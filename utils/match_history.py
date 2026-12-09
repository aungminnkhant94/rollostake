"""Reconcile history at read time without rewriting recorded bets or fixtures."""
from utils.team_normalizer import normalize_team_name
from utils.match_resolver import parse_kickoff_utc


def reconcile_history(rows):
    """Deduplicate historical aliases deterministically (permutation-invariant)."""
    timestamps = {}

    def timestamp(value):
        if value not in timestamps:
            timestamps[value] = parse_kickoff_utc(value)
        return timestamps[value]

    normalized = []
    for original in rows:
        row = dict(original)
        row['home_team'] = normalize_team_name(row['home_team'])
        row['away_team'] = normalize_team_name(row['away_team'])
        normalized.append(row)

    def sort_key(row):
        stamp = timestamp(row.get('kickoff'))
        mid = str(row.get('match_id') or '')
        return (
            str(row.get('league') or ''),
            str(row['home_team'] or ''),
            str(row['away_team'] or ''),
            -1 if row.get('home_goals') is None else int(row['home_goals']),
            -1 if row.get('away_goals') is None else int(row['away_goals']),
            stamp is None,
            stamp.timestamp() if stamp is not None else 0.0,
            0 if mid.startswith('espn_') else 1,
            mid,
            str(row.get('kickoff') or ''),
        )

    groups = {}
    for row in sorted(normalized, key=sort_key):
        key = (row.get('league'), row['home_team'], row['away_team'], row['home_goals'], row['away_goals'])
        group = groups.setdefault(key, [])
        stamp = timestamp(row.get('kickoff'))
        duplicate = None
        for index, old in enumerate(group):
            previous = timestamp(old.get('kickoff'))
            date_only = len(str(row.get('kickoff'))) == 10 or len(str(old.get('kickoff'))) == 10
            if stamp and previous and abs((stamp - previous).total_seconds()) <= (36 if date_only else 18) * 3600:
                duplicate = index
                break
        if duplicate is None:
            group.append(row)
        else:
            existing = group[duplicate]
            if str(row.get('match_id') or '').startswith('espn_') and not str(existing.get('match_id') or '').startswith('espn_'):
                merged = dict(row)
                donor = existing
            else:
                merged = dict(existing)
                donor = row
            for extra_key, extra_val in donor.items():
                if extra_key not in ('match_id', 'kickoff', 'home_team', 'away_team', 'league', 'home_goals', 'away_goals'):
                    if merged.get(extra_key) is None and extra_val is not None:
                        merged[extra_key] = extra_val
            group[duplicate] = merged
    return [row for group in groups.values() for row in group]
