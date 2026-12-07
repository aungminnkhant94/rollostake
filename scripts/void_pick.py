#!/usr/bin/env python3
"""Exclude an invalid official pick from performance while retaining its audit row."""

import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config.paths import DB_PATH


def void_pick(pick_id: int, reason: str, db_path=None) -> bool:
    """Void one pick and remove its settled-performance row atomically."""
    if db_path is None:
        db_path = DB_PATH
    reason = str(reason or "").strip()
    if not reason:
        raise ValueError("A non-empty void reason is required")

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT status, stake, risk_note FROM picks WHERE id = ?",
            (pick_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"Pick {pick_id} does not exist")

        status, stake, risk_note = row
        marker = f"VOID: {reason}"
        existing_note = str(risk_note or "").strip()
        if marker not in existing_note:
            audit_note = f"{existing_note} | {marker}" if existing_note else marker
        else:
            audit_note = existing_note

        removed_results = conn.execute(
            "DELETE FROM results WHERE pick_id = ?",
            (pick_id,),
        ).rowcount
        conn.execute(
            """
            UPDATE picks
            SET status = 'void', result = 'void', pnl = 0,
                payout = COALESCE(stake, 0), risk_note = ?,
                settled_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (audit_note, pick_id),
        )
        conn.commit()
        return status != "void" or removed_results > 0
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Void a pick without deleting its audit record"
    )
    parser.add_argument("pick_id", type=int)
    parser.add_argument("--reason", required=True)
    args = parser.parse_args()
    changed = void_pick(args.pick_id, args.reason)
    print(f"Pick {args.pick_id}: {'voided' if changed else 'already void'}")


if __name__ == "__main__":
    main()
