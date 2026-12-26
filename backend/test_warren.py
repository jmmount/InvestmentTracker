#!/usr/bin/env python3
"""Warren tests: sensitivity math + claims parsing. Fixture only.
Run: python3 -m unittest test_warren -v"""
import os
import sqlite3
import sys
import tempfile
import unittest

import warren

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..",
                                "refresh"))
from market_data.dcf import dcf_value as refresh_dcf  # noqa: E402

INPUTS = {"fcf": 1.0e9, "revenue_growth": 0.10, "cash": 2.0e9,
          "debt": 5.0e8, "shares": 1.0e8, "as_of": "2026-12-24"}


class SensitivityTests(unittest.TestCase):
    def test_base_matches_refresh_dcf(self):
        expected = refresh_dcf(INPUTS["fcf"],
                               INPUTS["revenue_growth"],
                               INPUTS["cash"], INPUTS["debt"],
                               INPUTS["shares"])
        s = warren.sensitivity(INPUTS, dcf=round(expected, 2))
        self.assertEqual(s["status"], "ok")
        self.assertAlmostEqual(s["base"]["value"], expected,
                               places=2)
        self.assertEqual(s["base"]["discount_rate"], 0.10)
        self.assertEqual(s["base"]["terminal_growth"], 0.03)
        # Matrix center cell is the base case.
        self.assertEqual(
            s["matrix_discount_x_terminal"]["10%"]["3%"],
            s["base"]["value"])

    def test_grid_directions(self):
        s = warren.sensitivity(INPUTS, dcf=100.0)
        disc = [x["value"] for x in s["discount_series"]]
        self.assertEqual(disc, sorted(disc, reverse=True))
        term = [x["value"] for x in s["terminal_series"]]
        self.assertEqual(term, sorted(term))
        grow = [x["value"] for x in s["growth_series"]]
        self.assertEqual(grow, sorted(grow))
        self.assertLess(s["range"]["low"], s["base"]["value"])
        self.assertGreater(s["range"]["high"], s["base"]["value"])

    def test_growth_clamped(self):
        s = warren.sensitivity({**INPUTS, "revenue_growth": 0.40},
                               dcf=100.0)
        self.assertEqual(s["base"]["revenue_growth"], 0.15)
        self.assertTrue(all(x["revenue_growth"] <= 0.15
                            for x in s["growth_series"]))
        s2 = warren.sensitivity({**INPUTS, "revenue_growth": -0.20},
                                dcf=100.0)
        self.assertEqual(s2["base"]["revenue_growth"], 0.0)

    def test_na_where_dcf_na(self):
        for note in ("financial — FCF-based DCF N/A",
                     "fund — DCF N/A"):
            s = warren.sensitivity(None, dcf=None, dcf_note=note)
            self.assertEqual(s["status"], "na")
            self.assertEqual(s["note"], note)
            self.assertIsNone(s["range"])

    def test_inputs_unavailable_not_fabricated(self):
        s = warren.sensitivity(None, dcf=134.58)
        self.assertEqual(s["status"], "inputs_unavailable")
        self.assertIsNone(s["base"])
        s = warren.sensitivity({**INPUTS, "fcf": -5}, dcf=10.0)
        self.assertEqual(s["status"], "inputs_unavailable")

    def test_for_ticker_live_read(self):
        path = os.path.join(tempfile.mkdtemp(), "x.db")
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE market_data (ticker TEXT, name TEXT,"
                   " price REAL, prev_close REAL, day_change_pct REAL,"
                   " week_close REAL, week_change_pct REAL,"
                   " graham REAL, graham_note TEXT, close_date TEXT,"
                   " updated_at TEXT)")
        db.execute("INSERT INTO market_data VALUES ('BAC','BofA',50,"
                   "49,2,48,4,NULL,'financial — FCF-based DCF N/A',"
                   "'2026-12-24','x')")
        db.execute("INSERT INTO market_data VALUES ('NVO','Novo',40,"
                   "39,2,38,4,134.58,'','2026-12-24','x')")
        db.commit()
        self.assertEqual(
            warren.sensitivity_for_ticker(db, "BAC")["status"], "na")
        self.assertEqual(
            warren.sensitivity_for_ticker(db, "NVO")["status"],
            "inputs_unavailable")
        db.execute("CREATE TABLE dcf_inputs (ticker TEXT PRIMARY KEY,"
                   " fcf REAL, revenue_growth REAL, cash REAL,"
                   " debt REAL, shares REAL, as_of TEXT)")
        db.execute("INSERT INTO dcf_inputs VALUES ('NVO',?,?,?,?,?,?)",
                   (INPUTS["fcf"], INPUTS["revenue_growth"],
                    INPUTS["cash"], INPUTS["debt"], INPUTS["shares"],
                    "2026-12-24"))
        db.commit()
        s = warren.sensitivity_for_ticker(db, "nvo")
        self.assertEqual(s["status"], "ok")
        self.assertEqual(s["ticker"], "NVO")
        db.close()


class ClaimsTests(unittest.TestCase):
    def test_parse_valid_claims_and_strip(self):
        text = ("NVO trades below its DCF of $134.58.\n"
                'CLAIMS_JSON: [{"ticker": "NVO", "field": "dcf",'
                ' "value": 134.58, "label": "DCF",'
                ' "as_of": "2026-12-24"}, {"ticker": null,'
                ' "field": "total_value", "value": 1000.0}]')
        clean, claims = warren.parse_claims(
            text, default_as_of="2026-12-24")
        self.assertNotIn("CLAIMS_JSON", clean)
        self.assertEqual(len(claims), 2)
        self.assertEqual(claims[0], {"ticker": "NVO", "field": "dcf",
                                     "value": 134.58, "label": "DCF",
                                     "as_of": "2026-12-24"})
        self.assertIsNone(claims[1]["ticker"])
        self.assertEqual(claims[1]["as_of"], "2026-12-24")

    def test_missing_claims_empty_never_crash(self):
        for text in ("Just prose, no claims.", "", None, 42,
                     "CLAIMS_JSON: not json",
                     "CLAIMS_JSON: [{\"ticker\": ]",
                     "CLAIMS_JSON: []"):
            clean, claims = warren.parse_claims(text)
            self.assertEqual(claims, [], repr(text))

    def test_invalid_claims_dropped(self):
        text = ('Reply.\nCLAIMS_JSON: ['
                '{"ticker": "NVO", "field": "dcf", "value": 1,'
                ' "label": "Graham number"},'
                '{"ticker": "NVO", "field": "pe_ratio", "value": 1},'
                '{"ticker": "not a ticker", "field": "price",'
                ' "value": 1},'
                '{"ticker": null, "field": "price", "value": 1},'
                '{"ticker": "NVO", "field": "price", "value": "40"},'
                '{"ticker": "NVO", "field": "price", "value": true},'
                '"junk",'
                '{"ticker": "nvo", "field": "price", "value": 39.61}]')
        _, claims = warren.parse_claims(text,
                                        default_as_of="2026-12-24")
        self.assertEqual(claims, [{"ticker": "NVO", "field": "price",
                                   "value": 39.61, "label": "price",
                                   "as_of": "2026-12-24"}])

    def test_claims_shape_matches_auditor(self):
        import finance_agents
        facts = {"close_date": "2026-12-24", "degraded": False,
                 "totals": {"total_value": 1000.0,
                            "holdings_value": 900.0,
                            "cash_balance": 100.0},
                 "positions": [{"ticker": "NVO", "price": 39.61,
                                "dcf": 134.58, "dcf_note": None}]}
        _, claims = warren.parse_claims(
            'x\nCLAIMS_JSON: [{"ticker": "NVO", "field": "dcf",'
            ' "value": 134.58, "label": "DCF",'
            ' "as_of": "2026-12-24"}]')
        result = finance_agents.auditor_check(facts, claims)
        self.assertTrue(result["ok"])
        self.assertEqual(result["counts"]["verified"], 1)


if __name__ == "__main__":
    unittest.main()
