"""Point-in-time standings tied to the source's explicit fixture season."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from utils.match_resolver import parse_kickoff_utc


def table_for_fixture(path, match_id, league, kickoff, teams=(), as_of=None):
    """Return a verified current table, or no evidence; never reconstruct all years.

    The collector verifies fixture-season identity against ESPN. A snapshot
    captured after a kickoff cannot be used for a historical recalculation.
    """
    now = as_of or datetime.now(timezone.utc)
    target = parse_kickoff_utc(kickoff)
    try:
        snapshot = json.loads(Path(path).read_text(encoding='utf-8'))
        fixture = snapshot['fixtures'][match_id]
        standing = snapshot['leagues'][league]
        observed = datetime.fromisoformat(standing['observed_at'].replace('Z', '+00:00'))
        if observed.tzinfo is None:
            return {}
        if snapshot.get('version') != 1 or target is None or not observed <= now < target:
            return {}
        if now - observed > timedelta(hours=6):
            return {}
        if fixture['league'] != league or fixture['season'] != standing['season']:
            return {}
        if parse_kickoff_utc(fixture['kickoff']) != target:
            return {}
        if teams and tuple(teams) != (fixture['home_team'], fixture['away_team']):
            return {}
        if not str(standing.get('source_url', '')).startswith('https://'):
            return {}
        table = standing['table']
        if not isinstance(table, dict) or not table:
            return {}
        for row in table.values():
            if not 1 <= int(row['rank']) <= len(table) or int(row['played']) < 0:
                return {}
        if any(team not in table for team in teams):
            return {}
        return table
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
