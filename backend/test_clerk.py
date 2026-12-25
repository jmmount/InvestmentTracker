#!/usr/bin/env python3
"""Clerk tests (finance agents Step 4): fixture DB only, never the
live investments.db. Run: python3 -m unittest test_clerk -v"""
import os
import sqlite3
import tempfile
import unittest

import clerk


def make_db(path):
    db = sqlite3.connect(path)
    # lots shape mirrors the live table (positional insert in
    # fidelity_pdf.ingest: row_num, ts, ticker, purchase_date,
    # shares, purchase_price, sector, purchase_type).
    db.execute("CREATE TABLE lots (row_num INTEGER PRIMARY KEY,"
               " ts TEXT, ticker TEXT, purchase_date TEXT,"
               " shares REAL, purchase_price REAL, sector TEXT,"
               " purchase_type TEXT)")
    db.execute("INSERT INTO lots VALUES (1, '2026-01-05 00:00:00',"
               " 'NVO', '01/05/2026', 10, 50.0, 'Health', 'Cash')")
    db.execute("CREATE TABLE cash_positions ("
               " statement_period TEXT PRIMARY KEY, balance REAL,"
               " as_of TEXT)")
    db.execute("INSERT INTO cash_positions VALUES"
               " ('2026-11', 615.79, '2026-11-30')")
    db.execute("CREATE TABLE watchlist (ticker TEXT PRIMARY KEY,"
               " cik INTEGER NOT NULL, added_at TEXT NOT NULL,"
               " sort_order INTEGER)")
    db.execute("INSERT INTO watchlist VALUES"
               " ('ORCL', 1341439, '2026-12-01 09:00 EST', 0)")
    db.execute("CREATE TABLE watchlist_metrics ("
               " ticker TEXT PRIMARY KEY, name TEXT NOT NULL,"
               " edgar_url TEXT NOT NULL, fetched_at TEXT NOT NULL,"
               " metrics_json TEXT NOT NULL, notes_json TEXT NOT NULL)")
    db.commit()
    db.close()


class ClerkTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "investments.db")
        make_db(self.path)

    def query(self, sql, args=()):
        db = sqlite3.connect(self.path)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    # --- each kind: preview + apply + read-back ---------------------

    def test_cash_update(self):
        p = clerk.create_proposal(
            self.path, "cash_update",
            {"amount": 700.0, "as_of": "2026-12-31"})
        self.assertEqual(p["status"], "pending")
        self.assertIn("615.79", p["preview"]["summary"])
        self.assertIn("700.00", p["preview"]["summary"])
        # Nothing written before confirm.
        self.assertEqual(self.query(
            "SELECT balance FROM cash_positions"
            " ORDER BY statement_period DESC LIMIT 1"), [(615.79,)])
        r = clerk.apply_proposal(
            self.path, p["id"],
            steward_check=lambda: {"ok": True, "summary": "pass"})
        self.assertEqual(r["status"], "applied")
        self.assertTrue(r["verified"])
        self.assertTrue(r["steward"]["ok"])
        self.assertTrue(os.path.exists(r["db_backup"]))
        self.assertEqual(self.query(
            "SELECT balance, as_of FROM cash_positions"
            " WHERE statement_period='2026-12'"),
            [(700.0, "2026-12-31")])
        self.assertEqual(self.query(
            "SELECT agent, status FROM agent_runs"
            " ORDER BY id DESC LIMIT 1"), [("clerk", "applied")])

    def test_watchlist_add_and_remove(self):
        p = clerk.create_proposal(
            self.path, "watchlist_add",
            {"ticker": "aapl", "cik": 320193})
        self.assertEqual(p["payload"]["ticker"], "AAPL")
        r = clerk.apply_proposal(self.path, p["id"])
        self.assertTrue(r["verified"])
        self.assertEqual(self.query(
            "SELECT cik, sort_order FROM watchlist"
            " WHERE ticker='AAPL'"), [(320193, 1)])
        p2 = clerk.create_proposal(
            self.path, "watchlist_remove", {"ticker": "AAPL"})
        r2 = clerk.apply_proposal(self.path, p2["id"])
        self.assertTrue(r2["verified"])
        self.assertEqual(self.query(
            "SELECT COUNT(*) FROM watchlist WHERE ticker='AAPL'"),
            [(0,)])

    def test_lot_add(self):
        p = clerk.create_proposal(
            self.path, "lot_add",
            {"ticker": "NVO", "shares": 5, "cost": 40.0,
             "date": "2026-12-20"})
        self.assertIn("10 -> 15", p["preview"]["summary"])
        r = clerk.apply_proposal(self.path, p["id"])
        self.assertTrue(r["verified"])
        self.assertEqual(self.query(
            "SELECT ticker, purchase_date, shares, purchase_price,"
            " purchase_type FROM lots WHERE row_num=2"),
            [("NVO", "2026-12-20", 5.0, 40.0, "Cash")])

    def test_decision_journal_round_trip(self):
        p = clerk.create_proposal(
            self.path, "decision",
            {"date": "2026-12-25", "ticker": "NVO", "action": "pass",
             "price": 39.61, "dcf": 134.58,
             "thesis": "Cheap but pipeline risk.",
             "invalidation": "Phase 3 miss."})
        r = clerk.apply_proposal(self.path, p["id"])
        self.assertTrue(r["verified"])
        self.assertEqual(self.query(
            "SELECT date, ticker, action, price, dcf, thesis,"
            " invalidation, reviewed_at, outcome_note FROM decisions"),
            [("2026-12-25", "NVO", "pass", 39.61, 134.58,
              "Cheap but pipeline risk.", "Phase 3 miss.",
              None, None)])

    # --- validation ---------------------------------------------------

    def test_validation_rejections(self):
        bad = [
            ("nope", {}),                                   # unknown kind
            ("cash_update", {"amount": -1, "as_of": "2026-12-31"}),
            ("cash_update", {"amount": 1}),                 # missing date
            ("cash_update", {"amount": 1, "as_of": "12/31/2026"}),
            ("cash_update", {"amount": 1, "as_of": "2026-02-30"}),
            ("cash_update", {"amount": 1, "as_of": "2026-12-31",
                             "sql": "DROP TABLE lots"}),    # extra field
            ("watchlist_add", {"ticker": "AAPL"}),          # missing cik
            ("watchlist_add", {"ticker": "AAPL", "cik": -3}),
            ("watchlist_remove", {"ticker": "not a ticker!"}),
            ("lot_add", {"ticker": "NVO", "shares": -5, "cost": 1,
                         "date": "2026-12-20"}),
            ("lot_add", {"ticker": "NVO", "shares": 5, "cost": 1}),
            ("decision", {"date": "2026-12-25", "ticker": "NVO",
                          "action": "yolo"}),
            ("decision", {"date": "2026-12-25", "ticker": "NVO",
                          "action": "buy", "price": -1}),
        ]
        for kind, payload in bad:
            with self.assertRaises(clerk.ClerkError, msg=(kind, payload)):
                clerk.create_proposal(self.path, kind, payload)
        self.assertEqual(clerk.list_proposals(self.path), [])

    # --- stale preview / rollback / reject ----------------------------

    def test_stale_preview_blocks_apply(self):
        p = clerk.create_proposal(
            self.path, "cash_update",
            {"amount": 700.0, "as_of": "2026-12-31"})
        db = sqlite3.connect(self.path)  # data moves under the preview
        db.execute("UPDATE cash_positions SET balance=999"
                   " WHERE statement_period='2026-11'")
        db.commit()
        db.close()
        with self.assertRaises(clerk.ClerkError) as cm:
            clerk.apply_proposal(self.path, p["id"])
        self.assertEqual(cm.exception.code, "stale_preview")
        self.assertEqual(clerk.get_proposal(self.path, p["id"])
                         ["status"], "pending")
        self.assertEqual(self.query(
            "SELECT COUNT(*) FROM cash_positions"
            " WHERE statement_period='2026-12'"), [(0,)])

    def test_rollback_on_failure_marks_failed(self):
        # Duplicate lot: preview warns, apply refuses, nothing doubles.
        db = sqlite3.connect(self.path)
        db.execute("INSERT INTO lots VALUES (2, '2026-12-20 00:00:00',"
                   " 'NVO', '2026-12-20', 5, 40.0, '', 'Cash')")
        db.commit()
        db.close()
        p = clerk.create_proposal(
            self.path, "lot_add",
            {"ticker": "NVO", "shares": 5, "cost": 40.0,
             "date": "2026-12-20"})
        self.assertIn("WARNING", p["preview"]["summary"])
        with self.assertRaises(clerk.ClerkError) as cm:
            clerk.apply_proposal(self.path, p["id"])
        self.assertEqual(cm.exception.code, "duplicate_lot")
        after = clerk.get_proposal(self.path, p["id"])
        self.assertEqual(after["status"], "failed")
        self.assertIn("FAILED", after["applied_summary"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM lots"),
                         [(2,)])

    def test_reject_path(self):
        p = clerk.create_proposal(
            self.path, "watchlist_remove", {"ticker": "ORCL"})
        r = clerk.reject_proposal(self.path, p["id"])
        self.assertEqual(r["status"], "rejected")
        self.assertEqual(self.query(
            "SELECT COUNT(*) FROM watchlist WHERE ticker='ORCL'"),
            [(1,)])
        with self.assertRaises(clerk.ClerkError):
            clerk.apply_proposal(self.path, p["id"])
        with self.assertRaises(clerk.ClerkError):
            clerk.reject_proposal(self.path, 9999)

    def test_list_and_expiry(self):
        p = clerk.create_proposal(
            self.path, "decision",
            {"date": "2026-12-25", "ticker": "BAC", "action": "hold"})
        db = sqlite3.connect(self.path)
        db.execute("UPDATE proposals SET created_at='2026-01-01"
                   " 09:00 EST' WHERE id=?", (p["id"],))
        db.commit()
        db.close()
        listed = clerk.list_proposals(self.path, status="expired")
        self.assertEqual([x["id"] for x in listed], [p["id"]])


if __name__ == "__main__":
    unittest.main()
