"""Evaluate frozen base-model & Model V2 variants without writing production data."""

import argparse
import hashlib
import io
import json
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis.shadow_validation import (
    EnrichedMatchResult,
    ModelV2DixonColes,
    ShadowDixonColesModel,
    anchor_prediction_with_open,
    chronological_folds,
    evaluate_opening_bet_simulation,
    expected_calibration_error,
    score_forecast,
    score_log_loss,
    sharp_market_probs,
    supported_teams,
)
from config.paths import DB_PATH
from models.core import MATCH_STATS_COLUMNS
from utils.match_history import reconcile_history
from utils.match_resolver import freeze_fixture_timezone, parse_kickoff_utc


def _family_name(market: str) -> str:
    return market.split(':')[0] + (':' + market.split(':')[-1] if market.startswith('TT') else '')


def validate(
    matches,
    start,
    end,
    half_life=180.0,
    ridge=2.0,
    step_days=28,
    xg_weight=0.50,
    red_card_weight=0.65,
    v2_history_limit=380,
    include_v2=True,
):
    records = []
    folds = []
    exclusions = []
    leagues = sorted({m.league for m in matches})
    with freeze_fixture_timezone():
        for league in leagues:
            league_matches = [m for m in matches if m.league == league]
            for cutoff, train, test in chronological_folds(league_matches, start, end, step_days):
                if len(train) < 20:
                    exclusions.append(dict(league=league, cutoff=cutoff.isoformat(), reason='fewer than 20 training rows'))
                    continue
                models = {
                    'baseline': ShadowDixonColesModel(cutoff),
                    'decay_shrinkage': ShadowDixonColesModel(cutoff, half_life, ridge),
                }
                if include_v2:
                    models['v2_xg_redcard'] = ModelV2DixonColes(
                        cutoff,
                        half_life_days=half_life,
                        ridge=ridge,
                        xg_weight=xg_weight,
                        red_card_weight=red_card_weight,
                        history_limit=v2_history_limit,
                    )
                try:
                    for model in models.values():
                        with redirect_stdout(io.StringIO()):
                            model.fit(train)
                except (ValueError, ArithmeticError) as exc:
                    exclusions.append(dict(league=league, cutoff=cutoff.isoformat(), reason=str(exc)))
                    continue

                retained = 0
                for match in test:
                    if not all(supported_teams(model, match) for model in models.values()):
                        exclusions.append(dict(
                            league=league,
                            kickoff=match.date,
                            home_team=match.home_team,
                            away_team=match.away_team,
                            reason='thin/unseen team support',
                        ))
                        continue
                    predictions = {name: model.predict(match.home_team, match.away_team) for name, model in models.items()}
                    sharp = sharp_market_probs(getattr(match, 'stats', None))
                    if include_v2 and 'v2_xg_redcard' in predictions:
                        anchored = anchor_prediction_with_open(predictions['v2_xg_redcard'], sharp, model_weight=0.5)
                        if anchored is not None:
                            predictions['v2_anchored_open'] = anchored
                    if 'baseline' in predictions:
                        base_anchored = anchor_prediction_with_open(predictions['baseline'], sharp, model_weight=0.5)
                        if base_anchored is not None:
                            predictions['baseline_anchored_open'] = base_anchored

                    scores = {name: score_forecast(pred, match) for name, pred in predictions.items()}
                    log_losses = {name: score_log_loss(pred, match) for name, pred in predictions.items()}
                    records.append(dict(
                        league=league,
                        cutoff=cutoff.isoformat(),
                        kickoff=match.date,
                        home_team=match.home_team,
                        away_team=match.away_team,
                        final_score=[match.home_goals, match.away_goals],
                        predictions=predictions,
                        scores=scores,
                        log_losses=log_losses,
                        sharp=sharp,
                    ))
                    retained += 1
                folds.append(dict(
                    league=league,
                    cutoff=cutoff.isoformat(),
                    training_rows=models['baseline'].training_matches,
                    test_rows=len(test),
                    retained=retained,
                ))

    aggregates_brier = defaultdict(list)
    aggregates_ll = defaultdict(list)
    ou_cal_pairs = defaultdict(list)
    sharp_matched_brier = defaultdict(list)
    sharp_matched_ll = defaultdict(list)

    for row in records:
        hg, ag = row['final_score']
        over25 = (hg + ag) > 2.5
        for variant, score_map in row['scores'].items():
            for market, value in score_map.items():
                aggregates_brier[(variant, _family_name(market))].append(value)
        for variant, ll_map in row['log_losses'].items():
            for market, value in ll_map.items():
                aggregates_ll[(variant, _family_name(market))].append(value)
        for variant, pred in row['predictions'].items():
            ou_cal_pairs[variant].append((float(pred['prob_over_2_5']), over25))

        # Matched sharp-closing subset (only matches that have Pinnacle closing odds)
        close_data = (row.get('sharp') or {}).get('pinnacle_close') or {}
        if '1X2' in close_data:
            p_close = close_data['1X2']['probs']
            exp_1x2 = [int(hg > ag), int(hg == ag), int(hg < ag)]
            exp_idx = 0 if hg > ag else (1 if hg == ag else 2)
            probs = [p_close['prob_home_win'], p_close['prob_draw'], p_close['prob_away_win']]
            sharp_matched_brier[('pinnacle_close', '1X2')].append(sum((p - y) ** 2 for p, y in zip(probs, exp_1x2)))
            sharp_matched_ll[('pinnacle_close', '1X2')].append(-__import__('math').log(max(1e-9, probs[exp_idx])))
            for variant, score_map in row['scores'].items():
                sharp_matched_brier[(variant, '1X2')].append(score_map['1X2'])
                sharp_matched_ll[(variant, '1X2')].append(row['log_losses'][variant]['1X2'])
        if 'OU25' in close_data:
            p_o25 = close_data['OU25']['probs']['prob_over_2_5']
            sharp_matched_brier[('pinnacle_close', 'OU')].append((p_o25 - int(over25)) ** 2)
            p_clip = min(max(p_o25, 1e-9), 1.0 - 1e-9)
            sharp_matched_ll[('pinnacle_close', 'OU')].append(-__import__('math').log(p_clip if over25 else 1.0 - p_clip))
            for variant, score_map in row['scores'].items():
                sharp_matched_brier[(variant, 'OU')].append(score_map['OU:Over2.5'])
                sharp_matched_ll[(variant, 'OU')].append(row['log_losses'][variant]['OU:Over2.5'])

    mean_brier = {}
    for (variant, market), values in aggregates_brier.items():
        mean_brier.setdefault(variant, {})[market] = sum(values) / len(values)

    mean_log_loss = {}
    for (variant, market), values in aggregates_ll.items():
        mean_log_loss.setdefault(variant, {})[market] = sum(values) / len(values)

    ou_ece = {variant: expected_calibration_error(pairs) for variant, pairs in ou_cal_pairs.items()}

    sharp_comparison = {'brier': {}, 'log_loss': {}, 'counts': {}}
    for (variant, market), values in sharp_matched_brier.items():
        sharp_comparison['brier'].setdefault(variant, {})[market] = sum(values) / len(values)
        sharp_comparison['counts'].setdefault(variant, {})[market] = len(values)
    for (variant, market), values in sharp_matched_ll.items():
        sharp_comparison['log_loss'].setdefault(variant, {})[market] = sum(values) / len(values)

    opening_sim = {}
    all_variants = sorted({v for row in records for v in row['predictions']})
    for variant in all_variants:
        opening_sim[variant] = {
            'ou_and_1x2_edge_5pct': evaluate_opening_bet_simulation(records, variant, min_edge=0.05),
            'ou_only_edge_5pct': evaluate_opening_bet_simulation(records, variant, min_edge=0.05, markets=('OU25',)),
            'ou_and_1x2_keep_10_25': evaluate_opening_bet_simulation(records, variant, min_edge=0.10, max_edge=0.25),
            'ou_and_1x2_strong_25plus': evaluate_opening_bet_simulation(records, variant, min_edge=0.25),
            'ou_only_net_ev_pos': evaluate_opening_bet_simulation(
                records, variant, min_edge=0.03, require_net_ev_positive=True, markets=('OU25',)
            ),
        }

    return dict(
        status='RESEARCH_ONLY_NOT_PROMOTED',
        parameters={
            'half_life_days': half_life,
            'ridge': ridge,
            'step_days': step_days,
            'xg_weight': xg_weight,
            'red_card_weight': red_card_weight,
            'v2_history_limit': v2_history_limit,
        },
        matches=len(records),
        folds=folds,
        mean_brier=mean_brier,
        mean_log_loss=mean_log_loss,
        ou_ece=ou_ece,
        sharp_closing_comparison=sharp_comparison,
        opening_bet_simulation=opening_sim,
        exclusions=exclusions,
        records=records,
        limitations=[
            'Base and Model V2 statistical models only; historic injury/rotation/news snapshots are unavailable for a full 14-layer replay.',
            'Current reconciled historical scores may contain source revisions; this is not a frozen prospective trial.',
            'Opening-odds simulation uses Pinnacle opening/closing prices from Football-Data with Polymarket fee estimate, not actual Polymarket account fills.',
            'Matched folds/support/games for core variants; no automatic production promotion.',
        ],
    )


def load_enriched_matches(db_path: Path, leagues=None):
    """Read reconciled completed matches joined with optional match_stats (read-only)."""
    target_leagues = sorted(set(leagues or ['EPL', 'L1', 'Bundesliga', 'SerieA', 'LaLiga']))
    placeholders = ','.join('?' for _ in target_leagues)
    with freeze_fixture_timezone():
        with closing(sqlite3.connect(f'file:{Path(db_path).resolve().as_posix()}?mode=ro', uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            has_stats = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='match_stats'"
            ).fetchone() is not None
            if has_stats:
                stat_select = ', '.join(f's.{col}' for col in MATCH_STATS_COLUMNS)
                query = f"""
                    SELECT m.match_id, m.home_team, m.away_team, m.league, m.kickoff,
                           m.home_goals, m.away_goals, {stat_select}
                    FROM matches m
                    LEFT JOIN match_stats s ON s.match_id = m.match_id
                    WHERE m.status='completed' AND m.home_goals IS NOT NULL AND m.away_goals IS NOT NULL
                      AND m.league IN ({placeholders})
                """
            else:
                query = f"""
                    SELECT match_id, home_team, away_team, league, kickoff, home_goals, away_goals
                    FROM matches
                    WHERE status='completed' AND home_goals IS NOT NULL AND away_goals IS NOT NULL
                      AND league IN ({placeholders})
                """
            rows = reconcile_history(conn.execute(query, target_leagues).fetchall())

        now = datetime.now(timezone.utc)
        matches = []
        for r in rows:
            ko = parse_kickoff_utc(r['kickoff'])
            if ko is None or ko >= now:
                continue
            if str(r['match_id']).lower().startswith(('demo', 'sample')):
                continue
            stats = {col: r[col] for col in MATCH_STATS_COLUMNS if col in r and r[col] is not None}
            matches.append(EnrichedMatchResult(
                r['home_team'],
                r['away_team'],
                r['home_goals'],
                r['away_goals'],
                r['kickoff'],
                r['league'],
                stats=stats or None,
            ))
    return matches


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-date', required=True)
    parser.add_argument('--to-date', required=True)
    parser.add_argument('--league', action='append', choices=['EPL', 'L1', 'Bundesliga', 'SerieA', 'LaLiga'])
    parser.add_argument('--db', type=Path, default=Path(DB_PATH), help='Optional disposable SQLite DB path (read-only)')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--half-life-days', type=float, default=180.)
    parser.add_argument('--ridge', type=float, default=2.)
    parser.add_argument('--xg-weight', type=float, default=0.50)
    parser.add_argument('--red-card-weight', type=float, default=0.65)
    parser.add_argument('--v2-history-limit', type=int, default=380)
    args = parser.parse_args()

    start = parse_kickoff_utc(args.from_date + ' 00:00')
    end = parse_kickoff_utc(args.to_date + ' 23:59:59')
    if start is None or end is None:
        parser.error('Valid dates required')
    db_path = Path(args.db)
    before = hashlib.sha256(db_path.read_bytes()).hexdigest()
    matches = load_enriched_matches(db_path, leagues=args.league)
    report = validate(
        matches,
        start,
        end,
        half_life=args.half_life_days,
        ridge=args.ridge,
        xg_weight=args.xg_weight,
        red_card_weight=args.red_card_weight,
        v2_history_limit=args.v2_history_limit,
    )
    after = hashlib.sha256(db_path.read_bytes()).hexdigest()
    if before != after:
        raise RuntimeError('Database changed during validation')
    report['database_sha256'] = before
    report['source_window'] = {'from': args.from_date, 'to': args.to_date}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    summary_keys = ('status', 'matches', 'mean_brier', 'mean_log_loss', 'ou_ece', 'sharp_closing_comparison', 'opening_bet_simulation', 'limitations')
    print(json.dumps({k: report[k] for k in summary_keys}, indent=2))


if __name__ == '__main__':
    main()
