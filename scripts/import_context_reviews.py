"""Import sourced manual context reviews for an exact existing fixture scope."""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.paths import DB_PATH, DATA_DIR
from utils.context_reviews import REVIEW_VALUES, context_review_issue
from utils.match_resolver import parse_kickoff_utc
from utils.team_normalizer import normalize_team_name


def merge_reviews(existing, reviews, fixtures, as_of=None):
    """Validate the complete batch before producing a replacement document."""
    now = as_of or datetime.now(timezone.utc)
    scoped = {row['match_id']: row for row in fixtures}
    teams = {team: dict(entry) for team, entry in (existing.get('teams') or {}).items()}
    seen = set()
    count = 0
    for row in reviews:
        match = scoped.get(row.get('match_id'))
        team = normalize_team_name(row.get('team') or '')
        if not match or team not in (match['home_team'], match['away_team']):
            raise ValueError(f"Review outside exact fixture/team scope: {row.get('match_id')} / {team}")
        if team in seen:
            raise ValueError(f"Duplicate/ambiguous team review: {team}")
        seen.add(team)
        entry = dict(teams.get(team) or {})
        present = [kind for kind in REVIEW_VALUES if kind in row]
        if not present:
            raise ValueError(f"No manager/rotation/international observations for {team}")
        for kind in present:
            review = dict(row[kind])
            if review.get('status', 'reviewed') != 'reviewed':
                raise ValueError(f'{team}: cannot certify an unreviewed {kind} input')
            if 'fixture_kickoff' in review and parse_kickoff_utc(review['fixture_kickoff']) != parse_kickoff_utc(match['kickoff']):
                raise ValueError(f'{team}: {kind} observations belong to another fixture')
            if 'match_id' in review and review['match_id'] != match['match_id']:
                raise ValueError(f'{team}: {kind} observations belong to another fixture')
            review.update(status='reviewed', fixture_kickoff=match['kickoff'], match_id=match['match_id'])
            candidate = {f'{kind}_review': review}
            issue = context_review_issue(candidate, kind, match['kickoff'], now)
            # Explicit uncertainty is worth storing, but remains a gate blocker.
            if issue and issue != 'international workload unresolved':
                raise ValueError(f'{team}: {issue}')
            entry.update(candidate)
            count += 1
        teams[team] = entry
    if not count:
        raise ValueError('Empty review batch; existing context preserved')
    return {**existing, 'teams': teams}, count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--from-date', required=True)
    parser.add_argument('--to-date', required=True)
    parser.add_argument('--context-path', type=Path, default=DATA_DIR/'team_context.json')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    start = parse_kickoff_utc(args.from_date + ' 00:00')
    end = parse_kickoff_utc(args.to_date + ' 23:59:59')
    if start is None or end is None or end < start:
        parser.error('Valid ordered Macau dates required')
    with closing(sqlite3.connect(f'file:{Path(DB_PATH).as_posix()}?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        fixtures = [dict(row) for row in conn.execute(
            "SELECT match_id,home_team,away_team,kickoff FROM matches WHERE status='scheduled'"
        ) if (stamp := parse_kickoff_utc(row['kickoff'])) is not None and start <= stamp <= end]
    original = args.context_path.read_bytes() if args.context_path.exists() else None
    existing = json.loads(original) if original is not None else {}
    reviews = json.loads(args.input.read_text(encoding='utf-8'))['reviews']
    result, count = merge_reviews(existing, reviews, fixtures)
    print(json.dumps({'scoped_fixtures':len(fixtures),'review_records':count,
        'reviewed_teams':len(reviews),'dry_run':args.dry_run}))
    if not args.dry_run:
        # Recheck before the scoped file replacement; never rewrite a concurrent edit.
        current = args.context_path.read_bytes() if args.context_path.exists() else None
        if current != original:
            raise RuntimeError('Context changed during validation; repeat dry-run')
        args.context_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.context_path.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
        temporary.replace(args.context_path)


if __name__ == '__main__':
    main()
