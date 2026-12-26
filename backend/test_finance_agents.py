#!/usr/bin/env python3
"""Unit tests for finance_agents (Steward + DCF convergence).
Synthetic series only — no live DB, no network.
Run: python3 -m unittest backend.test_finance_agents
(or from backend/: python3 -m unittest test_finance_agents)"""
import math
import os
import sqlite3
import sys
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import finance_agents as fa  # noqa: E402

ET = ZoneInfo("America/New_York")


def series(n, price_fn, dcf_fn=lambda i: 100.0):
    return [(f"2026-01-{(i % 28) + 1:02d}", price_fn(i), dcf_fn(i))
            for i in range(n)]


class ConvergenceTests(unittest.TestCase):
    def test_converging_below_dcf(self):
        # Price rises steadily toward a flat $100 DCF.
        pts = series(60, lambda i: 62 * math.exp(0.002 * i))
        r = fa.convergence(pts)
        self.assertEqual(r["status"], "ok")
        p = r["primary"]
        self.assertEqual(p["window"], 60)
        self.assertEqual(p["classification"], "Converging")
        self.assertGreater(p["closing_pts_wk"], 0.2)
        self.assertGreater(p["r2"], 0.9)
        self.assertIsNotNone(p["eta_weeks"])
        # Decomposition: all price, no DCF revision.
        self.assertAlmostEqual(
            p["decomposition"]["dcf_revision_pts"], 0.0, places=1)
        self.assertLess(p["decomposition"]["price_move_pts"], 0)

    def test_diverging_below_dcf(self):
        pts = series(60, lambda i: 80 * math.exp(-0.002 * i))
        p = fa.convergence(pts)["primary"]
        self.assertEqual(p["classification"], "Diverging")
        self.assertIsNone(p["eta_weeks"])

    def test_flat(self):
        pts = series(60, lambda i: 62.0)
        r = fa.convergence(pts)
        self.assertEqual(r["gap_pct"], -38.0)
        self.assertEqual(r["primary"]["classification"], "Flat")
        self.assertIsNone(r["primary"]["eta_weeks"])

    def test_dcf_revision_step_decomposition(self):
        # Price flat; DCF cut from 100 to 80 halfway — gap closes
        # because the estimate fell, and decomposition must say so.
        pts = series(60, lambda i: 62.0,
                     lambda i: 100.0 if i < 30 else 80.0)
        r = fa.convergence(pts)
        d = r["primary"]["decomposition"]
        self.assertAlmostEqual(d["price_move_pts"], 0.0, places=1)
        self.assertLess(d["dcf_revision_pts"], -20)
        self.assertTrue(any(s["dcf_revision"] for s in r["series"]))

    def test_insufficient_history_collecting(self):
        r = fa.convergence(series(7, lambda i: 62.0))
        self.assertEqual(r["status"], "collecting")
        self.assertEqual(r["days"], 7)
        self.assertIsNone(r["primary"])
        self.assertEqual(r["gap_pct"], -38.0)

    def test_no_history(self):
        self.assertEqual(fa.convergence([])["status"], "no_history")

    def test_eta_gated_by_r2(self):
        # Converging on average but very noisy: ETA must be withheld.
        pts = series(60, lambda i: 62 * math.exp(0.001 * i)
                     * (1.25 if i % 2 else 0.8))
        p = fa.convergence(pts)["primary"]
        if p["classification"] == "Converging":
            self.assertLess(p["r2"], 0.4)
            self.assertIsNone(p["eta_weeks"])

    def test_above_dcf_converging_down(self):
        # Price above DCF falling toward it is also Converging.
        pts = series(60, lambda i: 140 * math.exp(-0.002 * i))
        p = fa.convergence(pts)["primary"]
        self.assertEqual(p["classification"], "Converging")
        self.assertIsNotNone(p["eta_weeks"])

    def test_windows_present(self):
        r = fa.convergence(series(130, lambda i: 62.0))
        self.assertEqual(sorted(r["windows"]), ["120", "20", "60"])
        self.assertEqual(r["primary"]["window"], 60)


def make_db():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE price_history (ticker TEXT, date TEXT,"
               " close REAL, PRIMARY KEY (ticker, date))")
    db.execute("INSERT INTO price_history VALUES"
               " ('^GSPC', '2026-12-24', 7000)")
    return db


def good_snapshot(now):
    return {
        "refreshed_at": now.strftime("%Y-%m-%d %H:%M %Z"),
        "market_as_of": "2026-12-24",
        "total_value": 1100.0, "holdings_value": 1000.0,
        "cash_balance": 100.0, "cash_as_of": "2026-11-30",
        "holdings_cost": 900.0, "total_cost": 1000.0,
        "total_gain": 100.0,
        "positions": [
            {"ticker": "NVO", "price": 40.0, "value": 400.0,
             "dcf": 90.0, "dcf_note": ""},
            {"ticker": "BAC", "price": 47.0, "value": 600.0,
             "dcf": None,
             "dcf_note": "financial — FCF-based DCF N/A"},
        ],
    }


class StewardTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 25, 5, 0, tzinfo=ET)
        self.db = make_db()

    def check(self, snap, name):
        r = fa.steward_checks(self.db, snap, now=self.now)
        return r, next(c for c in r["checks"] if c["name"] == name)

    def test_all_pass(self):
        r = fa.steward_checks(self.db, good_snapshot(self.now),
                              now=self.now)
        self.assertTrue(r["ok"], r["summary"])

    def test_stale_refresh_fails(self):
        snap = good_snapshot(self.now - timedelta(days=10))
        r, c = self.check(snap, "refresh_fresh")
        self.assertFalse(c["ok"])
        self.assertFalse(r["ok"])

    def test_unpriced_position_fails(self):
        snap = good_snapshot(self.now)
        snap["positions"][0]["price"] = None
        snap["positions"][0]["value"] = None
        _, c = self.check(snap, "positions_priced")
        self.assertFalse(c["ok"])
        self.assertEqual(c["offenders"], ["NVO"])

    def test_missing_cash_fails(self):
        snap = good_snapshot(self.now)
        snap["cash_balance"] = 0
        snap["cash_as_of"] = None
        _, c = self.check(snap, "cash_present_dated")
        self.assertFalse(c["ok"])

    def test_double_added_cash_fails(self):
        snap = good_snapshot(self.now)
        snap["total_value"] = 1200.0  # cash added twice
        _, c = self.check(snap, "total_is_holdings_plus_cash")
        self.assertFalse(c["ok"])

    def test_gain_including_cash_fails(self):
        snap = good_snapshot(self.now)
        snap["total_gain"] = 200.0  # cash counted as gain
        _, c = self.check(snap, "gain_holdings_only")
        self.assertFalse(c["ok"])

    def test_missing_dcf_without_reason_fails(self):
        snap = good_snapshot(self.now)
        snap["positions"][0]["dcf"] = None
        snap["positions"][0]["dcf_note"] = "lookup failed: timeout"
        _, c = self.check(snap, "dcf_present_or_na")
        self.assertFalse(c["ok"])
        self.assertEqual(c["offenders"], ["NVO"])

    def test_stale_benchmark_fails(self):
        snap = good_snapshot(self.now)
        snap["market_as_of"] = "2026-12-24"
        self.db.execute("UPDATE price_history SET date='2026-12-01'")
        _, c = self.check(snap, "benchmark_current")
        self.assertFalse(c["ok"])


class TableTests(unittest.TestCase):
    def test_record_and_read_back(self):
        db = make_db()
        for i in range(25):
            db.execute("INSERT INTO price_history VALUES (?,?,?)",
                       ("NVO", f"2026-02-{i + 1:02d}", 62.0))
        n = fa.record_dcf_history(db, [
            ("NVO", f"2026-02-{i + 1:02d}", 100.0, "")
            for i in range(25)] + [
            ("BAC", "2026-02-01", None, "financial — DCF N/A")])
        self.assertEqual(n, 25)
        r = fa.convergence_for_ticker(db, "NVO")
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["primary"]["window"], 20)
        self.assertEqual(
            fa.convergence_for_ticker(db, "BAC")["status"],
            "no_history")
        fa.log_agent_run(db, "steward", "pass", "2026-12-25",
                         {"ok": True})
        row = db.execute("SELECT agent, status FROM agent_runs"
                         ).fetchone()
        self.assertEqual(row, ("steward", "pass"))


class AgentRunsTests(unittest.TestCase):
    def test_list_agent_runs_newest_first(self):
        db = sqlite3.connect(":memory:")
        self.assertEqual(fa.list_agent_runs(db), [])  # no table yet
        fa.log_agent_run(db, "steward", "pass", input_ref="2026-12-24",
                         output={"summary": "all checks pass"})
        fa.log_agent_run(db, "scout", "pass",
                         output={"accepted": 2})
        runs = fa.list_agent_runs(db, limit=1)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["agent"], "scout")
        self.assertEqual(runs[0]["output"], {"accepted": 2})
        runs = fa.list_agent_runs(db, limit="bogus")
        self.assertEqual([r["agent"] for r in runs],
                         ["scout", "steward"])


if __name__ == "__main__":
    unittest.main()


def snapshot_fixture(steward_ok=True):
    return {
        "as_of": "2026-12-25", "market_as_of": "2026-12-24",
        "refreshed_at": "2026-12-25 04:30 EST",
        "total_value": 6675.87, "holdings_value": 6060.08,
        "cash_balance": 615.79, "cash_as_of": "2026-11-30",
        "total_cost": 5572.08, "holdings_cost": 4956.29,
        "total_gain": 1103.79, "total_gain_pct": 19.81,
        "steward": {"ok": steward_ok,
                    "summary": "all checks pass" if steward_ok
                    else "failed: refresh_fresh",
                    "checks": [{"name": "refresh_fresh",
                                "ok": steward_ok}]},
        "positions": [
            {"ticker": "NVO", "name": "Novo Nordisk", "price": 39.61,
             "value": 3214.0, "day_change_pct": -2.5,
             "week_change_pct": -8.0, "dcf": 134.58,
             "dcf_note": None,
             "convergence": {"status": "collecting", "days": 1,
                             "gap_pct": -70.57}},
            {"ticker": "BAC", "name": "Bank of America", "price": 47.45,
             "value": 15870.0, "day_change_pct": 0.4,
             "week_change_pct": 2.91, "dcf": None,
             "dcf_note": "DCF N/A: financial",
             "convergence": {"status": "na", "days": 0}},
            {"ticker": "FBNDX", "name": "Fidelity Bond", "price": 10.0,
             "value": 1000.0, "day_change_pct": 3.1,
             "week_change_pct": 0.5, "dcf": None,
             "dcf_note": "DCF N/A: fund",
             "convergence": {"status": "na", "days": 0}},
            {"ticker": "KO", "name": "Coca-Cola", "price": 94.07,
             "value": 45108.0, "day_change_pct": 1.9,
             "week_change_pct": 1.38, "dcf": 11.79,
             "dcf_note": None,
             "convergence": {"status": "collecting", "days": 1,
                             "gap_pct": 698.0}},
        ],
    }


class ReporterTests(unittest.TestCase):
    def test_fact_set_selection(self):
        f = fa.reporter_facts(snapshot_fixture())
        self.assertFalse(f["degraded"])
        self.assertIsNone(f["warning"])
        self.assertEqual(f["close_date"], "2026-12-24")
        self.assertEqual(f["totals"]["total_value"], 6675.87)
        # Movers >2% only, sorted by magnitude; KO 1.9% excluded.
        self.assertEqual([m["ticker"] for m in f["movers"]],
                         ["FBNDX", "NVO"])
        # Buy candidates price<DCF only (NVO yes, KO no, BAC N/A).
        self.assertEqual([b["ticker"] for b in f["buy_candidates"]],
                         ["NVO"])
        # Friday list: stocks only, funds excluded, BAC DCF N/A,
        # reason flag only below -7% week.
        friday = {r["ticker"]: r for r in f["friday_list"]}
        self.assertEqual(set(friday), {"NVO", "BAC", "KO"})
        self.assertEqual(friday["BAC"]["dcf_label"], "DCF N/A")
        self.assertTrue(friday["NVO"]["needs_reason"])
        self.assertFalse(friday["KO"]["needs_reason"])

    def test_steward_fail_degrades(self):
        f = fa.reporter_facts(snapshot_fixture(steward_ok=False))
        self.assertTrue(f["degraded"])
        self.assertEqual(f["steward"]["failed_checks"],
                         ["refresh_fresh"])
        self.assertIn("refresh_fresh", f["warning"])
        self.assertIn("STALE/DEGRADED", f["warning"])

    def test_missing_steward_degrades(self):
        snap = snapshot_fixture()
        del snap["steward"]
        f = fa.reporter_facts(snap)
        self.assertTrue(f["degraded"])
        self.assertEqual(f["steward"]["failed_checks"],
                         ["steward_missing"])


class AuditorTests(unittest.TestCase):
    def setUp(self):
        self.facts = fa.reporter_facts(snapshot_fixture())

    def test_verified_claims(self):
        r = fa.auditor_check(self.facts, [
            {"field": "total_value", "value": 6675.87},
            {"ticker": "NVO", "field": "price", "value": 39.61,
             "as_of": "2026-12-24"},
            {"ticker": "NVO", "field": "dcf", "value": 134.58,
             "label": "DCF"},
        ])
        self.assertTrue(r["ok"])
        self.assertEqual(r["counts"]["verified"], 3)

    def test_corrected_claim(self):
        r = fa.auditor_check(self.facts, [
            {"ticker": "KO", "field": "price", "value": 90.0}])
        self.assertTrue(r["ok"])  # corrected, not blocked
        res = r["results"][0]
        self.assertEqual(res["status"], "corrected")
        self.assertEqual(res["source_value"], 94.07)

    def test_blocked_graham_label_and_na_dcf(self):
        r = fa.auditor_check(self.facts, [
            {"ticker": "NVO", "field": "dcf", "value": 134.58,
             "label": "Graham number"},
            {"ticker": "BAC", "field": "dcf", "value": 55.0,
             "label": "DCF"},
        ])
        self.assertFalse(r["ok"])
        self.assertEqual(r["counts"]["blocked"], 2)

    def test_blocked_wrong_close_date_and_unknown(self):
        r = fa.auditor_check(self.facts, [
            {"ticker": "NVO", "field": "price", "value": 39.61,
             "as_of": "2026-12-25"},
            {"ticker": "ZZZ", "field": "price", "value": 1.0},
        ])
        self.assertFalse(r["ok"])
        self.assertEqual(r["counts"]["blocked"], 2)
        self.assertEqual(r["results"][0]["source_value"],
                         "2026-12-24")

    def test_cash_double_add_named(self):
        r = fa.auditor_check(self.facts, [
            {"field": "total_value",
             "value": round(6060.08 + 2 * 615.79, 2)}])
        res = r["results"][0]
        self.assertEqual(res["status"], "corrected")
        self.assertIn("double-adds cash", res["detail"])
        self.assertEqual(res["source_value"], 6675.87)
        self.assertTrue(r["cash_arithmetic_ok"])
