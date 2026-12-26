#!/usr/bin/env python3
"""Finance agents Step 4 (Jason, 2026-12-25): the Clerk.

The Clerk is the ONLY agent allowed to propose data changes.
Jason's way (2026-12-25, clerk-auto-apply): trusted sources
auto-apply, ambiguity holds — he does NOT want routine approvals.
A Fidelity statement upload and Jason's own direct instructions
(source="jason") apply immediately after deterministic validation,
DB backup, read-back, and a Steward check, with an after-the-fact
report. Only failed validation (duplicate lot, totals that do not
reconcile, unmatched ticker, unhandled/needs-review rows) holds as
a pending proposal with the reason, for Jason to apply or reject.
Untrusted/ambiguous proposals keep the original gated path: a
structured, validated payload plus a preview diff, nothing written
until Jason confirms via the apply endpoint, at which point this
module re-verifies the preview, backs up the DB, applies in a
single transaction under an exclusive file lock, reads the change
back, and runs the Steward. No LLM output is ever executed as SQL;
payloads are validated field by field and unknown kinds/fields are
rejected outright. Design:
~/workspace/investments/finance-agents-design-2026-12-25.md
"""
import fcntl
import json
import os
import re
import shutil
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import finance_agents

ET = ZoneInfo("America/New_York")
TICKER_RE = re.compile(r"^[A-Z]{1,6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PERIOD_RE = re.compile(r"^\d{4}-\d{2}$")
PROPOSAL_TTL_DAYS = 30
ACTIONS = ("buy", "pass", "sell", "hold")

# kind -> (required fields, optional fields). Anything else is rejected.
KINDS = {
    "cash_update": ({"amount", "as_of"}, {"statement_period"}),
    "watchlist_add": ({"ticker", "cik"}, set()),
    "watchlist_remove": ({"ticker"}, set()),
    "lot_add": ({"ticker", "shares", "cost", "date"},
                {"purchase_type", "sector"}),
    "decision": ({"date", "ticker", "action"},
                 {"price", "dcf", "thesis", "invalidation"}),
    # A held statement import: the full parsed statement plus the
    # reasons auto-apply refused it. Applying it (Jason's confirm)
    # runs the same fidelity_pdf.ingest the auto path would have.
    "statement_import": ({"statement_period", "lots", "sales",
                          "splits", "cash", "hold_reasons"},
                         {"unhandled"}),
}


class ClerkError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _now():
    return datetime.now(ET)


def _stamp(dt=None):
    return (dt or _now()).strftime("%Y-%m-%d %H:%M %Z")


# --- tables ---------------------------------------------------------------

def ensure_clerk_tables(db, db_path=None):
    """Create proposals + decisions on first use; backup first when
    the DB file is known (structural change, DB-care rule)."""
    have = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
        " AND name IN ('proposals', 'decisions')")}
    if len(have) == 2:
        return
    if db_path and os.path.exists(db_path):
        backup = (str(db_path) + ".bak-clerk-"
                  + _now().strftime("%Y%m%d-%H%M%S"))
        shutil.copyfile(db_path, backup)
    db.execute(
        "CREATE TABLE IF NOT EXISTS proposals ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,"
        " payload_json TEXT NOT NULL, preview_json TEXT NOT NULL,"
        " status TEXT NOT NULL DEFAULT 'pending',"
        " created_at TEXT NOT NULL, decided_at TEXT,"
        " applied_summary TEXT)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS decisions ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL,"
        " ticker TEXT NOT NULL, action TEXT NOT NULL, price REAL,"
        " dcf REAL, thesis TEXT, invalidation TEXT, reviewed_at TEXT,"
        " outcome_note TEXT)")
    db.commit()


def _table_exists(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone() is not None


# --- validation -----------------------------------------------------------

def _num(payload, field, minimum, exclusive=False):
    v = payload.get(field)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ClerkError("invalid_payload",
                         f"{field} must be a number.")
    if exclusive and not v > minimum:
        raise ClerkError("invalid_payload",
                         f"{field} must be greater than {minimum}.")
    if not exclusive and not v >= minimum:
        raise ClerkError("invalid_payload",
                         f"{field} must be at least {minimum}.")
    return float(v)


def _ticker(payload):
    t = payload.get("ticker")
    if not isinstance(t, str) or not TICKER_RE.match(t.strip().upper()):
        raise ClerkError("invalid_payload",
                         "ticker must be a symbol like GOOGL.")
    return t.strip().upper()


def _date(payload, field):
    v = payload.get(field)
    if not isinstance(v, str) or not DATE_RE.match(v):
        raise ClerkError("invalid_payload",
                         f"{field} must be a YYYY-MM-DD date.")
    try:
        datetime.strptime(v, "%Y-%m-%d")
    except ValueError:
        raise ClerkError("invalid_payload",
                         f"{field} is not a real calendar date.")
    return v


def _text(payload, field, required=False):
    v = payload.get(field)
    if v is None:
        if required:
            raise ClerkError("invalid_payload", f"{field} is required.")
        return None
    if not isinstance(v, str) or not v.strip():
        raise ClerkError("invalid_payload",
                         f"{field} must be non-empty text.")
    return v.strip()


def validate(kind, payload):
    """Return the normalized payload, or raise ClerkError. Unknown
    kinds and unknown/missing fields are rejected, never ignored."""
    if kind not in KINDS:
        raise ClerkError("unknown_kind",
                         f"Unknown proposal kind: {kind!r}. "
                         f"Allowed: {', '.join(sorted(KINDS))}.")
    if not isinstance(payload, dict):
        raise ClerkError("invalid_payload", "payload must be an object.")
    required, optional = KINDS[kind]
    extra = set(payload) - required - optional
    if extra:
        raise ClerkError("invalid_payload",
                         f"Unknown field(s) for {kind}: "
                         f"{', '.join(sorted(extra))}.")
    missing = required - set(payload)
    if missing:
        raise ClerkError("invalid_payload",
                         f"Missing field(s) for {kind}: "
                         f"{', '.join(sorted(missing))}.")
    if kind == "cash_update":
        out = {"amount": _num(payload, "amount", 0),
               "as_of": _date(payload, "as_of")}
        period = payload.get("statement_period") or out["as_of"][:7]
        if not isinstance(period, str) or not PERIOD_RE.match(period):
            raise ClerkError("invalid_payload",
                             "statement_period must be YYYY-MM.")
        out["statement_period"] = period
        return out
    if kind == "watchlist_add":
        cik = payload.get("cik")
        if isinstance(cik, bool) or not isinstance(cik, int) or cik <= 0:
            raise ClerkError(
                "invalid_payload",
                "cik must be the positive SEC CIK integer (resolve it "
                "via the watchlist add flow first).")
        return {"ticker": _ticker(payload), "cik": cik}
    if kind == "watchlist_remove":
        return {"ticker": _ticker(payload)}
    if kind == "lot_add":
        return {"ticker": _ticker(payload),
                "shares": _num(payload, "shares", 0, exclusive=True),
                "cost": _num(payload, "cost", 0),
                "date": _date(payload, "date"),
                "purchase_type": _text(payload, "purchase_type")
                or "Cash",
                # sector may legitimately be "" (unknown until the
                # next refresh classifies the ticker).
                "sector": (payload.get("sector") or "").strip()
                if isinstance(payload.get("sector"), (str, type(None)))
                else _text(payload, "sector")}
    if kind == "statement_import":
        period = payload.get("statement_period")
        if not isinstance(period, str) or not PERIOD_RE.match(period):
            raise ClerkError("invalid_payload",
                             "statement_period must be YYYY-MM.")
        for f in ("lots", "sales", "splits", "hold_reasons"):
            if not isinstance(payload.get(f), list):
                raise ClerkError("invalid_payload",
                                 f"{f} must be a list.")
        cash = payload.get("cash")
        if cash is not None and not (
                isinstance(cash, dict)
                and isinstance(cash.get("balance"), (int, float))
                and not isinstance(cash.get("balance"), bool)
                and cash["balance"] >= 0
                and isinstance(cash.get("as_of"), str)
                and DATE_RE.match(cash["as_of"])):
            raise ClerkError("invalid_payload",
                             "cash must be {balance, as_of} or null.")
        return {"statement_period": period,
                "lots": payload["lots"], "sales": payload["sales"],
                "splits": payload["splits"], "cash": cash,
                "hold_reasons": [str(r) for r in payload["hold_reasons"]],
                "unhandled": payload.get("unhandled") or []}
    # decision
    action = payload.get("action")
    if action not in ACTIONS:
        raise ClerkError("invalid_payload",
                         f"action must be one of {', '.join(ACTIONS)}.")
    out = {"date": _date(payload, "date"), "ticker": _ticker(payload),
           "action": action,
           "thesis": _text(payload, "thesis"),
           "invalidation": _text(payload, "invalidation")}
    for f in ("price", "dcf"):
        out[f] = (_num(payload, f, 0, exclusive=True)
                  if payload.get(f) is not None else None)
    return out


# --- preview --------------------------------------------------------------
# A preview is {"kind", "summary", "changes": [{field, current,
# proposed}], "basis": {...}}. `basis` is the machine-checkable
# snapshot of the underlying data the preview was computed from;
# apply recomputes it and blocks if it moved (stale preview).

def _latest_cash(db):
    if not _table_exists(db, "cash_positions"):
        return None
    row = db.execute(
        "SELECT statement_period, balance, as_of FROM cash_positions"
        " ORDER BY statement_period DESC LIMIT 1").fetchone()
    if not row:
        return None
    return {"statement_period": row[0], "balance": row[1],
            "as_of": row[2]}


def _watchlist_row(db, ticker):
    if not _table_exists(db, "watchlist"):
        return None
    row = db.execute(
        "SELECT ticker, cik, added_at, sort_order FROM watchlist"
        " WHERE ticker=?", (ticker,)).fetchone()
    if not row:
        return None
    return {"ticker": row[0], "cik": row[1], "added_at": row[2],
            "sort_order": row[3]}


def _lot_basis(db, p):
    """Existing position in the ticker + duplicate-lot check."""
    if not _table_exists(db, "lots"):
        return {"lots": 0, "shares": 0.0, "duplicate": False}
    lots, shares = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(shares), 0) FROM lots"
        " WHERE ticker=?", (p["ticker"],)).fetchone()
    dup = db.execute(
        "SELECT 1 FROM lots WHERE ticker=? AND purchase_date=?"
        " AND ABS(shares - ?) < 0.0005"
        " AND ABS(purchase_price - ?) < 0.005 AND purchase_type=?",
        (p["ticker"], p["date"], p["shares"], p["cost"],
         p["purchase_type"])).fetchone() is not None
    return {"lots": lots, "shares": round(shares, 6), "duplicate": dup}


def preview(db, kind, p):
    if kind == "cash_update":
        cur = _latest_cash(db)
        same_period = None
        if _table_exists(db, "cash_positions"):
            row = db.execute(
                "SELECT balance, as_of FROM cash_positions"
                " WHERE statement_period=?",
                (p["statement_period"],)).fetchone()
            if row:
                same_period = {"balance": row[0], "as_of": row[1]}
        return {
            "kind": kind,
            "summary": (f"Cash ${cur['balance']:,.2f} (as of "
                        f"{cur['as_of']}) -> ${p['amount']:,.2f} "
                        f"(as of {p['as_of']})" if cur else
                        f"Cash (none recorded) -> ${p['amount']:,.2f} "
                        f"(as of {p['as_of']})"),
            "changes": [
                {"field": "cash_balance",
                 "current": cur["balance"] if cur else None,
                 "proposed": p["amount"]},
                {"field": "cash_as_of",
                 "current": cur["as_of"] if cur else None,
                 "proposed": p["as_of"]},
                {"field": "statement_period",
                 "current": cur["statement_period"] if cur else None,
                 "proposed": p["statement_period"]}],
            "basis": {"latest": cur, "same_period": same_period}}
    if kind == "watchlist_add":
        cur = _watchlist_row(db, p["ticker"])
        return {
            "kind": kind,
            "summary": (f"{p['ticker']} already on watchlist"
                        if cur else
                        f"Add {p['ticker']} (CIK {p['cik']}) to "
                        f"watchlist"),
            "changes": [{"field": "watchlist",
                         "current": cur,
                         "proposed": {"ticker": p["ticker"],
                                      "cik": p["cik"]}}],
            "basis": {"existing": cur}}
    if kind == "watchlist_remove":
        cur = _watchlist_row(db, p["ticker"])
        return {
            "kind": kind,
            "summary": (f"Remove {p['ticker']} from watchlist"
                        if cur else
                        f"{p['ticker']} is not on the watchlist"),
            "changes": [{"field": "watchlist", "current": cur,
                         "proposed": None}],
            "basis": {"existing": cur}}
    if kind == "lot_add":
        basis = _lot_basis(db, p)
        return {
            "kind": kind,
            "summary": (f"Add lot: {p['shares']:g} {p['ticker']} @ "
                        f"${p['cost']:,.2f} on {p['date']} "
                        f"({p['purchase_type']}); position "
                        f"{basis['shares']:g} -> "
                        f"{basis['shares'] + p['shares']:g} shares"
                        + (" — WARNING: identical lot already in DB"
                           if basis["duplicate"] else "")),
            "changes": [
                {"field": "shares_held", "current": basis["shares"],
                 "proposed": round(basis["shares"] + p["shares"], 6)},
                {"field": "lot_count", "current": basis["lots"],
                 "proposed": basis["lots"] + 1}],
            "basis": basis}
    if kind == "statement_import":
        return {
            "kind": kind,
            "summary": (f"HELD statement {p['statement_period']}: "
                        + "; ".join(p["hold_reasons"])
                        + f" ({len(p['lots'])} lots, "
                          f"{len(p['sales'])} sales, "
                          f"{len(p['splits'])} splits)"),
            "changes": [
                {"field": "lots", "current": None,
                 "proposed": len(p["lots"])},
                {"field": "cash", "current": _latest_cash(db),
                 "proposed": p["cash"]}],
            # Basis is the hold itself: stable, so Jason's confirm
            # is never blocked as "stale" — ingest re-checks
            # idempotency row by row instead.
            "basis": {"hold_reasons": p["hold_reasons"],
                      "statement_period": p["statement_period"]}}
    # decision: journal append; basis is the existing entry count for
    # the ticker so a duplicate draft is visible in the preview.
    count = 0
    if _table_exists(db, "decisions"):
        count = db.execute(
            "SELECT COUNT(*) FROM decisions WHERE ticker=?",
            (p["ticker"],)).fetchone()[0]
    return {
        "kind": kind,
        "summary": (f"Journal: {p['action']} {p['ticker']} on "
                    f"{p['date']}"
                    + (f" @ ${p['price']:,.2f}" if p["price"] else "")
                    + (f" (DCF ${p['dcf']:,.2f})" if p["dcf"] else "")),
        "changes": [{"field": "decision_entries_for_ticker",
                     "current": count, "proposed": count + 1}],
        "basis": {"entries_for_ticker": count}}


# --- proposal CRUD --------------------------------------------------------

def _row_to_proposal(row):
    return {"id": row[0], "kind": row[1],
            "payload": json.loads(row[2]),
            "preview": json.loads(row[3]), "status": row[4],
            "created_at": row[5], "decided_at": row[6],
            "applied_summary": row[7]}


_COLS = ("id, kind, payload_json, preview_json, status, created_at,"
         " decided_at, applied_summary")


def _expire_stale(db):
    cutoff = (_now() - timedelta(days=PROPOSAL_TTL_DAYS)).strftime(
        "%Y-%m-%d")
    with db:
        db.execute(
            "UPDATE proposals SET status='expired', decided_at=?"
            " WHERE status='pending' AND substr(created_at,1,10) < ?",
            (_stamp(), cutoff))


def create_proposal(db_path, kind, payload):
    p = validate(kind, payload)
    db = sqlite3.connect(db_path)
    try:
        ensure_clerk_tables(db, db_path)
        _expire_stale(db)
        prev = preview(db, kind, p)
        with db:
            cur = db.execute(
                "INSERT INTO proposals (kind, payload_json,"
                " preview_json, status, created_at)"
                " VALUES (?,?,?,'pending',?)",
                (kind, json.dumps(p), json.dumps(prev), _stamp()))
        return get_proposal(db_path, cur.lastrowid)
    finally:
        db.close()


def list_proposals(db_path, status=None):
    db = sqlite3.connect(db_path)
    try:
        ensure_clerk_tables(db, db_path)
        _expire_stale(db)
        if status:
            rows = db.execute(
                f"SELECT {_COLS} FROM proposals WHERE status=?"
                " ORDER BY id DESC", (status,))
        else:
            rows = db.execute(
                f"SELECT {_COLS} FROM proposals ORDER BY id DESC")
        return [_row_to_proposal(r) for r in rows]
    finally:
        db.close()


def get_proposal(db_path, proposal_id):
    db = sqlite3.connect(db_path)
    try:
        ensure_clerk_tables(db, db_path)
        _expire_stale(db)
        row = db.execute(
            f"SELECT {_COLS} FROM proposals WHERE id=?",
            (proposal_id,)).fetchone()
        return _row_to_proposal(row) if row else None
    finally:
        db.close()


def reject_proposal(db_path, proposal_id):
    db = sqlite3.connect(db_path)
    try:
        ensure_clerk_tables(db, db_path)
        _expire_stale(db)
        row = db.execute("SELECT status FROM proposals WHERE id=?",
                         (proposal_id,)).fetchone()
        if not row:
            raise ClerkError("not_found",
                             f"No proposal #{proposal_id}.")
        if row[0] != "pending":
            raise ClerkError("not_pending",
                             f"Proposal #{proposal_id} is {row[0]}, "
                             "not pending.")
        with db:
            db.execute(
                "UPDATE proposals SET status='rejected', decided_at=?"
                " WHERE id=?", (_stamp(), proposal_id))
        finance_agents.log_agent_run(
            db, "clerk", "rejected",
            input_ref=f"proposal:{proposal_id}")
        return get_proposal(db_path, proposal_id)
    finally:
        db.close()


# --- apply ----------------------------------------------------------------

def _apply_write(db, kind, p):
    """The single gated write. Returns (summary, verify_fn) where
    verify_fn(db) re-reads the change and returns True/False.
    Raises ClerkError for a change that no longer makes sense."""
    if kind == "cash_update":
        db.execute(
            "CREATE TABLE IF NOT EXISTS cash_positions ("
            " statement_period TEXT PRIMARY KEY, balance REAL,"
            " as_of TEXT)")
        db.execute("INSERT OR REPLACE INTO cash_positions VALUES"
                   " (?,?,?)",
                   (p["statement_period"], p["amount"], p["as_of"]))
        return (f"cash ${p['amount']:,.2f} as of {p['as_of']} "
                f"(period {p['statement_period']})",
                lambda d: _latest_cash(d) is not None and abs(
                    _latest_cash(d)["balance"] - p["amount"]) < 0.005
                and _latest_cash(d)["as_of"] == p["as_of"])
    if kind == "watchlist_add":
        if _watchlist_row(db, p["ticker"]):
            raise ClerkError("already_present",
                             f"{p['ticker']} is already on the "
                             "watchlist; nothing to add.")
        db.execute(
            "INSERT INTO watchlist (ticker, cik, added_at, sort_order)"
            " VALUES (?,?,?, (SELECT COALESCE(MAX(sort_order), -1) + 1"
            " FROM watchlist))",
            (p["ticker"], p["cik"], _stamp()))
        return (f"watchlist += {p['ticker']}",
                lambda d: (_watchlist_row(d, p["ticker"]) or {})
                .get("cik") == p["cik"])
    if kind == "watchlist_remove":
        if not _watchlist_row(db, p["ticker"]):
            raise ClerkError("not_present",
                             f"{p['ticker']} is not on the watchlist; "
                             "nothing to remove.")
        if _table_exists(db, "watchlist_metrics"):
            db.execute("DELETE FROM watchlist_metrics WHERE ticker=?",
                       (p["ticker"],))
        if _table_exists(db, "dividend_history"):
            db.execute("DELETE FROM dividend_history WHERE ticker=?",
                       (p["ticker"],))
        db.execute("DELETE FROM watchlist WHERE ticker=?",
                   (p["ticker"],))
        return (f"watchlist -= {p['ticker']}",
                lambda d: _watchlist_row(d, p["ticker"]) is None)
    if kind == "lot_add":
        if _lot_basis(db, p)["duplicate"]:
            raise ClerkError(
                "duplicate_lot",
                "An identical lot is already in the DB; refusing to "
                "double it. Propose a corrected lot if this is a "
                "genuine second purchase.")
        cols = [r[1] for r in db.execute("PRAGMA table_info(lots)")]
        if not cols:
            raise ClerkError("no_lots_table",
                             "lots table does not exist in this DB.")
        row_num = db.execute(
            "SELECT COALESCE(MAX(row_num), 0) + 1 FROM lots"
        ).fetchone()[0]
        values = {"row_num": row_num, "ticker": p["ticker"],
                  "purchase_date": p["date"], "shares": p["shares"],
                  "purchase_price": p["cost"], "sector": p["sector"],
                  "purchase_type": p["purchase_type"]}
        # Any other column (the legacy timestamp column) gets the
        # purchase-date timestamp, matching fidelity_pdf.ingest.
        for c in cols:
            values.setdefault(c, p["date"] + " 00:00:00")
        db.execute(
            f"INSERT INTO lots ({', '.join(cols)})"
            f" VALUES ({', '.join('?' * len(cols))})",
            [values[c] for c in cols])
        return (f"lot #{row_num}: {p['shares']:g} {p['ticker']} @ "
                f"${p['cost']:,.2f} on {p['date']}",
                lambda d: d.execute(
                    "SELECT 1 FROM lots WHERE row_num=? AND ticker=?"
                    " AND ABS(shares - ?) < 0.0005",
                    (row_num, p["ticker"], p["shares"])).fetchone()
                is not None)
    # decision
    cur = db.execute(
        "INSERT INTO decisions (date, ticker, action, price, dcf,"
        " thesis, invalidation) VALUES (?,?,?,?,?,?,?)",
        (p["date"], p["ticker"], p["action"], p["price"], p["dcf"],
         p["thesis"], p["invalidation"]))
    did = cur.lastrowid
    return (f"decision #{did}: {p['action']} {p['ticker']} "
            f"{p['date']}",
            lambda d: d.execute(
                "SELECT 1 FROM decisions WHERE id=? AND ticker=?"
                " AND action=?",
                (did, p["ticker"], p["action"])).fetchone() is not None)


def apply_proposal(db_path, proposal_id, steward_check=None):
    """Jason's confirm. Exclusive file lock (one writer), stale-
    preview block, backup, single transaction, read-back, Steward,
    agent_runs log. On failure the transaction rolls back and the
    proposal is marked 'failed' with the reason in applied_summary;
    a stale preview instead leaves it 'pending' (nothing written)
    so Jason can reject and re-propose against fresh data."""
    lock_path = str(db_path) + ".clerk.lock"
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _apply_locked(db_path, proposal_id, steward_check)


def _apply_locked(db_path, proposal_id, steward_check):
    db = sqlite3.connect(db_path)
    try:
        ensure_clerk_tables(db, db_path)
        _expire_stale(db)
        row = db.execute(
            f"SELECT {_COLS} FROM proposals WHERE id=?",
            (proposal_id,)).fetchone()
        if not row:
            raise ClerkError("not_found",
                             f"No proposal #{proposal_id}.")
        prop = _row_to_proposal(row)
        if prop["status"] != "pending":
            raise ClerkError("not_pending",
                             f"Proposal #{proposal_id} is "
                             f"{prop['status']}, not pending.")
        kind, p = prop["kind"], validate(prop["kind"], prop["payload"])
        # Stale-preview gate: the data the preview was computed from
        # must not have moved since Jason saw the diff.
        fresh = preview(db, kind, p)
        if fresh["basis"] != prop["preview"]["basis"]:
            finance_agents.log_agent_run(
                db, "clerk", "blocked_stale_preview",
                input_ref=f"proposal:{proposal_id}",
                output={"kind": kind})
            raise ClerkError(
                "stale_preview",
                "Underlying data changed since the preview was "
                f"computed ({prop['preview']['summary']} -> now: "
                f"{fresh['summary']}). Nothing was written; reject "
                "and re-propose to see a fresh diff.")
        backup = (str(db_path) + ".bak-clerk-apply-"
                  + _now().strftime("%Y%m%d-%H%M%S"))
        shutil.copyfile(db_path, backup)
        if kind == "statement_import":
            # Jason confirmed a held statement: ingest runs its own
            # transaction/connection, so it cannot nest inside the
            # proposal transaction below.
            _, result, verified = _ingest_statement(db_path, p)
            summary = (f"statement {p['statement_period']} applied "
                       f"after hold: {len(result.get('inserted') or [])}"
                       " lot(s) inserted")
            with db:
                db.execute(
                    "UPDATE proposals SET status='applied',"
                    " decided_at=?, applied_summary=? WHERE id=?",
                    (_stamp(), summary, proposal_id))
            steward = _steward_result(steward_check)
            finance_agents.log_agent_run(
                db, "clerk", "applied" if verified else "verify_failed",
                input_ref=f"proposal:{proposal_id}",
                output={"kind": kind, "summary": summary,
                        "steward_ok": (steward or {}).get("ok")})
            out = get_proposal(db_path, proposal_id)
            out["verified"] = verified
            out["db_backup"] = backup
            out["steward"] = steward
            return out
        try:
            with db:  # single transaction; rolls back on exception
                summary, verify = _apply_write(db, kind, p)
                if not verify(db):
                    raise ClerkError(
                        "verify_failed",
                        "Read-back inside the transaction did not "
                        "find the change; rolled back.")
                db.execute(
                    "UPDATE proposals SET status='applied',"
                    " decided_at=?, applied_summary=? WHERE id=?",
                    (_stamp(), summary, proposal_id))
        except Exception as e:
            reason = (e.message if isinstance(e, ClerkError)
                      else f"{type(e).__name__}: {e}")
            with db:
                db.execute(
                    "UPDATE proposals SET status='failed',"
                    " decided_at=?, applied_summary=? WHERE id=?",
                    (_stamp(),
                     f"FAILED: {reason} (backup {backup})",
                     proposal_id))
            finance_agents.log_agent_run(
                db, "clerk", "failed",
                input_ref=f"proposal:{proposal_id}",
                output={"kind": kind, "reason": reason})
            if isinstance(e, ClerkError):
                raise
            raise ClerkError("apply_failed",
                             f"Apply failed and rolled back: {reason}")
        # Read-back again on a fresh connection (committed state).
        check = sqlite3.connect(db_path)
        try:
            verified = verify(check)
        finally:
            check.close()
        steward = None
        if steward_check is not None:
            try:
                steward = steward_check()
            except Exception as e:  # steward failure never undoes
                steward = {"ok": False,                  # the write
                           "summary": f"steward error: {e}"}
        finance_agents.log_agent_run(
            db, "clerk", "applied" if verified else "verify_failed",
            input_ref=f"proposal:{proposal_id}",
            output={"kind": kind, "summary": summary,
                    "steward_ok": (steward or {}).get("ok")})
        result = get_proposal(db_path, proposal_id)
        result["verified"] = verified
        result["db_backup"] = backup
        result["steward"] = steward
        return result
    finally:
        db.close()


# --- auto-apply (Jason's way: trusted applies, ambiguity holds) ----------

def _steward_result(steward_check):
    """Run the Steward; a failure (or crash) surfaces in the report
    and never undoes a verified write."""
    if steward_check is None:
        return None
    try:
        return steward_check()
    except Exception as e:
        return {"ok": False, "summary": f"steward error: {e}"}


def validate_statement(db_path, parsed, classified=None):
    """Hold reasons for a parsed Fidelity statement, [] when it may
    auto-apply. classified is the server preview classification
    {lots/sales/splits: [{status}], unhandled: [...]} when available.
    Only ambiguity holds: duplicate lot, totals that do not
    reconcile, unmatched ticker, unhandled / needs-review rows."""
    reasons = []
    classified = classified or {}
    period = parsed.get("statement_period")
    if not isinstance(period, str) or not PERIOD_RE.match(period):
        reasons.append(f"totals do not reconcile: bad statement "
                       f"period {period!r}")
    unhandled = (classified.get("unhandled")
                 or parsed.get("unhandled") or [])
    if unhandled:
        reasons.append(
            f"totals do not reconcile: {len(unhandled)} unhandled "
            "row(s) the parser could not read (unmatched name or "
            "unrecognized activity)")
    cash = parsed.get("cash")
    if not cash or not isinstance(cash.get("balance"), (int, float)) \
            or cash["balance"] < 0 or not cash.get("as_of"):
        note = parsed.get("cash_note") or "no readable core balance"
        reasons.append(f"totals do not reconcile: cash — {note}")
    totals = parsed.get("totals") or {}
    if totals.get("lots") is not None \
            and totals["lots"] != len(parsed.get("lots") or []):
        reasons.append(
            f"totals do not reconcile: statement says "
            f"{totals['lots']} lots, parsed "
            f"{len(parsed.get('lots') or [])}")
    if totals.get("cash") is not None and cash \
            and abs(totals["cash"] - cash["balance"]) > 0.01:
        reasons.append(
            f"totals do not reconcile: statement cash "
            f"${totals['cash']:,.2f} vs parsed "
            f"${cash['balance']:,.2f}")
    db = sqlite3.connect(db_path)
    try:
        known = set()
        if _table_exists(db, "tickers"):
            known = {r[0] for r in db.execute("SELECT ticker FROM tickers")}
        if cash and period and _table_exists(db, "cash_positions"):
            row = db.execute(
                "SELECT balance FROM cash_positions"
                " WHERE statement_period=?", (period,)).fetchone()
            if row and abs(row[0] - cash["balance"]) > 0.01:
                reasons.append(
                    f"totals do not reconcile: cash for {period} "
                    f"already recorded as ${row[0]:,.2f}, statement "
                    f"says ${cash['balance']:,.2f}")
    finally:
        db.close()
    seen = set()
    for i, lot in enumerate(parsed.get("lots") or []):
        ticker = lot.get("ticker") or ""
        if not TICKER_RE.match(ticker) or (known and ticker not in known):
            reasons.append(f"unmatched ticker: {ticker!r} is not in "
                           "the tickers registry")
        key = (ticker, lot.get("purchase_date"), lot.get("shares"),
               lot.get("purchase_price"), lot.get("purchase_type"))
        if key in seen:
            reasons.append(f"duplicate lot: {ticker} "
                           f"{lot.get('purchase_date')} "
                           f"{lot.get('shares')} @ "
                           f"{lot.get('purchase_price')} appears twice")
        seen.add(key)
        status = ((classified.get("lots") or [{}] * (i + 1))[i]
                  .get("status") if i < len(classified.get("lots") or [])
                  else None)
        if status == "already_in_db":
            reasons.append(
                f"duplicate lot: {ticker} {lot.get('purchase_date')} "
                "already in the lots table (not from a prior "
                "statement import)")
        if not (isinstance(lot.get("shares"), (int, float))
                and lot["shares"] > 0
                and isinstance(lot.get("purchase_price"), (int, float))
                and lot["purchase_price"] >= 0):
            reasons.append(f"invalid lot: {ticker} shares/price")
    for sale in classified.get("sales") or []:
        if sale.get("status") == "needs_review":
            reasons.append(
                f"unmatched sale: {sale.get('ticker')} "
                f"{sale.get('sale_date')} cannot be FIFO-matched")
    for sp in classified.get("splits") or []:
        if sp.get("status") == "needs_review" or not sp.get("ratio"):
            reasons.append(
                f"unresolved split: {sp.get('ticker')} "
                f"{sp.get('split_date')} ratio unknown")
    # Stable order, no repeats.
    return list(dict.fromkeys(reasons))


def _ingest_statement(db_path, parsed):
    """Backup + fidelity_pdf.ingest + read-back. Shared by the auto
    path and Jason's confirm of a held statement_import."""
    import fidelity_pdf
    backup = (str(db_path) + ".bak-clerk-statement-"
              + _now().strftime("%Y%m%d-%H%M%S"))
    shutil.copyfile(db_path, backup)
    result = fidelity_pdf.ingest(str(db_path), {
        "statement_period": parsed["statement_period"],
        "lots": parsed.get("lots") or [],
        "sales": parsed.get("sales") or [],
        "splits": [s for s in parsed.get("splits") or []
                   if s.get("ratio")],
        "cash": parsed.get("cash")})
    db = sqlite3.connect(db_path)
    try:
        verified = all(db.execute(
            "SELECT 1 FROM lots WHERE row_num=?",
            (x["row_num"],)).fetchone()
            for x in result.get("inserted") or [])
        cash = parsed.get("cash")
        if cash:
            verified = verified and db.execute(
                "SELECT 1 FROM cash_positions WHERE statement_period=?"
                " AND ABS(balance - ?) < 0.01",
                (parsed["statement_period"], cash["balance"])
            ).fetchone() is not None
    finally:
        db.close()
    return backup, result, bool(verified)


def auto_apply_statement(db_path, parsed, classified=None,
                         steward_check=None):
    """Trusted source: a Fidelity statement upload. Validates, then
    either applies at once (backup, ingest, read-back, Steward,
    after-the-fact report) or holds ONLY the ambiguity as a pending
    statement_import proposal with its reasons. Nothing is applied
    on a hold."""
    reasons = validate_statement(db_path, parsed, classified)
    if reasons:
        proposal = create_proposal(db_path, "statement_import", {
            "statement_period": parsed.get("statement_period") or "0000-00",
            "lots": parsed.get("lots") or [],
            "sales": parsed.get("sales") or [],
            "splits": parsed.get("splits") or [],
            "cash": parsed.get("cash"),
            "hold_reasons": reasons,
            "unhandled": (classified or {}).get("unhandled")
            or parsed.get("unhandled") or []})
        db = sqlite3.connect(db_path)
        try:
            finance_agents.log_agent_run(
                db, "clerk", "held",
                input_ref=f"statement:{parsed.get('statement_period')}",
                output={"proposal": proposal["id"], "reasons": reasons})
        finally:
            db.close()
        return {"auto_applied": False, "held": True,
                "hold_reasons": reasons, "proposal": proposal,
                "report": ("HELD — nothing applied. "
                           + "; ".join(reasons)
                           + f" Pending proposal #{proposal['id']} "
                             "for Jason to apply or reject.")}
    backup, result, verified = _ingest_statement(db_path, parsed)
    steward = _steward_result(steward_check)
    inserted = result.get("inserted") or []
    db = sqlite3.connect(db_path)
    try:
        finance_agents.log_agent_run(
            db, "clerk", "auto_applied" if verified else "verify_failed",
            input_ref=f"statement:{parsed['statement_period']}",
            output={"inserted": len(inserted),
                    "cash": result.get("cash_recorded"),
                    "steward_ok": (steward or {}).get("ok")})
    finally:
        db.close()
    report = (
        f"Auto-applied statement {parsed['statement_period']}: "
        f"{len(inserted)} lot(s) inserted "
        f"({', '.join(x['ticker'] for x in inserted) or 'none'}), "
        f"{len(result.get('already_imported') or [])} already "
        f"imported, {len(result.get('sales_inserted') or [])} "
        f"sale(s), {len(result.get('splits_inserted') or [])} "
        f"split(s), cash "
        + (f"${result['cash_recorded']['balance']:,.2f} as of "
           f"{result['cash_recorded']['as_of']}"
           if result.get("cash_recorded") else "not recorded")
        + f". Verified: {verified}. Backup: {backup}."
        + (f" Steward: {steward.get('summary')}"
           if steward else ""))
    return {"auto_applied": True, "held": False, "hold_reasons": [],
            "inserted": len(inserted),
            "inserted_tickers": [x["ticker"] for x in inserted],
            "already_imported": len(result.get("already_imported") or []),
            "sales_inserted": result.get("sales_inserted") or [],
            "splits_inserted": result.get("splits_inserted") or [],
            "cash_recorded": result.get("cash_recorded"),
            "verified": verified, "db_backup": backup,
            "steward": steward, "report": report}


def apply_direct(db_path, kind, payload, source=None,
                 steward_check=None):
    """Jason's direct instruction (source="jason": watchlist
    add/remove, decision journal, cash update, lot add) applies
    immediately — no routine approval step. Any other source keeps
    the gated path: a pending proposal, nothing written."""
    if kind == "statement_import":
        raise ClerkError("invalid_payload",
                         "statement_import is held-only; apply the "
                         "pending proposal to confirm it.")
    proposal = create_proposal(db_path, kind, payload)
    if source != "jason":
        return {"auto_applied": False, "held": True,
                "hold_reasons": ["untrusted source — gated proposal"],
                "proposal": proposal,
                "report": (f"Pending proposal #{proposal['id']} "
                           "(gated: source is not Jason).")}
    applied = apply_proposal(db_path, proposal["id"],
                             steward_check=steward_check)
    return {"auto_applied": True, "held": False, "hold_reasons": [],
            "proposal": applied, "verified": applied.get("verified"),
            "db_backup": applied.get("db_backup"),
            "steward": applied.get("steward"),
            "report": (f"Applied Jason's {kind}: "
                       f"{applied.get('applied_summary')} "
                       f"Verified: {applied.get('verified')}.")}
