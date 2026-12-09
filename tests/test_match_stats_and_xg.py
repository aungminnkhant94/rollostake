"""Tests for Football-Data match_stats ingestion, de-vigging, fee math, shot-xG, and Model V2."""

from __future__ import annotations

import math
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from analysis.shadow_validation import (
    EnrichedMatchResult,
    ModelV2DixonColes,
    ShadowDixonColesModel,
    anchor_prediction_with_open,
    evaluate_opening_bet_simulation,
    sharp_market_probs,
)
from models.core import init_db
from models.xg_proxy import DEFAULT_HOME_COEFFS, ShotXGModel
from scrapers.football_data import FootballDataLoader, parse_csv_content
from utils.market_math import (
    all_in_breakeven_prob,
    anchor_probability,
    binary_clv,
    devig_multiplicative,
    devig_power,
    net_ev_fraction,
    polymarket_taker_fee_per_share,
)
from utils.match_history import reconcile_history


SAMPLE_FD_CSV = (
    "\ufeffDiv,Date,Time,HomeTeam,AwayTeam,FTHG,FTAG,FTR,HS,AS,HST,AST,HC,AC,HR,AR,"
    "B365H,B365D,B365A,PSH,PSD,PSA,PSCH,PSCD,PSCA,P>2.5,P<2.5,PC>2.5,PC<2.5,"
    "AHCh,PCAHH,PCAHA,BFECH,BFECD,BFECA,BFEC>2.5,BFEC<2.5,AvgCH,AvgCD,AvgCA,AvgC>2.5,AvgC<2.5\n"
    "E0,15/08/2025,20:00,Liverpool,Bournemouth,4,2,H,19,10,10,3,6,7,0,1,"
    "1.30,6.00,8.50,1.28,6.56,9.07,1.29,6.55,9.75,1.37,3.26,1.41,2.95,"
    "-1.75,2.07,1.85,1.32,6.80,10.00,1.41,3.40,1.29,6.02,8.68,1.36,3.05\n"
    "E0,16/08/2025,12:30,Aston Villa,Newcastle,0,0,D,,,,,,,,,"
    "2.25,3.50,2.90,,,,,,,,,,,bad,,,,,,,,,,\n"
)


class FootballDataStatsIngestionTests(unittest.TestCase):
    def test_parse_csv_extracts_shots_cards_and_sharp_odds_and_handles_sparse_rows(self):
        matches = parse_csv_content(SAMPLE_FD_CSV, league="EPL", season="2526")
        self.assertEqual(len(matches), 2)

        first = matches[0]
        self.assertEqual(first["home_team"], "Liverpool")
        self.assertEqual(first["away_team"], "Bournemouth")
        self.assertEqual(first["date"], "2025-08-15")
        stats = first["stats"]
        self.assertEqual(stats["home_shots"], 19)
        self.assertEqual(stats["away_shots"], 10)
        self.assertEqual(stats["home_sot"], 10)
        self.assertEqual(stats["away_sot"], 3)
        self.assertEqual(stats["home_corners"], 6)
        self.assertEqual(stats["away_red"], 1)
        self.assertAlmostEqual(stats["pinnacle_open_home"], 1.28)
        self.assertAlmostEqual(stats["pinnacle_close_home"], 1.29)
        self.assertAlmostEqual(stats["pinnacle_close_over25"], 1.41)
        self.assertAlmostEqual(stats["pinnacle_close_under25"], 2.95)
        self.assertAlmostEqual(stats["pinnacle_ah_line"], -1.75)
        self.assertAlmostEqual(stats["betfair_close_over25"], 1.41)
        self.assertAlmostEqual(stats["avg_close_under25"], 3.05)

        second = matches[1]
        self.assertNotIn("stats", second)
        self.assertAlmostEqual(second["odds_home"], 2.25)

    def test_save_to_db_persists_match_stats_and_coalesces_sparse_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.db"
            init_db(db)
            loader = FootballDataLoader()
            matches = parse_csv_content(SAMPLE_FD_CSV, league="EPL", season="2526")
            loader.save_to_db(matches, db_path=db)

            # Upserting a sparse update must not erase previously stored shot/odds columns.
            sparse_update = [{
                "match_id": matches[0]["match_id"],
                "home_team": "Liverpool",
                "away_team": "Bournemouth",
                "home_goals": 4,
                "away_goals": 2,
                "date": "2025-08-15",
                "league": "EPL",
                "season": "2526",
                "stats": {"home_corners": 8},
            }]
            loader.save_to_db(sparse_update, db_path=db)

            with closing(sqlite3.connect(db)) as conn:
                conn.row_factory = sqlite3.Row
                row = conn.execute(
                    "SELECT * FROM match_stats WHERE match_id = ?", (matches[0]["match_id"],)
                ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["home_shots"], 19)
            self.assertEqual(row["home_corners"], 8)
            self.assertAlmostEqual(row["pinnacle_close_over25"], 1.41)

    def test_reconcile_history_preserves_football_data_stats_on_espn_winner(self):
        espn_row = {
            "match_id": "espn_eng_1_12345",
            "home_team": "Liverpool",
            "away_team": "Bournemouth",
            "league": "EPL",
            "kickoff": "2025-08-15T19:00:00Z",
            "home_goals": 4,
            "away_goals": 2,
            "home_sot": None,
            "pinnacle_close_over25": None,
        }
        fd_row = {
            "match_id": "Liverpool_vs_Bournemouth_2025-08-15",
            "home_team": "Liverpool",
            "away_team": "Bournemouth",
            "league": "EPL",
            "kickoff": "2025-08-15",
            "home_goals": 4,
            "away_goals": 2,
            "home_sot": 10,
            "pinnacle_close_over25": 1.41,
        }
        for order in ([espn_row, fd_row], [fd_row, espn_row]):
            reconciled = reconcile_history(order)
            self.assertEqual(len(reconciled), 1)
            self.assertEqual(reconciled[0]["match_id"], "espn_eng_1_12345")
            self.assertEqual(reconciled[0]["home_sot"], 10)
            self.assertAlmostEqual(reconciled[0]["pinnacle_close_over25"], 1.41)


class MarketMathTests(unittest.TestCase):
    def test_devig_power_and_multiplicative_invariants(self):
        odds = (1.29, 6.55, 9.75)
        mult = devig_multiplicative(odds)
        power = devig_power(odds)
        self.assertIsNotNone(mult)
        self.assertIsNotNone(power)
        self.assertAlmostEqual(sum(mult), 1.0, places=10)
        self.assertAlmostEqual(sum(power), 1.0, places=10)
        # Power method removes more vig from the longshot, leaving the heavy favourite higher than multiplicative.
        self.assertGreater(power[0], mult[0])
        self.assertLess(power[2], mult[2])
        self.assertIsNone(devig_power((1.0, 2.0)))
        self.assertIsNone(devig_power((float("nan"), 2.0)))
        self.assertIsNone(devig_power((True, 2.0)))

    def test_polymarket_fee_breakeven_net_ev_and_clv(self):
        # At p=0.50 (odds 2.0) and r=0.05, taker fee is 0.05 * 0.5 * 0.5 = 0.0125/share.
        self.assertAlmostEqual(polymarket_taker_fee_per_share(0.50, 0.05), 0.0125, places=8)
        self.assertAlmostEqual(all_in_breakeven_prob(2.0, 0.05), 0.5125, places=8)
        self.assertAlmostEqual(net_ev_fraction(0.5125, 2.0, 0.05), 0.0, places=8)
        self.assertGreater(net_ev_fraction(0.56, 2.0, 0.05), 0.0)
        self.assertLess(net_ev_fraction(0.505, 2.0, 0.05), 0.0)
        self.assertAlmostEqual(binary_clv(2.0, 0.58), 0.08, places=8)
        self.assertAlmostEqual(binary_clv(2.0, 0.44), -0.06, places=8)

    def test_anchor_probability_linear_and_log_odds(self):
        self.assertAlmostEqual(anchor_probability(0.70, 0.50, 0.5, mode="linear"), 0.60, places=8)
        lo = anchor_probability(0.70, 0.50, 0.5, mode="log_odds")
        self.assertTrue(0.50 < lo < 0.70)
        self.assertAlmostEqual(anchor_probability(0.60, 0.60, 0.5, mode="log_odds"), 0.60, places=8)


class ShotXGAndModelV2Tests(unittest.TestCase):
    def _synthetic_matches(self, n: int = 80):
        teams = ["Alpha", "Beta", "Gamma", "Delta", "Epsilon", "Zeta"]
        base = datetime(2025, 9, 1, 15, tzinfo=timezone.utc)
        out = []
        for i in range(n):
            h = teams[i % len(teams)]
            a = teams[(i * 2 + 1) % len(teams)]
            if h == a:
                a = teams[(i + 1) % len(teams)]
            h_sot = 3 + (i % 6)
            a_sot = 2 + ((i + 2) % 5)
            hg = 1 if h_sot < 6 else 2
            ag = 0 if a_sot < 4 else 1
            stats = {
                "home_shots": h_sot + 6,
                "away_shots": a_sot + 5,
                "home_sot": h_sot,
                "away_sot": a_sot,
                "home_corners": 5,
                "away_corners": 4,
                "home_red": 1 if i % 15 == 0 else 0,
                "away_red": 0,
                "pinnacle_open_home": 1.95,
                "pinnacle_open_draw": 3.60,
                "pinnacle_open_away": 4.10,
                "pinnacle_close_home": 1.85,
                "pinnacle_close_draw": 3.70,
                "pinnacle_close_away": 4.40,
                "pinnacle_open_over25": 1.90,
                "pinnacle_open_under25": 2.00,
                "pinnacle_close_over25": 1.80,
                "pinnacle_close_under25": 2.12,
            }
            out.append(EnrichedMatchResult(
                h, a, hg, ag, (base + timedelta(days=i)).isoformat(), "EPL", stats=stats
            ))
        return out

    def test_shot_xg_prior_fallback_fit_and_red_card_downweighting(self):
        small = ShotXGModel().fit(self._synthetic_matches(10))
        self.assertTrue((small.home_coeffs == DEFAULT_HOME_COEFFS).all())

        matches = self._synthetic_matches(60)
        fitted = ShotXGModel().fit(matches)
        self.assertEqual(fitted.fitted_matches, 60)
        self.assertTrue((fitted.home_coeffs >= 0).all())
        self.assertTrue((fitted.away_coeffs >= 0).all())
        # Mean conservation invariant: training-fold shot_xg must match mean actual goals (no lambda inflation).
        pred_h = sum(fitted.predict_match_xg(m)[0] for m in matches) / len(matches)
        pred_a = sum(fitted.predict_match_xg(m)[1] for m in matches) / len(matches)
        act_h = sum(m.home_goals for m in matches) / len(matches)
        act_a = sum(m.away_goals for m in matches) / len(matches)
        self.assertAlmostEqual(pred_h, act_h, places=2)
        self.assertAlmostEqual(pred_a, act_a, places=2)
        xg_h, xg_a = fitted.predict_match_xg(matches[0])
        self.assertTrue(0.05 <= xg_h <= 6.0 and 0.05 <= xg_a <= 6.0)

        # Match 0 has 1 red card -> weight multiplier 0.65; match 1 has 0 red cards -> 1.0.
        _, _, w0 = fitted.training_target(matches[0], xg_weight=0.5, red_card_weight=0.65)
        _, _, w1 = fitted.training_target(matches[1], xg_weight=0.5, red_card_weight=0.65)
        self.assertAlmostEqual(w0, 0.65)
        self.assertAlmostEqual(w1, 1.0)

        # Missing stats falls back cleanly to actual goals.
        no_stats = EnrichedMatchResult("Alpha", "Beta", 3, 1, "2025-09-01T15:00:00Z", "EPL", stats=None)
        th, ta, wm = fitted.training_target(no_stats, xg_weight=0.5, red_card_weight=0.65)
        self.assertEqual((th, ta, wm), (3.0, 1.0, 1.0))

    def test_model_v2_matches_shadow_baseline_when_disabled_and_converges_with_xg(self):
        matches = self._synthetic_matches(80)
        cutoff = datetime(2026, 2, 1, tzinfo=timezone.utc)

        base = ShadowDixonColesModel(cutoff).fit(matches)
        v2_parity = ModelV2DixonColes(
            cutoff, half_life_days=0.0, ridge=0.0, xg_weight=0.0, red_card_weight=1.0, history_limit=200
        ).fit(matches)
        pb = base.predict("Alpha", "Beta")
        pv = v2_parity.predict("Alpha", "Beta")
        # Vectorized ShadowDixonColesModel.predict() must match production DixonColesModel.predict() exactly.
        from models.dixon_coles import DixonColesModel
        pb_prod = DixonColesModel.predict(base, "Alpha", "Beta")
        self.assertEqual(pb, pb_prod)
        for key in ("lambda_h", "lambda_a", "prob_home_win", "prob_over_2_5"):
            self.assertAlmostEqual(pb[key], pv[key], places=3)

        v2 = ModelV2DixonColes(cutoff, half_life_days=180.0, ridge=2.0, xg_weight=0.5, red_card_weight=0.65).fit(matches)
        self.assertTrue(v2.fit_success)
        pred = v2.predict("Alpha", "Beta")
        self.assertAlmostEqual(pred["prob_home_win"] + pred["prob_draw"] + pred["prob_away_win"], 1.0, places=2)

        # Leak guard: match finishing after cutoff must be rejected.
        future_match = EnrichedMatchResult("Alpha", "Beta", 1, 0, (cutoff - timedelta(minutes=30)).isoformat(), "EPL")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            ModelV2DixonColes(cutoff).fit(matches + [future_match])

        # Analytical gradient matches numerical finite differences.
        import numpy as np
        from scipy.optimize import check_grad
        n_teams = len(v2.params["team_index"])
        probe = np.linspace(0.7, 1.3, 2 * n_teams + 1)
        err = check_grad(
            lambda p: v2._v2_loss_and_grad(p, n_teams)[0],
            lambda p: v2._v2_loss_and_grad(p, n_teams)[1],
            probe,
        )
        self.assertLess(err, 1e-4)

    def test_sharp_anchor_and_opening_bet_simulation(self):
        matches = self._synthetic_matches(5)
        sharp = sharp_market_probs(matches[0].stats)
        self.assertIn("pinnacle_open", sharp)
        self.assertIn("pinnacle_close", sharp)
        pred = {"prob_home_win": 0.70, "prob_draw": 0.18, "prob_away_win": 0.12, "prob_over_2_5": 0.68, "prob_under_2_5": 0.32}
        anchored = anchor_prediction_with_open(pred, sharp, model_weight=0.5)
        self.assertIsNotNone(anchored)
        self.assertAlmostEqual(anchored["prob_home_win"] + anchored["prob_draw"] + anchored["prob_away_win"], 1.0, places=6)

        rec = [{
            "final_score": [2, 1],
            "predictions": {"v2": pred},
            "sharp": sharp,
        }]
        sim = evaluate_opening_bet_simulation(rec, "v2", min_edge=0.05, markets=("OU25",))
        self.assertEqual(sim["bets"], 1)
        self.assertEqual(sim["wins"], 1)
        self.assertGreater(sim["mean_clv"], 0.0)
        self.assertLess(sim["net_pnl_after_pm_fee"], sim["gross_pnl"])


if __name__ == "__main__":
    unittest.main()
