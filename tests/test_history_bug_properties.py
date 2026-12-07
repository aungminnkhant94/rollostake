"""Property tests mapping every historical bugfix commit and implicit invariant.

Each test class cites the git commit SHA(s) or audit counterexample it locks down.
Uses deterministic grids and fixed-seed permutations so failures are reproducible
with zero external dependencies beyond Python's standard library.
"""

import io
import math
import random
import sqlite3
import tempfile
import unicodedata
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from itertools import permutations, product
from pathlib import Path
from unittest.mock import patch

import main
from analysis.edge_calculator import EdgeCalculator
from analysis.paper_comparison import price_anchor
from dashboard.generator import DashboardGenerator
from models.core import init_db
from models.dixon_coles import DixonColesModel, MatchResult, training_sample
from scripts import import_match_results, void_pick
from utils.context_reviews import REVIEW_VALUES, context_review_issue
from utils.forecast_history import forecast_record_issue, utc_record_time
from utils.match_history import reconcile_history
from utils.match_resolver import format_kickoff_local, parse_kickoff_utc
from utils.odds_quality import COHERENCE_TOLERANCE, find_incoherent_selections
from utils.player_news import injury_news, news_role, reconcile_news
from utils.prediction_safety import (
    MIN_TEAM_TRAINING_MATCHES,
    MIN_TRAINING_MATCHES,
    prediction_issue,
    selection_issue,
    supported_line,
)
from utils.team_normalizer import TEAM_NAME_MAP, normalize_team_name


class TeamNormalizationProperties(unittest.TestCase):
    """Commits 1fd489e (team normalization) + Bayern/St Pauli/accented-key audit."""

    def test_normalization_is_idempotent_case_and_whitespace_invariant(self):
        samples = list(TEAM_NAME_MAP.keys()) + list(set(TEAM_NAME_MAP.values()))
        for raw in samples:
            once = normalize_team_name(raw)
            with self.subTest(raw=raw):
                self.assertEqual(normalize_team_name(once), once)
                self.assertEqual(normalize_team_name(f"  {raw.upper()}  "), once)
                self.assertEqual(normalize_team_name(f"\t{raw.lower()}\n"), once)

    def test_no_unreachable_accented_keys_in_team_map(self):
        # normalize_team_name strips combining marks before dict lookup.
        for key in TEAM_NAME_MAP:
            decomposed = unicodedata.normalize("NFKD", key)
            has_combining = any(unicodedata.combining(ch) for ch in decomposed)
            self.assertFalse(has_combining, f"Unreachable accented key in TEAM_NAME_MAP: {key!r}")

    def test_bundesliga_and_accented_aliases_collapse_to_canonical(self):
        expected = {
            "Bayern München": "Bayern Munich",
            "Bayern Munchen": "Bayern Munich",
            "FC Bayern München": "Bayern Munich",
            "FC St. Pauli": "St Pauli",
            "St. Pauli": "St Pauli",
            "Borussia Mönchengladbach": "M'gladbach",
            "Mönchengladbach": "M'gladbach",
            "Gladbach": "M'gladbach",
            "1. FC Köln": "FC Koln",
            "Deportivo Alavés": "Alaves",
            "Atlético Madrid": "Atletico Madrid",
            "Real Betis Balompié": "Betis",
            "Real Sociedad de Fútbol": "Sociedad",
            "Paris FC": "Paris FC",
            "Paris SG": "PSG",
            "Inter": "Inter Milan",
        }
        for raw, canonical in expected.items():
            with self.subTest(raw=raw):
                self.assertEqual(normalize_team_name(raw), canonical)


class DixonColesAndEdgeProperties(unittest.TestCase):
    """Commits 02014ad, 8257202 (BTTS includes 0-0), acf4bc6, cc199a1 + DC domain audit."""

    def test_score_probabilities_obey_kolmogorov_axioms_across_extreme_parameters(self):
        # Includes box-bound extremes where lambda > 1/|rho| previously yielded negative cells.
        for atk_h, def_a, atk_a, def_h, home_adv, rho in product(
            (0.1, 1.0, 2.2, 3.0),
            (0.2, 1.5, 3.0),
            (0.1, 1.2, 3.0),
            (0.2, 1.5, 3.0),
            (1.0, 1.35, 2.0),
            (-0.30, -0.13, 0.0),
        ):
            model = DixonColesModel(rho=rho)
            model.params = {
                "attack": [atk_h, atk_a],
                "defense": [def_h, def_a],
                "home_advantage": home_adv,
                "rho": rho,
                "team_index": {"Home": 0, "Away": 1},
            }
            model.fit_success = True
            model.training_matches = 20
            model.team_training_matches = {"Home": 10, "Away": 10}
            model.model_league = "EPL"
            pred = model.predict("Home", "Away")
            for key in (
                "prob_home_win", "prob_draw", "prob_away_win",
                "prob_over_1_5", "prob_over_2_5", "prob_under_2_5", "prob_btts_yes",
            ):
                self.assertGreaterEqual(pred[key], 0.0, (key, pred))
                self.assertLessEqual(pred[key], 1.0, (key, pred))
            self.assertAlmostEqual(
                pred["prob_home_win"] + pred["prob_draw"] + pred["prob_away_win"], 1.0, delta=0.004
            )
            self.assertAlmostEqual(pred["prob_over_2_5"] + pred["prob_under_2_5"], 1.0, delta=0.004)
            # Dominance: {H+A >= 3} subset {H+A >= 2} and {H>=1, A>=1} subset {H+A >= 2}
            self.assertLessEqual(pred["prob_over_2_5"], pred["prob_over_1_5"] + 0.002)
            self.assertLessEqual(pred["prob_btts_yes"], pred["prob_over_1_5"] + 0.002)

    def test_training_sample_selects_exact_newest_n_across_mixed_kickoff_formats(self):
        rng = random.Random(20261207)
        base = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        local = timezone(timedelta(hours=8))
        rows = []
        for idx in range(260):
            ts = base + timedelta(hours=idx * 6)
            fmt = ts.isoformat() if idx % 2 == 0 else ts.astimezone(local).strftime("%Y-%m-%d %H:%M")
            rows.append(MatchResult(f"H{idx}", f"A{idx}", 1, 0, fmt, "EPL"))
        shuffled = list(rows)
        rng.shuffle(shuffled)
        sampled = training_sample(shuffled, limit=200)
        self.assertEqual(len(sampled), 200)
        self.assertEqual({m.home_team for m in sampled}, {f"H{i}" for i in range(60, 260)})

    def test_league_training_matches_never_leak_other_leagues(self):
        hist = [
            {"home_team": "A", "away_team": "B", "home_goals": 2, "away_goals": 1, "date": "2026-01-01", "league": lg}
            for lg in ("EPL", "Championship", "UCL", "FA Cup", "LaLiga")
        ]
        scoped = main._league_training_matches(hist, {"A", "B"}, "EPL")
        self.assertEqual([m.league for m in scoped], ["EPL"])

    def test_calculate_edge_matches_expected_value_identity(self):
        calc = EdgeCalculator()
        for num, odds in product(range(5, 96, 5), (1.25, 1.5, 1.7, 1.85, 2.0, 2.5, 4.0)):
            p = num / 100.0
            edge, implied = calc.calculate_edge(p, odds)
            self.assertAlmostEqual(implied, round(1.0 / odds, 4), places=4)
            self.assertAlmostEqual(edge, round(p * odds - 1.0, 4), places=4)

    def test_price_anchor_rejects_invalid_domain(self):
        for p, o in ((0.5, 1.0), (0.5, 0.5), (0.5, 0.0), (1.0, 2.0), (0.0, 2.0), (-0.1, 2.0), (math.nan, 2.0)):
            with self.subTest(p=p, o=o):
                with self.assertRaises(ValueError):
                    price_anchor(p, o)


class HistoryAndNewsDeterminismProperties(unittest.TestCase):
    """Commits 8257202, cc199a1 (reconciliation & injury-role safety) + permutation audit."""

    def test_reconcile_history_is_permutation_invariant_and_idempotent(self):
        # Specifically includes the 00:00 / 12:00 (espn_) / 24:00 bridge counterexample.
        base = datetime(2026, 9, 1, 0, 0, tzinfo=timezone.utc)
        rows = [
            {"match_id": "fd_1", "league": "SerieA", "home_team": "Inter", "away_team": "Roma",
             "home_goals": 2, "away_goals": 1, "kickoff": base.isoformat()},
            {"match_id": "espn_2", "league": "SerieA", "home_team": "Inter Milan", "away_team": "AS Roma",
             "home_goals": 2, "away_goals": 1, "kickoff": (base + timedelta(hours=12)).isoformat()},
            {"match_id": "fd_3", "league": "SerieA", "home_team": "Internazionale", "away_team": "Roma",
             "home_goals": 2, "away_goals": 1, "kickoff": (base + timedelta(hours=24)).isoformat()},
            {"match_id": "fd_4", "league": "SerieA", "home_team": "Inter Milan", "away_team": "Roma",
             "home_goals": 2, "away_goals": 1, "kickoff": (base + timedelta(days=90)).isoformat()},
        ]
        baseline = None
        for perm in permutations(rows):
            out = reconcile_history(list(perm))
            signature = [(r["match_id"], r["home_team"], r["away_team"], r["kickoff"]) for r in out]
            if baseline is None:
                baseline = signature
            self.assertEqual(signature, baseline)
            # Idempotence
            self.assertEqual(reconcile_history(out), out)

    def test_reconcile_news_is_permutation_invariant_and_recovery_beats_older_injury(self):
        items = [
            {"team": "Arsenal", "player": "Bukayo Saka", "status": "injured",
             "observed_at": "2026-10-01T10:00:00Z", "confidence": "high", "source": "feed"},
            {"team": "Arsenal", "player": "Bukayo Saka", "status": "fit",
             "observed_at": "2026-10-02T10:00:00Z", "confidence": "low", "source": "feed"},
            # Exact timestamp/confidence/source tie between fit and injured
            {"team": "Chelsea", "player": "Cole Palmer", "status": "fit",
             "observed_at": "2026-10-02T10:00:00Z", "confidence": "high", "source": "same"},
            {"team": "Chelsea", "player": "Cole Palmer", "status": "injured",
             "observed_at": "2026-10-02T10:00:00Z", "confidence": "high", "source": "same"},
        ]
        baseline = None
        for perm in permutations(items):
            out = sorted(
                ((r["team"], r["player"], r["status"]) for r in reconcile_news(list(perm)))
            )
            if baseline is None:
                baseline = out
            self.assertEqual(out, baseline)
            active = {(r["team"], r["player"]) for r in injury_news(list(perm))}
            self.assertNotIn(("Arsenal", "Bukayo Saka"), active)
            # Conservative tie-breaker keeps 'injured' over 'fit' regardless of input order
            self.assertIn(("Chelsea", "Cole Palmer"), active)

    def test_injury_location_and_player_name_do_not_invent_attack_role(self):
        for name, reason in product(
            ("John Striker", "Marc Forward", "Sam Keeper"),
            ("hamstring strain", "groin", "knee swelling", "illness", "ankle sprain"),
        ):
            self.assertEqual(news_role({"player": name, "position": "", "reason": reason}), "unknown")
        for pos, expected in (("G", "goalkeeper"), ("D", "defense"), ("M", "midfield"), ("F", "attack")):
            self.assertEqual(news_role({"player": "X", "position": pos, "reason": "striker clash"}), expected)


class OddsCoherenceAndLineSafetyProperties(unittest.TestCase):
    """Commits 8257202, acf4bc6, 10c9f01 + Kolmogorov dominance / staircase / .0 audit."""

    def test_supported_line_rejects_booleans_and_non_half_steps(self):
        self.assertFalse(supported_line(True))
        self.assertFalse(supported_line(False))
        for k in range(-20, 21):
            self.assertTrue(supported_line(k * 0.5))
            self.assertFalse(supported_line(k * 0.5 + 0.25))

    def test_selection_issue_enforces_non_negative_totals_and_allows_dnb(self):
        self.assertIsNone(selection_issue("AH", "Arsenal DNB"))
        self.assertIsNone(selection_issue("AH", "Home AH -0.5"))
        self.assertIsNone(selection_issue("OU", "Over 0.0"))
        for bad_mkt, bad_sel in (
            ("OU", "Under -0.5"),
            ("TT", "Home O-1.5"),
            ("OU", "Over 2.25"),
            ("OU", "Over 2.5/3.0"),
            ("OU", "Over 2,25"),
            ("AH", "Home AH -0.25"),
            ("AH", "Home AH 0/-0.5"),
            ("AH", "Home AH \u22120.25"),
            ("TT", "1. FC Koln O1.25"),
        ):
            with self.subTest(bad_mkt=bad_mkt, bad_sel=bad_sel):
                self.assertIsNotNone(selection_issue(bad_mkt, bad_sel))

    def test_coherence_catches_staircase_zero_decimal_under_ah_and_subset_violations(self):
        # 1. Staircase transitivity: each adjacent gap is 0.015 (<= 0.02), total gap is 0.03 (> 0.02)
        staircase = [
            {"market": "OU", "selection": "Over 1.5", "odds": 1.0 / 0.600},
            {"market": "OU", "selection": "Over 2.5", "odds": 1.0 / 0.615},
            {"market": "OU", "selection": "Over 3.5", "odds": 1.0 / 0.630},
        ]
        bad_stair = find_incoherent_selections(staircase)
        self.assertIn(("OU", "Over 1.5"), bad_stair)
        self.assertIn(("OU", "Over 3.5"), bad_stair)

        # 2. Whole-line '.0' formatting preserves opposite 'Under 2.0'
        whole = [
            {"market": "OU", "selection": "Over 2.0", "odds": 2.5},
            {"market": "OU", "selection": "Under 2.0", "odds": 1.6},
            {"market": "OU", "selection": "Over 3.0", "odds": 1.8},
        ]
        self.assertIn(("OU", "Under 2.0"), find_incoherent_selections(whole))

        # 3. Under-only monotonicity
        unders = [
            {"market": "OU", "selection": "Under 1.5", "odds": 1.5},
            {"market": "OU", "selection": "Under 2.5", "odds": 2.5},
        ]
        self.assertTrue({("OU", "Under 1.5"), ("OU", "Under 2.5")} <= find_incoherent_selections(unders))

        # 4. BTTS Yes subset Over 1.5
        btts_ou = [
            {"market": "BTTS", "selection": "BTTS Yes", "odds": 1.5},
            {"market": "OU", "selection": "Over 1.5", "odds": 2.5},
        ]
        self.assertIn(("BTTS", "BTTS Yes"), find_incoherent_selections(btts_ou))

        # 5. Team total O(k) subset Match Over(k)
        tt_ou = [
            {"market": "TT", "selection": "Home O1.5", "odds": 1.5},
            {"market": "OU", "selection": "Over 1.5", "odds": 2.5},
        ]
        self.assertIn(("TT", "Home O1.5"), find_incoherent_selections(tt_ou))

        # 6. AH monotonicity: AH -1.5 <= AH -0.5
        ah = [
            {"market": "AH", "selection": "Home AH -1.5", "odds": 1.5},
            {"market": "AH", "selection": "Home AH -0.5", "odds": 2.5},
        ]
        self.assertEqual(find_incoherent_selections(ah), {("AH", "Home AH -1.5"), ("AH", "Home AH -0.5")})

        # 7. Monotone valid ladder produces zero false positives
        valid = [
            {"market": "OU", "selection": "Over 1.5", "odds": 1.0 / 0.78},
            {"market": "OU", "selection": "Over 2.5", "odds": 1.0 / 0.55},
            {"market": "OU", "selection": "Over 3.5", "odds": 1.0 / 0.32},
            {"market": "OU", "selection": "Under 1.5", "odds": 1.0 / 0.24},
            {"market": "OU", "selection": "Under 2.5", "odds": 1.0 / 0.47},
            {"market": "OU", "selection": "Under 3.5", "odds": 1.0 / 0.70},
            {"market": "BTTS", "selection": "BTTS Yes", "odds": 1.0 / 0.52},
            {"market": "TT", "selection": "Home O0.5", "odds": 1.0 / 0.76},
            {"market": "TT", "selection": "Home O1.5", "odds": 1.0 / 0.44},
            {"market": "AH", "selection": "Home AH -1.5", "odds": 1.0 / 0.30},
            {"market": "AH", "selection": "Home AH -0.5", "odds": 1.0 / 0.54},
        ]
        self.assertEqual(find_incoherent_selections(valid), set())
        self.assertGreater(COHERENCE_TOLERANCE, 0)


class SettlementSafetyAndProvenanceProperties(unittest.TestCase):
    """Commits 80e0bd5, b90b2fe, 8aceb15, 3c50eca, 688282b, acf4bc6, cc199a1, 10c9f01 + audit."""

    def test_overlapping_team_names_never_settle_to_shorter_prefix(self):
        settle = import_match_results._settle_selection
        pairs = (
            ("Home", "Home City"),
            ("Inter", "Inter Milan"),
            ("Athletic", "Athletic Bilbao"),
            ("Real", "Real Betis"),
            ("Milan", "AC Milan"),
            ("Paris", "Paris FC"),
        )
        for short_name, long_name in pairs:
            with self.subTest(home=short_name, away=long_name):
                # Home wins 2-0 -> away (long_name) bets must LOSE, home (short_name) bets WIN.
                self.assertEqual(settle(f"{long_name} Win", "1X2", short_name, long_name, 2, 0), "loss")
                self.assertEqual(settle(f"{short_name} Win", "1X2", short_name, long_name, 2, 0), "win")
                self.assertEqual(settle(f"{long_name} DNB", "AH", short_name, long_name, 2, 0), "loss")
                self.assertEqual(settle(f"{long_name} AH -0.5", "AH", short_name, long_name, 2, 0), "loss")
                self.assertEqual(settle(f"{long_name} O0.5", "TT", short_name, long_name, 2, 0), "loss")
                self.assertEqual(settle(f"{short_name} O1.5", "TT", short_name, long_name, 2, 0), "win")
                # Reversed fixture (long_name at home wins 2-0)
                self.assertEqual(settle(f"{long_name} Win", "1X2", long_name, short_name, 2, 0), "win")
                self.assertEqual(settle(f"{short_name} Win", "1X2", long_name, short_name, 2, 0), "loss")

    def test_alias_and_generic_home_away_team_totals_and_quarter_refusal(self):
        settle = import_match_results._settle_selection
        self.assertEqual(settle("Inter AH -0.5", "AH", "Inter Milan", "Roma", 2, 0), "win")
        self.assertEqual(settle("Hull City AH +1.5", "AH", "Bournemouth", "Hull", 1, 0), "win")
        self.assertEqual(settle("Home Over 1.5", "TT", "Arsenal", "Chelsea", 2, 0), "win")
        self.assertEqual(settle("Away Under 1.5", "TT", "Arsenal", "Chelsea", 2, 2), "loss")
        self.assertIsNone(settle("Madrid Win", "1X2", "Atletico Madrid", "Real Madrid", 2, 0))
        # Unsupported quarter/split lines must refuse settlement (return None)
        for mkt, sel in (("OU", "Under 2.25"), ("OU", "Over 2.75"), ("AH", "Home AH -0.25"), ("TT", "Home O1.25")):
            self.assertIsNone(settle(sel, mkt, "Home", "Away", 1, 1))

    def test_forecast_and_context_review_gates_prevent_post_kickoff_leakage(self):
        kickoff = datetime(2026, 11, 10, 20, 0, tzinfo=timezone.utc)
        for delta_min in (-120, -1, 0, 1, 60):
            row = {
                "created_at": (kickoff + timedelta(minutes=delta_min)).isoformat(),
                "kickoff": kickoff.isoformat(),
                "model_prob": 0.62,
                "settled_at": (kickoff + timedelta(minutes=120)).isoformat(),
            }
            issue = forecast_record_issue(row, as_of=kickoff + timedelta(minutes=130))
            self.assertEqual(issue is None, delta_min < 0)

        for kind, values in REVIEW_VALUES.items():
            for val in values:
                for obs_days_before, now_hours_before in product((1, 7, 8), (1, 0, -1)):
                    observed = kickoff - timedelta(days=obs_days_before)
                    now = kickoff - timedelta(hours=now_hours_before)
                    ctx = {
                        f"{kind}_review": {
                            "status": "reviewed",
                            "value": val,
                            "source": "press conference",
                            "notes": "checked",
                            "fixture_kickoff": kickoff.isoformat(),
                            "observed_at": observed.isoformat(),
                        }
                    }
                    ok = (
                        obs_days_before <= 7
                        and now_hours_before > 0
                        and observed <= now < kickoff
                        and (now - observed) <= timedelta(days=7)
                        and not (kind == "international" and val == "uncertain")
                    )
                    self.assertEqual(context_review_issue(ctx, kind, kickoff.isoformat(), as_of=now) is None, ok)

    def test_prediction_issue_enforces_exact_training_floors(self):
        for total, home_n, away_n, status in product(
            (MIN_TRAINING_MATCHES - 1, MIN_TRAINING_MATCHES),
            (MIN_TEAM_TRAINING_MATCHES - 1, MIN_TEAM_TRAINING_MATCHES),
            (MIN_TEAM_TRAINING_MATCHES - 1, MIN_TEAM_TRAINING_MATCHES),
            ("FITTED", "FALLBACK", "UNKNOWN"),
        ):
            pred = {
                "model_status": status,
                "model_league": "EPL",
                "training_matches": total,
                "home_training_matches": home_n,
                "away_training_matches": away_n,
            }
            expected_ok = (
                status == "FITTED"
                and total >= MIN_TRAINING_MATCHES
                and home_n >= MIN_TEAM_TRAINING_MATCHES
                and away_n >= MIN_TEAM_TRAINING_MATCHES
            )
            self.assertEqual(prediction_issue(pred, "espn_1", "EPL") is None, expected_ok)

    def test_main_settle_pick_guard_and_void_pick_dynamic_db_idempotence(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "ledger.db"
            with patch("models.core.DB_PATH", db):
                init_db()
            now = datetime.now(timezone.utc)
            future = (now + timedelta(hours=3)).isoformat()
            past = (now - timedelta(hours=4)).isoformat()
            with closing(sqlite3.connect(db)) as conn:
                with conn:
                    conn.execute("INSERT INTO matches (match_id, home_team, away_team, league, kickoff, status) VALUES ('fut','A','B','EPL',?,'scheduled')", (future,))
                    conn.execute("INSERT INTO matches (match_id, home_team, away_team, league, kickoff, status) VALUES ('fin','A','B','EPL',?,'scheduled')", (past,))
                    conn.execute("INSERT INTO picks (id, match_id, selection, market, odds, stake, range_code, quality, status) VALUES (1,'fut','Over 2.5','OU',2.0,10,'D','KEEP','pending')")
                    conn.execute("INSERT INTO picks (id, match_id, selection, market, odds, stake, range_code, quality, status) VALUES (2,'fin','Over 2.5','OU',2.0,10,'D','KEEP','pending')")
                with patch("main.DB_PATH", db), redirect_stdout(io.StringIO()):
                    with self.assertRaisesRegex(ValueError, "final-result window"):
                        main.settle_pick(1, "win")
                    self.assertEqual(conn.execute("SELECT status FROM picks WHERE id=1").fetchone()[0], "pending")
                    main.settle_pick(2, "win")
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM results WHERE pick_id=2").fetchone()[0], 1)
                # Patched void_pick.DB_PATH must bind dynamically at call time (never hit live DB)
                with patch.object(void_pick, "DB_PATH", db):
                    self.assertTrue(void_pick.void_pick(2, "non-executable quote"))
                    self.assertFalse(void_pick.void_pick(2, "non-executable quote"))
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM results WHERE pick_id=2").fetchone()[0], 0)
                with patch("main.DB_PATH", db):
                    with self.assertRaisesRegex(ValueError, "voided pick"):
                        main.settle_pick(2, "loss")

    def test_macau_kickoff_formatting_round_trips_to_same_utc_minute(self):
        for offset_hours in range(-12, 13, 4):
            tz = timezone(timedelta(hours=offset_hours))
            dt = datetime(2026, 8, 15, 14, 30, tzinfo=tz)
            formatted = format_kickoff_local(dt.isoformat())
            reparsed = parse_kickoff_utc(formatted)
            self.assertEqual(reparsed, dt.astimezone(timezone.utc))
        self.assertIsNotNone(utc_record_time("2026-12-07 08:29:46"))

    def test_dashboard_defaults_to_dark_theme_and_hides_high_risk_tab(self):
        # Commits 9a2d358 (dark default), 497e54b (tab order), Dec 4 decision (Low Risk -> Parley).
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "dash.db"
            out = Path(td) / "index.html"
            with patch("models.core.DB_PATH", db), patch("dashboard.generator.DB_PATH", db):
                init_db()
                gen = DashboardGenerator(initialize=False)
                gen.output_file = out
                self.assertEqual(gen.tab_range_codes, ["D"])
                html_text = out.read_text(encoding="utf-8") if gen.generate() else ""
                self.assertIn("Low Risk", html_text)
                self.assertIn("Parley", html_text)
                self.assertIn("--background:#1a1a18;", html_text)
                self.assertNotIn("switchRange('C')", html_text)
                self.assertLess(html_text.index("switchRange('D')"), html_text.index("switchRange('PARLEY')"))


if __name__ == "__main__":
    unittest.main()
