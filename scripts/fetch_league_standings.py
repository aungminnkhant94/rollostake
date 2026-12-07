#!/usr/bin/env python3
"""Collect season-identified standings for an exact saved domestic slate."""

import argparse
import hashlib
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.paths import DB_PATH, PROJECT_ROOT
from scripts.fetch_weekly_fixtures import API_BASE, LEAGUE_CODES, _request_json
from utils.league_standings import table_for_fixture
from utils.match_resolver import parse_kickoff_utc
from utils.team_normalizer import normalize_team_name


def scoped_fixtures(start, end):
    lower = parse_kickoff_utc(start+' 00:00')
    upper = parse_kickoff_utc(end+' 23:59:59')
    if lower is None or upper is None or upper < lower:
        raise ValueError('Valid ordered Macau dates required')
    with sqlite3.connect(f'file:{Path(DB_PATH).as_posix()}?mode=ro', uri=True) as conn:
        conn.row_factory = sqlite3.Row
        return {r['match_id']:dict(r) for r in conn.execute(
            "SELECT match_id,home_team,away_team,league,kickoff FROM matches WHERE status='scheduled'"
        ) if r['league'] in LEAGUE_CODES and (stamp:=parse_kickoff_utc(r['kickoff'])) is not None and lower <= stamp <= upper}


def fixture_season(fixture):
    league = fixture['league']; code = LEAGUE_CODES[league]
    prefix = f"espn_{code.replace('.', '_')}_"
    if not fixture['match_id'].startswith(prefix):
        raise ValueError('An explicit ESPN fixture identity is required: '+fixture['match_id'])
    event = fixture['match_id'][len(prefix):]
    url = f'{API_BASE}/{code}/summary?event={event}'
    header = _request_json(url)['header']
    if str(header['id']) != event or header['league']['slug'].lower() != code:
        raise ValueError('Fixture/competition identity mismatch: '+fixture['match_id'])
    competitors = header['competitions'][0]['competitors']
    for side in ('home', 'away'):
        name = next(r['team']['displayName'] for r in competitors if r['homeAway']==side)
        if normalize_team_name(name) != fixture[side+'_team']:
            raise ValueError('Fixture team identity mismatch: '+fixture['match_id'])
    # Season comes from this event, not a guessed July date boundary.
    return dict(fixture, season=int(header['season']['year']), season_source_url=url)


def parse_standings(data, season):
    tables = []
    def visit(node):
        if isinstance(node.get('standings'), dict):
            tables.append(node['standings'])
        for child in node.get('children', []):
            visit(child)
    visit(data)
    if len(tables)!=1 or int(tables[0]['season'])!=season:
        raise ValueError('Standings competition-season identity unresolved')
    table = {}
    for entry in tables[0]['entries']:
        team = normalize_team_name(entry['team']['displayName'])
        stats = {r['name']:r['value'] for r in entry['stats'] if 'value' in r}
        if team in table:
            raise ValueError('Duplicate normalized team in standings: '+team)
        played = int(stats['gamesPlayed'])
        table[team] = dict(played=played, rank=int(stats['rank']), points=float(stats['points']),
                           gf=int(stats['pointsFor']), ga=int(stats['pointsAgainst']),
                           ppg=float(stats['points'])/played if played else 0.0)
    if not 16 <= len(table) <= 24 or {r['rank'] for r in table.values()} != set(range(1,len(table)+1)):
        raise ValueError('Incomplete standings or invalid ranks')
    return table


def collect(fixtures):
    if not fixtures:
        raise ValueError('No scoped fixtures')
    with ThreadPoolExecutor(max_workers=6) as pool:
        records = list(pool.map(fixture_season, fixtures.values()))
    leagues = {}
    for league in sorted({r['league'] for r in records}):
        seasons = {r['season'] for r in records if r['league']==league}
        if len(seasons)!=1:
            raise ValueError('Slate crosses multiple source seasons: '+league)
        season = seasons.pop()
        url = f'https://site.web.api.espn.com/apis/v2/sports/soccer/{LEAGUE_CODES[league]}/standings?season={season}'
        data = _request_json(url)
        leagues[league] = dict(season=season, source_url=url,
            observed_at=datetime.now(timezone.utc).isoformat(), table=parse_standings(data,season))
    for r in records:
        for side in ('home','away'):
            if r[side+'_team'] not in leagues[r['league']]['table']:
                raise ValueError('Fixture team absent from source-season table: '+r[side+'_team'])
    return dict(version=1, generated_at=datetime.now(timezone.utc).isoformat(),
                leagues=leagues, fixtures={r['match_id']:r for r in records})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-date', required=True)
    parser.add_argument('--to-date', required=True)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--report', type=Path)
    parser.add_argument('--from-report', type=Path)
    parser.add_argument('--output', type=Path, default=PROJECT_ROOT/'data/league_standings.json')
    args = parser.parse_args()
    fixtures = scoped_fixtures(args.from_date,args.to_date)
    original = args.output.read_bytes() if args.output.exists() else None
    digest = hashlib.sha256(original).hexdigest() if original is not None else None
    if args.dry_run:
        if args.report is None:
            parser.error('--dry-run requires --report PATH for the exact review artifact')
        snapshot = collect(fixtures)
        snapshot.update(scope={'from':args.from_date,'to':args.to_date}, previous_sha256=digest)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(snapshot,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    else:
        if args.from_report is None:
            parser.error('Run --dry-run --report first, then --from-report PATH')
        snapshot = json.loads(args.from_report.read_text(encoding='utf-8'))
        if snapshot['scope']!={'from':args.from_date,'to':args.to_date} or snapshot['previous_sha256']!=digest:
            raise ValueError('Scope or prior output changed; repeat dry run')
        expected = {mid:{k:r[k] for k in ['match_id','home_team','away_team','league','kickoff']} for mid,r in snapshot['fixtures'].items()}
        if expected!=fixtures:
            raise ValueError('Saved fixture scope changed; repeat dry run')
        now = datetime.now(timezone.utc)
        for mid, fixture in fixtures.items():
            if parse_kickoff_utc(fixture['kickoff']) > now and not table_for_fixture(
                args.from_report,mid,fixture['league'],fixture['kickoff'],
                (fixture['home_team'],fixture['away_team']),now):
                raise ValueError('Stale or invalid future-fixture table: '+mid)
        current = args.output.read_bytes() if args.output.exists() else None
        if current!=original:
            raise ValueError('Concurrent standings change; repeat dry run')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.output.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(snapshot,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
        temporary.replace(args.output)
    print(json.dumps({'dry_run':args.dry_run,'scoped_fixtures':len(fixtures),'verified_season_fixtures':len(snapshot['fixtures']),
        'leagues':len(snapshot['leagues']),'table_teams':sum(len(r['table']) for r in snapshot['leagues'].values())}))


if __name__=='__main__':
    main()
