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
    db.execute("CREATE TABLE tickers (ticker TEXT PRIMARY KEY,"
               " name TEXT, sector TEXT)")
    db.executemany("INSERT INTO tickers VALUES (?,?,?)",
                   [("NVO", "Novo Nordisk", "Health"),
                    ("ORCL", "Oracle", "Tech"),
                    ("AAPL", "Apple", "Tech")])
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


def parsed_statement(**over):
    base = {"statement_period": "2026-12",
            "lots": [{"ticker": "NVO", "purchase_date": "12/20/2026",
                      "shares": 5.0, "purchase_price": 40.0,
                      "purchase_type": "Cash"}],
            "sales": [], "splits": [], "unhandled": [],
            "cash": {"balance": 700.0, "as_of": "2026-12-31"},
            "cash_note": None}
    base.update(over)
    return base


class ClerkAutoApplyTests(unittest.TestCase):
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

    def test_statement_auto_applies_with_backup_readback_steward(self):
        r = clerk.auto_apply_statement(
            self.path, parsed_statement(),
            classified={"lots": [{"status": "new"}], "sales": [],
                        "splits": [], "unhandled": []},
            steward_check=lambda: {"ok": True, "summary": "pass"})
        self.assertTrue(r["auto_applied"])
        self.assertFalse(r["held"])
        self.assertTrue(r["verified"])
        self.assertTrue(os.path.exists(r["db_backup"]))
        self.assertTrue(r["steward"]["ok"])
        self.assertIn("Auto-applied statement 2026-12", r["report"])
        self.assertEqual(self.query(
            "SELECT ticker, shares FROM lots ORDER BY row_num"),
            [("NVO", 10.0), ("NVO", 5.0)])
        self.assertEqual(self.query(
            "SELECT balance FROM cash_positions"
            " WHERE statement_period='2026-12'"), [(700.0,)])
        self.assertEqual(clerk.list_proposals(self.path), [])

    def test_hold_on_duplicate_unreconciled_unmatched(self):
        cases = [
            # duplicate lot inside the statement
            (parsed_statement(lots=parsed_statement()["lots"] * 2),
             {"lots": [{"status": "new"}, {"status": "new"}]},
             "duplicate lot"),
            # duplicate vs DB (classified already_in_db)
            (parsed_statement(),
             {"lots": [{"status": "already_in_db"}]}, "duplicate lot"),
            # totals do not reconcile: unhandled rows
            (parsed_statement(unhandled=[{"date": "12/01/2026",
                                          "line": "???"}]),
             {"lots": [{"status": "new"}],
              "unhandled": [{"date": "12/01/2026", "line": "???"}]},
             "do not reconcile"),
            # totals do not reconcile: cash lines disagree
            (parsed_statement(cash=None,
                              cash_note="core balance lines disagree"),
             {"lots": [{"status": "new"}]}, "do not reconcile"),
            # totals do not reconcile: declared totals mismatch
            (parsed_statement(totals={"lots": 3, "cash": 700.0}),
             {"lots": [{"status": "new"}]}, "do not reconcile"),
            # unmatched ticker (not in registry)
            (parsed_statement(lots=[{"ticker": "ZZZZ",
                                     "purchase_date": "12/20/2026",
                                     "shares": 1.0,
                                     "purchase_price": 10.0,
                                     "purchase_type": "Cash"}]),
             {"lots": [{"status": "new"}]}, "unmatched ticker"),
        ]
        for parsed, classified, needle in cases:
            classified = {"sales": [], "splits": [],
                          "unhandled": [], **classified}
            r = clerk.auto_apply_statement(self.path, parsed,
                                           classified=classified)
            self.assertFalse(r["auto_applied"], needle)
            self.assertTrue(r["held"])
            self.assertTrue(any(needle in x
                                for x in r["hold_reasons"]),
                            r["hold_reasons"])
            self.assertEqual(r["proposal"]["status"], "pending")
            self.assertEqual(r["proposal"]["kind"], "statement_import")
            # Nothing applied on a hold.
            self.assertEqual(self.query("SELECT COUNT(*) FROM lots"),
                             [(1,)])
            self.assertEqual(self.query(
                "SELECT COUNT(*) FROM cash_positions"
                " WHERE statement_period='2026-12'"), [(0,)])

    def test_held_statement_applies_on_jason_confirm(self):
        r = clerk.auto_apply_statement(
            self.path,
            parsed_statement(lots=[{"ticker": "ZZZZ",
                                    "purchase_date": "12/20/2026",
                                    "shares": 1.0,
                                    "purchase_price": 10.0,
                                    "purchase_type": "Cash"}]),
            classified={"lots": [{"status": "new"}], "sales": [],
                        "splits": [], "unhandled": []})
        self.assertTrue(r["held"])
        applied = clerk.apply_proposal(
            self.path, r["proposal"]["id"],
            steward_check=lambda: {"ok": True, "summary": "pass"})
        self.assertEqual(applied["status"], "applied")
        self.assertTrue(applied["verified"])
        self.assertEqual(self.query(
            "SELECT COUNT(*) FROM lots WHERE ticker='ZZZZ'"), [(1,)])

    def test_direct_jason_instruction_applies_immediately(self):
        for kind, payload in [
                ("watchlist_add", {"ticker": "AAPL", "cik": 320193}),
                ("decision", {"date": "2026-12-25", "ticker": "NVO",
                              "action": "hold"}),
                ("cash_update", {"amount": 800.0,
                                 "as_of": "2026-12-31"})]:
            r = clerk.apply_direct(
                self.path, kind, payload, source="jason",
                steward_check=lambda: {"ok": True, "summary": "pass"})
            self.assertTrue(r["auto_applied"], kind)
            self.assertTrue(r["verified"], kind)
            self.assertEqual(r["proposal"]["status"], "applied")
        self.assertEqual(self.query(
            "SELECT COUNT(*) FROM watchlist WHERE ticker='AAPL'"),
            [(1,)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM decisions"),
                         [(1,)])
        # watchlist_remove direct too
        r = clerk.apply_direct(self.path, "watchlist_remove",
                               {"ticker": "AAPL"}, source="jason")
        self.assertTrue(r["auto_applied"])
        self.assertEqual(self.query(
            "SELECT COUNT(*) FROM watchlist WHERE ticker='AAPL'"),
            [(0,)])

    def test_untrusted_source_stays_gated(self):
        r = clerk.apply_direct(self.path, "watchlist_remove",
                               {"ticker": "ORCL"}, source="scout")
        self.assertFalse(r["auto_applied"])
        self.assertEqual(r["proposal"]["status"], "pending")
        self.assertEqual(self.query(
            "SELECT COUNT(*) FROM watchlist WHERE ticker='ORCL'"),
            [(1,)])

    def test_steward_failure_surfaces_not_undoes(self):
        def boom():
            raise RuntimeError("steward exploded")
        r = clerk.auto_apply_statement(
            self.path, parsed_statement(),
            classified={"lots": [{"status": "new"}], "sales": [],
                        "splits": [], "unhandled": []},
            steward_check=boom)
        self.assertTrue(r["auto_applied"])
        self.assertTrue(r["verified"])
        self.assertFalse(r["steward"]["ok"])
        self.assertIn("steward error", r["report"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM lots"),
                         [(2,)])
        r2 = clerk.apply_direct(
            self.path, "cash_update",
            {"amount": 900.0, "as_of": "2027-01-31"}, source="jason",
            steward_check=lambda: {"ok": False,
                                   "summary": "failed: refresh_fresh"})
        self.assertTrue(r2["auto_applied"])
        self.assertFalse(r2["steward"]["ok"])


if __name__ == "__main__":
    unittest.main()
