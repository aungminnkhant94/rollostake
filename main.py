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
from scrapers.historical_loader import HistoricalDataLoader, get_historical_matches
from scrapers.stake_scraper import fetch_all_leagues
from analysis.adjustment_layers import AdjustmentLayerEngine, save_prediction_layers
from analysis.edge_calculator import EdgeCalculator
from analysis.fatigue import FatigueAnalyzer, save_fatigue_analysis
from dashboard.generator import DashboardGenerator
from tests.backtest import Backtester
from config.paths import DB_PATH
from config.settings import load_settings
from utils.match_history import reconcile_history
from utils.match_resolver import parse_kickoff_utc
from utils.prediction_safety import MIN_TRAINING_MATCHES, prediction_issue


def _decision_from_probs(win_condition: bool, loss_condition: bool) -> str:
    if win_condition:
        return 'win'
    if loss_condition:
        return 'loss'
    return 'push'


def _settle_selection(selection, market, home_team, away_team, home_goals, away_goals):
    """Return win/loss/push for a pick from the final score."""
    import re

    total_goals = home_goals + away_goals

    if market == '1X2':
        if selection == 'Draw':
            return 'win' if home_goals == away_goals else 'loss'
        if home_team in selection:
            return 'win' if home_goals > away_goals else 'loss'
        if away_team in selection:
            return 'win' if away_goals > home_goals else 'loss'

    if market == 'BTTS':
        both_scored = home_goals > 0 and away_goals > 0
        if 'BTTS Yes' in selection:
            return 'win' if both_scored else 'loss'
        if 'BTTS No' in selection:
            return 'loss' if both_scored else 'win'

    if market == 'OU':
        match = re.search(r'\b(Over|Under)\s+(\d+(?:\.\d+)?)\b', selection, re.IGNORECASE)
        if match:
            direction = match.group(1).lower()
            line = float(match.group(2))
            if direction == 'over':
                return _decision_from_probs(total_goals > line, total_goals < line)
            return _decision_from_probs(total_goals < line, total_goals > line)

    if market == 'TT':
        match = re.search(r'\b(O|U|Over|Under)\s*(\d+(?:\.\d+)?)\b', selection, re.IGNORECASE)
        if match:
            if home_team in selection:
                team_goals = home_goals
            elif away_team in selection:
                team_goals = away_goals
            else:
                return None
            direction = match.group(1).lower()
            line = float(match.group(2))
            if direction in ('o', 'over'):
                return _decision_from_probs(team_goals > line, team_goals < line)
            return _decision_from_probs(team_goals < line, team_goals > line)

    if market == 'AH':
        match = re.search(r'\bAH\s*([+-]?\d+(?:\.\d+)?)\b', selection, re.IGNORECASE)
        if match:
            handicap = float(match.group(1))
            if home_team in selection:
                margin = home_goals + handicap - away_goals
            elif away_team in selection:
                margin = away_goals + handicap - home_goals
            else:
                return None
            return _decision_from_probs(margin > 0, margin < 0)

    return None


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
    
    # Step 4: Scrape odds
    if not skip_scrape:
        print("\n[4/8] Scraping odds from Stake.com...")
        try:
            odds = fetch_all_leagues(configured_leagues)
            print(f"Scraped {len(odds)} odds entries")
        except Exception as e:
            print(f"Scraping failed: {e}")
            print("Using existing prices, subject to the publication freshness checks")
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

    if predictions_only:
        print("Predictions saved for review; card publication is a separate step.")
        return []

    # Step 6: Analyze upcoming matches (already loaded in step 2b)
    print("\n[6/8] Analyzing upcoming matches...")
    print(f"  {len(upcoming)} matches scheduled")
    
    # Step 6: Fatigue analysis
    if use_fatigue:
        print("\n[6/8] Running fatigue analysis...")
        fatigue = FatigueAnalyzer()
        
        for match in upcoming:
            analysis = fatigue.analyze_matchup(
                match['home_team'], 
                match['away_team'],
                match['kickoff'][:10]
            )
            save_fatigue_analysis(match['match_id'], analysis)
            
            if analysis['fatigue_advantage'] != 'even':
                print(f"  {match['home_team']} vs {match['away_team']}: {analysis['fatigue_advantage_desc']} (diff: {analysis['fatigue_diff']:+.1f})")
    else:
        print("\n[6/8] Skipping fatigue analysis")
    
    # Step 7b: Apply team news adjustments (if any exist)
    print("\n[7b/8] Checking team news adjustments...")
    from analysis.team_news import TeamNewsAdjuster
    adjuster = TeamNewsAdjuster()
    
    # Load any saved adjustments from previous runs
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('PRAGMA table_info(predictions)')
    columns = [col[1] for col in c.fetchall()]
    conn.close()
    
    if 'adj_prob_home' in columns:
        print("  Adjusted predictions available (run scripts/team_news_cli.py to add)")
    else:
        print("  No adjustments applied yet")
    
    # Step 8: Calculate edges and picks
    staking_mode = settings.get('staking_mode', 'kelly')
    use_ranges = bool(settings.get('use_ranges', False))
    print(f"\n[8/8] Calculating edges and generating picks ({staking_mode}, ranges={use_ranges})...")
    range_configs = EdgeCalculator.range_configs_from_settings(settings)
    calc = EdgeCalculator(
        bankroll=float(settings.get('bankroll', 1000.0)),
        staking_mode=staking_mode,
        flat_stake=float(settings.get('flat_stake', 200.0)),
        use_ranges=use_ranges,
        range_configs=range_configs,
        bookmaker=settings.get('default_bookmaker', 'polymarket'),
        context_gate=settings.get('context_gate'),
        standings_path=settings.get('adjustment_layers', {}).get('standings_file'),
    )
    if use_ranges:
        picks = calc.generate_range_picks(requested_leagues[0] if requested_leagues else None)
        saved_picks = calc.save_range_picks(picks)
    else:
        picks = calc.generate_picks(requested_leagues[0] if requested_leagues else None, min_edge=float(settings.get('min_edge', 0.05)))
        saved_picks = calc.save_picks(
            picks,
            max_picks=int(settings.get('max_picks', 12)),
            scale_to_bankroll=staking_mode != 'flat',
        )
    
    # Count by quality
    strong = sum(1 for p in saved_picks if p.quality == 'STRONG')
    keep = sum(1 for p in saved_picks if p.quality == 'KEEP')
    caution = sum(1 for p in saved_picks if p.quality == 'CAUTION')
    total_stake = sum(p.stake for p in saved_picks)
    high_risk = sum(1 for p in saved_picks if p.range_code == 'C')
    low_risk = sum(1 for p in saved_picks if p.range_code == 'D')
    
    print(f"Generated {len(saved_picks)} picks:")
    print(f"  STRONG: {strong}")
    print(f"  KEEP: {keep}")
    print(f"  CAUTION: {caution}")
    print(f"  High Risk: {high_risk}")
    print(f"  Low Risk: {low_risk}")
    print(f"  Total stake: ${total_stake:.0f}")
    
    # Generate dashboard
    print("\n" + "=" * 60)
    gen = DashboardGenerator()
    dashboard_path = gen.generate()
    
    print("\nPipeline complete!")
    print(f"Dashboard: file://{dashboard_path}")
    print(f"\nRun backtest: python3 tests/backtest.py")
    print(f"View dashboard: python3 -m http.server 8080 --directory {os.path.dirname(dashboard_path)}")
    
    return picks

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

def update_results(match_id, result=None, home_goals=None, away_goals=None):
    """Update match score and settle each pick against its own market rules."""
    import sqlite3
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    c.execute('SELECT home_team, away_team FROM matches WHERE match_id = ?', (match_id,))
    match_row = c.fetchone()
    if not match_row:
        conn.close()
        raise ValueError(f"No match found with id {match_id}")
    home_team, away_team = match_row
    
    # Update match status
    c.execute('''
        UPDATE matches SET status = ?, home_goals = ?, away_goals = ?
        WHERE match_id = ?
    ''', ('completed', home_goals, away_goals, match_id))

    c.execute('''
        SELECT id, selection, market, odds, stake, range_code, quality
        FROM picks
        WHERE match_id = ? AND status IN ('pending', 'settled')
    ''', (match_id,))

    settled = []
    for pick_id, selection, market, odds, stake, range_code, quality in c.fetchall():
        pick_result = None
        if home_goals is not None and away_goals is not None:
            pick_result = _settle_selection(
                selection, market, home_team, away_team, home_goals, away_goals
            )
        if pick_result is None:
            pick_result = result
        if pick_result not in {'win', 'loss', 'push'}:
            conn.close()
            raise ValueError(f"Could not settle pick {pick_id}: {market} {selection}")

        if pick_result == 'win':
            pnl = stake * (odds - 1)
            payout = stake + pnl
        elif pick_result == 'loss':
            pnl = -stake
            payout = 0
        else:
            pnl = 0
            payout = stake

        c.execute(
            '''
            UPDATE picks
            SET status = 'settled', result = ?, pnl = ?, payout = ?,
                settled_at = CURRENT_TIMESTAMP
            WHERE id = ?
            ''',
            (pick_result, pnl, payout, pick_id)
        )
        c.execute('DELETE FROM results WHERE pick_id = ?', (pick_id,))
        c.execute(
            '''
            INSERT INTO results
            (pick_id, match_id, range_code, quality, result, home_goals, away_goals,
             stake, odds, payout, pnl)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (pick_id, match_id, range_code, quality, pick_result, home_goals, away_goals,
             stake, odds, payout, pnl)
        )
        settled.append((pick_id, selection, pick_result, pnl))
    
    conn.commit()
    conn.close()
    
    print(f"Updated result for {match_id}: {home_team} {home_goals}-{away_goals} {away_team}")
    for pick_id, selection, pick_result, pnl in settled:
        print(f"  Pick {pick_id} {selection}: {pick_result} ({pnl:+.2f})")


def settle_pick(pick_id, result):
    """Settle one pick and calculate pick-level P&L."""
    import sqlite3

    result = result.lower()
    if result not in {'win', 'loss', 'push', 'pending'}:
        raise ValueError("Result must be one of: win, loss, push, pending")

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('SELECT match_id, odds, stake, range_code, quality FROM picks WHERE id = ?', (pick_id,))
    row = c.fetchone()
    if not row:
        conn.close()
        raise ValueError(f"No pick found with id {pick_id}")

    match_id, odds, stake, range_code, quality = row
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
    parser.add_argument('--backtest', action='store_true', help='Run backtest only')
    parser.add_argument('--update-result', nargs=4, metavar=('MATCH_ID', 'RESULT', 'HG', 'AG'), help='Update match result')
    parser.add_argument('--settle-pick', nargs=2, metavar=('PICK_ID', 'RESULT'), help='Settle one pick: win, loss, push, or pending')
    
    args = parser.parse_args()
    
    if args.backtest:
        backtester = Backtester(bankroll=10000.0, stake=200.0)
        results = backtester.run_backtest(
            train_size=20,
            test_size=15,
            min_edge=0.05
        )
        backtester.print_report(results)
    elif args.update_result:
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
