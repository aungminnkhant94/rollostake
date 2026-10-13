"""Production eligibility shared by candidate generation and publication."""

import math
import re


MIN_TRAINING_MATCHES = 5
# Operational evidence floor, not a claim that eight games calibrate a team.
MIN_TEAM_TRAINING_MATCHES = 8
PROVENANCE_COLUMNS = {
    "model_status": "'UNKNOWN'",
    "model_league": "NULL",
    "training_matches": "0",
    "home_training_matches": "0",
    "away_training_matches": "0",
}


def supported_line(line):
    """Only integer/half lines have supported win/loss/push settlement."""
    return math.isfinite(line) and math.isclose(line * 2, round(line * 2), abs_tol=1e-9)


def selection_issue(market, selection):
    market = str(market or "").upper()
    if market not in {"OU", "TT", "AH"}:
        return None
    if re.search(r"\d(?:\.\d+)?\s*[/,]\s*[+-]?\d", str(selection or "")):
        return "unsupported split/quarter or malformed goal line"
    patterns = {
        "OU": r"\b(?:Over|Under)\s+([+-]?\d+(?:\.\d+)?)\s*$",
        "TT": r"\b(?:O|U|Over|Under)\s*([+-]?\d+(?:\.\d+)?)\s*$",
        "AH": r"(?:\bAH\s*)?([+-]?\d+(?:\.\d+)?)\s*$",
    }
    match = re.search(patterns[market], str(selection or ""), re.IGNORECASE)
    if not match or not supported_line(float(match.group(1))):
        return "unsupported split/quarter or malformed goal line"
    return None


def provenance_select(cursor, alias="p"):
    """Read old databases safely; missing provenance is never assumed fitted."""
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(predictions)")}
    return ", ".join(
        f"{alias}.{name} AS {name}" if name in columns else f"{default} AS {name}"
        for name, default in PROVENANCE_COLUMNS.items()
    )


def prediction_issue(prediction, match_id, league):
    if str(match_id or "").lower().startswith(("demo", "sample")):
        return "demo/sample fixture"
    if str(prediction.get("model_status") or "UNKNOWN") != "FITTED":
        return "successful fitted-model provenance missing; recompute this fixture"
    if not league or prediction.get("model_league") != league:
        return "model was not fitted to this fixture's league"
    try:
        if int(prediction.get("training_matches") or 0) < MIN_TRAINING_MATCHES:
            return "insufficient real league training history"
        for side in ("home", "away"):
            count = prediction.get(f"{side}_training_matches")
            if count is None:
                return "per-team training support missing; recompute this fixture"
            if int(count) < MIN_TEAM_TRAINING_MATCHES:
                return f"insufficient {side}-team league support ({count}; minimum {MIN_TEAM_TRAINING_MATCHES})"
    except (TypeError, ValueError, OverflowError):
        return "invalid training provenance"
    return None


def publication_issues(cursor, selections):
    """Recheck persisted provenance even for manually constructed selections."""
    fields = provenance_select(cursor)
    issues = []
    for pick in selections:
        match_id = pick["match_id"]
        issue = selection_issue(pick.get("market"), pick.get("selection"))
        if not issue:
            fixture = cursor.execute(
                "SELECT league FROM matches WHERE match_id=?", (match_id,)
            ).fetchone()
            row = cursor.execute(
                f"SELECT {fields} FROM predictions p WHERE match_id=? "
                "ORDER BY calculated_at DESC LIMIT 1", (match_id,)
            ).fetchone()
            metadata = dict(zip(PROVENANCE_COLUMNS, row)) if row else {}
            issue = prediction_issue(metadata, match_id, fixture[0] if fixture else None)
        if issue:
            issues.append(f"{match_id}: {issue}")
    return issues
