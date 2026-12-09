"""
Football-Data.co.uk Loader
Fetches free historical match data for model training.
"""

import csv
import io
import math
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.paths import DB_PATH
from models.core import MATCH_STATS_COLUMNS, ensure_match_stats_table
from utils.team_normalizer import normalize_team_name

# Football-Data.co.uk CSV URLs
# Season format: 2526 = 2025-26 season
SEASONS = {
    '2122': '2021-22',
    '2223': '2022-23',
    '2324': '2023-24',
    '2425': '2024-25',
    '2526': '2025-26',
    '2627': '2026-27',
}

LEAGUE_CODES = {
    'EPL': 'E0',      # England Premier League
    'Championship': 'E1',
    'Ligue2': 'F2',
    'Bundesliga2': 'D2',
    'SerieB': 'I2',
    'LaLiga2': 'SP2',
    'L1': 'F1',       # France Ligue 1
    'Bundesliga': 'D1', # Germany Bundesliga
    'SerieA': 'I1',   # Italy Serie A
    'LaLiga': 'SP1',  # Spain La Liga
}

BASE_URL = 'https://www.football-data.co.uk/mmz4281/{season}/{league}.csv'


def _parse_int(value) -> Optional[int]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    if not math.isfinite(parsed) or parsed < 0 or not parsed.is_integer():
        return None
    return int(parsed)


def _parse_odds(value) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    if not math.isfinite(parsed) or parsed <= 1.0:
        return None
    return parsed


def _parse_line(value) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = float(text)
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _extract_match_stats(row: Dict[str, str]) -> Dict[str, Optional[float]]:
    """Extract optional shots, cards, and sharp opening/closing odds from a CSV row."""
    stats = {
        'home_shots': _parse_int(row.get('HS')),
        'away_shots': _parse_int(row.get('AS')),
        'home_sot': _parse_int(row.get('HST')),
        'away_sot': _parse_int(row.get('AST')),
        'home_corners': _parse_int(row.get('HC')),
        'away_corners': _parse_int(row.get('AC')),
        'home_red': _parse_int(row.get('HR')),
        'away_red': _parse_int(row.get('AR')),
        'pinnacle_open_home': _parse_odds(row.get('PSH')),
        'pinnacle_open_draw': _parse_odds(row.get('PSD')),
        'pinnacle_open_away': _parse_odds(row.get('PSA')),
        'pinnacle_close_home': _parse_odds(row.get('PSCH')),
        'pinnacle_close_draw': _parse_odds(row.get('PSCD')),
        'pinnacle_close_away': _parse_odds(row.get('PSCA')),
        'pinnacle_open_over25': _parse_odds(row.get('P>2.5')),
        'pinnacle_open_under25': _parse_odds(row.get('P<2.5')),
        'pinnacle_close_over25': _parse_odds(row.get('PC>2.5')),
        'pinnacle_close_under25': _parse_odds(row.get('PC<2.5')),
        'pinnacle_ah_line': _parse_line(row.get('AHCh')) if row.get('AHCh') not in (None, '') else _parse_line(row.get('AHh')),
        'pinnacle_close_ah_home': _parse_odds(row.get('PCAHH')) or _parse_odds(row.get('PAHH')),
        'pinnacle_close_ah_away': _parse_odds(row.get('PCAHA')) or _parse_odds(row.get('PAHA')),
        'betfair_close_home': _parse_odds(row.get('BFECH')),
        'betfair_close_draw': _parse_odds(row.get('BFECD')),
        'betfair_close_away': _parse_odds(row.get('BFECA')),
        'betfair_close_over25': _parse_odds(row.get('BFEC>2.5')),
        'betfair_close_under25': _parse_odds(row.get('BFEC<2.5')),
        'avg_close_home': _parse_odds(row.get('AvgCH')),
        'avg_close_draw': _parse_odds(row.get('AvgCD')),
        'avg_close_away': _parse_odds(row.get('AvgCA')),
        'avg_close_over25': _parse_odds(row.get('AvgC>2.5')),
        'avg_close_under25': _parse_odds(row.get('AvgC<2.5')),
    }
    return {k: v for k, v in stats.items() if v is not None}


def parse_csv_content(content: str, league: str, season: str) -> List[Dict]:
    """Parse a football-data.co.uk CSV string into normalized match records with stats."""
    cleaned = content.lstrip('\ufeff')
    reader = csv.DictReader(io.StringIO(cleaned))
    matches = []
    for row in reader:
        try:
            if not row.get('HomeTeam') or not row.get('AwayTeam'):
                continue
            if not row.get('FTHG') or not row.get('FTAG'):
                continue

            date_str = (row.get('Date') or '').strip()
            if '/' in date_str:
                day, month, year = date_str.split('/')
                year = '20' + year if len(year) == 2 else year
                date = f"{year}-{month.zfill(2)}-{day.zfill(2)}"
            else:
                date = date_str

            home_team = normalize_team_name(row['HomeTeam'].strip())
            away_team = normalize_team_name(row['AwayTeam'].strip())
            match = {
                'match_id': f"{home_team}_vs_{away_team}_{date}",
                'home_team': home_team,
                'away_team': away_team,
                'home_goals': int(row['FTHG']),
                'away_goals': int(row['FTAG']),
                'date': date,
                'league': league,
                'result': (row.get('FTR') or '').strip(),
                'season': season,
            }

            b365_h = _parse_odds(row.get('B365H'))
            b365_d = _parse_odds(row.get('B365D'))
            b365_a = _parse_odds(row.get('B365A'))
            if b365_h is not None:
                match['odds_home'] = b365_h
            if b365_d is not None:
                match['odds_draw'] = b365_d
            if b365_a is not None:
                match['odds_away'] = b365_a

            stats = _extract_match_stats(row)
            if stats:
                match['stats'] = stats

            matches.append(match)
        except (ValueError, KeyError):
            continue
    return matches


def current_season_code(reference_date: datetime = None) -> str:
    """Return the football-data.co.uk season code for the current season."""
    reference_date = reference_date or datetime.now()
    start_year = reference_date.year if reference_date.month >= 7 else reference_date.year - 1
    return f"{str(start_year)[-2:]}{str(start_year + 1)[-2:]}"

class FootballDataLoader:
    """
    Loads historical match data from football-data.co.uk
    Free, comprehensive, includes odds from multiple bookmakers.
    """
    
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36'
        })
    
    def fetch_season(self, league: str, season: str = None) -> List[Dict]:
        """
        Fetch a full season of match data.
        
        Args:
            league: League code (EPL, L1, Bundesliga, etc.)
            season: Season code (e.g., '2526' for 2025-26)
        
        Returns:
            List of match dictionaries with results and odds
        """
        if league not in LEAGUE_CODES:
            print(f"Unknown league: {league}")
            return []
        
        season = season or current_season_code()
        league_code = LEAGUE_CODES[league]
        url = BASE_URL.format(season=season, league=league_code)
        
        try:
            print(f"Fetching {SEASONS.get(season, season)} {league}...")
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
            
            # Parse CSV
            content = response.content.decode('utf-8-sig', errors='ignore')
            matches = parse_csv_content(content, league=league, season=season)

            print(f"  Loaded {len(matches)} matches")
            return matches
            
        except requests.RequestException as e:
            print(f"  Error: {e}")
            return []
    
    def fetch_multiple_seasons(self, league: str, seasons: List[str]) -> List[Dict]:
        """Fetch multiple seasons for a league."""
        all_matches = []
        for season in seasons:
            matches = self.fetch_season(league, season)
            all_matches.extend(matches)
        return all_matches
    
    def save_to_db(self, matches: List[Dict], db_path=None):
        """Save matches and optional match_stats rows to SQLite database."""
        target = Path(db_path) if db_path is not None else DB_PATH
        conn = sqlite3.connect(target)
        c = conn.cursor()
        ensure_match_stats_table(c)

        stats_cols_sql = ', '.join(MATCH_STATS_COLUMNS)
        stats_placeholders = ', '.join('?' for _ in MATCH_STATS_COLUMNS)
        stats_updates = ', '.join(
            f"{col} = COALESCE(excluded.{col}, match_stats.{col})"
            for col in MATCH_STATS_COLUMNS
        )
        stats_upsert_sql = f'''
            INSERT INTO match_stats (match_id, season, source, {stats_cols_sql})
            VALUES (?, ?, 'football_data', {stats_placeholders})
            ON CONFLICT(match_id) DO UPDATE SET
                season = COALESCE(excluded.season, match_stats.season),
                {stats_updates},
                updated_at = CURRENT_TIMESTAMP
        '''

        count = 0
        stats_count = 0
        for match in matches:
            c.execute('''
                INSERT INTO matches
                (match_id, home_team, away_team, league, kickoff,
                 home_goals, away_goals, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(match_id) DO UPDATE SET
                    home_goals = excluded.home_goals,
                    away_goals = excluded.away_goals,
                    status = 'completed'
            ''', (
                match['match_id'],
                match['home_team'],
                match['away_team'],
                match['league'],
                match['date'],
                match['home_goals'],
                match['away_goals'],
                'completed'
            ))

            if c.rowcount > 0:
                count += 1

            stats = match.get('stats')
            if stats:
                c.execute(
                    stats_upsert_sql,
                    (match['match_id'], match.get('season')) + tuple(stats.get(col) for col in MATCH_STATS_COLUMNS),
                )
                stats_count += 1

        conn.commit()
        conn.close()
        print(f"Upserted {count} completed matches and {stats_count} match_stats rows to database")
    
    def load_all_data(self, leagues: List[str] = None, seasons: List[str] = None):
        """
        Load all available data.
        
        Args:
            leagues: List of leagues to load (default: all)
            seasons: List of seasons to load (default: current season)
        """
        if leagues is None:
            leagues = list(LEAGUE_CODES.keys())
        if seasons is None:
            seasons = [current_season_code()]
        
        total = 0
        for league in leagues:
            matches = self.fetch_multiple_seasons(league, seasons)
            self.save_to_db(matches)
            total += len(matches)
        
        print(f"\nTotal matches loaded: {total}")
        return total

if __name__ == '__main__':
    loader = FootballDataLoader()
    
    # Test with one season of EPL
    matches = loader.fetch_season('EPL')
    loader.save_to_db(matches)
    
    print(f"\nDatabase now has {len(matches)} matches")
