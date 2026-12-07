import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.void_pick import void_pick


class VoidPickTests(unittest.TestCase):
    def test_void_pick_removes_performance_result_and_preserves_audit_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "void.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE picks (
                    id INTEGER PRIMARY KEY,
                    status TEXT,
                    result TEXT,
                    stake REAL,
                    payout REAL,
                    pnl REAL,
                    risk_note TEXT,
                    settled_at TEXT
                );
                CREATE TABLE results (pick_id INTEGER, result TEXT, pnl REAL);
                INSERT INTO picks VALUES (137, 'settled', 'win', 10, 18.349, 8.349, 'old note', '2026-09-15');
                INSERT INTO results VALUES (137, 'win', 8.349);
                """
            )
            conn.commit()
            conn.close()

            changed = void_pick(137, "invalid non-executable odds", db_path=db_path)

            conn = sqlite3.connect(db_path)
            pick = conn.execute(
                "SELECT status, result, payout, pnl, risk_note FROM picks WHERE id=137"
            ).fetchone()
            result_count = conn.execute(
                "SELECT COUNT(*) FROM results WHERE pick_id=137"
            ).fetchone()[0]
            conn.close()

        self.assertTrue(changed)
        self.assertEqual(pick[:4], ("void", "void", 10.0, 0.0))
        self.assertIn("old note", pick[4])
        self.assertIn("invalid non-executable odds", pick[4])
        self.assertEqual(result_count, 0)


if __name__ == "__main__":
    unittest.main()
