import unittest
from datetime import datetime, timezone

from main import _league_training_matches, _prediction_window


class ModelTrainingScopeTests(unittest.TestCase):
    def test_training_keeps_only_the_requested_league(self):
        historical = [
            {
                "home_team": "Promoted A",
                "away_team": "Promoted B",
                "home_goals": 1,
                "away_goals": 0,
                "date": "2026-04-01",
                "league": "Championship",
            },
            {
                "home_team": "Promoted A",
                "away_team": "Established C",
                "home_goals": 1,
                "away_goals": 1,
                "date": "2026-08-20",
                "league": "EPL",
            },
            {
                "home_team": "Promoted B",
                "away_team": "Established C",
                "home_goals": 2,
                "away_goals": 1,
                "date": "2026-09-01",
                "league": "EPL",
            },
        ]

        matches = _league_training_matches(
            historical,
            {"Promoted A", "Promoted B", "Established C"},
            "EPL",
        )

        self.assertEqual(len(matches), 2)
        self.assertTrue(all(match.league == "EPL" for match in matches))

    def test_prediction_window_excludes_started_and_distant_scheduled_rows(self):
        now = datetime(2026, 9, 18, 11, 0, tzinfo=timezone.utc)
        upcoming = [
            {"match_id": "started", "kickoff": "2026-09-18T10:59:00+00:00"},
            {"match_id": "this-week", "kickoff": "2026-09-24T15:00:00+00:00"},
            {"match_id": "later", "kickoff": "2026-09-26T12:00:00+00:00"},
        ]

        scoped = _prediction_window(upcoming, 7, now_utc=now)

        self.assertEqual([match["match_id"] for match in scoped], ["this-week"])


if __name__ == "__main__":
    unittest.main()
