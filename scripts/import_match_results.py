#!/usr/bin/env python3
"""Import completed match scores and settle affected picks."""

import argparse
import csv
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.paths import DB_PATH
from models.core import init_db
from utils.match_resolver import format_kickoff_local, kickoff_result_window_elapsed, parse_kickoff_utc, resolve_match_id
from utils.prediction_safety import selection_issue
from utils.team_normalizer import normalize_team_name


_SUFFIX_RE = re.compile(
    r"\s+(?:Win|DNB|AH\s*[+-]?\d+(?:\.\d+)?|(?:Over|Under|O|U)\s*\d+(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)


def _decision(win: bool, loss: bool):
    if win:
        return "win"
    if loss:
        return "loss"
    return "push"


def _team_match_score(selection: str, team_name: str, side_alias: str) -> tuple[int, int]:
    """Rank boundary-aware team matches; raw team names beat alias/Home/Away."""
    sel = str(selection or "").strip()
    raw = str(team_name or "").strip()
    best = (0, 0)
    if raw:
        match = re.search(rf"(?<!\w){re.escape(raw)}(?!\w)", sel, re.IGNORECASE)
        if match:
            best = max(best, (3, len(raw)))
        norm_team = normalize_team_name(raw)
        prefix = _SUFFIX_RE.sub("", sel).strip()
        if prefix and norm_team and normalize_team_name(prefix).lower() == norm_team.lower():
            best = max(best, (2, len(norm_team)))
    alias_match = re.search(rf"(?<!\w){re.escape(side_alias)}(?!\w)", sel, re.IGNORECASE)
    if alias_match:
        best = max(best, (1, len(side_alias)))
    return best


def _match_team_side(selection: str, home_team: str, away_team: str):
    """Resolve whether selection refers to 'home' or 'away'; None if ambiguous."""
    home_score = _team_match_score(selection, home_team, "Home")
    away_score = _team_match_score(selection, away_team, "Away")
    if home_score == away_score:
        return None
    if home_score[0] == 3 and away_score[0] == 3:
        if home_score[1] == away_score[1]:
            return None
        return "home" if home_score[1] > away_score[1] else "away"
    return "home" if home_score > away_score else "away"


def _settle_selection(selection, market, home_team, away_team, home_goals, away_goals):
    selection = str(selection or "").strip()
    market_code = str(market or "").upper()
    total_goals = home_goals + away_goals

    if market_code in {"OU", "TT", "AH"} and selection_issue(market_code, selection):
        return None

    if market_code == "1X2":
        if selection.lower() == "draw":
            return "win" if home_goals == away_goals else "loss"
        side = _match_team_side(selection, home_team, away_team)
        if side == "home":
            return "win" if home_goals > away_goals else "loss"
        if side == "away":
            return "win" if away_goals > home_goals else "loss"
        return None

    if re.search(r"\bDNB\s*$", selection, re.IGNORECASE):
        side = _match_team_side(selection, home_team, away_team)
        if side is None:
            return None
        if home_goals == away_goals:
            return "push"
        if side == "home":
            return "win" if home_goals > away_goals else "loss"
        return "win" if away_goals > home_goals else "loss"

    if market_code == "BTTS":
        both_scored = home_goals > 0 and away_goals > 0
        if "BTTS Yes" in selection:
            return "win" if both_scored else "loss"
        if "BTTS No" in selection:
            return "loss" if both_scored else "win"
        return None

    if market_code == "OU":
        match = re.search(r"\b(Over|Under)\s+(\d+(?:\.\d+)?)\s*$", selection, re.IGNORECASE)
        if match:
            direction = match.group(1).lower()
            line = float(match.group(2))
            if direction == "over":
                return _decision(total_goals > line, total_goals < line)
            return _decision(total_goals < line, total_goals > line)

    if market_code == "TT":
        match = re.search(r"\b(O|U|Over|Under)\s*(\d+(?:\.\d+)?)\s*$", selection, re.IGNORECASE)
        if match:
            side = _match_team_side(selection, home_team, away_team)
            if side == "home":
                team_goals = home_goals
            elif side == "away":
                team_goals = away_goals
            else:
                return None
            direction = match.group(1).lower()
            line = float(match.group(2))
            if direction in ("o", "over"):
                return _decision(team_goals > line, team_goals < line)
            return _decision(team_goals < line, team_goals > line)

    if market_code == "AH":
        match = re.search(r"(?:\bAH\s*)?([+-]?\d+(?:\.\d+)?)\s*$", selection, re.IGNORECASE)
        if match:
            handicap = float(match.group(1))
            side = _match_team_side(selection, home_team, away_team)
            if side == "home":
                margin = home_goals + handicap - away_goals
            elif side == "away":
                margin = away_goals + handicap - home_goals
            else:
                return None
            return _decision(margin > 0, margin < 0)

    return None


def _duplicate_match_ids(c, match_id, home_team, away_team, league, kickoff):
    instant = parse_kickoff_utc(kickoff)
    if not league or instant is None:
        return [match_id]
    candidates = c.execute(
        """
        SELECT match_id, kickoff
        FROM matches
        WHERE match_id <> ? AND home_team = ? AND away_team = ? AND league = ?
          AND status IN ('scheduled', 'stale')
        ORDER BY match_id
        """,
        (match_id, home_team, away_team, league),
    )
    return [match_id] + [
        candidate_id for candidate_id, candidate_kickoff in candidates
        if parse_kickoff_utc(candidate_kickoff) == instant
    ]


def _match_kickoff(c, match_id: str) -> str:
    c.execute("SELECT kickoff FROM matches WHERE match_id = ?", (match_id,))
    row = c.fetchone()
    return row[0] if row else ""


def _settle_ready_parley_slips(c, slip_ids=None):
    """Settle pending parlays as soon as their outcome is irreversible."""
    if slip_ids is None:
        c.execute("SELECT id FROM parley_slips WHERE status = 'pending'")
        slip_ids = {row[0] for row in c.fetchall()}

    settled_slips = []
    for slip_id in set(slip_ids):
        c.execute(
            "SELECT stake FROM parley_slips WHERE id = ? AND status = 'pending'",
            (slip_id,),
        )
        row = c.fetchone()
        if not row:
            continue
        stake = float(row[0] or 0)

        c.execute(
            """
            SELECT l.result, l.odds
            FROM parley_legs l
            WHERE l.slip_id = ?
            ORDER BY l.leg_order
            """,
            (slip_id,),
        )
        legs = c.fetchall()
        if not legs:
            continue
        leg_results = [result for result, _odds in legs]

        # One lost leg makes the whole parlay an immediate, irreversible loss.
        if "loss" in leg_results:
            slip_result = "loss"
            payout = 0.0
            pnl = -stake
        elif any(result not in {"win", "push"} for result in leg_results):
            continue
        else:
            effective_odds = 1.0
            for leg_result, odds in legs:
                if leg_result == "win":
                    effective_odds *= float(odds or 1)
            if effective_odds > 1:
                slip_result = "win"
                payout = stake * effective_odds
                pnl = payout - stake
            else:
                slip_result = "push"
                payout = stake
                pnl = 0.0

        c.execute(
            """
            UPDATE parley_slips
            SET status = 'settled', result = ?, payout = ?, pnl = ?, settled_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'pending'
            """,
            (slip_result, payout, pnl, slip_id),
        )
        if c.rowcount:
            settled_slips.append((slip_id, slip_result, pnl))

    return settled_slips


def settle_ready_parley_slips():
    """Backfill any pending slip whose saved leg results already decide it."""
    init_db()
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    settled_slips = _settle_ready_parley_slips(c)
    conn.commit()
    conn.close()
    return settled_slips


def _settle_parley_slips(c, match_ids, home_team, away_team, home_goals, away_goals):
    c.execute(
        f"""
        SELECT id, slip_id, match_id, selection, market
        FROM parley_legs
        WHERE match_id IN ({",".join("?" for _ in match_ids)})
        """,
        match_ids,
    )
    affected_slips = set()
    settled_legs = []
    for leg_id, slip_id, leg_match_id, selection, market in c.fetchall():
        leg_result = _settle_selection(selection, market, home_team, away_team, home_goals, away_goals)
        if leg_result not in {"win", "loss", "push"}:
            continue
        c.execute(
            """
            UPDATE parley_legs
            SET result = ?, home_goals = ?, away_goals = ?, settled_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (leg_result, home_goals, away_goals, leg_id),
        )
        affected_slips.add(slip_id)
        settled_legs.append((slip_id, selection, leg_result))

    settled_slips = _settle_ready_parley_slips(c, affected_slips)

    return settled_legs, settled_slips


def update_results(match_id, result=None, home_goals=None, away_goals=None, allow_future: bool = False):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute("SELECT home_team, away_team, league, kickoff FROM matches WHERE match_id = ?", (match_id,))
    match_row = c.fetchone()
    if not match_row:
        conn.close()
        raise ValueError(f"No match found with id {match_id}")
    home_team, away_team, league, kickoff = match_row
    if not allow_future and not kickoff_result_window_elapsed(kickoff):
        conn.close()
        local_kickoff = format_kickoff_local(kickoff)
        raise ValueError(f"Refusing to settle {match_id}: final-result window has not passed in Macau time ({local_kickoff})")

    match_ids = _duplicate_match_ids(c, match_id, home_team, away_team, league, kickoff)

    for resolved_match_id in match_ids:
        c.execute(
            """
            UPDATE matches SET status = ?, home_goals = ?, away_goals = ?
            WHERE match_id = ?
            """,
            ("completed", home_goals, away_goals, resolved_match_id),
        )

    c.execute(
        f"""
        SELECT id, match_id, selection, market, odds, stake, range_code, quality
        FROM picks
        WHERE match_id IN ({",".join("?" for _ in match_ids)})
          AND status IN ('pending', 'settled')
        """,
        match_ids,
    )

    settled = []
    for pick_id, pick_match_id, selection, market, odds, stake, range_code, quality in c.fetchall():
        pick_result = None
        if home_goals is not None and away_goals is not None:
            pick_result = _settle_selection(
                selection, market, home_team, away_team, home_goals, away_goals
            )
        if pick_result is None:
            pick_result = result
        if pick_result not in {"win", "loss", "push"}:
            conn.close()
            raise ValueError(f"Could not settle pick {pick_id}: {market} {selection}")

        if pick_result == "win":
            pnl = stake * (odds - 1)
            payout = stake + pnl
        elif pick_result == "loss":
            pnl = -stake
            payout = 0
        else:
            pnl = 0
            payout = stake

        c.execute(
            """
            UPDATE picks
            SET status = 'settled', result = ?, pnl = ?, payout = ?,
                settled_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (pick_result, pnl, payout, pick_id),
        )
        c.execute("DELETE FROM results WHERE pick_id = ?", (pick_id,))
        c.execute(
            """
            INSERT INTO results
            (pick_id, match_id, range_code, quality, result, home_goals, away_goals,
             stake, odds, payout, pnl)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (pick_id, pick_match_id, range_code, quality, pick_result, home_goals, away_goals,
             stake, odds, payout, pnl),
        )
        settled.append((pick_id, selection, pick_result, pnl))

    settled_parley_legs, settled_parley_slips = _settle_parley_slips(
        c, match_ids, home_team, away_team, home_goals, away_goals
    )

    conn.commit()
    conn.close()

    print(f"Updated result for {match_id}: {home_team} {home_goals}-{away_goals} {away_team}")
    if len(match_ids) > 1:
        print(f"  Also marked duplicate fixture ids completed: {', '.join(match_ids[1:])}")
    for pick_id, selection, pick_result, pnl in settled:
        print(f"  Pick {pick_id} {selection}: {pick_result} ({pnl:+.2f})")
    for slip_id, selection, leg_result in settled_parley_legs:
        print(f"  Parley slip {slip_id} leg {selection}: {leg_result}")
    for slip_id, slip_result, pnl in settled_parley_slips:
        print(f"  Parley slip {slip_id}: {slip_result} ({pnl:+.2f})")


def import_results(path: str) -> dict:
    init_db()
    imported = 0
    skipped = 0
    future_skipped = 0
    now_utc = datetime.now(timezone.utc)
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            match_id = resolve_match_id(
                row,
                statuses=("scheduled", "stale"),
                allow_unknown_id_fallback=False,
            )
            if not match_id:
                skipped += 1
                continue
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            kickoff = _match_kickoff(c, match_id)
            conn.close()
            if not kickoff_result_window_elapsed(kickoff, now_utc=now_utc):
                future_skipped += 1
                print(f"Skipped not-yet-final result for {match_id}: kickoff {format_kickoff_local(kickoff)} Macau time")
                continue
            try:
                home_goals = int(row["home_goals"])
                away_goals = int(row["away_goals"])
            except (KeyError, TypeError, ValueError):
                skipped += 1
                continue
            update_results(match_id, "auto", home_goals, away_goals)
            imported += 1
    if imported:
        try:
            from analysis.paper_comparison import refresh_report
            report = refresh_report(db_path=DB_PATH)
            if report:
                print(f"Paper comparison: {report['status']}; {report['completed_weeks']} completed weeks")
        except Exception as exc:
            print(f"Paper report unavailable (settled results preserved): {exc}")
    return {"imported": imported, "skipped": skipped, "future_skipped": future_skipped}


def main():
    parser = argparse.ArgumentParser(description="Import match results from CSV")
    parser.add_argument("csv_path", nargs="?", default="match_results.csv")
    args = parser.parse_args()
    summary = import_results(args.csv_path)
    print(
        f"Match results imported: {summary['imported']} skipped: {summary['skipped']} "
        f"future_skipped: {summary['future_skipped']}"
    )


if __name__ == "__main__":
    main()
