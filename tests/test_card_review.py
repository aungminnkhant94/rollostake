import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from analysis.edge_calculator import EdgeCalculator, Pick
from dashboard.generator import DashboardGenerator
from scripts.rebuild_card import _evidence_blockers, draft_card, rebuild_card, _fresh_timestamp


class CardReviewTests(unittest.TestCase):
    def test_reviewed_draft_limits_under_25_across_weekly_refreshes(self):
        now = datetime(2026, 11, 29, 17, tzinfo=timezone.utc)  # Monday 01:00 Macau
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'card.db'
            with sqlite3.connect(db) as conn:
                conn.executescript('''
                    CREATE TABLE picks(match_id, range_code, market, selection, status, created_at);
                    CREATE TABLE parley_slips(id, status);
                    CREATE TABLE parley_legs(slip_id, match_id);
                    INSERT INTO picks VALUES
                        ('already-open', NULL, 'OU', 'under 2.50', 'pending', '2026-11-22 15:59:59'),
                        ('this-week', 'D', 'OU', 'Under 2.5', 'settled', '2026-11-29 16:00:00'),
                        ('previous-week', 'D', 'OU', 'Under 2.5', 'settled', '2026-11-29T15:59:59Z'),
                        ('void', 'D', 'OU', 'Under 2.5', 'void', '2026-11-29 16:01:00');
                ''')
            conn.close()

            def pick(match_id, edge, selection='Under 2.5', market='OU', band='D'):
                return Pick(match_id, 'Home', 'Away', 'EPL', '2026-12-02 22:00',
                            selection, market, .60, .50, edge, 2, stake=10, range_code=band)

            candidates = [pick('already-open', 30), pick('early', 12), pick('best-edge', 20),
                          pick('wide-line', 16, 'Under 3.5'),
                          pick('team-total', 15, 'Home U2.5', market='TT'),
                          pick('high-risk', 15, band='C')]
            calc = SimpleNamespace(
                generate_range_picks=MagicMock(return_value=candidates),
                range_configs={code: SimpleNamespace(max_picks=10) for code in ('C', 'D')},
                bookmaker='polymarket', context_blocks=[], production_blocks=[],
            )
            original = db.read_bytes()
            with patch('scripts.rebuild_card.DB_PATH', db), \
                 patch('scripts.rebuild_card.datetime', wraps=datetime) as clock, \
                 patch('scripts.rebuild_card.EdgeCalculator', return_value=calc), \
                 patch('scripts.rebuild_card._evidence_blockers', return_value=[]), \
                 patch.object(DashboardGenerator, 'preview_parley_slips', return_value=[]) as parley:
                clock.now.return_value = now
                draft, picks, _ = draft_card(league='EPL')

            self.assertEqual([p.match_id for p in picks], ['best-edge', 'wide-line', 'team-total', 'high-risk'])
            self.assertEqual(draft['overlap_removed'], ['already-open'])
            self.assertEqual(draft['concentration_removed'], ['early'])
            self.assertEqual([p.match_id for p in parley.call_args.kwargs['singles']],
                             ['early', 'best-edge', 'wide-line', 'team-total', 'high-risk'])
            self.assertEqual(db.read_bytes(), original)

    def test_pending_records_are_never_superseded_by_a_refresh(self):
        conn = sqlite3.connect(':memory:')
        conn.executescript('CREATE TABLE matches(match_id TEXT,kickoff TEXT); CREATE TABLE picks(id INTEGER,match_id TEXT,status TEXT);')
        now = datetime.now(timezone.utc)
        fixtures = [('future', (now + timedelta(days=1)).isoformat()),
                    ('past', (now - timedelta(days=1)).isoformat()), ('unknown', None)]
        conn.executemany('INSERT INTO matches VALUES (?,?)', fixtures)
        conn.executemany('INSERT INTO picks VALUES (?,?,?)', [(1,'future','pending'), (2,'past','pending'), (3,'unknown','pending'), (4,'future','settled')])
        self.assertTrue(EdgeCalculator._has_pending_pick_for_match(conn.cursor(), 'future'))
        self.assertEqual(conn.execute('SELECT id,status FROM picks ORDER BY id').fetchall(),
                         [(1,'pending'), (2,'pending'), (3,'pending'), (4,'settled')])
        conn.close()

    def test_publishing_requires_exact_unblocked_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'draft.json'
            draft = {'input_fingerprint': 'old', 'blockers': []}
            path.write_text(json.dumps(draft))
            with patch('scripts.rebuild_card.draft_card', return_value=({'input_fingerprint':'new','blockers':[]}, [], None)):
                with self.assertRaisesRegex(ValueError, 'no longer matches'):
                    rebuild_card(reviewed=path)
            draft['blockers'] = ['stale odds']
            path.write_text(json.dumps(draft))
            with patch('scripts.rebuild_card.draft_card', return_value=(draft, [], None)):
                with self.assertRaisesRegex(ValueError, 'Publication blocked'):
                    rebuild_card(reviewed=path)
        with self.assertRaisesRegex(ValueError, 'preview'):
            rebuild_card()

    def test_timestamp_gate_rejects_stale_unknown_and_future_data(self):
        now = datetime.now(timezone.utc)
        self.assertTrue(_fresh_timestamp((now - timedelta(hours=2)).isoformat(), now))
        for value in (None, 'invalid', (now-timedelta(hours=7)).isoformat(), (now+timedelta(hours=1)).isoformat()):
            self.assertFalse(_fresh_timestamp(value, now))

    def test_publication_blocks_logically_incoherent_team_total(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "card.db"
            now = datetime.now(timezone.utc)
            fresh = now.isoformat()
            kickoff = (now + timedelta(days=1)).isoformat()
            conn = sqlite3.connect(db)
            try:
                conn.executescript(
                    "CREATE TABLE predictions(match_id TEXT, calculated_at TEXT);"
                    "CREATE TABLE matches(match_id TEXT, league TEXT);"
                    "CREATE TABLE odds(match_id TEXT, bookmaker TEXT, market TEXT, selection TEXT, odds REAL, scraped_at TEXT);"
                )
                conn.execute("INSERT INTO predictions VALUES (?,?)", ("match-1", fresh))
                conn.execute("INSERT INTO matches VALUES (?,?)", ("match-1", "LaLiga"))
                conn.executemany(
                    "INSERT INTO odds VALUES (?,?,?,?,?,?)",
                    [
                        ("match-1", "polymarket", "TT", "Villarreal O0.5", 1 / 0.545, fresh),
                        ("match-1", "polymarket", "TT", "Villarreal U0.5", 1 / 0.455, fresh),
                        ("match-1", "polymarket", "TT", "Betis O0.5", 1 / 0.705, fresh),
                        ("match-1", "polymarket", "BTTS", "BTTS Yes", 1 / 0.63, fresh),
                    ],
                )
                conn.commit()
            finally:
                conn.close()
            pick = {
                "match_id": "match-1",
                "home_team": "Villarreal",
                "away_team": "Betis",
                "kickoff": kickoff,
                "market": "TT",
                "selection": "Villarreal O0.5",
                "odds": 1 / 0.545,
            }
            with patch("scripts.rebuild_card.DB_PATH", db):
                blockers = _evidence_blockers([pick], "polymarket")

        self.assertTrue(any("logically inconsistent" in blocker for blocker in blockers))

    def test_dashboard_keeps_placed_odds_when_market_price_changes(self):
        from contextlib import closing
        from models.core import init_db

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.db"
            with patch("models.core.DB_PATH", db):
                init_db()
            gen = DashboardGenerator(initialize=False)
            gen.display_tz = timezone(timedelta(hours=8))
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("""INSERT INTO matches (match_id, home_team, away_team, league, kickoff, status)
                                VALUES ('fixture', 'Home', 'Away', 'EPL', '2026-12-07 01:00', 'scheduled')""")
                conn.execute("""INSERT INTO picks
                                (match_id,market,selection,odds,stake,edge_pct,model_prob,book_prob,range_code,created_at)
                                VALUES ('fixture','OU','Under 2.5',2.439,10,19.6,.574,.41,'D','2026-12-04 04:34:32')""")

            with patch("dashboard.generator.DB_PATH", db):
                before = gen._render_pick("D", gen.get_picks()[0], 1)
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("""INSERT INTO odds (match_id,bookmaker,market,selection,odds,scraped_at)
                                    VALUES ('fixture','polymarket','OU','Under 2.5',2.381,'2026-12-06 13:00:00')""")
                after = gen._render_pick("D", gen.get_picks()[0], 1)

            self.assertEqual(before, after)
            self.assertIn("@2.4390</strong><span>Placed odds", after)
            self.assertIn("Placed Dec 04, 12:34 Macau", after)
            self.assertIn("Edge at entry", after)
            self.assertNotIn("STALE ODDS/EDGE", after)
            self.assertNotIn("CURRENT ASK", after)

    def test_dashboard_omits_unknown_placement_time(self):
        gen = DashboardGenerator.__new__(DashboardGenerator)
        self.assertEqual(gen._placement_label(None), "")

    def test_parleys_preserve_pending_exposure_and_do_not_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'card.db'
            with sqlite3.connect(db) as conn:
                conn.executescript("CREATE TABLE parley_slips(id INTEGER,label TEXT,status TEXT,pnl REAL,stake REAL); CREATE TABLE parley_legs(slip_id INTEGER,match_id TEXT); CREATE TABLE picks(match_id TEXT,status TEXT); CREATE TABLE matches(match_id TEXT,kickoff TEXT); INSERT INTO parley_slips VALUES(1,'Prior repair','pending',NULL,5); INSERT INTO parley_legs VALUES(1,'existing'); INSERT INTO picks VALUES('single','pending');")
            conn.close()
            gen = DashboardGenerator.__new__(DashboardGenerator)
            gen.settings = {'bankroll':100, 'flat_stake':10}
            candidates = [{'match_id':match,'odds':1.5,'model_prob':0.8,'kickoff':'2099-01-01 20:00'}
                          for match in ['existing','single','a','b','c','d','e','f']]
            proposed = [type('Pick', (), {'match_id': 'a'})()]
            with patch('dashboard.generator.DB_PATH', db), patch.object(gen, '_parley_candidates', return_value=candidates):
                slips = gen.preview_parley_slips(singles=proposed)
            ids = [leg['match_id'] for slip in slips for leg in slip['legs']]
            self.assertEqual(len(slips), 2)
            self.assertEqual(len(ids), len(set(ids)))
            self.assertNotIn('existing', ids)
            self.assertNotIn('single', ids)
            self.assertNotIn('a', ids)

    def test_parleys_do_not_duplicate_a_pending_slip_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'card.db'
            with sqlite3.connect(db) as conn:
                conn.executescript("CREATE TABLE parley_slips(id INTEGER,label TEXT,status TEXT,pnl REAL,stake REAL); CREATE TABLE parley_legs(slip_id INTEGER,match_id TEXT); CREATE TABLE picks(match_id TEXT,status TEXT); INSERT INTO parley_slips VALUES(1,'Conservative 2-leg','pending',NULL,5);")
            conn.close()
            gen = DashboardGenerator.__new__(DashboardGenerator)
            gen.settings = {'bankroll': 100, 'flat_stake': 10}
            candidates = [
                {'match_id': match, 'odds': 1.5, 'model_prob': 0.8, 'kickoff': '2099-01-01 20:00'}
                for match in ['a', 'b', 'c', 'd']
            ]
            with patch('dashboard.generator.DB_PATH', db), patch.object(gen, '_parley_candidates', return_value=candidates):
                slips = gen.preview_parley_slips()

            self.assertEqual([slip['label'] for slip in slips], ['Balanced 3-leg'])

    def test_parley_candidates_reject_skip_quality(self):
        gen = DashboardGenerator.__new__(DashboardGenerator)
        gen.settings = {
            'bankroll': 100,
            'use_ranges': True,
            'staking_mode': 'flat',
            'flat_stake': 10,
            'default_bookmaker': 'polymarket',
            'context_gate': {},
        }
        gen.range_configs = {}
        common = dict(
            home_team='Home', away_team='Away', league='EPL',
            kickoff='2099-01-01 20:00', selection='Away AH +1.5', market='AH',
            model_prob=0.8, book_prob=0.7, edge_pct=8.0, odds=1.4,
            stake=10, reasoning='', risk_note='', missing_context=(),
        )
        skip = SimpleNamespace(match_id='skip', quality='SKIP', **common)
        keep = SimpleNamespace(match_id='keep', quality='KEEP', **common)
        calc = MagicMock()
        calc.context_gate_enabled = True
        calc.generate_picks.return_value = [skip, keep]
        calc._apply_settled_reliability.side_effect = lambda pick, *_: pick
        calc._is_hard_loss_trap.return_value = False
        calc._historical_pick_score.return_value = 1.0
        calc._learned_performance_adjustments.return_value = {}
        calc._loss_trap_segments.return_value = {}
        calc._settled_market_reliability.return_value = {}
        with patch('dashboard.generator.EdgeCalculator', return_value=calc):
            candidates = gen._parley_candidates()
        self.assertEqual([candidate['match_id'] for candidate in candidates], ['keep'])


if __name__ == '__main__':
    unittest.main()
