"""Forecast-validation cohorts; recovered ledger entries remain in accounting."""

import math
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from utils.match_resolver import parse_kickoff_utc


def utc_record_time(value):
    """SQLite creation/settlement timestamps are UTC, unlike naive kickoffs."""
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def forecast_record_issue(row, as_of=None):
    created = utc_record_time(row.get('created_at'))
    kickoff = parse_kickoff_utc(row.get('kickoff'))
    if created is None or kickoff is None:
        return 'missing or invalid forecast timing'
    if created >= kickoff:
        return 'recorded at or after kickoff'
    try:
        probability = float(row.get('model_prob'))
        if not math.isfinite(probability) or not 0 < probability < 1:
            return 'invalid saved forecast probability'
    except (TypeError, ValueError):
        return 'missing saved forecast probability'
    if as_of is not None:
        settled = utc_record_time(row.get('settled_at'))
        if settled is None or settled > as_of or kickoff + timedelta(minutes=105) > as_of:
            return 'result unavailable at evaluation cutoff'
    return None


def load_forecast_results(db_path, as_of=None):
    """All singles learners share the same SELECT-only timing/probability gate."""
    cutoff = as_of or datetime.now(timezone.utc)
    with closing(sqlite3.connect(f'file:{Path(db_path).as_posix()}?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute('''
            SELECT p.id AS pick_id, p.match_id,
                   COALESCE(r.range_code,p.range_code) AS range_code,
                   COALESCE(r.quality,p.quality) AS quality,
                   p.market,p.selection,p.odds,p.model_prob,p.created_at,
                   m.home_team,m.away_team,m.kickoff,r.result,r.settled_at,
                   COALESCE(r.stake,0) AS stake,COALESCE(r.pnl,0) AS pnl
            FROM results r JOIN picks p ON r.pick_id=p.id AND r.match_id=p.match_id
            JOIN matches m ON m.match_id=p.match_id
            WHERE COALESCE(r.range_code,p.range_code) IS NOT NULL
              AND r.result IN ('win','loss','push')
            ORDER BY p.id
        ''')]
    return [row for row in rows if forecast_record_issue(row, cutoff) is None]


def load_parley_leg_results(db_path, as_of=None):
    """Calibrate leg probabilities from leg outcomes, not whole-slip losses."""
    cutoff = as_of or datetime.now(timezone.utc)
    with closing(sqlite3.connect(f'file:{Path(db_path).as_posix()}?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = [dict(row) for row in conn.execute('''
            SELECT l.id AS leg_id,l.slip_id,l.match_id,l.market,l.selection,
                   l.odds,l.model_prob,l.result,l.settled_at,s.created_at,
                   m.kickoff,'P' AS range_code,1.0 AS stake,
                   CASE WHEN l.result='win' THEN l.odds-1
                        WHEN l.result='loss' THEN -1.0 ELSE 0.0 END AS pnl
            FROM parley_legs l JOIN parley_slips s ON s.id=l.slip_id
            JOIN matches m ON m.match_id=l.match_id
            WHERE l.result IN ('win','loss','push') ORDER BY l.id
        ''')]
    # A leg can be reused in historical slips. Count each frozen selection once.
    eligible = {}
    for row in rows:
        if forecast_record_issue(row, cutoff) is None:
            eligible.setdefault((row['match_id'],row['market'],row['selection']), row)
    return list(eligible.values())
