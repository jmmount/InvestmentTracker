#!/usr/bin/env python3
"""Finance agents Step 3 (Jason, 2026-12-25): Scout.

Scout watches holdings + watchlist between briefings and speaks only
above the bar: earnings/guidance, dividend changes, major analyst
actions, thesis-changing filings, price crossing DCF, a mover >2%
*with* a real cause. The LLM search happens Muse-side; this module
is the machinery it feeds — structured finding cards with dedupe and
bar enforcement, plus deterministic detectors (DCF crossing, mover
needing a cause, convergence classification change / fair-band
entry) that create findings through the same dedupe path.

Forbidden by design: repeating a story already briefed (dedupe_key),
reporting a price move as news (mover_cause requires a cause and a
source; the detector only flags "cause needed"), general market
commentary (kinds are a closed list). Scout never trades, sends, or
mutates portfolio data — findings are its only write.
Design: ~/workspace/investments/finance-agents-design-2026-12-25.md
"""
import hashlib
import re
import os
import shutil
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import finance_agents

ET = ZoneInfo("America/New_York")

# The bar: closed kind list. Anything else is general commentary and
# is rejected at ingest, not filtered later.
KINDS = ("earnings", "guidance", "dividend", "analyst", "filing",
         "price_cross_dcf", "mover_cause")
STATUSES = ("new", "briefed", "dismissed")
NEXT_STEPS = ("none", "ask_warren", "review_dcf", "find_cause")
MOVER_THRESHOLD_PCT = 2.0
FAIR_BAND = (0.85, 1.15)  # price/dcf ratio ~ fairly priced
TICKER_RE = re.compile(r"^[A-Z]{1,6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_BATCH = 100       # ingest cards per call (Muse-side routine)
MAX_STATUS_BATCH = 200


# --- table ----------------------------------------------------------------

def ensure_findings_table(db, db_path=None):
    """Create findings on first use, backup first when the DB file is
    known (same structural-change rule as finance_agents)."""
    have = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table'"
        " AND name='findings'").fetchone()
    if have:
        return
    if db_path and os.path.exists(db_path):
        backup = (str(db_path) + ".bak-scout-"
                  + datetime.now(ET).strftime("%Y%m%d-%H%M%S"))
        shutil.copyfile(db_path, backup)
    db.execute(
        "CREATE TABLE IF NOT EXISTS findings ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " ticker TEXT NOT NULL, kind TEXT NOT NULL,"
        " headline TEXT NOT NULL, source_url TEXT,"
        " published_date TEXT NOT NULL, relevance TEXT,"
        " suggested_next_step TEXT NOT NULL DEFAULT 'none',"
        " status TEXT NOT NULL DEFAULT 'new',"
        " dedupe_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)")
    db.commit()


def _dedupe_key(ticker, kind, published_date, headline):
    digest = hashlib.sha256(
        f"{ticker}|{kind}|{published_date}|{headline.strip().lower()}"
        .encode()).hexdigest()[:24]
    return f"{ticker}:{kind}:{published_date}:{digest}"


def _row_to_card(row):
    cols = ("id", "ticker", "kind", "headline", "source_url",
            "published_date", "relevance", "suggested_next_step",
            "status", "dedupe_key", "created_at")
    return dict(zip(cols, row))


_SELECT = ("SELECT id, ticker, kind, headline, source_url,"
           " published_date, relevance, suggested_next_step, status,"
           " dedupe_key, created_at FROM findings")


# --- ingest -----------------------------------------------------------------

def validate_finding(f):
    """-> error string or None. The bar, enforced at the door."""
    if not isinstance(f, dict):
        return "finding must be an object"
    ticker = (f.get("ticker") or "").strip().upper() \
        if isinstance(f.get("ticker"), str) else ""
    if not TICKER_RE.match(ticker):
        return "ticker must be a symbol like NVO"
    kind = f.get("kind")
    if kind not in KINDS:
        return f"kind must be one of {', '.join(KINDS)}"
    if not (f.get("headline") or "").strip():
        return "headline required"
    published = f.get("published_date")
    if not isinstance(published, str) or not DATE_RE.match(published):
        return "published_date must be YYYY-MM-DD (no undated findings)"
    try:
        datetime.strptime(published, "%Y-%m-%d")
    except ValueError:
        return "published_date is not a real calendar date"
    source = f.get("source_url")
    if source is not None and not (
            isinstance(source, str)
            and source.startswith(("https://", "http://",
                                   "detector://"))):
        return "source_url must be an http(s) URL"
    # A price move alone is not news: mover_cause needs the cause in
    # relevance and a source to check it against.
    if kind == "mover_cause":
        if not (f.get("relevance") or "").strip():
            return "mover_cause requires a cause in relevance"
        if not (f.get("source_url") or "").strip():
            return "mover_cause requires source_url"
        # The detector's own flag (cause needed, find_cause) is the
        # one mover_cause without a real cause; an external card
        # claiming a cause must actually state one, sourced.
        is_flag = ((f.get("source_url") or "")
                   .startswith("detector://")
                   and (f.get("suggested_next_step") == "find_cause"))
        if not is_flag and "cause needed" in (
                (f.get("headline") or "") + " "
                + (f.get("relevance") or "")).lower():
            return ("mover_cause requires the actual cause, not a "
                    "'cause needed' flag")
        if not is_flag and (f.get("source_url") or "").startswith(
                "detector://"):
            return "mover_cause requires a real http(s) source"
    elif kind != "price_cross_dcf":
        # News kinds must cite where they came from. price_cross_dcf
        # is exempt: its source is our own dcf_history.
        if not (f.get("source_url") or "").strip():
            return f"{kind} requires source_url"
    step = f.get("suggested_next_step") or "none"
    if step not in NEXT_STEPS:
        return f"suggested_next_step must be one of {', '.join(NEXT_STEPS)}"
    return None


def ingest_findings(db, findings, db_path=None):
    """Insert finding cards, deduped on dedupe_key. A repeat of an
    already-briefed story is a duplicate, not a new finding — that
    is the no-repeat rule. -> {accepted, duplicates, rejected}."""
    if findings is not None and not isinstance(findings, list):
        return {"accepted": [], "duplicates": [],
                "rejected": [{"finding": findings,
                              "error": "findings must be a list"}]}
    if findings and len(findings) > MAX_BATCH:
        return {"accepted": [], "duplicates": [],
                "rejected": [{"finding": None,
                              "error": f"batch over {MAX_BATCH} "
                                       "findings — split it"}]}
    ensure_findings_table(db, db_path)
    accepted, duplicates, rejected = [], [], []
    now = datetime.now(ET).strftime("%Y-%m-%d %H:%M %Z")
    for f in findings or []:
        err = validate_finding(f)
        if err:
            rejected.append({"finding": f, "error": err})
            continue
        ticker = f["ticker"].strip().upper()
        key = f.get("dedupe_key") or _dedupe_key(
            ticker, f["kind"], f["published_date"], f["headline"])
        cur = db.execute(
            "INSERT OR IGNORE INTO findings (ticker, kind, headline,"
            " source_url, published_date, relevance,"
            " suggested_next_step, status, dedupe_key, created_at)"
            " VALUES (?,?,?,?,?,?,?,'new',?,?)",
            (ticker, f["kind"], f["headline"].strip(),
             f.get("source_url"), f["published_date"],
             f.get("relevance"),
             f.get("suggested_next_step") or "none", key, now))
        if cur.rowcount:
            accepted.append(_row_to_card(db.execute(
                _SELECT + " WHERE id=?", (cur.lastrowid,)).fetchone()))
        else:
            duplicates.append({"dedupe_key": key, "ticker": ticker,
                               "kind": f["kind"]})
    db.commit()
    return {"accepted": accepted, "duplicates": duplicates,
            "rejected": rejected}


def list_findings(db, status="new", limit=100):
    ensure_findings_table(db)
    if status not in STATUSES + ("all",):
        return {"ok": False,
                "error": f"status must be one of {', '.join(STATUSES)}, all"}
    if status == "all":
        rows = db.execute(_SELECT + " ORDER BY published_date DESC,"
                          " id DESC LIMIT ?", (limit,)).fetchall()
    else:
        rows = db.execute(_SELECT + " WHERE status=? ORDER BY"
                          " published_date DESC, id DESC LIMIT ?",
                          (status, limit)).fetchall()
    return {"ok": True, "status": status,
            "findings": [_row_to_card(r) for r in rows]}


def set_status(db, finding_id, status):
    """new -> briefed/dismissed (and back to new if Jason wants a
    second look). Unknown id is an error, never a silent no-op."""
    ensure_findings_table(db)
    if status not in STATUSES:
        return {"ok": False,
                "error": f"status must be one of {', '.join(STATUSES)}"}
    cur = db.execute("UPDATE findings SET status=? WHERE id=?",
                     (status, finding_id))
    db.commit()
    if not cur.rowcount:
        return {"ok": False, "error": "not_found"}
    return {"ok": True, "finding": _row_to_card(db.execute(
        _SELECT + " WHERE id=?", (finding_id,)).fetchone())}


def set_status_batch(db, finding_ids, status):
    """Batch mark-briefed / dismiss for the briefing routine: one
    call after consuming new_findings. Unknown ids are reported in
    not_found, never silently dropped; known ids still update."""
    ensure_findings_table(db)
    if status not in STATUSES:
        return {"ok": False,
                "error": f"status must be one of {', '.join(STATUSES)}"}
    if not isinstance(finding_ids, list) or not finding_ids:
        return {"ok": False, "error": "ids must be a non-empty list"}
    if len(finding_ids) > MAX_STATUS_BATCH:
        return {"ok": False,
                "error": f"batch over {MAX_STATUS_BATCH} ids"}
    ids = []
    for i in finding_ids:
        if isinstance(i, bool) or not isinstance(i, int):
            return {"ok": False, "error": "ids must be integers"}
        if i not in ids:
            ids.append(i)
    updated, not_found = [], []
    for fid in ids:
        cur = db.execute("UPDATE findings SET status=? WHERE id=?",
                         (status, fid))
        if cur.rowcount:
            updated.append(_row_to_card(db.execute(
                _SELECT + " WHERE id=?", (fid,)).fetchone()))
        else:
            not_found.append(fid)
    db.commit()
    return {"ok": not not_found, "status": status,
            "updated": updated, "not_found": not_found}


# --- deterministic detectors ------------------------------------------------
# These read the snapshot + dcf_history and create findings through
# the same ingest path, so dedupe and the bar apply uniformly.
# Detector findings cite our own data as source (source_url None,
# relevance carries the numbers).

def _dcf_points(db, ticker):
    try:
        return db.execute(
            "SELECT d.date, p.close, d.dcf FROM dcf_history d"
            " JOIN price_history p"
            "   ON p.ticker = d.ticker AND p.date = d.date"
            " WHERE d.ticker=? ORDER BY d.date", (ticker,)).fetchall()
    except sqlite3.Error:
        return []


def detect_crossings(db, tickers):
    """Price crossing DCF in either direction between the last two
    dcf_history rows. Ratio sign change around 1.00 only — drifting
    inside the fair band is not a crossing."""
    out = []
    for ticker in tickers:
        pts = _dcf_points(db, ticker)
        if len(pts) < 2:
            continue
        (d0, p0, v0), (d1, p1, v1) = pts[-2], pts[-1]
        if not (p0 and v0 and p1 and v1):
            continue
        below0, below1 = p0 < v0, p1 < v1
        if below0 == below1:
            continue
        direction = "below" if below1 else "above"
        out.append({
            "ticker": ticker, "kind": "price_cross_dcf",
            "headline": (f"{ticker} crossed {direction} its DCF"
                         f" (${p1:,.2f} vs ${v1:,.2f})"),
            "published_date": d1,
            "relevance": (f"Close {d1}: price ${p1:,.2f}, DCF"
                          f" ${v1:,.2f} (ratio {p1 / v1:.2f});"
                          f" prior row {d0}: ${p0:,.2f} vs"
                          f" ${v0:,.2f}. Source: dcf_history."),
            "suggested_next_step": "review_dcf",
            # One crossing per ticker per date, whatever the wording.
            "dedupe_key": f"{ticker}:price_cross_dcf:{d1}:{direction}",
        })
    return out


def detect_movers(snapshot):
    """Mover >2% needing a cause. This is a flag for the Muse-side
    search, not news: headline says cause needed, next step is
    find_cause, and it must never reach the briefing as a story
    until a sourced mover_cause finding replaces it."""
    close_date = snapshot.get("market_as_of") or snapshot.get("as_of")
    out = []
    for p in snapshot.get("positions") or []:
        chg = p.get("day_change_pct")
        if chg is None or abs(chg) <= MOVER_THRESHOLD_PCT:
            continue
        out.append({
            "ticker": p["ticker"], "kind": "mover_cause",
            "headline": (f"{p['ticker']} moved {chg:+.2f}%"
                         " — cause needed"),
            "published_date": close_date,
            "relevance": (f"Day change {chg:+.2f}% on {close_date}"
                          f" close ${p.get('price')}. Flag only:"
                          " find the cause before briefing it."),
            "source_url": "detector://snapshot-movers",
            "suggested_next_step": "find_cause",
            "dedupe_key": f"{p['ticker']}:mover_flag:{close_date}",
        })
    return out


def detect_convergence_changes(db, tickers):
    """Classification change (primary window) or entering the fair
    band, comparing convergence on all points vs all-but-last.
    Needs enough history for a primary read on both sides; until
    then (20-day reads from late Jan 2027) this stays silent."""
    out = []
    for ticker in tickers:
        pts = _dcf_points(db, ticker)
        if len(pts) < 21:
            continue
        now = finance_agents.convergence(pts)
        prev = finance_agents.convergence(pts[:-1])
        if now.get("status") != "ok" or prev.get("status") != "ok":
            continue
        date, price, dcf = pts[-1]
        ratio = price / dcf
        prev_ratio = pts[-2][1] / pts[-2][2]
        in_band = FAIR_BAND[0] <= ratio <= FAIR_BAND[1]
        was_in_band = FAIR_BAND[0] <= prev_ratio <= FAIR_BAND[1]
        cls_now = now["primary"]["classification"]
        cls_prev = prev["primary"]["classification"]
        if in_band and not was_in_band:
            kind_note = "entered_fair_band"
            headline = (f"{ticker} entered the DCF fair band"
                        f" (ratio {ratio:.2f})")
        elif cls_now != cls_prev:
            kind_note = f"class_{cls_prev}_to_{cls_now}"
            headline = (f"{ticker} convergence {cls_prev} →"
                        f" {cls_now} ({now['primary']['window']}d)")
        else:
            continue
        out.append({
            "ticker": ticker, "kind": "price_cross_dcf",
            "headline": headline, "published_date": date,
            "relevance": (
                f"Gap {now['gap_pct']:+.1f}%, {cls_now.lower()}"
                f" {abs(now['primary']['closing_pts_wk']):.1f} pts/wk"
                f" ({now['primary']['window']}d,"
                f" R² {now['primary']['r2']:.2f})."
                " Source: dcf_history convergence."),
            "suggested_next_step": "none",
            "dedupe_key": f"{ticker}:convergence:{date}:{kind_note}",
        })
    return out


def run_detectors(db, snapshot, db_path=None):
    """All deterministic detectors -> ingest. Tickers = positions
    plus any ticker with dcf_history (watchlist included)."""
    tickers = [p["ticker"] for p in snapshot.get("positions") or []]
    try:
        known = [r[0] for r in db.execute(
            "SELECT DISTINCT ticker FROM dcf_history")]
    except sqlite3.Error:
        known = []
    tickers = sorted(set(tickers) | set(known))
    findings = (detect_crossings(db, tickers)
                + detect_movers(snapshot)
                + detect_convergence_changes(db, tickers))
    return ingest_findings(db, findings, db_path=db_path)


def scout_summary(db, snapshot=None, db_path=None):
    """Refresh-time entry: run detectors (when a snapshot is given),
    then summarize new findings for latest.json. Caller guards
    exceptions; this returns the summary shape the briefing reads."""
    detected = None
    if snapshot is not None:
        r = run_detectors(db, snapshot, db_path=db_path)
        detected = {"accepted": len(r["accepted"]),
                    "duplicates": len(r["duplicates"]),
                    "rejected": len(r["rejected"])}
    new = list_findings(db, status="new")["findings"]
    return {
        "agent": "scout",
        "checked_at": datetime.now(ET).strftime("%Y-%m-%d %H:%M %Z"),
        "new_count": len(new),
        "new_findings": new,
        "detectors": detected,
        "error": None,
    }
