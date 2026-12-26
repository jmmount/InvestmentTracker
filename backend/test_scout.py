#!/usr/bin/env python3
"""Unit tests for scout (finance agents Step 3). Fixture DB only —
no live DB, no network.
Run: python3 -m unittest backend.test_scout
(or from backend/: python3 -m unittest test_scout)"""
import math
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scout  # noqa: E402


def fresh_db():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE price_history (ticker TEXT, date TEXT,"
               " close REAL, PRIMARY KEY (ticker, date))")
    db.execute("CREATE TABLE dcf_history (ticker TEXT, date TEXT,"
               " dcf REAL, inputs_hash TEXT,"
               " PRIMARY KEY (ticker, date))")
    return db


def card(**kw):
    base = {"ticker": "NVO", "kind": "earnings",
            "headline": "NVO beats Q4, raises guidance",
            "source_url": "https://example.com/nvo-q4",
            "published_date": "2026-12-24",
            "relevance": "Holding; guidance up.",
            "suggested_next_step": "ask_warren"}
    base.update(kw)
    return base


def seed_history(db, ticker, points):
    for date, price, dcf in points:
        db.execute("INSERT INTO price_history VALUES (?,?,?)",
                   (ticker, date, price))
        db.execute("INSERT INTO dcf_history VALUES (?,?,?,?)",
                   (ticker, date, dcf, "h"))
    db.commit()


class IngestTests(unittest.TestCase):
    def test_accept_and_list_new(self):
        db = fresh_db()
        r = scout.ingest_findings(db, [card()])
        self.assertEqual(len(r["accepted"]), 1)
        self.assertEqual(r["accepted"][0]["status"], "new")
        listed = scout.list_findings(db, "new")
        self.assertEqual(len(listed["findings"]), 1)

    def test_dedupe_same_story(self):
        db = fresh_db()
        scout.ingest_findings(db, [card()])
        r = scout.ingest_findings(db, [card()])
        self.assertEqual(len(r["accepted"]), 0)
        self.assertEqual(len(r["duplicates"]), 1)

    def test_dedupe_survives_briefed(self):
        # No repeating a story already briefed.
        db = fresh_db()
        fid = scout.ingest_findings(db, [card()])["accepted"][0]["id"]
        scout.set_status(db, fid, "briefed")
        r = scout.ingest_findings(db, [card()])
        self.assertEqual(len(r["duplicates"]), 1)
        self.assertEqual(
            len(scout.list_findings(db, "new")["findings"]), 0)

    def test_bar_rejections(self):
        db = fresh_db()
        cases = [
            card(kind="market_commentary"),          # off-bar kind
            card(source_url=None),                    # unsourced news
            card(published_date=None),                # undated
            card(headline="  "),                      # no headline
            card(kind="mover_cause", relevance=None),  # move, no cause
            card(kind="mover_cause", source_url=None),
            card(suggested_next_step="buy"),          # never a trade
        ]
        r = scout.ingest_findings(db, cases)
        self.assertEqual(len(r["accepted"]), 0)
        self.assertEqual(len(r["rejected"]), len(cases))

    def test_mover_cause_with_cause_accepted(self):
        db = fresh_db()
        r = scout.ingest_findings(db, [card(
            kind="mover_cause",
            headline="NVO +4.1% on Glemway approval",
            relevance="Approval announced pre-market.")])
        self.assertEqual(len(r["accepted"]), 1)

    def test_status_transitions(self):
        db = fresh_db()
        fid = scout.ingest_findings(db, [card()])["accepted"][0]["id"]
        self.assertTrue(scout.set_status(db, fid, "dismissed")["ok"])
        self.assertEqual(
            scout.list_findings(db, "dismissed")["findings"][0]["id"],
            fid)
        self.assertFalse(scout.set_status(db, 9999, "briefed")["ok"])
        self.assertFalse(scout.set_status(db, fid, "acted")["ok"])
        self.assertFalse(scout.list_findings(db, "bogus")["ok"])


class DetectorTests(unittest.TestCase):
    def test_crossing_below_and_above(self):
        db = fresh_db()
        seed_history(db, "KO", [("2026-12-23", 105.0, 100.0),
                                ("2026-12-24", 95.0, 100.0)])
        seed_history(db, "PR", [("2026-12-23", 18.0, 20.0),
                                ("2026-12-24", 21.0, 20.0)])
        seed_history(db, "UMC", [("2026-12-23", 10.0, 20.0),
                                 ("2026-12-24", 11.0, 20.0)])
        found = scout.detect_crossings(db, ["KO", "PR", "UMC"])
        self.assertEqual({f["ticker"] for f in found}, {"KO", "PR"})
        r = scout.ingest_findings(db, found)
        self.assertEqual(len(r["accepted"]), 2)
        # Same crossing re-detected next refresh dedupes.
        r2 = scout.ingest_findings(
            db, scout.detect_crossings(db, ["KO", "PR"]))
        self.assertEqual(len(r2["duplicates"]), 2)

    def test_mover_flag(self):
        snap = {"market_as_of": "2026-12-24", "positions": [
            {"ticker": "STRL", "price": 292.81,
             "day_change_pct": -3.4},
            {"ticker": "KO", "price": 94.07, "day_change_pct": 0.5},
            {"ticker": "BAC", "price": 47.45,
             "day_change_pct": None}]}
        found = scout.detect_movers(snap)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["suggested_next_step"], "find_cause")
        self.assertIn("cause needed", found[0]["headline"])

    def test_convergence_change_needs_history(self):
        db = fresh_db()
        seed_history(db, "NVO", [("2026-12-23", 40.0, 100.0),
                                 ("2026-12-24", 41.0, 100.0)])
        self.assertEqual(
            scout.detect_convergence_changes(db, ["NVO"]), [])

    def test_fair_band_entry(self):
        db = fresh_db()
        # 30 points rising from ratio 0.70 into the band on the last.
        pts = []
        for i in range(30):
            ratio = 0.70 + 0.005 * i
            pts.append((f"2026-11-{i + 1:02d}" if i < 30 else
                        "2026-12-01", ratio * 100, 100.0))
        pts[-2] = ("2026-11-29", 84.0, 100.0)   # ratio 0.84, outside
        pts[-1] = ("2026-11-30", 86.0, 100.0)   # ratio 0.86, inside
        seed_history(db, "NVO", pts)
        found = scout.detect_convergence_changes(db, ["NVO"])
        self.assertEqual(len(found), 1)
        self.assertIn("fair band", found[0]["headline"])

    def test_summary_shape_and_detector_run(self):
        db = fresh_db()
        seed_history(db, "KO", [("2026-12-23", 105.0, 100.0),
                                ("2026-12-24", 95.0, 100.0)])
        snap = {"market_as_of": "2026-12-24", "positions": [
            {"ticker": "KO", "price": 95.0, "day_change_pct": -2.5}]}
        s = scout.scout_summary(db, snap)
        self.assertEqual(s["agent"], "scout")
        self.assertIsNone(s["error"])
        # Crossing + mover flag.
        self.assertEqual(s["new_count"], 2)
        self.assertEqual(s["detectors"]["accepted"], 2)
        # Second run: everything dedupes, count unchanged.
        s2 = scout.scout_summary(db, snap)
        self.assertEqual(s2["new_count"], 2)
        self.assertEqual(s2["detectors"]["duplicates"], 2)


class FeedCompletionTests(unittest.TestCase):
    def test_batch_ingest_contract(self):
        db = fresh_db()
        cards = [card(headline=f"NVO story {i}",
                      source_url=f"https://example.com/{i}")
                 for i in range(3)]
        r = scout.ingest_findings(db, cards)
        self.assertEqual(len(r["accepted"]), 3)
        # Non-list and oversized batches rejected whole.
        self.assertEqual(
            len(scout.ingest_findings(db, {"x": 1})["rejected"]), 1)
        big = [card(headline=f"s{i}") for i in range(scout.MAX_BATCH + 1)]
        r = scout.ingest_findings(db, big)
        self.assertEqual(len(r["accepted"]), 0)
        self.assertIn("split", r["rejected"][0]["error"])

    def test_ingest_validation_dates_tickers_sources(self):
        db = fresh_db()
        cases = [
            card(ticker="not a ticker"),
            card(published_date="12/24/2026"),
            card(published_date="2026-02-30"),
            card(source_url="example.com/no-scheme"),
            card(kind="mover_cause",
                 headline="NVO moved — cause needed",
                 relevance="cause needed",
                 source_url="https://example.com/x"),
            card(kind="mover_cause",
                 headline="NVO +4% on approval",
                 relevance="Approval.",
                 source_url="detector://snapshot-movers"),
        ]
        r = scout.ingest_findings(db, cases)
        self.assertEqual(len(r["accepted"]), 0, r)
        self.assertEqual(len(r["rejected"]), len(cases))

    def test_detector_flag_still_ingests_and_dedupes(self):
        db = fresh_db()
        snap = {"market_as_of": "2026-12-24", "positions": [
            {"ticker": "STRL", "price": 292.81,
             "day_change_pct": -3.4}]}
        flags = scout.detect_movers(snap)
        self.assertEqual(
            len(scout.ingest_findings(db, flags)["accepted"]), 1)
        self.assertEqual(
            len(scout.ingest_findings(db, flags)["duplicates"]), 1)

    def test_batch_briefed_and_dismiss(self):
        db = fresh_db()
        ids = [c["id"] for c in scout.ingest_findings(db, [
            card(headline=f"NVO story {i}",
                 source_url=f"https://example.com/{i}")
            for i in range(3)])["accepted"]]
        r = scout.set_status_batch(db, ids[:2], "briefed")
        self.assertTrue(r["ok"])
        self.assertEqual([c["id"] for c in r["updated"]], ids[:2])
        self.assertEqual(
            [c["id"] for c in
             scout.list_findings(db, "new")["findings"]], [ids[2]])
        r = scout.set_status_batch(db, [ids[2]], "dismissed")
        self.assertTrue(r["ok"])
        self.assertEqual(
            len(scout.list_findings(db, "dismissed")["findings"]), 1)
        # Briefed story never re-enters as new (no-repeat).
        r = scout.ingest_findings(db, [card(
            headline="NVO story 0",
            source_url="https://example.com/0")])
        self.assertEqual(len(r["duplicates"]), 1)

    def test_batch_status_errors_reported(self):
        db = fresh_db()
        fid = scout.ingest_findings(db, [card()])["accepted"][0]["id"]
        r = scout.set_status_batch(db, [fid, 9999], "briefed")
        self.assertFalse(r["ok"])
        self.assertEqual(r["not_found"], [9999])
        self.assertEqual(len(r["updated"]), 1)  # known id still done
        for bad_ids, status in [([], "briefed"), ("1", "briefed"),
                                ([True], "briefed"), ([fid], "acted")]:
            self.assertFalse(
                scout.set_status_batch(db, bad_ids, status)["ok"])


if __name__ == "__main__":
    unittest.main()
