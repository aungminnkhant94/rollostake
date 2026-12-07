import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import analysis.adjustment_layers as adjustment_module
from analysis.adjustment_layers import AdjustmentLayerEngine
from scrapers.browser_news_scraper import TeamNewsDB, BetinfScraper
from scripts import update_historical
from utils.team_normalizer import normalize_team_name


class TeamNewsRefreshTests(unittest.TestCase):
    def test_current_betinf_heading_and_table_without_explicit_tbody(self):
        document = '<h3 id="Inter">Inter</h3><table><tr><td>4.9</td><td>Player One <span>(F)</span></td><td>2</td><td>0-0</td><td>Knee</td><td>?</td></tr></table><h3>General news</h3>'
        rows = BetinfScraper.parse_html(document)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['team'],rows[0]['player'],rows[0]['status']), ('Inter Milan','Player One','doubtful'))
        self.assertIn('forward',rows[0]['reason'])

    def test_betinf_uses_public_page_when_browser_is_unavailable(self):
        document = '<h3 id="Inter">Inter</h3><table><tr><td>4.9</td><td>Player One <span>(F)</span></td><td>2</td><td>0-0</td><td>Knee</td><td>?</td></tr></table>'
        scraper = BetinfScraper(leagues=['SerieA'])
        with patch.object(scraper, '_navigate', return_value=False), patch.object(
            scraper, '_fetch_http', return_value=document
        ):
            rows = scraper.fetch()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['team'], 'Inter Milan')

    def test_replace_current_does_not_accumulate_old_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "news.db"
            db = TeamNewsDB(db_path)
            db.save(
                [{"team": "Old Team", "player": "Old Player", "status": "injured"}]
            )
            db.save(
                [{"team": "New Team", "player": "New Player", "status": "injured"}],
                replace_current=True,
            )
            conn = sqlite3.connect(db_path)
            rows = conn.execute("SELECT team, player FROM team_news").fetchall()
            conn.close()
            self.assertEqual(rows, [("New Team", "New Player")])

    def test_zero_row_team_coverage_is_persisted_and_accepted_as_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "news.db"
            db = TeamNewsDB(db_path)
            db.save(
                [],
                replace_current=True,
                coverage=[{
                    "team": "Lyon",
                    "league": "L1",
                    "source": "betinf",
                    "observed_at": "2026-09-18T02:57:00+00:00",
                }],
            )
            conn = sqlite3.connect(db_path)
            rows = conn.execute(
                "SELECT team, league, source FROM team_news_coverage"
            ).fetchall()
            conn.close()
            self.assertEqual(rows, [("Lyon", "L1", "betinf")])

            engine = AdjustmentLayerEngine({"adjustment_layers": {}})
            with patch.object(adjustment_module, "DB_PATH", db_path):
                self.assertTrue(
                    engine._team_news_feed_fresh(
                        "2026-09-20 02:45", team="Lyon"
                    )
                )

    def test_history_scope_includes_current_season_and_feeder_divisions(self):
        seasons, leagues = update_historical.resolve_scope(
            {"historical_seasons": ["2526"], "leagues": ["EPL", "L1"]},
            reference_date=datetime(2026, 9, 18),
        )
        self.assertEqual(seasons, ["2526", "2627"])
        self.assertEqual(
            leagues,
            [
                "EPL",
                "L1",
                "Championship",
                "Ligue2",
            ],
        )

    def test_promoted_team_aliases_match_feeder_division_history(self):
        self.assertEqual(normalize_team_name("Paderborn"), "SC Paderborn 07")
        self.assertEqual(normalize_team_name("Elversberg"), "SV Elversberg")
        self.assertEqual(normalize_team_name("Santander"), "Racing Santander")


if __name__ == "__main__":
    unittest.main()
