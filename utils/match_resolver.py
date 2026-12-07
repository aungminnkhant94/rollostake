"""Resolve match ids across fixture sources."""

import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config.paths import DB_PATH
from config.settings import load_settings
from utils.team_normalizer import normalize_team_name

_frozen_timezone = ContextVar("frozen_fixture_timezone", default=None)


def _fixture_timezone():
    zone = _frozen_timezone.get()
    if zone is not None:
        return zone
    try:
        settings = load_settings()
        return ZoneInfo(settings.get("fixture_timezone", "Asia/Macau"))
    except (Exception, ZoneInfoNotFoundError):
        return timezone(timedelta(hours=8), "Asia/Macau")


@contextmanager
def freeze_fixture_timezone():
    """Reuse the same fixture timezone while processing immutable inputs."""
    token = _frozen_timezone.set(_fixture_timezone())
    try:
        yield
    finally:
        _frozen_timezone.reset(token)


def parse_kickoff_utc(value: str):
    value = (value or "").strip()
    if not value:
        return None
    try:
        normalized = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        try:
            parsed = datetime.strptime(value[:16], "%Y-%m-%d %H:%M")
        except ValueError:
            try:
                parsed = datetime.strptime(value[:10], "%Y-%m-%d")
            except ValueError:
                return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_fixture_timezone())
    return parsed.astimezone(timezone.utc)


def format_kickoff_local(value: str, fallback: str = "TBD") -> str:
    kickoff_utc = parse_kickoff_utc(value)
    if kickoff_utc is None:
        return str(value or fallback)
    return kickoff_utc.astimezone(_fixture_timezone()).strftime("%Y-%m-%d %H:%M")


def kickoff_has_started(value: str, now_utc=None) -> bool:
    kickoff_utc = parse_kickoff_utc(value)
    if kickoff_utc is None:
        return False
    now_utc = now_utc or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    return kickoff_utc <= now_utc.astimezone(timezone.utc)


def kickoff_result_window_elapsed(value: str, now_utc=None, minutes: int = 105) -> bool:
    kickoff_utc = parse_kickoff_utc(value)
    if kickoff_utc is None:
        return False
    now_utc = now_utc or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    return kickoff_utc + timedelta(minutes=minutes) <= now_utc.astimezone(timezone.utc)


def _closest_kickoff_match(rows: list[tuple[str, str]], kickoff: str) -> str:
    target = parse_kickoff_utc(kickoff)
    if target is None:
        return ""

    best_match_id = ""
    best_delta = None
    max_delta_seconds = 18 * 60 * 60
    for match_id, candidate_kickoff in rows:
        candidate = parse_kickoff_utc(candidate_kickoff)
        if candidate is None:
            continue
        delta = abs((candidate - target).total_seconds())
        if delta <= max_delta_seconds and (best_delta is None or delta < best_delta):
            best_match_id = match_id
            best_delta = delta
    return best_match_id


def resolve_match_id(row: dict, statuses=None, allow_unknown_id_fallback: bool = True) -> str:
    """Resolve CSV row to the local SQLite match_id.

    Laptop fixtures may use football-data ids while server imports may create
    manual_* ids from the same home/away/kickoff. Prefer an existing match_id,
    but fall back to teams plus kickoff or teams only when needed. Strict
    explicit-ID callers also require any supplied metadata to agree.
    """
    match_id = (row.get("match_id") or "").strip()
    home_team = normalize_team_name((row.get("home_team") or "").strip())
    away_team = normalize_team_name((row.get("away_team") or "").strip())
    kickoff = (row.get("kickoff") or "").strip()

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    if match_id:
        c.execute(
            "SELECT match_id, status, home_team, away_team, kickoff FROM matches WHERE match_id = ?",
            (match_id,),
        )
        found = c.fetchone()
        if found:
            consistent = True
            if not allow_unknown_id_fallback:
                consistent = (
                    (not home_team or home_team == normalize_team_name(found[2]))
                    and (not away_team or away_team == normalize_team_name(found[3]))
                )
                if kickoff:
                    instant = parse_kickoff_utc(kickoff)
                    consistent = consistent and instant is not None and instant == parse_kickoff_utc(found[4])
                league = str(row.get("league") or "").strip()
                if league and consistent:
                    actual_league, = c.execute("SELECT league FROM matches WHERE match_id = ?", (match_id,)).fetchone()
                    consistent = league == actual_league
            conn.close()
            if consistent and (not statuses or found[1] in statuses):
                return found[0]
            # An explicit known id belongs to that historical fixture.  If its
            # status is outside the caller's scope, skip it instead of silently
            # remapping the row to a newer fixture with the same teams.
            return ""
        if not allow_unknown_id_fallback:
            conn.close()
            return ""

    clauses = ["home_team = ?", "away_team = ?"]
    params = [home_team, away_team]
    if not home_team or not away_team:
        conn.close()
        return ""

    if kickoff:
        clauses.append("kickoff = ?")
        params.append(kickoff)
    if statuses:
        placeholders = ",".join("?" for _ in statuses)
        clauses.append(f"status IN ({placeholders})")
        params.extend(statuses)

    c.execute(
        f"""
        SELECT match_id
        FROM matches
        WHERE {' AND '.join(clauses)}
        ORDER BY kickoff
        LIMIT 1
        """,
        params,
    )
    found = c.fetchone()
    if not found and kickoff:
        clauses = ["home_team = ?", "away_team = ?"]
        params = [home_team, away_team]
        if statuses:
            placeholders = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({placeholders})")
            params.extend(statuses)
        c.execute(
            f"""
            SELECT match_id, kickoff
            FROM matches
            WHERE {' AND '.join(clauses)}
            ORDER BY kickoff
            """,
            params,
        )
        closest = _closest_kickoff_match(c.fetchall(), kickoff)
        if closest:
            conn.close()
            return closest

        c.execute(
            f"""
            SELECT match_id
            FROM matches
            WHERE {' AND '.join(clauses)}
            ORDER BY kickoff
            LIMIT 1
            """,
            params,
        )
        found = c.fetchone()

    conn.close()
    return found[0] if found else ""
