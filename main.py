#!/usr/bin/env python3
"""
Rollo Stake Model v1.0 - Main Orchestrator
Runs the full pipeline: load history â†’ fit model â†’ scrape odds â†’ fatigue â†’ edge â†’ dashboard
"""

import sys
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from models.core import init_db
from models.dixon_coles import DixonColesModel, MatchResult, save_prediction, invalidate_predictions
from scrapers.historical_loader import HistoricalDataLoader
from analysis.adjustment_layers import AdjustmentLayerEngine, save_prediction_layers
from scripts.import_match_results import update_results
from config.paths import DB_PATH
from config.settings import load_settings
from utils.match_history import reconcile_history
from utils.match_resolver import format_kickoff_local, kickoff_result_window_elapsed, parse_kickoff_utc
from utils.prediction_safety import MIN_TRAINING_MATCHES, prediction_issue


def _league_training_matches(historical, league_teams, league):
    """Build one league's fit set without feeder, cup, or UEFA contamination."""
    matches = []
    for item in historical:
        if (
            item.get('league') == league
            and item.get('home_team') in league_teams
            and item.get('away_team') in league_teams
            and item.get('home_goals') is not None
            and item.get('away_goals') is not None
        ):
            matches.append(MatchResult(
                home_team=item['home_team'],
                away_team=item['away_team'],
                home_goals=item['home_goals'],
                away_goals=item['away_goals'],
                date=item.get('date', '2025-01-01'),
                league=league,
            ))
    return matches


def _prediction_window(upcoming, days_ahead, now_utc=None):
    """Keep only future fixtures inside the configured production horizon."""
    now_utc = now_utc or datetime.now(timezone.utc)
    cutoff = now_utc + timedelta(days=max(1, int(days_ahead)))
    scoped = []
    for match in upcoming:
        kickoff = parse_kickoff_utc(match.get('kickoff'))
        if kickoff is not None and now_utc < kickoff <= cutoff:
            scoped.append(match)
    return scoped


def _fit_league_model(historical, fixtures, league):
    """Retry once using broader real history from the same league."""
    fixture_teams = {team for match in fixtures for team in (match['home_team'], match['away_team'])}
    league_teams = {team for item in historical if item.get('league') == league
                    for team in (item.get('home_team'), item.get('away_team'))}
    last_fitted = None
    for attempt, teams in enumerate((fixture_teams, league_teams), 1):
        matches = _league_training_matches(historical, teams, league)
        if len(matches) < MIN_TRAINING_MATCHES:
            print(f"  {league}: attempt {attempt} has only {len(matches)} real league matches")
            continue
        model = DixonColesModel()
        try:
            model.fit(matches, maxiter=100 if attempt == 1 else 300)
            last_fitted = model
            covered = set(model.params.get('team_index', {}))
            if fixture_teams <= covered:
                print(f"  {league}: fitted on {model.training_matches} real league matches (attempt {attempt})")
                return model
            print(f"  {league}: attempt {attempt} lacks training coverage for {', '.join(sorted(fixture_teams - covered))}")
        except (ValueError, RuntimeError, ArithmeticError) as exc:
            print(f"  {league}: fit attempt {attempt} failed ({exc})")
    # A valid fit may still cover some fixtures. Their predictions remain usable.
    return last_fitted


def run_pipeline(leagues=None, skip_scrape=False, use_fatigue=True, predictions_only=True):
    """
    Run the full betting model pipeline.
    
    Pipeline:
    1. Initialize database
    2. Load historical match data
    3. Fit Dixon-Coles model
    4. Scrape odds from Stake.com (if not skipped)
    5. Fatigue analysis for upcoming matches
    6. Generate predictions
    7. Calculate edges and generate picks
    8. Generate HTML dashboard
    """
    print("=" * 60)
    print("ROLLO STAKE MODEL v1.0")
    print("=" * 60)
    settings = load_settings()
    requested_leagues = leagues
    configured_leagues = requested_leagues if requested_leagues else settings.get('leagues')
    
    # Step 1: Initialize database
    print("\n[1/8] Initializing database...")
    init_db()
    
    # Step 2: Load historical data from database (real data)
    print("\n[2/8] Loading historical data...")
    
    # Try loading from database first (has real data from football-data.co.uk)
    import sqlite3
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    c = db.cursor()
    c.execute('SELECT match_id, home_team, away_team, home_goals, away_goals, kickoff, league FROM matches WHERE status="completed" AND home_goals IS NOT NULL AND away_goals IS NOT NULL')
    rows = reconcile_history(c.fetchall())
    db.close()
    
    historical = []
    now_utc = datetime.now(timezone.utc)
    for row in rows:
        played = parse_kickoff_utc(row['kickoff'])
        if played is None or played >= now_utc or str(row['match_id']).lower().startswith(('demo', 'sample')):
            continue
        historical.append({
            'home_team': row['home_team'], 'away_team': row['away_team'],
            'home_goals': row['home_goals'], 'away_goals': row['away_goals'],
            'date': row['kickoff'], 'league': row['league']
        })
    
    print(f"Total historical matches: {len(historical)}")
    
    # Step 2b: Load upcoming fixtures
    print("\n[2b/8] Loading upcoming fixtures...")
    fixture_source = settings.get('fixture_source', 'manual')
    if fixture_source == 'manual':
        upcoming = get_upcoming_matches()
        if configured_leagues:
            upcoming = [m for m in upcoming if m['league'] in configured_leagues]
        upcoming = _prediction_window(
            upcoming,
            settings.get('fixture_days_ahead', 7),
        )
        if not upcoming:
            print("No manual fixtures found. Add fixtures with:")
            print("  python3 scrapers/manual_fixtures.py --interactive")
            return []
    else:
        from scrapers.fixtures import FixturesFetcher
        fetcher = FixturesFetcher(
            api_key=settings.get('api_football_key'),
            days_ahead=int(settings.get('fixture_days_ahead', 7)),
            timezone=settings.get('fixture_timezone', 'Asia/Macau'),
            season=settings.get('fixture_season'),
            use_rapidapi=bool(settings.get('api_football_use_rapidapi', False)),
        )
        upcoming = []
        for attempt in (1, 2):
            try:
                upcoming = fetcher.get_all_upcoming(configured_leagues)
                if upcoming:
                    break
            except Exception as exc:
                print(f"Fixture source attempt {attempt} failed ({exc})")
        if not upcoming:
            print("Checking existing real scheduled fixtures after source recovery attempts")
            upcoming = get_upcoming_matches()
        if configured_leagues:
            upcoming = [m for m in upcoming if m['league'] in configured_leagues]
        upcoming = _prediction_window(upcoming, settings.get('fixture_days_ahead', 7))

    if not upcoming:
        print("No real upcoming fixtures in scope; existing picks are preserved")
        return []
    
    print(f"Upcoming matches: {len(upcoming)}")
    
    # Step 3: Fit model PER LEAGUE (only on teams in upcoming fixtures)
    print("\n[3/8] Fitting Dixon-Coles model per league...")
    
    # Group upcoming fixtures by league
    upcoming_by_league = {}
    for match in upcoming:
        league = match.get('league', 'EPL')
        if league not in upcoming_by_league:
            upcoming_by_league[league] = []
        upcoming_by_league[league].append(match)
    
    # Fit one model per league, with bounded recovery before excluding fixtures.
    league_models = {}
    for league, league_fixtures in upcoming_by_league.items():
        model = _fit_league_model(historical, league_fixtures, league)
        if model is not None:
            league_models[league] = model
        else:
            print(f"  {league}: recovery exhausted; skipping this league, continuing the others")
    
    # Step 4: Live odds collection runs through scripts/scrape_polymarket_full.py
    if not skip_scrape:
        print("\n[4/8] Built-in Stake.com scraping was removed; refresh odds via scripts/scrape_polymarket_full.py.")
    else:
        print("\n[4/8] Skipping scrape (using existing data)")
    
    # Step 5: Generate predictions using per-league models and the 14-layer
    # football-context adjustment stack.
    print("\n[5/8] Generating predictions...")
    layer_engine = AdjustmentLayerEngine(settings)
    layer_active_count = 0
    generated_count = 0
    excluded = []
    for match in upcoming:
        league = match.get('league', 'EPL')
        model = league_models.get(league)
        if model is None:
            excluded.append(match['match_id'])
            continue
        preds = model.predict(match['home_team'], match['away_team'])
        issue = prediction_issue(preds, match['match_id'], league)
        if issue:
            print(f"SKIPPED {match['match_id']}: {issue}")
            excluded.append(match['match_id'])
            continue
        preds = layer_engine.apply(match, preds)
        save_prediction(match['match_id'], preds)
        save_prediction_layers(match['match_id'], preds.get('layers', []))
        layer_active_count += sum(1 for layer in preds.get('layers', []) if layer.active)
        generated_count += 1

    invalidate_predictions(excluded)

    print(f"Generated predictions for {generated_count} matches; excluded {len(excluded)} unsupported fixtures")
    print(f"  14-layer adjustments recorded: {layer_active_count} active layer hits")

    if not predictions_only:
        raise ValueError(
            "Unreviewed card publication from main.py is disabled; "
            "use scripts/rebuild_card.py --preview PATH and --publish-reviewed PATH."
        )
    print("Predictions saved for review; card publication is a separate step.")
    return []

def get_upcoming_matches():
    """Get upcoming matches from database."""
    import sqlite3
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    
    c.execute('''
        SELECT match_id, home_team, away_team, league, kickoff
        FROM matches
        WHERE status = 'scheduled'
        ORDER BY kickoff
    ''')
    
    matches = [
        {
            'match_id': row[0],
            'home_team': row[1],
            'away_team': row[2],
            'league': row[3],
            'kickoff': row[4]
        }
        for row in c.fetchall()
    ]
    
    conn.close()
    return matches

def settle_pick(pick_id, result, allow_future=False):
    """Settle one pick after checking void immutability and the 105-min window."""
    import sqlite3

    result = result.lower()
    if result not in {'win', 'loss', 'push', 'pending'}:
        raise ValueError("Result must be one of: win, loss, push, pending")

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        '''
        SELECT p.match_id, p.odds, p.stake, p.range_code, p.quality, p.status, m.kickoff
        FROM picks p
        LEFT JOIN matches m ON m.match_id = p.match_id
        WHERE p.id = ?
        ''',
        (pick_id,),
    )
    row = c.fetchone()
    if not row:
        conn.close()
        raise ValueError(f"No pick found with id {pick_id}")

    match_id, odds, stake, range_code, quality, current_status, kickoff = row
    if current_status == 'void':
        conn.close()
        raise ValueError(f"Refusing to modify voided pick {pick_id}")
    if result in {'win', 'loss', 'push'} and not allow_future:
        if not kickoff or not kickoff_result_window_elapsed(kickoff):
            conn.close()
            local_kickoff = format_kickoff_local(kickoff) if kickoff else "unknown"
            raise ValueError(
                f"Refusing to settle pick {pick_id}: final-result window has not passed in Macau time ({local_kickoff})"
            )
    if result == 'win':
        pnl = stake * (odds - 1)
        payout = stake + pnl
        status = 'settled'
    elif result == 'loss':
        pnl = -stake
        payout = 0
        status = 'settled'
    elif result == 'push':
        pnl = 0
        payout = stake
        status = 'settled'
    else:
        pnl = None
        payout = 0
        status = 'pending'
        result = None

    c.execute(
        '''
        UPDATE picks
        SET status = ?, result = ?, pnl = ?, payout = ?,
            settled_at = CASE WHEN ? = 'settled' THEN CURRENT_TIMESTAMP ELSE NULL END
        WHERE id = ?
        ''',
        (status, result, pnl, payout, status, pick_id)
    )
    c.execute('DELETE FROM results WHERE pick_id = ?', (pick_id,))
    if status == 'settled':
        c.execute(
            '''
            INSERT INTO results
            (pick_id, match_id, range_code, quality, result, stake, odds, payout, pnl)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (pick_id, match_id, range_code, quality, result, stake, odds, payout, pnl)
        )
    conn.commit()
    conn.close()

    print(f"Updated pick {pick_id}: {result or 'pending'}")

if __name__ == '__main__':
    import argparse
    
    parser = argparse.ArgumentParser(description='Rollo Stake Model')
    parser.add_argument('--skip-scrape', action='store_true', help='Skip odds scraping')
    parser.add_argument('--leagues', nargs='+', help='Leagues to process')
    parser.add_argument('--no-fatigue', action='store_true', help='Skip fatigue analysis')
    parser.add_argument('--predictions-only', action='store_true', default=True, help='Save fitted predictions for review (default); publish separately with rebuild_card.py')
    parser.add_argument('--update-result', nargs=4, metavar=('MATCH_ID', 'RESULT', 'HG', 'AG'), help='Update match result')
    parser.add_argument('--settle-pick', nargs=2, metavar=('PICK_ID', 'RESULT'), help='Settle one pick: win, loss, push, or pending')
    
    args = parser.parse_args()
    
    if args.update_result:
        match_id, result, hg, ag = args.update_result
        update_results(match_id, result, int(hg), int(ag))
    elif args.settle_pick:
        pick_id, result = args.settle_pick
        settle_pick(int(pick_id), result)
    else:
        run_pipeline(
            leagues=args.leagues,
            skip_scrape=args.skip_scrape,
            use_fatigue=not args.no_fatigue,
            predictions_only=args.predictions_only,
        )
