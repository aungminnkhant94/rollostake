#!/usr/bin/env python3
"""Rebuild risk-band picks and dashboard from saved predictions and odds."""

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from dataclasses import asdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis.edge_calculator import EdgeCalculator
from config.settings import load_settings
from dashboard.generator import DashboardGenerator
from config.paths import DB_PATH
from utils.match_resolver import parse_kickoff_utc
from utils.odds_quality import find_incoherent_selections
from utils.prediction_safety import publication_issues
from utils.context_reviews import context_review_issue
from utils.forecast_history import utc_record_time
from analysis.adjustment_layers import AdjustmentLayerEngine


LOW_RISK_UNDER_25_LIMIT = 3


def _is_under_25(selection):
    return re.fullmatch(r'under\s+2\.50*', (selection or '').strip(), re.IGNORECASE) is not None


def _count_low_risk_under_25(conn, now):
    local_now = now.astimezone(ZoneInfo('Asia/Macau'))
    monday = local_now - timedelta(days=local_now.weekday())
    week_start = monday.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = conn.execute(
        """SELECT selection, status, created_at FROM picks
           WHERE COALESCE(range_code, 'D') = 'D' AND market = 'OU'
           AND status IN ('pending', 'settled')"""
    )
    count = 0
    for selection, status, created_at in rows:
        if _is_under_25(selection):
            placed = utc_record_time(created_at)
            if status == 'pending' or (placed is not None and week_start <= placed <= now):
                count += 1
    return count


def _input_fingerprint():
    digest = hashlib.sha256()
    with closing(sqlite3.connect(f'file:{Path(DB_PATH).as_posix()}?mode=ro', uri=True)) as conn:
        digest.update(conn.serialize())
    root = Path(__file__).resolve().parents[1]
    for name in ['config/settings.json', 'config/settings.py', 'analysis/edge_calculator.py',
                 'analysis/adjustment_layers.py', 'dashboard/generator.py',
                 'analysis/paper_comparison.py', 'analysis/shadow_validation.py',
                 'scripts/paper_comparison.py',
                 'scripts/rebuild_card.py', 'utils/player_news.py',
                 'utils/prediction_safety.py', 'utils/odds_quality.py',
                 'utils/forecast_history.py', 'utils/market_math.py',
                 'utils/context_reviews.py', 'utils/match_resolver.py', 'utils/team_normalizer.py',
                 'utils/league_standings.py',
                 'models/dixon_coles.py', 'models/xg_proxy.py', 'models/core.py', 'main.py']:
        digest.update((root / name).read_bytes())
    settings = load_settings()
    context_path = Path(settings.get('adjustment_layers', {}).get('manual_context_file', 'data/team_context.json'))
    if not context_path.is_absolute():
        context_path = root / context_path
    standings_path = Path(settings.get('adjustment_layers', {}).get('standings_file', 'data/league_standings.json'))
    if not standings_path.is_absolute():
        standings_path = root / standings_path
    for path in (context_path, root/'data/external_card_profile.json', standings_path):
        digest.update(str(path).encode())
        digest.update(path.read_bytes() if path.exists() else b'MISSING')
    return digest.hexdigest()


def _fresh_timestamp(raw, now, hours=6):
    try:
        stamp = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return 0 <= (now - stamp).total_seconds() <= hours * 3600
    except (ValueError, TypeError):
        return False


def _evidence_blockers(picks, bookmaker):
    """Reject stale prices/predictions and already-started or uncertain fixtures."""
    blockers = []
    now = datetime.now(timezone.utc)
    settings = load_settings()
    gate = settings.get('context_gate', {})
    context_engine = AdjustmentLayerEngine(settings)
    with closing(sqlite3.connect(f'file:{Path(DB_PATH).as_posix()}?mode=ro', uri=True)) as conn:
        blockers.extend(publication_issues(conn.cursor(), picks))
        incoherent_by_match = {}
        for match_id in {pick['match_id'] for pick in picks}:
            odds_rows = conn.execute(
                '''SELECT market,selection,odds FROM odds
                   WHERE match_id=? AND bookmaker=? ORDER BY scraped_at DESC''',
                (match_id, bookmaker),
            ).fetchall()
            latest = {}
            for market, selection, odds in odds_rows:
                latest.setdefault((market, selection), {
                    'market': market, 'selection': selection, 'odds': odds,
                })
            incoherent_by_match[match_id] = find_incoherent_selections(list(latest.values()))

        for pick in picks:
            goal_market = str(pick.get('market') or '').upper() in {'OU','TT','BTTS'}
            required = set(gate.get('required_layers', {}).get(
                'goal_markets' if goal_market else 'default',
                (1,2,3,5,7,10,11) if goal_market else (1,2,5,7,10,11)))
            if gate.get('enabled', True):
                for team in (pick.get('home_team'), pick.get('away_team')):
                    for layer, kind in ((5, 'manager'), (11, 'rotation')):
                        if layer in required:
                            issue = context_review_issue(context_engine._team_context(team or ''), kind, pick.get('kickoff'), now)
                            if issue:
                                blockers.append(f"{pick['match_id']}: {team} {issue}")
            kickoff = parse_kickoff_utc(pick.get('kickoff'))
            if kickoff is None or kickoff <= now or (kickoff - now).days >= 7:
                blockers.append(f"{pick['match_id']}: kickoff outside future seven-day window")
            row = conn.execute('SELECT calculated_at FROM predictions WHERE match_id=? ORDER BY calculated_at DESC LIMIT 1', (pick['match_id'],)).fetchone()
            if not row or not _fresh_timestamp(row[0], now):
                blockers.append(f"{pick['match_id']}: prediction older than 6 hours or unknown")
            row = conn.execute('SELECT odds,scraped_at FROM odds WHERE match_id=? AND market=? AND selection=? AND bookmaker=? ORDER BY scraped_at DESC LIMIT 1', (pick['match_id'],pick['market'],pick['selection'],bookmaker)).fetchone()
            if not row or not _fresh_timestamp(row[1], now) or abs(float(row[0]) - float(pick['odds'])) > 1e-8:
                blockers.append(f"{pick['match_id']}: current exact-market odds missing, changed, or older than 6 hours")
            if (pick['market'], pick['selection']) in incoherent_by_match.get(pick['match_id'], set()):
                blockers.append(
                    f"{pick['match_id']}: {pick['selection']} odds are logically inconsistent with related markets"
                )
    return blockers


def draft_card(league: str = None):
    fingerprint = _input_fingerprint()
    settings = load_settings()
    calc = EdgeCalculator(
        bankroll=float(settings.get("bankroll", 10000)),
        use_ranges=bool(settings.get("use_ranges", True)),
        staking_mode=settings.get("staking_mode", "flat"),
        flat_stake=float(settings.get("flat_stake", 200)),
        range_configs=EdgeCalculator.range_configs_from_settings(settings),
        bookmaker=settings.get("default_bookmaker", "polymarket"),
        context_gate=settings.get("context_gate"),
        standings_path=settings.get('adjustment_layers', {}).get('standings_file'),
    )
    picks = calc.generate_range_picks(league=league)
    # Existing singles and parlays remain outstanding obligations. A refresh may
    # add picks only on unused matches and only up to each band's total ceiling.
    with closing(sqlite3.connect(f'file:{Path(DB_PATH).as_posix()}?mode=ro', uri=True)) as conn:
        pending_rows = conn.execute(
            "SELECT match_id, COALESCE(range_code, 'D') FROM picks WHERE status='pending'"
        ).fetchall()
        exposed = {row[0] for row in pending_rows}
        existing_by_band = {}
        for _, code in pending_rows:
            existing_by_band[code] = existing_by_band.get(code, 0) + 1
        exposed.update(row[0] for row in conn.execute(
            "SELECT l.match_id FROM parley_legs l JOIN parley_slips s ON s.id=l.slip_id WHERE s.status='pending'"
        ))
        under_25_used = _count_low_risk_under_25(conn, datetime.now(timezone.utc))
    overlap_removed = [p.match_id for p in picks if p.match_id in exposed]
    remaining = {
        code: max(0, config.max_picks - existing_by_band.get(code, 0))
        for code, config in calc.range_configs.items()
    }
    capacity_removed = []
    additions = []
    for pick in picks:
        if pick.match_id in exposed:
            continue
        if remaining.get(pick.range_code, 0) <= 0:
            capacity_removed.append(pick.match_id)
            continue
        additions.append(pick)
        remaining[pick.range_code] -= 1
    constrained = sorted(
        (pick for pick in additions
         if pick.range_code == 'D' and pick.market == 'OU' and _is_under_25(pick.selection)),
        key=lambda pick: (-pick.edge_pct, -pick.model_prob, pick.match_id),
    )
    under_25_slots = max(0, LOW_RISK_UNDER_25_LIMIT - under_25_used)
    omitted = constrained[under_25_slots:]
    removed_selections = {(pick.match_id, pick.selection) for pick in omitted}
    picks = [pick for pick in additions if not (
        pick.range_code == 'D' and pick.market == 'OU'
        and (pick.match_id, pick.selection) in removed_selections
    )]
    dashboard = DashboardGenerator(initialize=False)
    # Hold the omitted stake in reserve and keep the same Parley exclusions.
    slips = dashboard.preview_parley_slips(singles=additions)
    selections = [asdict(p) for p in picks]
    blockers = _evidence_blockers(selections + [leg for s in slips for leg in s['legs']], calc.bookmaker)
    if fingerprint != _input_fingerprint():
        raise RuntimeError('Inputs changed while drafting; generate a new preview')
    draft = dict(version=1, input_fingerprint=fingerprint, league=league,
                 singles=selections, new_parleys=slips, blockers=blockers,
                 overlap_removed=overlap_removed, capacity_removed=capacity_removed,
                 concentration_removed=[pick.match_id for pick in omitted],
                 context_blocks=calc.context_blocks,
                 production_exclusions=calc.production_blocks + getattr(dashboard, 'production_blocks', []))
    # Normalize tuples and JSON types for exact comparison with saved previews.
    return json.loads(json.dumps(draft)), picks, calc


def rebuild_card(league=None, reviewed=None, paper_quote_evidence=None):
    if reviewed is None:
        raise ValueError('Create and audit --preview PATH, then use --publish-reviewed PATH')
    expected = json.loads(Path(reviewed).read_text(encoding='utf-8'))
    draft, picks, calc = draft_card(league=league)
    if draft != expected:
        raise ValueError('Reviewed draft no longer matches inputs or selections; create a new preview')
    if draft['blockers']:
        raise ValueError('Publication blocked: ' + '; '.join(draft['blockers']))
    paper_run = None
    try:
        from analysis.paper_comparison import capture_comparison
        paper_run = capture_comparison(draft, db_path=DB_PATH, quote_evidence=paper_quote_evidence)
    except Exception as exc:
        # Optional research logging must never change the official publication decision.
        print(f"Paper comparison unavailable (official workflow continues): {exc}")
        try:
            from analysis.paper_comparison import record_failure
            record_failure(DB_PATH, 'capture', exc)
        except Exception:
            pass
    if draft.get('singles') or draft.get('new_parleys'):
        if draft['input_fingerprint'] != _input_fingerprint():
            raise ValueError('Inputs changed during paper capture; create a new reviewed preview')
        issues = _evidence_blockers(draft['singles'] + [leg for s in draft['new_parleys'] for leg in s['legs']], calc.bookmaker)
        if issues:
            raise ValueError('Publication blocked after paper capture: ' + '; '.join(issues))
    calc.save_range_picks(picks)
    dashboard = DashboardGenerator()
    saved = dashboard.save_parley_slips(draft['new_parleys'])
    dashboard.generate()
    if paper_run is not None:
        try:
            from analysis.paper_comparison import mark_published
            mark_published(paper_run, draft['input_fingerprint'])
            print(f"Paper comparison frozen: {paper_run}")
        except Exception as exc:
            print(f"Paper publication receipt unavailable; report will exclude this run: {exc}")
            try:
                from analysis.paper_comparison import record_failure
                record_failure(DB_PATH, 'publication-receipt', exc)
            except Exception:
                pass
    print(f"Published reviewed card: {len(picks)} singles, {len(saved)} new parley slips")
    return picks, calc


def main():
    parser = argparse.ArgumentParser(description="Rebuild official card from saved predictions and odds")
    parser.add_argument("--league", default=None, help="Optional league filter")
    parser.add_argument('--paper-quote-evidence', type=Path, help='Optional reviewed book/depth JSON to archive with the paper comparison')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--preview', type=Path, help='Write a draft JSON without changing the database or dashboard')
    mode.add_argument('--publish-reviewed', type=Path, help='Publish the exact audited preview if inputs still match and no blockers remain')
    args = parser.parse_args()

    if args.preview:
        draft, picks, calc = draft_card(league=args.league)
        args.preview.parent.mkdir(parents=True, exist_ok=True)
        args.preview.write_text(json.dumps(draft, indent=2), encoding='utf-8')
        print(f"Draft saved to {args.preview}; {len(draft['blockers'])} publication blockers")
        for blocker in draft['blockers']:
            print('BLOCKED ' + blocker)
        for match_id in draft['concentration_removed']:
            print(f"SKIPPED {match_id} | Low Risk Under 2.5 concentration limit")
    else:
        picks, calc = rebuild_card(league=args.league, reviewed=args.publish_reviewed, paper_quote_evidence=args.paper_quote_evidence)
    blocked_matches = {item["match_id"] for item in calc.context_blocks}
    for item in calc.production_blocks:
        print(f"SKIPPED {item['match_id']} | {item['selection']} | {item['reason']}")
    if blocked_matches:
        print(f"Context gate blocked candidates from {len(blocked_matches)} matches")
        for item in calc.context_blocks:
            print(
                f"BLOCKED {item['match']} | {item['selection']} | "
                f"missing {', '.join(item['missing'])}"
            )
    for pick in picks:
        risk_name = calc.range_configs[pick.range_code].name
        print(
            f"{risk_name} {pick.market} {pick.home_team} vs {pick.away_team} | "
            f"{pick.selection} @{pick.odds:.2f} | {pick.quality} | edge {pick.edge_pct:.1f}%"
        )


if __name__ == "__main__":
    main()
