"""Deterministic generated regressions for settlement and bankroll rules."""

import io
import math
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from itertools import product
from pathlib import Path
from unittest.mock import patch

import main
from analysis.edge_calculator import EdgeCalculator
from analysis.paper_comparison import price_anchor
from models.core import init_db
from scripts import import_match_results
from scripts.rebuild_card import _count_low_risk_under_25
from utils.match_resolver import freeze_fixture_timezone, kickoff_result_window_elapsed, parse_kickoff_utc, resolve_match_id
from utils.odds_quality import executable_binary_prices
from utils.prediction_safety import supported_line


class MarketProperties(unittest.TestCase):
    def test_binary_book_uses_executable_prices_and_inclusive_spread_limit(self):
        for bid, spread in product(range(5, 85, 5), (-1, 0, 1, 9, 10, 11, 14)):
            ask = bid + spread
            market = {"bestBid": f"{bid / 100:.2f}", "bestAsk": f"{ask / 100:.2f}",
                      "outcomePrices": ["0.5", "0.5"]}
            with self.subTest(bid=bid, ask=ask):
                prices = executable_binary_prices(market)
                if 0 <= spread <= 10:
                    self.assertIsNotNone(prices)
                    self.assertAlmostEqual(prices[0], ask / 100)
                    self.assertAlmostEqual(prices[1], (100 - bid) / 100)
                else:
                    self.assertIsNone(prices)

    def test_integer_scores_partition_paired_markets(self):
        settle = import_match_results._settle_selection
        opposite = {"win": "loss", "loss": "win", "push": "push"}
        for home, away, twice_line in product(range(7), range(7), range(9)):
            line = twice_line / 2
            examples = (
                ("OU", f"Over {line}", f"Under {line}", home + away - line),
                ("TT", f"Away O{line}", f"Away U{line}", away - line),
                ("AH", f"Home AH +{line}", f"Away AH -{line}", home + line - away),
            )
            for market, first, second, margin in examples:
                with self.subTest(home=home, away=away, market=market, line=line):
                    outcome = settle(first, market, "Home", "Away", home, away)
                    self.assertEqual(outcome, "win" if margin > 0 else "loss" if margin < 0 else "push")
                    self.assertEqual(settle(second, market, "Home", "Away", home, away), opposite[outcome])
                    if twice_line % 2:
                        self.assertNotEqual(outcome, "push")
        for home, away in product(range(7), repeat=2):
            yes = settle("BTTS Yes", "BTTS", "Home", "Away", home, away)
            self.assertEqual(yes, "win" if min(home, away) else "loss")
            self.assertEqual(settle("BTTS No", "BTTS", "Home", "Away", home, away), opposite[yes])

    def test_quarter_lines_cannot_become_supported_by_scaling(self):
        for anchor, offset in product((0, 1, 2, 10**8, 10**12), (-.75, -.5, -.25, 0, .25, .5, .75)):
            for sign in (-1, 1):
                line = sign * (anchor + offset)
                with self.subTest(line=line):
                    self.assertEqual(supported_line(line), offset in (-.5, 0, .5))
        self.assertTrue(supported_line(1e308))
        for invalid in (math.nan, math.inf, -math.inf):
            self.assertFalse(supported_line(invalid))

    def test_half_market_anchor_halves_signed_edge(self):
        for numerator, decimal_odds in product(range(5, 100, 5), (1.25, 1.5, 2.0, 2.5, 5.0)):
            probability = numerator / 100
            quote = 1 / decimal_odds
            blended = price_anchor(probability, decimal_odds)
            with self.subTest(probability=probability, odds=decimal_odds):
                self.assertAlmostEqual(blended * decimal_odds - 1, (probability * decimal_odds - 1) / 2)
                self.assertLessEqual(min(quote, probability), blended)
                self.assertLessEqual(blended, max(quote, probability))

    def test_macau_result_boundary_is_representation_independent(self):
        local = timezone(timedelta(hours=8))
        kickoff = datetime(2026, 1, 1, 16, 35, tzinfo=timezone.utc)
        for day, offset in product(range(0, 360, 29), (-1, 0, 1)):
            starts = kickoff + timedelta(days=day)
            now = starts + timedelta(minutes=105, microseconds=offset)
            local_string = starts.astimezone(local).strftime("%Y-%m-%d %H:%M")
            for recorded in (starts.isoformat(), local_string, starts.astimezone(local).isoformat()):
                self.assertEqual(kickoff_result_window_elapsed(recorded, now), offset >= 0)

    def test_frozen_timezone_is_scoped_and_restored_after_failure(self):
        instant = "2026-12-04 12:30"
        with patch("utils.match_resolver.load_settings", return_value={"fixture_timezone": "UTC"}) as settings:
            expected = parse_kickoff_utc(instant)
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                with freeze_fixture_timezone():
                    settings.return_value = {"fixture_timezone": "Asia/Macau"}
                    for _ in range(5):
                        self.assertEqual(parse_kickoff_utc(instant), expected)
                    self.assertEqual(settings.call_count, 2)
                    raise RuntimeError("interrupted")
            self.assertEqual(parse_kickoff_utc(instant), expected - timedelta(hours=8))


class LedgerProperties(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "ledger.db"
        with patch("models.core.DB_PATH", self.db):
            init_db()

    def add_match(self, conn, match_id, league, kickoff):
        conn.execute(
            """INSERT INTO matches (match_id, home_team, away_team, league, kickoff, status)
               VALUES (?, 'Home', 'Away', ?, ?, 'scheduled')""",
            (match_id, league, kickoff),
        )

    def test_both_score_entry_points_reject_unfinished_matches(self):
        now = datetime.now(timezone.utc)
        with closing(sqlite3.connect(self.db)) as conn:
            for i, (entry, minutes) in enumerate(product(
                (main.update_results, import_match_results.update_results), (5, -20, -60, -104)
            )):
                match_id = f"fixture-{i}"
                with conn:
                    self.add_match(conn, match_id, "EPL", (now + timedelta(minutes=minutes)).isoformat())
                with self.subTest(entry=entry.__module__, minutes=minutes):
                    with patch("main.DB_PATH", self.db), patch.object(import_match_results, "DB_PATH", self.db):
                        with self.assertRaisesRegex(ValueError, "final-result window"):
                            entry(match_id, "auto", 2, 1)
            statuses = conn.execute("SELECT DISTINCT status FROM matches").fetchall()
            self.assertEqual(statuses, [("scheduled",)])

    def test_result_only_propagates_across_exact_fixture_aliases(self):
        kickoff = datetime(2026, 1, 1, 20, tzinfo=timezone.utc)
        local = kickoff.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
        with closing(sqlite3.connect(self.db)) as conn:
            with conn:
                self.add_match(conn, "main", "EPL", kickoff.isoformat())
                self.add_match(conn, "alias", "EPL", local)
                for i, (league, hours) in enumerate(product(("EPL", "FA Cup"), (0, 1, 24, 48, 72))):
                    if league != "EPL" or hours:
                        self.add_match(conn, f"other-{i}", league, (kickoff + timedelta(hours=hours)).isoformat())
            with patch.object(import_match_results, "DB_PATH", self.db), redirect_stdout(io.StringIO()):
                import_match_results.update_results("main", "auto", 3, 1)
            completed = conn.execute("SELECT match_id FROM matches WHERE status='completed' ORDER BY match_id").fetchall()
            self.assertEqual(completed, [("alias",), ("main",)])

    def test_explicit_final_score_identity_rejects_conflicting_metadata(self):
        kickoff = "2026-01-01T20:00:00+00:00"
        with closing(sqlite3.connect(self.db)) as conn, conn:
            self.add_match(conn, "correct", "EPL", kickoff)
        valid = {"match_id": "correct", "home_team": "Home", "away_team": "Away",
                 "league": "EPL", "kickoff": "2026-01-02 04:00"}
        with patch("utils.match_resolver.DB_PATH", self.db):
            self.assertEqual(resolve_match_id(valid, allow_unknown_id_fallback=False), "correct")
            for field, value in (("home_team", "Other"), ("away_team", "Home"),
                                 ("league", "FA Cup"), ("kickoff", "2026-01-02 04:01"),
                                 ("kickoff", "unparseable"), ("match_id", "unknown")):
                with self.subTest(field=field, value=value):
                    self.assertEqual(resolve_match_id({**valid, field: value}, allow_unknown_id_fallback=False), "")

    def test_parley_outcome_and_payout_for_all_two_and_three_leg_states(self):
        prices = (2, 1.5, 1.25)
        expected = {}
        with closing(sqlite3.connect(self.db)) as conn:
            with conn:
                for size in (2, 3):
                    for legs in product((None, "win", "push", "loss"), repeat=size):
                        slip = conn.execute("INSERT INTO parley_slips (stake) VALUES (10)").lastrowid
                        conn.executemany(
                            "INSERT INTO parley_legs (slip_id, leg_order, result, odds) VALUES (?, ?, ?, ?)",
                            [(slip, index, status, price)
                             for index, (status, price) in enumerate(zip(legs, prices), start=1)],
                        )
                        if "loss" in legs:
                            expected[slip] = ("settled", "loss", 0, -10)
                        elif None in legs:
                            expected[slip] = ("pending", None, 0, None)
                        else:
                            payout = 10 * math.prod(price for status, price in zip(legs, prices) if status == "win")
                            expected[slip] = ("settled", "win" if "win" in legs else "push", payout, payout - 10)
            with patch.object(import_match_results, "DB_PATH", self.db), patch("models.core.DB_PATH", self.db):
                import_match_results.settle_ready_parley_slips()
                self.assertEqual(import_match_results.settle_ready_parley_slips(), [])
            actual = conn.execute("SELECT id, status, result, payout, pnl FROM parley_slips").fetchall()
            self.assertEqual({row[0]: tuple(row[1:]) for row in actual}, expected)

    def test_new_stakes_never_spend_pending_reserves(self):
        settings = {"use_ranges": True, "active_ranges": ["D"], "ranges": {"D": {
            "bankroll": 25, "flat_stake": 10, "min_odds": 1.7, "max_odds": 2.7, "max_picks": 10,
        }}}
        configs = EdgeCalculator.range_configs_from_settings(settings)
        calculator = EdgeCalculator(range_configs=configs)
        with closing(sqlite3.connect(self.db)) as conn, patch("analysis.edge_calculator.DB_PATH", self.db):
            with conn:
                conn.execute("INSERT INTO picks (stake, range_code, status) VALUES (100, 'C', 'pending')")
                conn.execute("INSERT INTO picks (stake, range_code, status) VALUES (100, 'D', 'void')")
            for pnl, reserved in product((-30, -5, 0, 5, 20), (0, 5, 10, 15, 30, 50)):
                with conn:
                    conn.execute("DELETE FROM results")
                    conn.execute("INSERT INTO results (range_code,pnl) VALUES ('D',?)", (pnl,))
                    conn.execute("DELETE FROM picks WHERE range_code IS NULL")
                    conn.execute("INSERT INTO picks (stake,range_code,status) VALUES (?,NULL,'pending')", (reserved,))
                with self.subTest(pnl=pnl, reserved=reserved):
                    count = calculator._range_bank_state("D", configs["D"])["stake_slots"]
                    available = max(0, Fraction(25) + Fraction(pnl) - Fraction(reserved))
                    self.assertLessEqual(count * 10, available)
                    self.assertGreater((count + 1) * 10, available)

    def test_under_cap_counts_only_pending_or_in_week_exposure(self):
        monday = datetime(2026, 11, 29, 16, tzinfo=timezone.utc)
        now = monday + timedelta(hours=1)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            for status, band, market, line, minute in product(
                ("pending", "settled", "void"), ("C", "D", None), ("OU", "TT"),
                ("Under 2.50", "Under 3.5"), (-1, 0, 30, 60, 61),
            ):
                conn.execute("DELETE FROM picks")
                placed = monday + timedelta(minutes=minute)
                conn.execute(
                    "INSERT INTO picks (range_code, market, selection, status, created_at) VALUES (?, ?, ?, ?, ?)",
                    (band, market, line, status, placed.isoformat()),
                )
                eligible = status == "pending" or (status == "settled" and 0 <= minute <= 60)
                expected = int(eligible and band != "C" and market == "OU" and line == "Under 2.50")
                self.assertEqual(_count_low_risk_under_25(conn, now), expected)
