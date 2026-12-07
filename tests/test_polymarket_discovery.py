import unittest

from scripts.scrape_polymarket_full import (
    _is_parent_match_slug,
    convert_all_markets,
    event_match_metadata,
)
from utils.team_normalizer import normalize_team_name


class PolymarketDiscoveryTests(unittest.TestCase):
    def test_parent_match_slug_ends_at_date(self):
        self.assertTrue(_is_parent_match_slug("epl-ips-liv-2026-09-04"))

    def test_child_market_events_are_not_matches(self):
        self.assertFalse(_is_parent_match_slug("epl-ips-liv-2026-09-04-more-markets"))
        self.assertFalse(_is_parent_match_slug("epl-ips-liv-2026-09-04-second-half-result"))
        self.assertFalse(_is_parent_match_slug("epl-ips-liv-2026-09-04-player-props"))

    def test_gamma_end_date_is_used_as_kickoff(self):
        meta = event_match_metadata(
            {
                "title": "Toulouse FC vs. Lille OSC",
                "startDate": "2026-08-21T04:00:13Z",
                "endDate": "2026-09-03T18:45:00Z",
            }
        )
        self.assertEqual(meta["home_team"], "Toulouse FC")
        self.assertEqual(meta["away_team"], "Lille OSC")
        self.assertEqual(meta["kickoff"], "2026-09-03T18:45:00Z")

    def test_current_polymarket_team_aliases_resolve(self):
        expected = {
            "Frosinone Calcio": "Frosinone",
            "ES Troyes AC": "Troyes",
            "SV 07 Elversberg": "SV Elversberg",
            "Real Racing Club": "Racing Santander",
            "AC Monza": "Monza",
        }
        self.assertEqual(
            {name: normalize_team_name(name) for name in expected},
            expected,
        )

    def test_imported_odds_use_executable_top_of_book_not_midpoint(self):
        rows, validation = convert_all_markets(
            "match-1",
            [
                {
                    "sportsMarketType": "soccer_team_totals",
                    "groupItemTitle": "Villarreal CF O/U 0.5",
                    "outcomes": ["Over", "Under"],
                    "outcomePrices": ["0.545", "0.455"],
                    "bestBid": 0.54,
                    "bestAsk": 0.56,
                }
            ],
        )

        prices = {row["selection"]: row["odds"] for row in rows}
        self.assertEqual(prices["Villarreal O0.5"], 1.7857)
        self.assertEqual(prices["Villarreal U0.5"], 2.1739)
        self.assertEqual(validation["bad_rows"], 0)

    def test_logically_incoherent_team_total_is_rejected(self):
        rows, validation = convert_all_markets(
            "match-1",
            [
                {
                    "sportsMarketType": "both_teams_to_score",
                    "groupItemTitle": "Both Teams to Score",
                    "outcomes": ["Yes", "No"],
                    "outcomePrices": ["0.630", "0.370"],
                    "bestBid": 0.62,
                    "bestAsk": 0.64,
                },
                {
                    "sportsMarketType": "soccer_team_totals",
                    "groupItemTitle": "Villarreal CF O/U 0.5",
                    "outcomes": ["Over", "Under"],
                    "outcomePrices": ["0.545", "0.455"],
                    "bestBid": 0.54,
                    "bestAsk": 0.56,
                },
                {
                    "sportsMarketType": "soccer_team_totals",
                    "groupItemTitle": "Real Betis Balompie O/U 0.5",
                    "outcomes": ["Over", "Under"],
                    "outcomePrices": ["0.705", "0.295"],
                    "bestBid": 0.70,
                    "bestAsk": 0.71,
                },
            ],
        )

        selections = {row["selection"] for row in rows}
        self.assertNotIn("Villarreal O0.5", selections)
        self.assertNotIn("Villarreal U0.5", selections)
        self.assertIn("Betis O0.5", selections)
        self.assertGreaterEqual(validation["bad_rows"], 2)

    def test_rejected_wide_book_does_not_discard_valid_markets(self):
        rows, validation = convert_all_markets(
            "match-1",
            [
                {
                    "sportsMarketType": "both_teams_to_score",
                    "groupItemTitle": "Both Teams to Score",
                    "outcomes": ["Yes", "No"],
                    "outcomePrices": ["0.50", "0.50"],
                    "bestBid": 0.49,
                    "bestAsk": 0.51,
                },
                {
                    "sportsMarketType": "soccer_team_totals",
                    "groupItemTitle": "Arsenal FC O/U 2.5",
                    "outcomes": ["Over", "Under"],
                    "outcomePrices": ["0.40", "0.60"],
                    "bestBid": 0.10,
                    "bestAsk": 0.70,
                },
            ],
        )

        selections = {row["selection"] for row in rows}
        self.assertEqual(selections, {"BTTS Yes", "BTTS No"})
        self.assertEqual(validation["bad_rows"], 2)

    def test_unpriced_unsupported_market_does_not_fail_official_validation(self):
        rows, validation = convert_all_markets(
            "match-1",
            [
                {
                    "sportsMarketType": "soccer_halftime_result",
                    "groupItemTitle": "Draw",
                    "outcomes": ["Yes", "No"],
                    "outcomePrices": ["0.40", "0.60"],
                }
            ],
        )

        self.assertEqual(rows, [])
        self.assertEqual(validation["unsupported_markets"], 1)
        self.assertEqual(validation["bad_rows"], 0)


if __name__ == "__main__":
    unittest.main()
