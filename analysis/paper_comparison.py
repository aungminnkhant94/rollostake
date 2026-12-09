"""Prospective probability challengers, isolated from the official betting ledger.

Captures are immutable publication-batch experiments. Every challenger shares
the production history, pending exposure and bankroll at that capture; this is
not a replay of an autonomous counterfactual betting history.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from analysis.adjustment_layers import AdjustmentLayerEngine
from analysis.edge_calculator import EdgeCalculator
from analysis.shadow_validation import EnrichedMatchResult, ModelV2DixonColes, supported_teams
from config.paths import DB_PATH, PROJECT_ROOT
from models.core import MATCH_STATS_COLUMNS
from utils.forecast_history import utc_record_time
from utils.market_math import DEFAULT_POLYMARKET_SPORTS_FEE_RATE, net_ev_fraction
from utils.match_history import reconcile_history
from utils.match_resolver import (
    format_kickoff_local, freeze_fixture_timezone, kickoff_result_window_elapsed, parse_kickoff_utc,
)

VARIANTS = ('current', 'price_anchor_half', 'rolling_form_damped')
EXTRA_VARIANTS = ('model_v2_xg', 'model_v2_anchored_fee')
MODEL_V2_PARAMS = {
    'half_life_days': 180.0,
    'ridge': 2.0,
    'xg_weight': 0.50,
    'red_card_weight': 0.65,
    'history_limit': 380,
    'fee_rate': DEFAULT_POLYMARKET_SPORTS_FEE_RATE,
}
PROTOCOL = {
    'version': 1,
    'price_anchor_weight': 0.5,
    'rolling_movement_scale': 0.5,
    'checkpoint_weeks': 4,
    'promotion': 'RESEARCH_ONLY_NOT_PROMOTED',
    'scope': 'Publication batches with common frozen production history, exposure and bank',
}
UNDER_25_TRIAL_START = "2026-12-08"
UNDER_25_TRIAL_LIMIT = 2


def _now():
    return datetime.now(timezone.utc)


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _write(path, value, *, exclusive=False):
    with Path(path).open('x' if exclusive else 'w', encoding='utf-8') as handle:
        json.dump(value, handle, indent=2, allow_nan=False)
        handle.write('\n')


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _ro(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)


def _key(row):
    return (row['match_id'], row['market'], row['selection'])


def price_anchor(probability, odds):
    """A price is a conservative benchmark, not a fair market probability."""
    p, o = float(probability), float(odds)
    if not math.isfinite(p) or not 0 < p < 1 or not math.isfinite(o) or o <= 1:
        raise ValueError('Invalid probability or decimal odds for paper comparison')
    return 0.5 * p + 0.5 / o


class PriceAnchoredCalculator(EdgeCalculator):
    def _apply_settled_reliability(self, pick, code, reliability):
        calibrated = super()._apply_settled_reliability(pick, code, reliability)
        probability = price_anchor(calibrated.model_prob, calibrated.odds)
        edge, book = self.calculate_edge(probability, calibrated.odds)
        return replace(calibrated, model_prob=round(probability, 3), book_prob=book,
                       edge_pct=round(edge * 100, 1), quality=self.classify_pick(edge),
                       reasoning='Paper price anchor after existing downside calibration. ' + calibrated.reasoning)


class FeeAwarePriceAnchoredCalculator(PriceAnchoredCalculator):
    """Paper-only 50/50 market anchor with silent Polymarket sports taker fee deduction."""

    FEE_RATE = DEFAULT_POLYMARKET_SPORTS_FEE_RATE

    def _apply_settled_reliability(self, pick, code, reliability):
        anchored = super()._apply_settled_reliability(pick, code, reliability)
        net_ev = net_ev_fraction(
            min(max(anchored.model_prob, 1e-6), 1.0 - 1e-6),
            anchored.odds,
            fee_rate=self.FEE_RATE,
        )
        return replace(
            anchored,
            edge_pct=round(net_ev * 100, 1),
            quality=self.classify_pick(net_ev),
            reasoning=f'Paper fee-adjusted ({self.FEE_RATE:.0%} Polymarket sports curve). ' + anchored.reasoning,
        )


class DampedRollingEngine(AdjustmentLayerEngine):
    def _layer_rolling_blend(self, moves, lambda_h, lambda_a, *args):
        home, away = super()._layer_rolling_blend(moves, lambda_h, lambda_a, *args)
        home = lambda_h + 0.5 * (home - lambda_h)
        away = lambda_a + 0.5 * (away - lambda_a)
        active = abs(home-lambda_h) >= .005 or abs(away-lambda_a) >= .005
        moves[-1] = replace(moves[-1], home_after=home, away_after=away,
                            active=active,
                            evidence_state='NO_SIGNAL' if moves[-1].evidence_state=='ACTIVE' and not active else moves[-1].evidence_state,
                            note='Paper half-strength rolling movement; ' + moves[-1].note)
        return home, away


def capture_comparison(draft, *, db_path=DB_PATH, root=PROJECT_ROOT, store=None,
                       quote_evidence=None):
    """Freeze an audited future draft; run existing selectors in a private child.

    The caller owns the publication gate. This function cannot save official
    picks. A separate publication receipt makes an experiment evaluable.
    """
    if not draft.get('singles') and not draft.get('new_parleys'):
        return None
    if draft.get('blockers'):
        raise ValueError('Paper capture requires an unblocked reviewed draft')
    fingerprint = str(draft.get('input_fingerprint', ''))
    if len(fingerprint) != 64 or any(c not in '0123456789abcdef' for c in fingerprint):
        raise ValueError('Paper capture requires a complete input fingerprint')
    captured = _now()
    selected = draft['singles'] + [leg for slip in draft['new_parleys'] for leg in slip['legs']]
    if any(parse_kickoff_utc(r.get('kickoff')) is None or parse_kickoff_utc(r['kickoff']) <= captured for r in selected):
        raise ValueError('Paper tests must be frozen before kickoff; no historical backfill')
    budget = min(180, min((parse_kickoff_utc(r['kickoff'])-captured).total_seconds() for r in selected)-30)
    if budget <= 0:
        raise ValueError('Paper capture skipped to preserve publication time before kickoff')
    db_path, root = Path(db_path).resolve(), Path(root).resolve()
    store = Path(store or db_path.parent / 'paper_comparison').resolve()
    store.mkdir(parents=True, exist_ok=True)
    target = store / fingerprint
    if target.exists():
        verify_capture(target)
        if _read(target / 'reviewed.json') != draft:
            raise ValueError('Existing paper capture differs from reviewed draft')
        return target
    with tempfile.TemporaryDirectory(prefix='.capture-', dir=store) as tmp:
        stage = Path(tmp)
        runtime = stage / 'runtime'
        runtime.mkdir()
        # Freeze local Python sources, never credentials, dotenv or browser state.
        for package in ('analysis', 'models', 'utils', 'config', 'dashboard', 'scripts', 'scrapers'):
            for source in (root / package).glob('*.py'):
                destination = runtime / package / source.name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
        shutil.copyfile(root / 'main.py', runtime / 'main.py')
        (runtime / 'data').mkdir()
        with closing(_ro(db_path)) as live, closing(sqlite3.connect(runtime / 'data/rollo_stake.db')) as clone:
            live.backup(clone)
        raw_settings = _read(root / 'config/settings.json')
        allowed = ('bankroll', 'flat_stake', 'use_ranges', 'staking_mode', 'ranges',
                   'active_ranges', 'default_bookmaker', 'context_gate', 'adjustment_layers',
                   'fixture_timezone', 'fixture_days_ahead')
        settings = {k: raw_settings[k] for k in allowed if k in raw_settings}
        settings.setdefault('adjustment_layers', {})
        for key, default, destination in (
                ('manual_context_file', 'data/team_context.json', 'data/team_context.json'),
                ('standings_file', 'data/league_standings.json', 'data/league_standings.json')):
            source = Path(settings['adjustment_layers'].get(key, default))
            if not source.is_absolute():
                source = root / source
            if source.exists():
                shutil.copyfile(source, runtime / destination)
            settings['adjustment_layers'][key] = destination
        profile = root / 'data/external_card_profile.json'
        if profile.exists():
            shutil.copyfile(profile, runtime / 'data/external_card_profile.json')
        _write(runtime / 'config/settings.json', settings)
        _write(stage / 'reviewed.json', draft)
        _write(runtime / '.paper-runtime.json', {'frozen': True})
        if quote_evidence:
            source = Path(quote_evidence)
            # Optional opaque book/depth evidence; this is not a verified-fill receipt.
            _read(source)
            shutil.copyfile(source, stage / 'quote-evidence.json')
        completed = subprocess.run(
            [sys.executable, '-E', '-B', str(runtime / 'scripts/paper_comparison.py'),
             '_worker', '--reviewed', str(stage / 'reviewed.json'), '--output', str(stage / 'comparison.json')],
            cwd=runtime, capture_output=True, text=True, timeout=budget,
        )
        if completed.returncode:
            raise RuntimeError('Isolated paper worker failed: ' + completed.stderr[-1800:])
        comparison = _read(stage / 'comparison.json')
        if comparison['variants']['current']['singles'] != draft['singles'] or comparison['variants']['current']['new_parleys'] != draft['new_parleys']:
            raise ValueError('Frozen baseline does not reproduce the reviewed official card')
        # Any slower capture must still finish before the proposed matches start.
        if any(parse_kickoff_utc(r['kickoff']) <= _now() for r in selected):
            raise ValueError('Kickoff passed during paper capture')
        hashes = {str(p.relative_to(stage)).replace('\\', '/'): _sha(p)
                  for p in stage.rglob('*') if p.is_file()}
        _write(stage / 'manifest.json', {
            'protocol': PROTOCOL, 'run_id': fingerprint, 'captured_at': captured.isoformat(),
            'completed_at': _now().isoformat(), 'files': hashes,
            'original_settings_sha256': _sha(root / 'config/settings.json'),
            'execution_costs': 'UNAVAILABLE: paper gross returns only; no verified fills/fees',
            'quote_evidence_attached': bool(quote_evidence),
        })
        stage.rename(target)
    return target


def verify_capture(path):
    path = Path(path)
    manifest = _read(path / 'manifest.json')
    if manifest.get('protocol') != PROTOCOL or not {'comparison.json','reviewed.json'} <= set(manifest.get('files',{})):
        raise ValueError('Unknown or incomplete paper protocol manifest')
    for name, expected in manifest['files'].items():
        file = (path / name).resolve()
        if path.resolve() not in file.parents or _sha(file) != expected:
            raise ValueError('Paper capture integrity failure: ' + name)
    return manifest


def mark_published(path, fingerprint):
    if path is None:
        return
    path = Path(path)
    manifest = verify_capture(path)
    if manifest['run_id'] != fingerprint:
        raise ValueError('Paper publication receipt fingerprint mismatch')
    receipt = path / 'published.json'
    if not receipt.exists():
        _write(receipt, {'run_id': fingerprint, 'published_at': _now().isoformat(),
                         'manifest_sha256': _sha(path / 'manifest.json')}, exclusive=True)


def record_failure(db_path, phase, error):
    store=Path(db_path).resolve().parent/'paper_comparison'
    store.mkdir(parents=True,exist_ok=True)
    with (store/'failures.jsonl').open('a',encoding='utf-8') as handle:
        handle.write(json.dumps({'at':_now().isoformat(),'phase':phase,'error':str(error)[:2000]})+'\n')


def _recompute_damped(db_path, settings, scope):
    """Change only a disposable DB, with a baseline reproduction gate per match."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        if not scope:
            return []
        placeholders=','.join('?' for _ in scope)
        matches = [dict(r) for r in conn.execute('SELECT * FROM matches WHERE match_id IN ('+placeholders+') ORDER BY match_id',sorted(scope))]
        baseline, damped = AdjustmentLayerEngine(settings), DampedRollingEngine(settings)
        failures = []
        for match in matches:
            pred = conn.execute('SELECT * FROM predictions WHERE match_id=?', (match['match_id'],)).fetchone()
            layers = conn.execute('SELECT * FROM prediction_adjustment_layers WHERE match_id=? ORDER BY layer_no', (match['match_id'],)).fetchall()
            if not pred:
                failures.append({'match_id':match['match_id'],'reason':'missing forecast'})
                continue
            if len(layers) != 14 or any(utc_record_time(r['created_at']) is None or not utc_record_time(r['created_at']) <= _now() < parse_kickoff_utc(match['kickoff']) for r in layers):
                conn.execute("UPDATE predictions SET model_status='UNAVAILABLE' WHERE match_id=?", (match['match_id'],))
                failures.append({'match_id':match['match_id'],'reason':'missing complete pre-kickoff layers'})
                continue
            try:
                raw = dict(pred)
                raw.update(lambda_h=float(layers[0]['home_before']), lambda_a=float(layers[0]['away_before']))
                if any(not math.isfinite(raw[k]) or raw[k]<=0 for k in ('lambda_h','lambda_a')):
                    raise ValueError('invalid saved base lambdas')
                reproduced = baseline.apply(match, raw)
                if any(abs(float(reproduced[k]) - float(pred[k])) > 0.0011 for k in ('lambda_h', 'lambda_a', 'prob_home_win', 'prob_draw', 'prob_away_win')):
                    raise ValueError('frozen context cannot reproduce original forecast')
                adjusted = damped.apply(match, raw)
            except (ValueError,TypeError,ArithmeticError) as exc:
                conn.execute("UPDATE predictions SET model_status='UNAVAILABLE' WHERE match_id=?", (match['match_id'],))
                failures.append({'match_id':match['match_id'],'reason':str(exc)})
                continue
            columns = ('lambda_h', 'lambda_a', 'prob_home_win', 'prob_draw', 'prob_away_win',
                       'prob_over_1_5', 'prob_over_2_5', 'prob_under_2_5', 'prob_btts_yes',
                       'adj_prob_home', 'adj_prob_draw', 'adj_prob_away', 'adjustment_note')
            conn.execute('UPDATE predictions SET ' + ','.join(k+'=?' for k in columns) + ' WHERE match_id=?',
                         [adjusted[k] for k in columns] + [match['match_id']])
            # Preserve the source calculation timestamp; no artificial freshness.
            for move in adjusted['layers']:
                conn.execute('''UPDATE prediction_adjustment_layers SET home_before=?,away_before=?,home_after=?,away_after=?,note=?,active=?,evidence_state=? WHERE match_id=? AND layer_no=?''',
                             (move.home_before, move.away_before, move.home_after, move.away_after,
                              move.note, int(move.active), move.evidence_state, match['match_id'], move.layer_no))
        conn.commit()
    return failures


def worker(reviewed, output):
    """Private-runtime entry point. It cannot run against the live checkout."""
    root = Path(PROJECT_ROOT).resolve()
    if not (root / '.paper-runtime.json').is_file() or Path(DB_PATH).resolve() != root / 'data/rollo_stake.db':
        raise ValueError('Worker requires a disposable frozen paper runtime')
    if Path(output).resolve() != root.parent/'comparison.json' or Path(reviewed).resolve() != root.parent/'reviewed.json':
        raise ValueError('Worker output and reviewed draft must stay in its private capture directory')
    with freeze_fixture_timezone():
        _compare_frozen_variants(reviewed, output)


def _recompute_model_v2(db_path, settings, scope, cutoff):
    """Refit Model V2 on exact-league frozen history and rerun all 14 context layers."""
    if not scope:
        return [], 0
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        placeholders = ','.join('?' for _ in scope)
        upcoming = [dict(r) for r in conn.execute(
            'SELECT * FROM matches WHERE match_id IN (' + placeholders + ') ORDER BY match_id',
            sorted(scope),
        )]
        target_leagues = sorted({str(m['league']) for m in upcoming if m.get('league')})
        if not target_leagues:
            return [{'match_id': '*', 'reason': 'no scoped leagues'}], 0

        has_stats = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='match_stats'"
        ).fetchone() is not None
        lg_placeholders = ','.join('?' for _ in target_leagues)
        if has_stats:
            stat_select = ', '.join(f's.{col}' for col in MATCH_STATS_COLUMNS)
            hist_query = f"""
                SELECT m.match_id, m.home_team, m.away_team, m.league, m.kickoff,
                       m.home_goals, m.away_goals, {stat_select}
                FROM matches m
                LEFT JOIN match_stats s ON s.match_id = m.match_id
                WHERE m.status='completed' AND m.home_goals IS NOT NULL AND m.away_goals IS NOT NULL
                  AND m.league IN ({lg_placeholders})
            """
        else:
            hist_query = f"""
                SELECT match_id, home_team, away_team, league, kickoff, home_goals, away_goals
                FROM matches
                WHERE status='completed' AND home_goals IS NOT NULL AND away_goals IS NOT NULL
                  AND league IN ({lg_placeholders})
            """
        reconciled = reconcile_history(conn.execute(hist_query, target_leagues).fetchall())

        from datetime import timedelta
        by_league = defaultdict(list)
        for row in reconciled:
            ko = parse_kickoff_utc(row['kickoff'])
            if ko is None or ko + timedelta(minutes=105) > cutoff:
                continue
            if str(row['match_id']).lower().startswith(('demo', 'sample')):
                continue
            stats = {col: row[col] for col in MATCH_STATS_COLUMNS if col in row and row[col] is not None}
            by_league[row['league']].append(EnrichedMatchResult(
                row['home_team'], row['away_team'], row['home_goals'], row['away_goals'],
                row['kickoff'], row['league'], stats=stats or None,
            ))

        fitted_models = {}
        league_errors = {}
        for league in target_leagues:
            train = by_league.get(league, [])
            if len(train) < 20:
                league_errors[league] = f'fewer than 20 completed exact-league matches ({len(train)})'
                continue
            try:
                fitted_models[league] = ModelV2DixonColes(
                    cutoff,
                    half_life_days=MODEL_V2_PARAMS['half_life_days'],
                    ridge=MODEL_V2_PARAMS['ridge'],
                    xg_weight=MODEL_V2_PARAMS['xg_weight'],
                    red_card_weight=MODEL_V2_PARAMS['red_card_weight'],
                    history_limit=MODEL_V2_PARAMS['history_limit'],
                ).fit(train)
            except (ValueError, ArithmeticError) as exc:
                league_errors[league] = str(exc)

        engine = AdjustmentLayerEngine(settings)
        failures = []
        updated = 0
        for match in upcoming:
            mid = match['match_id']
            league = match['league']
            pred_row = conn.execute('SELECT * FROM predictions WHERE match_id=?', (mid,)).fetchone()
            if not pred_row:
                failures.append({'match_id': mid, 'reason': 'missing baseline forecast'})
                continue
            model = fitted_models.get(league)
            if model is None:
                conn.execute("UPDATE predictions SET model_status='UNAVAILABLE' WHERE match_id=?", (mid,))
                failures.append({'match_id': mid, 'reason': league_errors.get(league, 'league model unavailable')})
                continue
            probe = EnrichedMatchResult(match['home_team'], match['away_team'], 0, 0, match['kickoff'], league)
            if not supported_teams(model, probe):
                conn.execute("UPDATE predictions SET model_status='UNAVAILABLE' WHERE match_id=?", (mid,))
                failures.append({'match_id': mid, 'reason': 'insufficient team training support in Model V2 fit'})
                continue
            try:
                base_pred = model.predict(match['home_team'], match['away_team'])
                adjusted = engine.apply(match, base_pred)
            except (ValueError, TypeError, ArithmeticError) as exc:
                conn.execute("UPDATE predictions SET model_status='UNAVAILABLE' WHERE match_id=?", (mid,))
                failures.append({'match_id': mid, 'reason': str(exc)})
                continue
            columns = (
                'lambda_h', 'lambda_a', 'prob_home_win', 'prob_draw', 'prob_away_win',
                'prob_over_1_5', 'prob_over_2_5', 'prob_under_2_5', 'prob_btts_yes',
                'adj_prob_home', 'adj_prob_draw', 'adj_prob_away', 'adjustment_note',
                'model_status', 'model_league', 'training_matches',
                'home_training_matches', 'away_training_matches',
            )
            conn.execute(
                'UPDATE predictions SET ' + ','.join(k + '=?' for k in columns) + ' WHERE match_id=?',
                [adjusted[k] for k in columns] + [mid],
            )
            conn.execute('DELETE FROM prediction_adjustment_layers WHERE match_id=?', (mid,))
            for move in adjusted['layers']:
                conn.execute(
                    '''INSERT INTO prediction_adjustment_layers
                       (match_id, layer_no, layer_name, home_before, away_before,
                        home_after, away_after, note, active, evidence_state, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    (
                        mid, move.layer_no, move.layer_name,
                        round(move.home_before, 4), round(move.away_before, 4),
                        round(move.home_after, 4), round(move.away_after, 4),
                        move.note, int(move.active), move.evidence_state,
                        pred_row['calculated_at'],
                    ),
                )
            updated += 1
        conn.commit()
    return failures, updated


def _run_frozen_variant(variant, pool_db, latest, draft, settings, card_module, dashboard_module, evidence_cache, now):
    Path(DB_PATH).write_bytes(pool_db)
    if variant == 'price_anchor_half':
        card_module.EdgeCalculator = PriceAnchoredCalculator
    elif variant == 'model_v2_anchored_fee':
        card_module.EdgeCalculator = FeeAwarePriceAnchoredCalculator
    else:
        card_module.EdgeCalculator = EdgeCalculator
    dashboard_module.EdgeCalculator = card_module.EdgeCalculator
    try:
        recompute_exclusions = []
        if variant == 'rolling_form_damped':
            recompute_exclusions = _recompute_damped(DB_PATH, settings, {r['match_id'] for r in latest.values()})
        elif variant in EXTRA_VARIANTS:
            recompute_exclusions, updated = _recompute_model_v2(
                DB_PATH, settings, {r['match_id'] for r in latest.values()}, now
            )
            if updated == 0:
                return {
                    'status': 'UNAVAILABLE',
                    'reason': 'no fixtures had sufficient exact-league history for Model V2 refit',
                    'singles': [], 'new_parleys': [], 'forecasts': [],
                    'recompute_exclusions': recompute_exclusions,
                }
        proposed, _, calc = card_module.draft_card(league=draft.get('league'))
        raw = {_key(asdict(p)): p for p in calc.generate_picks(league=draft.get('league'), min_edge=-1.0)}
        reliability = calc._settled_market_reliability()
        leg_reliability = calc._settled_parley_reliability()
        traps = calc._loss_trap_segments()
        stake_slots = {
            band: calc._range_bank_state(band, config)['stake_slots']
            for band, config in calc.range_configs.items()
        }
        eligible_legs = {_key(r) for r in dashboard_module.DashboardGenerator(initialize=False)._parley_candidates()}
        selected = {(_key(r), r['range_code']) for r in proposed['singles']}
        selected.update((_key(r), 'P') for slip in proposed['new_parleys'] for r in slip['legs'])
        forecasts = []
        for key, quote in latest.items():
            pick = raw.get(key)
            if pick is not None and key not in evidence_cache:
                evidence_cache[key] = card_module._evidence_blockers([asdict(pick)], calc.bookmaker)
            for band in ('D', 'C', 'P'):
                reason = []
                probability = None
                evidence_issues = []
                if pick is None:
                    reason.append('unsupported, missing forecast or production eligibility gate')
                else:
                    adjusted = calc._apply_settled_reliability(pick, 'D' if band == 'P' else band, reliability)
                    if band == 'P':
                        leg = calc._apply_settled_reliability(pick, 'P', leg_reliability)
                        if leg.model_prob < adjusted.model_prob:
                            adjusted = leg
                        if key not in eligible_legs:
                            reason.append('parley probability, price, context or learned-loss gate')
                    else:
                        config = calc.range_configs.get(band)
                        if config is None:
                            reason.append('inactive risk band')
                        else:
                            if stake_slots[band] <= 0: reason.append('bank below stake or fully reserved')
                            if not config.min_odds <= adjusted.odds <= config.max_odds: reason.append('odds band')
                            if adjusted.edge_pct / 100 < config.min_edge: reason.append('minimum edge')
                            if adjusted.model_prob < config.min_model_prob: reason.append('minimum probability')
                            if adjusted.quality == 'SKIP': reason.append('quality')
                            if not calc._range_filter_match(adjusted, config): reason.append('range/context filter')
                            if calc._is_hard_loss_trap(adjusted, band, traps) or calc._matches_loss_trap(adjusted, band, traps): reason.append('learned loss trap')
                    probability = adjusted.model_prob
                    evidence_issues = evidence_cache[key]
                    reason.extend(evidence_issues)
                is_selected = (key, band) in selected
                if not is_selected and not reason:
                    reason.append('ranking, market capacity or existing/cross-card exposure')
                forecasts.append({k: quote[k] for k in ('match_id', 'home_team', 'away_team', 'league', 'kickoff', 'market', 'selection', 'odds', 'scraped_at', 'prediction_at')} | {
                    'band': band, 'model_prob': probability, 'selected': is_selected,
                    'rejections': reason, 'eligible_for_scoring': probability is not None and not evidence_issues and not pick.missing_context,
                })
        return {
            'status': 'READY' if not proposed['blockers'] else 'BLOCKED',
            'singles': proposed['singles'], 'new_parleys': proposed['new_parleys'],
            'blockers': proposed['blockers'], 'forecasts': forecasts,
            'context_blocks': proposed['context_blocks'], 'production_exclusions': proposed['production_exclusions'],
            'recompute_exclusions': recompute_exclusions,
        }
    except (ValueError, sqlite3.Error) as exc:
        return {'status': 'UNAVAILABLE', 'reason': str(exc), 'singles': [], 'new_parleys': [], 'forecasts': []}


def _compare_frozen_variants(reviewed, output):
    from config.settings import load_settings
    import dashboard.generator as dashboard_module
    import scripts.rebuild_card as card_module
    draft = _read(reviewed)
    settings = load_settings()
    original = Path(DB_PATH).read_bytes()
    result = {'variants': {}, 'extra_variants': {}, 'model_v2_params': MODEL_V2_PARAMS, 'protocol': PROTOCOL}
    evidence_cache = {}
    with closing(_ro(DB_PATH)) as conn:
        conn.row_factory = sqlite3.Row
        records = [dict(r) for r in conn.execute('''SELECT o.*,m.home_team,m.away_team,m.league,m.kickoff,p.calculated_at AS prediction_at
            FROM odds o JOIN matches m USING(match_id) LEFT JOIN predictions p USING(match_id)
            WHERE m.status='scheduled' ORDER BY o.scraped_at DESC,o.id DESC''')]
    now = _now()
    latest = {}
    for row in records:
        kickoff = parse_kickoff_utc(row['kickoff'])
        if not kickoff or kickoff <= now or (kickoff-now).total_seconds() >= 7*86400:
            continue
        if str(row['bookmaker']).lower() != str(settings.get('default_bookmaker', 'polymarket')).lower():
            continue
        if draft.get('league') and row['league'] != draft['league']:
            continue
        latest.setdefault(_key(row), row)
    # Freeze exactly the latest quote per supported source selection in all versions.
    with closing(sqlite3.connect(DB_PATH)) as conn:
        conn.execute('DELETE FROM odds')
        for row in latest.values():
            cols = [k for k in row if k not in ('home_team','away_team','league','kickoff','prediction_at')]
            conn.execute('INSERT INTO odds ('+','.join(cols)+') VALUES ('+','.join('?' for _ in cols)+')', [row[k] for k in cols])
        conn.commit()
    pool_db = Path(DB_PATH).read_bytes()
    try:
        for variant in VARIANTS:
            result['variants'][variant] = _run_frozen_variant(
                variant, pool_db, latest, draft, settings, card_module, dashboard_module, evidence_cache, now
            )
        for extra in EXTRA_VARIANTS:
            result['extra_variants'][extra] = _run_frozen_variant(
                extra, pool_db, latest, draft, settings, card_module, dashboard_module, evidence_cache, now
            )
        _write(output, result)
    finally:
        Path(DB_PATH).write_bytes(original)


def _outcome(conn, row, now):
    from scripts.import_match_results import _settle_selection
    match = conn.execute('SELECT home_team,away_team,kickoff,status,home_goals,away_goals FROM matches WHERE match_id=?', (row['match_id'],)).fetchone()
    if not match or match[3] != 'completed' or match[4] is None or match[5] is None:
        return None
    if match[0:2] != (row['home_team'], row['away_team']) or parse_kickoff_utc(match[2]) != parse_kickoff_utc(row['kickoff']):
        return None
    if not kickoff_result_window_elapsed(row['kickoff'], now_utc=now):
        return None
    return _settle_selection(row['selection'], row['market'], row['home_team'], row['away_team'], match[4], match[5])


def _metrics(rows):
    decided = [r for r in rows if r.get('result') in ('win','loss','push')]
    binary = [r for r in decided if r['result'] != 'push' and r.get('model_prob') is not None]
    wins = sum(r['result']=='win' for r in decided)
    losses = sum(r['result']=='loss' for r in decided)
    staked = sum(r.get('stake',0) for r in decided)
    pnl = sum(r.get('pnl',0) for r in decided)
    running = peak = drawdown = 0.
    streak = longest = 0
    for r in sorted(decided,key=lambda r:parse_kickoff_utc(r['kickoff'])):
        running += r.get('pnl',0); peak=max(peak,running); drawdown=max(drawdown,peak-running)
        if r['result']=='loss': streak+=1; longest=max(longest,streak)
        elif r['result']=='win': streak=0
    bins = []
    for lower, upper in ((0,.55),(.55,.6),(.6,.65),(.65,.7),(.7,.8),(.8,1.01)):
        group = [r for r in binary if lower <= r['model_prob'] < upper]
        if group: bins.append({'range':[lower,min(upper,1)],'n':len(group),'mean_forecast':sum(r['model_prob'] for r in group)/len(group),'observed_rate':sum(r['result']=='win' for r in group)/len(group)})
    return {'n':len(rows),'settled':len(decided),'pending':len(rows)-len(decided),'wins':wins,'losses':losses,
        'pushes':len(decided)-wins-losses,'hit_rate':wins/(wins+losses) if wins+losses else None,
        'staked':staked,'gross_pnl':pnl,'gross_roi':pnl/staked if staked else None,
        'net_pnl':pnl-sum(r['cost'] for r in decided) if decided and all(r.get('cost') is not None for r in decided) else None,
        'net_roi':(pnl-sum(r['cost'] for r in decided))/staked if staked and all(r.get('cost') is not None for r in decided) else None,
        'missing_cost_records':sum(r.get('cost') is None for r in decided),
        'max_gross_drawdown':drawdown,'longest_losing_run':longest,
        'unique_matches':len({r['match_id'] for r in rows}),
        'brier':sum((r['model_prob']-(r['result']=='win'))**2 for r in binary)/len(binary) if binary else None,
        'log_loss':-sum(math.log(max(1e-9,min(1-1e-9,r['model_prob'] if r['result']=='win' else 1-r['model_prob']))) for r in binary)/len(binary) if binary else None,
        'calibration':bins}


def _low_risk_under_25_trial(rows):
    """Paper-only cap on the exact baseline selections and recorded prices."""
    from scripts.rebuild_card import _is_under_25

    rows = list(rows)
    unders_by_week = defaultdict(list)
    for row in rows:
        if row['market'] == 'OU' and _is_under_25(row['selection']):
            unders_by_week[row['publication_week']].append(row)
    omitted_ids = set()
    for unders in unders_by_week.values():
        unders.sort(key=lambda row: (
            row['published_at'], -float(row.get('edge_pct') or 0), -float(row['model_prob']), row['match_id'],
        ))
        omitted_ids.update(row['decision_id'] for row in unders[UNDER_25_TRIAL_LIMIT:])

    periods = {'retrospective': defaultdict(list), 'prospective': defaultdict(list)}
    for row in rows:
        published_date = row['published_at'].astimezone(ZoneInfo('Asia/Macau')).date().isoformat()
        period = 'prospective' if published_date >= UNDER_25_TRIAL_START else 'retrospective'
        periods[period][row['publication_week']].append((row, row['decision_id'] not in omitted_ids))

    def summarize(entries):
        baseline = [row for row, _ in entries]
        kept = [row for row, keep in entries if keep]
        omitted = [row for row, keep in entries if not keep]
        return {
            'baseline': _metrics(baseline),
            'cap_two': _metrics(kept),
            'idle_reference_stake': sum(row['stake'] for row in omitted),
            'omitted_decision_ids': [row['decision_id'] for row in omitted],
        }

    result = {'limit': UNDER_25_TRIAL_LIMIT, 'prospective_start_macau': UNDER_25_TRIAL_START}
    for period, weeks in periods.items():
        weekly = {week: summarize(entries) for week, entries in weeks.items()}
        result[period] = summarize([entry for entries in weeks.values() for entry in entries]) | {
            'weeks': weekly,
            'completed_binding_weeks': sum(
                bool(summary['omitted_decision_ids']) and summary['baseline']['pending'] == 0
                for summary in weekly.values()
            ),
        }
    return result


def _fee_aware_low_risk_trial(rows, *, fee_rate=DEFAULT_POLYMARKET_SPORTS_FEE_RATE):
    """Paper-only diagnostic applying Polymarket sports taker fee and OU / edge filters."""
    rows = list(rows)
    fee_rows = []
    for row in rows:
        ask = 1.0 / float(row['odds'])
        est_fee = float(row['stake']) * fee_rate * (1.0 - ask)
        net_ev = net_ev_fraction(min(max(float(row['model_prob']), 1e-6), 1.0 - 1e-6), float(row['odds']), fee_rate=fee_rate)
        fee_rows.append(dict(row, cost=est_fee, _est_net_ev=net_ev))

    def _subset(predicate):
        kept = [r for r in fee_rows if predicate(r)]
        return _metrics(kept)

    return {
        'fee_rate': fee_rate,
        'all_after_fee': _subset(lambda r: True),
        'net_ev_ge_5pct': _subset(lambda r: r['_est_net_ev'] >= 0.05),
        'ou_only_after_fee': _subset(lambda r: str(r.get('market') or '').upper() == 'OU'),
        'ou_and_keep_after_fee': _subset(
            lambda r: str(r.get('market') or '').upper() == 'OU' and float(r.get('edge_pct') or (r['model_prob'] * r['odds'] - 1) * 100) < 25.0
        ),
    }


def evaluate_comparisons(*, db_path=DB_PATH, store=None, now=None, costs=None):
    """Read immutable forecasts and verified completed ledger scores only."""
    with freeze_fixture_timezone():
        return _evaluate_comparisons_impl(db_path=db_path, store=store, now=now, costs=costs)


def _evaluate_comparisons_impl(*, db_path=DB_PATH, store=None, now=None, costs=None):
    now = now or _now()
    store = Path(store or Path(db_path).parent / 'paper_comparison')
    cost_input = _read(costs) if costs is not None else {}
    if cost_input and cost_input.get('basis') not in ('estimated','provided'):
        raise ValueError('Cost input requires basis estimated or provided')
    cost_values=cost_input.get('costs',{})
    if not isinstance(cost_values,dict) or any(isinstance(v,bool) or not isinstance(v,(int,float)) or not math.isfinite(v) or v<0 for v in cost_values.values()):
        raise ValueError('Costs must be explicit finite nonnegative amounts by decision ID')
    report = {'protocol':PROTOCOL,'as_of':now.isoformat(),'status':'WAITING_FOR_FIRST_FUTURE_CARD',
              'published_batches':0,'completed_weeks':0,'checkpoint_reached':False,
              'promotion_allowed':False,'variants':{},'model_v2_challengers':{},'batches':[], 'errors':[],
              'decisions':[], 'exposure_exclusions':[], 'cost_basis':cost_input.get('basis'),
              'weekly_coverage':{}, 'capture_failures':[], 'pending_fixtures':[],
              'low_risk_under_25_trial':_low_risk_under_25_trial(()),
              'low_risk_fee_ev_trial':{
                  'current': _fee_aware_low_risk_trial(()),
                  'price_anchor_half': _fee_aware_low_risk_trial(()),
              },
              'limitations':['Gross saved-price paper returns; verified execution costs/fills unavailable.',
                  'Common production history, pending exposure and bank at each publication; not autonomous alternate-history strategies.',
                  'Repeated refreshes deduplicate outcomes; weeks, not publication calls, determine the checkpoint.']}
    if not store.exists():
        return report
    failures=store/'failures.jsonl'
    if failures.exists():
        for line in failures.read_text(encoding='utf-8').splitlines():
            try: report['capture_failures'].append(json.loads(line))
            except ValueError: report['errors'].append({'run':'failure-log','reason':'Malformed paper failure record'})
    forecasts = {v:{} for v in VARIANTS}
    selections = {v:{b:{} for b in ('D','C','P')} for v in VARIANTS}
    exposure = {v:set() for v in VARIANTS}
    extra_forecasts = {v:{} for v in EXTRA_VARIANTS}
    extra_selections = {v:{b:{} for b in ('D','C','P')} for v in EXTRA_VARIANTS}
    extra_exposure = {v:set() for v in EXTRA_VARIANTS}
    extra_week_ready = {v: defaultdict(list) for v in EXTRA_VARIANTS}
    pending_fixtures = {}
    def need_result(row, outcome):
        if outcome is None:
            pending_fixtures.setdefault(row['match_id'],{
                k:row.get(k) for k in ('match_id','home_team','away_team','league','kickoff')
            } | {'kickoff_macau':format_kickoff_local(row['kickoff']),
                 'result_window_elapsed':kickoff_result_window_elapsed(row['kickoff'],now_utc=now),
                 'action':'Verify exact final source before importing; never infer final status from elapsed time.'})
    week_ready = defaultdict(list)
    with closing(_ro(db_path)) as conn:
        captures = []
        for path in store.iterdir():
            if not path.is_dir() or not (path/'manifest.json').is_file() or not (path/'published.json').is_file():
                continue
            try:
                manifest = verify_capture(path)
                receipt = _read(path/'published.json')
                if receipt.get('manifest_sha256') != _sha(path/'manifest.json') or receipt.get('run_id') != manifest['run_id']:
                    raise ValueError('Publication receipt does not match capture')
                captured, published = utc_record_time(manifest['captured_at']), utc_record_time(receipt['published_at'])
                if not captured or not published or not captured <= published <= now:
                    raise ValueError('Invalid capture/publication timing')
                captures.append((captured,published,path,_read(path/'comparison.json')))
            except (ValueError,OSError,KeyError) as exc:
                report['errors'].append({'run':path.name,'reason':str(exc)})
        for captured,published,path,data in sorted(captures,key=lambda x:x[0]):
            report['published_batches'] += 1
            local = published.astimezone(ZoneInfo('Asia/Macau'))
            from datetime import timedelta
            week = (local-timedelta(days=local.weekday())).date().isoformat()
            batch = {'run_id':path.name,'week':week,'variants':{}}
            all_ready = True
            for variant in VARIANTS:
                entry = data['variants'].get(variant,{})
                if entry.get('status') != 'READY':
                    all_ready = False
                    batch['variants'][variant]={'status':entry.get('status','UNAVAILABLE'),'reason':entry.get('reason',entry.get('blockers'))}
                    continue
                new = []
                scoring_rows = []
                for r in entry['forecasts']:
                    kickoff = parse_kickoff_utc(r['kickoff'])
                    if not kickoff or kickoff <= published or not r.get('eligible_for_scoring'):
                        continue
                    row = dict(r,result=_outcome(conn,r,now))
                    need_result(r,row['result'])
                    forecasts[variant].setdefault((_key(r),r['band']),row)
                    scoring_rows.append(row)
                for r in entry['singles']:
                    if parse_kickoff_utc(r['kickoff']) <= published:
                        all_ready=False; continue
                    outcome=_outcome(conn,r,now)
                    need_result(r,outcome)
                    row=dict(r,result=outcome,pnl=(r['stake']*(r['odds']-1) if outcome=='win' else -r['stake'] if outcome=='loss' else 0))
                    row['publication_week']=week
                    row['published_at']=published
                    if r['match_id'] in exposure[variant]:
                        report['exposure_exclusions'].append({'run_id':path.name,'variant':variant,'match_id':r['match_id'],'reason':'prior frozen paper exposure'})
                        continue
                    exposure[variant].add(r['match_id'])
                    identity=json.dumps([path.name,variant,r['range_code'],_key(r)],separators=(',',':'))
                    row['decision_id']=hashlib.sha256(identity.encode()).hexdigest()
                    row['cost']=cost_values.get(row['decision_id'])
                    # First selection per match/band wins; refreshes cannot add exposure twice.
                    selections[variant][r['range_code']].setdefault(r['match_id'],row)
                    new.append(row)
                for slip in entry['new_parleys']:
                    if any(parse_kickoff_utc(r['kickoff'])<=published for r in slip['legs']):
                        all_ready=False
                        continue
                    outcomes=[_outcome(conn,r,now) for r in slip['legs']]
                    for leg,outcome in zip(slip['legs'],outcomes):
                        need_result(leg,outcome)
                    outcome='loss' if 'loss' in outcomes else ('win' if all(x is not None for x in outcomes) and 'win' in outcomes else 'push' if all(x=='push' for x in outcomes) else None)
                    # A push changes effective odds; use exactly the official slip accounting.
                    effective=math.prod(r['odds'] for r,x in zip(slip['legs'],outcomes) if x=='win')
                    payout=0 if outcome=='loss' else slip['stake']*effective if outcome else 0
                    matches={r['match_id'] for r in slip['legs']}
                    if exposure[variant] & matches:
                        report['exposure_exclusions'].append({'run_id':path.name,'variant':variant,'matches':sorted(matches),'reason':'prior frozen paper exposure'})
                        continue
                    exposure[variant].update(matches)
                    key=tuple(sorted(_key(r) for r in slip['legs']))
                    identity=json.dumps([path.name,variant,'P',key],separators=(',',':'))
                    decision_id=hashlib.sha256(identity.encode()).hexdigest()
                    known_kickoffs=[r['kickoff'] for r,x in zip(slip['legs'],outcomes) if x is not None]
                    played=max(known_kickoffs or [r['kickoff'] for r in slip['legs']],key=parse_kickoff_utc)
                    row=dict(slip,match_id='|'.join(sorted(matches)),market='PARLEY',selection=slip['label'],
                        kickoff=played,result=outcome,pnl=payout-slip['stake'] if outcome else 0,
                        decision_id=decision_id,cost=cost_values.get(decision_id),publication_week=week)
                    selections[variant]['P'].setdefault(key,row);new.append(row)
                all_ready = all_ready and bool(scoring_rows) and all(r['result'] is not None for r in new+scoring_rows)
                batch['variants'][variant]={'status':'READY','new_low_risk':sum(r['range_code']=='D' for r in entry['singles']),
                    'low_risk_target_met_in_batch':8<=sum(r['range_code']=='D' for r in entry['singles'])<=10,
                    'new_slips':len(entry['new_parleys']),'pending':sum(r['result'] is None for r in new)}
            for extra in EXTRA_VARIANTS:
                entry = (data.get('extra_variants') or {}).get(extra)
                if not entry or entry.get('status') != 'READY':
                    continue
                extra_new = []
                extra_scoring = []
                extra_ready = True
                for r in entry.get('forecasts', []):
                    kickoff = parse_kickoff_utc(r['kickoff'])
                    if not kickoff or kickoff <= published or not r.get('eligible_for_scoring'):
                        continue
                    row = dict(r, result=_outcome(conn, r, now))
                    extra_forecasts[extra].setdefault((_key(r), r['band']), row)
                    extra_scoring.append(row)
                for r in entry.get('singles', []):
                    if parse_kickoff_utc(r['kickoff']) <= published:
                        extra_ready = False
                        continue
                    outcome = _outcome(conn, r, now)
                    row = dict(r, result=outcome, pnl=(r['stake'] * (r['odds'] - 1) if outcome == 'win' else -r['stake'] if outcome == 'loss' else 0))
                    row['publication_week'] = week
                    row['published_at'] = published
                    if r['match_id'] in extra_exposure[extra]:
                        continue
                    extra_exposure[extra].add(r['match_id'])
                    identity = json.dumps([path.name, extra, r['range_code'], _key(r)], separators=(',', ':'))
                    row['decision_id'] = hashlib.sha256(identity.encode()).hexdigest()
                    row['cost'] = cost_values.get(row['decision_id'])
                    extra_selections[extra][r['range_code']].setdefault(r['match_id'], row)
                    extra_new.append(row)
                extra_ready = extra_ready and bool(extra_scoring) and all(r['result'] is not None for r in extra_new + extra_scoring)
                extra_week_ready[extra][week].append(extra_ready)
            week_ready[week].append(all_ready)
            report['batches'].append(batch)
    common = set.intersection(*(set(forecasts[v]) for v in VARIANTS)) if captures else set()
    for variant in VARIANTS:
        report['variants'][variant]={'forecast_scores':{band:_metrics([r for key,r in forecasts[variant].items() if key in common and r['band']==band]) for band in ('D','C','P')},
            'paper_cards':{band:_metrics(list(rows.values())) for band,rows in selections[variant].items()}}
        for band, rows in selections[variant].items():
            for row in rows.values():
                report['decisions'].append({k:row.get(k) for k in ('decision_id','match_id','market','selection','kickoff','odds','stake','model_prob','result','pnl','cost')} | {'variant':variant,'band':band})
        counts={}
        for week in week_ready:
            counts[week]={band:sum(r['publication_week']==week for r in rows.values()) for band,rows in selections[variant].items()}
            counts[week]['low_risk_target_met']=8<=counts[week]['D']<=10
        report['weekly_coverage'][variant]=counts
    report['completed_weeks']=sum(all(x) for x in week_ready.values())
    report['low_risk_under_25_trial'] = _low_risk_under_25_trial(selections['current']['D'].values())
    report['low_risk_fee_ev_trial'] = {
        'current': _fee_aware_low_risk_trial(selections['current']['D'].values()),
        'price_anchor_half': _fee_aware_low_risk_trial(selections['price_anchor_half']['D'].values()),
    }
    for extra in EXTRA_VARIANTS:
        report['model_v2_challengers'][extra] = {
            'forecast_scores': {
                band: _metrics([r for r in extra_forecasts[extra].values() if r['band'] == band])
                for band in ('D', 'C', 'P')
            },
            'paper_cards': {
                band: _metrics(list(rows.values()))
                for band, rows in extra_selections[extra].items()
            },
            'low_risk_fee_diagnostic': _fee_aware_low_risk_trial(extra_selections[extra]['D'].values()),
            'completed_weeks': sum(all(x) for x in extra_week_ready[extra].values()),
        }
    report['pending_fixtures']=sorted(pending_fixtures.values(),key=lambda r:parse_kickoff_utc(r['kickoff']))
    report['paired_forecast_keys']=len(common)
    report['paired_forecast_scope']='Same match, market, selection and band, first eligible pre-kickoff forecast in each version; selections from one match are correlated.'
    report['checkpoint_reached']=report['completed_weeks']>=PROTOCOL['checkpoint_weeks']
    if report['published_batches']:
        report['status']='CHECKPOINT_REVIEW_REQUIRED' if report['checkpoint_reached'] else 'COLLECTING_PROSPECTIVE_RESULTS'
    if report['errors']: report['status']='INTEGRITY_REVIEW_REQUIRED'
    return report


def refresh_report(*, db_path=DB_PATH, store=None):
    store=Path(store or Path(db_path).parent/'paper_comparison')
    if not store.exists():
        return None
    report=evaluate_comparisons(db_path=db_path,store=store)
    _write(store/'latest-report.json',report)
    return report
