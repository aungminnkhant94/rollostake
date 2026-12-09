# Rollo Stake Model v1.0
# Systematic value-betting engine for soccer
# Separation of concerns: each module does ONE thing

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.paths import DB_PATH, ensure_runtime_dirs

def _table_columns(cursor, table: str) -> set:
    cursor.execute(f"PRAGMA table_info({table})")
    return {col[1] for col in cursor.fetchall()}


def _add_column_if_missing(cursor, table: str, column: str, definition: str):
    columns = _table_columns(cursor, table)
    if column not in columns:
        cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

MATCH_STATS_COLUMNS = (
    'home_shots', 'away_shots', 'home_sot', 'away_sot',
    'home_corners', 'away_corners', 'home_red', 'away_red',
    'pinnacle_open_home', 'pinnacle_open_draw', 'pinnacle_open_away',
    'pinnacle_close_home', 'pinnacle_close_draw', 'pinnacle_close_away',
    'pinnacle_open_over25', 'pinnacle_open_under25',
    'pinnacle_close_over25', 'pinnacle_close_under25',
    'pinnacle_ah_line', 'pinnacle_close_ah_home', 'pinnacle_close_ah_away',
    'betfair_close_home', 'betfair_close_draw', 'betfair_close_away',
    'betfair_close_over25', 'betfair_close_under25',
    'avg_close_home', 'avg_close_draw', 'avg_close_away',
    'avg_close_over25', 'avg_close_under25',
)


def ensure_match_stats_table(cursor):
    """Create match_stats table (shots, cards, sharp odds) if missing."""
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS match_stats (
            match_id TEXT PRIMARY KEY,
            season TEXT,
            source TEXT DEFAULT 'football_data',
            home_shots INTEGER,
            away_shots INTEGER,
            home_sot INTEGER,
            away_sot INTEGER,
            home_corners INTEGER,
            away_corners INTEGER,
            home_red INTEGER,
            away_red INTEGER,
            pinnacle_open_home REAL,
            pinnacle_open_draw REAL,
            pinnacle_open_away REAL,
            pinnacle_close_home REAL,
            pinnacle_close_draw REAL,
            pinnacle_close_away REAL,
            pinnacle_open_over25 REAL,
            pinnacle_open_under25 REAL,
            pinnacle_close_over25 REAL,
            pinnacle_close_under25 REAL,
            pinnacle_ah_line REAL,
            pinnacle_close_ah_home REAL,
            pinnacle_close_ah_away REAL,
            betfair_close_home REAL,
            betfair_close_draw REAL,
            betfair_close_away REAL,
            betfair_close_over25 REAL,
            betfair_close_under25 REAL,
            avg_close_home REAL,
            avg_close_draw REAL,
            avg_close_away REAL,
            avg_close_over25 REAL,
            avg_close_under25 REAL,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (match_id) REFERENCES matches(match_id)
        )
    ''')


def init_db(db_path=None):
    """Initialize SQLite database for persistence."""
    target_path = Path(db_path) if db_path is not None else DB_PATH
    if db_path is None:
        ensure_runtime_dirs()
    else:
        target_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target_path)
    c = conn.cursor()
    
    # Matches table
    c.execute('''
        CREATE TABLE IF NOT EXISTS matches (
            id INTEGER PRIMARY KEY,
            match_id TEXT UNIQUE,
            home_team TEXT,
            away_team TEXT,
            league TEXT,
            kickoff TIMESTAMP,
            home_goals INTEGER,
            away_goals INTEGER,
            status TEXT DEFAULT 'scheduled',
            home_fatigue_score REAL,
            away_fatigue_score REAL,
            fatigue_advantage TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Odds table
    c.execute('''
        CREATE TABLE IF NOT EXISTS odds (
            id INTEGER PRIMARY KEY,
            match_id TEXT,
            bookmaker TEXT DEFAULT 'stake',
            market TEXT,
            selection TEXT,
            odds REAL,
            implied_prob REAL,
            scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (match_id) REFERENCES matches(match_id)
        )
    ''')
    
    # Model predictions
    c.execute('''
        CREATE TABLE IF NOT EXISTS predictions (
            id INTEGER PRIMARY KEY,
            match_id TEXT,
            lambda_h REAL,
            lambda_a REAL,
            prob_home_win REAL,
            prob_draw REAL,
            prob_away_win REAL,
            prob_over_1_5 REAL,
            prob_over_2_5 REAL,
            prob_under_2_5 REAL,
            prob_btts_yes REAL,
            adj_prob_home REAL,
            adj_prob_draw REAL,
            adj_prob_away REAL,
            adjustment_note TEXT,
            calculated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (match_id) REFERENCES matches(match_id)
        )
    ''')
    
    # Picks / bets
    c.execute('''
        CREATE TABLE IF NOT EXISTS picks (
            id INTEGER PRIMARY KEY,
            match_id TEXT,
            selection TEXT,
            market TEXT,
            model_prob REAL,
            book_prob REAL,
            edge_pct REAL,
            odds REAL,
            stake REAL DEFAULT 200,
            range_code TEXT DEFAULT 'D',
            quality TEXT,
            reasoning TEXT,
            risk_note TEXT,
            payout REAL DEFAULT 0,
            status TEXT DEFAULT 'pending',
            result TEXT,
            pnl REAL,
            settled_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (match_id) REFERENCES matches(match_id)
        )
    ''')
    
    # Bankroll tracking
    c.execute('''
        CREATE TABLE IF NOT EXISTS bankroll (
            id INTEGER PRIMARY KEY,
            range_code TEXT DEFAULT 'D',
            week INTEGER,
            starting_bank REAL,
            total_staked REAL,
            total_pnl REAL,
            ending_bank REAL,
            roi_pct REAL,
            record TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    # Settled match/pick results. Picks also keep denormalized result fields for
    # dashboard speed, while this table provides an audit trail.
    c.execute('''
        CREATE TABLE IF NOT EXISTS results (
            id INTEGER PRIMARY KEY,
            pick_id INTEGER,
            match_id TEXT,
            range_code TEXT,
            quality TEXT,
            result TEXT,
            home_goals INTEGER,
            away_goals INTEGER,
            stake REAL,
            odds REAL,
            payout REAL,
            pnl REAL,
            settled_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (pick_id) REFERENCES picks(id),
            FOREIGN KEY (match_id) REFERENCES matches(match_id)
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS team_news (
            id INTEGER PRIMARY KEY,
            player TEXT,
            team TEXT,
            status TEXT,
            reason TEXT,
            source TEXT,
            confidence TEXT,
            return_date TEXT,
            fetched_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS team_news_coverage (
            id INTEGER PRIMARY KEY,
            team TEXT NOT NULL,
            league TEXT,
            source TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            UNIQUE (team, source)
        )
    ''')

    # Current post-transfer-window squad snapshot. Keep this separate from
    # team_news: a registered player is context, not an injury or an automatic
    # positive/negative model adjustment.
    c.execute('''
        CREATE TABLE IF NOT EXISTS squad_players (
            id INTEGER PRIMARY KEY,
            league TEXT NOT NULL,
            team TEXT NOT NULL,
            raw_team_name TEXT,
            espn_team_id TEXT NOT NULL,
            player_id TEXT NOT NULL,
            player_name TEXT NOT NULL,
            position TEXT,
            position_abbr TEXT,
            jersey TEXT,
            player_status TEXT,
            age INTEGER,
            season TEXT,
            source TEXT NOT NULL DEFAULT 'espn',
            source_url TEXT,
            fetched_at TEXT NOT NULL,
            UNIQUE (league, team, player_id)
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS squad_depth (
            id INTEGER PRIMARY KEY,
            league TEXT NOT NULL,
            team TEXT NOT NULL,
            goalkeepers INTEGER NOT NULL DEFAULT 0,
            defenders INTEGER NOT NULL DEFAULT 0,
            midfielders INTEGER NOT NULL DEFAULT 0,
            forwards INTEGER NOT NULL DEFAULT 0,
            unknown_positions INTEGER NOT NULL DEFAULT 0,
            total_players INTEGER NOT NULL DEFAULT 0,
            active_players INTEGER NOT NULL DEFAULT 0,
            season TEXT,
            source TEXT NOT NULL DEFAULT 'espn',
            source_url TEXT,
            fetched_at TEXT NOT NULL,
            UNIQUE (league, team)
        )
    ''')

    c.execute('''
        CREATE INDEX IF NOT EXISTS idx_squad_players_team_name
        ON squad_players(team, player_name)
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS prediction_adjustment_layers (
            id INTEGER PRIMARY KEY,
            match_id TEXT,
            layer_no INTEGER,
            layer_name TEXT,
            home_before REAL,
            away_before REAL,
            home_after REAL,
            away_after REAL,
            note TEXT,
            active INTEGER DEFAULT 0,
            evidence_state TEXT DEFAULT 'UNKNOWN',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (match_id) REFERENCES matches(match_id)
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS parley_slips (
            id INTEGER PRIMARY KEY,
            slip_key TEXT UNIQUE,
            label TEXT,
            odds REAL,
            model_prob REAL,
            stake REAL,
            quality TEXT DEFAULT 'KEEP',
            status TEXT DEFAULT 'pending',
            result TEXT,
            payout REAL DEFAULT 0,
            pnl REAL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            settled_at TIMESTAMP
        )
    ''')

    c.execute('''
        CREATE TABLE IF NOT EXISTS parley_legs (
            id INTEGER PRIMARY KEY,
            slip_id INTEGER,
            leg_order INTEGER,
            match_id TEXT,
            selection TEXT,
            market TEXT,
            odds REAL,
            model_prob REAL,
            edge_pct REAL,
            source_band TEXT,
            result TEXT,
            home_goals INTEGER,
            away_goals INTEGER,
            settled_at TIMESTAMP,
            FOREIGN KEY (slip_id) REFERENCES parley_slips(id),
            FOREIGN KEY (match_id) REFERENCES matches(match_id)
        )
    ''')

    ensure_match_stats_table(c)

    # Lightweight migrations for databases created before the Range C/D work.
    _add_column_if_missing(c, 'matches', 'home_fatigue_score', 'REAL')
    _add_column_if_missing(c, 'matches', 'away_fatigue_score', 'REAL')
    _add_column_if_missing(c, 'matches', 'fatigue_advantage', 'TEXT')
    _add_column_if_missing(c, 'predictions', 'adj_prob_home', 'REAL')
    _add_column_if_missing(c, 'predictions', 'adj_prob_draw', 'REAL')
    _add_column_if_missing(c, 'predictions', 'adj_prob_away', 'REAL')
    _add_column_if_missing(c, 'predictions', 'adjustment_note', 'TEXT')
    _add_column_if_missing(c, 'predictions', 'model_status', "TEXT DEFAULT 'UNKNOWN'")
    _add_column_if_missing(c, 'predictions', 'model_league', 'TEXT')
    _add_column_if_missing(c, 'predictions', 'training_matches', 'INTEGER DEFAULT 0')
    _add_column_if_missing(c, 'predictions', 'home_training_matches', 'INTEGER DEFAULT 0')
    _add_column_if_missing(c, 'predictions', 'away_training_matches', 'INTEGER DEFAULT 0')
    _add_column_if_missing(c, 'picks', 'range_code', "TEXT DEFAULT 'D'")
    _add_column_if_missing(c, 'picks', 'reasoning', 'TEXT')
    _add_column_if_missing(c, 'picks', 'risk_note', 'TEXT')
    _add_column_if_missing(c, 'picks', 'payout', 'REAL DEFAULT 0')
    _add_column_if_missing(c, 'picks', 'settled_at', 'TIMESTAMP')
    _add_column_if_missing(c, 'bankroll', 'range_code', "TEXT DEFAULT 'D'")
    _add_column_if_missing(c, 'team_news', 'return_date', 'TEXT')
    _add_column_if_missing(c, 'prediction_adjustment_layers', 'evidence_state', "TEXT DEFAULT 'UNKNOWN'")

    # Repeated pipeline runs should refresh the prediction for a fixture, not
    # accumulate duplicate rows that later multiply market candidates.
    c.execute('''
        DELETE FROM predictions
        WHERE id NOT IN (
            SELECT MAX(id)
            FROM predictions
            GROUP BY match_id
        )
    ''')
    c.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS idx_predictions_match_id
        ON predictions(match_id)
    ''')
    
    conn.commit()
    conn.close()

if __name__ == '__main__':
    init_db()
    print("Database initialized.")
