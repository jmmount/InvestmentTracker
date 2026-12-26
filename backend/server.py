#!/usr/bin/env python3
"""Investment Tracker — local backend (SQLite read path).

Serves the prebuilt frontend (frontend/dist) and the portfolio JSON from the
local SQLite store (backend/investments.db, refreshed by
~/workspace/investments/refresh_db.py — no sheet involved).
The payload is computed from the lots table with the exact aggregation
and rounding of apps-script/Code.gs buildPayload_ — including the
cash-only cost basis (Jason, 2026-11-12): reinvested-dividend lots add
shares and value, never cost. One deliberate difference from the old
endpoint: total_cost carries the frozen +$0.12 adjustment on the Nov
2026 seed lots (raw cash sum $4,956.17 vs Jason's settled $4,956.29),
read from sync_meta; see cost_adjustment().

Endpoints:
  GET  /api/portfolio            -> the doGet payload (same shape),
                                   plus per-position DCF convergence
                                   and the Steward check result
  GET  /api/steward              -> Steward data checks (pass/fail
                                   per check, offending tickers);
                                   the briefing gates on ok
  GET  /api/dividends            -> reinvested dividends received,
                                   per ticker per calendar year of
                                   the lot date, with per-year and
                                   all-time totals (read-only)
  POST /api/upload-statement     -> multipart Fidelity statement PDF;
                                   Clerk auto-apply (Jason's way):
                                   trusted statement applies at once
                                   (backup, ingest, read-back, Steward,
                                   after-the-fact report in clerk_auto);
                                   only failed validation holds as a
                                   pending proposal with its reason.
                                   Preview fields ride along either way
  POST /api/upload-statement/confirm -> { statement_period, lots, cash }
                                   inserts exactly the confirmed lots
                                   and records the cash balance
                                   (backup of investments.db first)
  GET  /api/warren/sensitivity?ticker=X
                                 -> deterministic DCF sensitivity grid
                                   (discount/terminal/growth) from live
                                   stored inputs; N/A where DCF is N/A
  POST /api/consult              -> { action: "consult", messages }
                                   (Gemini chat grounded in the live
                                   payload; GEMINI_API_KEY from the
                                   environment, never in the repo)
  GET  /api/watchlist            -> the watchlist: one item per ticker
                                   with the seven EDGAR fundamentals
                                   (current ratio, debt/equity, free
                                   cash flow, quarterly revenue growth,
                                   return on equity, R&D share, net
                                   margin) plus the DCF value and
                                   the current price with day, 3-month,
                                   6-month and 1-year changes, the 1-year
                                   price-history series and the 15-year
                                   dividend history from the yfinance
                                   refresh, and the source citation
  POST /api/watchlist            -> { ticker } — resolve the ticker to
                                   its CIK, fetch its EDGAR facts,
                                   compute the seven metrics and store
                                   them (idempotent: re-adding returns
                                   the existing item). A genuinely new
                                   ticker also kicks refresh_db.py in
                                   the background so its price, DCF
                                   number and dividends land at once
                                   instead of at the next 4:30 run
  GET  /api/refresh-status       -> whether a refresh_db.py run (cron
                                   or watchlist-triggered) is in
                                   flight, and when the data was last
                                   refreshed
  POST /api/watchlist/refresh    -> { ticker } — re-fetch EDGAR and
  POST /api/watchlist/reorder    -> { tickers: [...] } — save Jason's
                                    drag-to-reorder card positions
                                    (watchlist.sort_order)
                                   recompute the stored metrics
  DELETE /api/watchlist?ticker=X -> remove the ticker and its cached
                                   metrics
  GET  /api/scout/findings?status=new
                                -> Scout finding cards (Step 3);
                                   status new|briefed|dismissed|all
  POST /api/scout/findings      -> { findings: [cards] } ingest with
                                   dedupe + bar enforcement
  POST /api/scout/findings/status
                                -> { id, status } mark briefed /
                                   dismissed / new
  POST /api/scout/findings/{id}/briefed   -> mark one briefed
  POST /api/scout/findings/{id}/dismiss   -> mark one dismissed
  POST /api/scout/findings/briefed        -> { ids: [...] } batch
  POST /api/scout/findings/dismiss        -> { ids: [...] } batch
  POST /api/clerk/proposals      -> { kind, payload, source? } — Clerk
                                   proposal + preview diff, gated until
                                   confirmed; source="jason" is Jason's
                                   direct instruction and applies at
                                   once (watchlist/decision/cash/lot)
  GET  /api/agent-runs?limit=50  -> recent agent_runs, newest first
                                   (Agents view)
  GET  /api/clerk/proposals      -> proposals (optional ?status=)
  GET  /api/clerk/proposals/{id} -> one proposal with its preview
  POST /api/clerk/proposals/{id}/apply
                                 -> Jason's confirm: stale-preview
                                   check, DB backup, one transaction,
                                   read-back, Steward re-check
  POST /api/clerk/proposals/{id}/reject
                                 -> discard a pending proposal

Uploaded statement PDFs are saved under backend/documents/ (named by
statement period) and synced to the "Investment Documents" Drive
folder by Muse, per Jason's Dec 8, 2026 direction. The confirm step
still only ever sees the parsed lot list, never the PDF itself.

Run:  python3 backend/server.py [--port 8768]
"""
import json
import math
import os
import re
import shutil
import hashlib
import sqlite3
import subprocess
import sys
import tempfile
import threading

try:
    import fcntl
except ImportError:  # non-Unix: lock-held detection just reports False
    fcntl = None
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import fidelity_pdf
import edgar
import clerk
import finance_agents
import scout
# --- Warren sensitivity + claims (warren-sensitivity-claims) ---
import warren
# --- end Warren sensitivity + claims ---

HERE = Path(__file__).parent
DIST = HERE.parent / "frontend" / "dist"
DB_PATH = HERE / "investments.db"
REFRESH_DIR = HERE.parent / "refresh"
REFRESH_SCRIPT = REFRESH_DIR / "refresh_db.py"
REFRESH_LOG = REFRESH_DIR / "refresh.log"
REFRESH_LOCK_FILE = REFRESH_DIR / ".refresh.lock"
ET = ZoneInfo("America/New_York")
COST_BASIS = ("cash purchases only; reinvested dividends excluded "
              "(Jason, 2026-11-12); total value includes the SPAXX "
              "cash balance and the cost base includes it too, so "
              "gain dollars are holdings-only (Jason, 2026-12-19)")


def _load_env():
    """Load backend/.env (gitignored) into the environment if present.

    Lets the machine that runs this server hold GEMINI_API_KEY without
    exporting it in every shell. A real environment variable wins.
    """
    try:
        lines = (HERE / ".env").read_text().splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def round2(v):
    """JavaScript Math.round(v * 100) / 100 (half toward +infinity)."""
    return math.floor(v * 100 + 0.5) / 100


def round3(v):
    return math.floor(v * 1000 + 0.5) / 1000


def aggregate_lots(db):
    """lots + splits + matched sales -> per-ticker {shares, cost
    (cash only, FIFO-reduced by sales), dividend, sector,
    realized_gain}, in first-appearance order. The FIFO/split math
    lives in fidelity_pdf.replay so the refresh computes the same
    numbers. With no sales/splits recorded this is exactly the old
    Code.gs aggregateLots_ sum."""
    lots, splits, sales = fidelity_pdf.load_state(db)
    positions, _ = fidelity_pdf.replay(lots, splits, sales)
    order = []
    for lot in lots:
        if lot["ticker"] not in order:
            order.append(lot["ticker"])
    return {t: positions[t] for t in order if t in positions}


def cost_adjustment(db):
    """Frozen +$0.12 gap on the Nov 2026 seed lots (see refresh_db.py):
    the lots sum to $4,956.17 at raw precision while Jason's settled
    cash cost is $4,956.29 (the sheet's CurrentValue pivot, 2026-11-12).
    Stored in sync_meta by the refresh; 0.0 when absent."""
    try:
        row = db.execute(
            "SELECT value FROM sync_meta WHERE key='cost_adjustment'"
        ).fetchone()
        if row:
            return float(json.loads(row[0]).get("value", 0.0))
    except Exception:
        pass
    return 0.0


def last_refreshed_at(db):
    """When the last full refresh completed, as recorded by
    refresh_db.py in sync_meta ('YYYY-MM-DD HH:MM EST/EDT').
    None before the first refresh records one."""
    try:
        row = db.execute(
            "SELECT value FROM sync_meta WHERE key='last_refreshed_at'"
        ).fetchone()
        return row[0] if row else None
    except sqlite3.Error:
        return None


def benchmark_closes(db):
    """Daily S&P 500 (^GSPC) closes for the gain/loss-by-period
    benchmark bars (Jason, 2026-12-23), from the first portfolio
    snapshot (minus a week, so the first period has a start close)
    onward. The refresh keeps ^GSPC in price_history like any other
    ticker. [] before the first refresh that records it — the chart
    then shows portfolio bars alone, never a guessed benchmark."""
    try:
        return [{"date": r[0], "close": r[1]} for r in db.execute(
            "SELECT date, close FROM price_history WHERE ticker='^GSPC'"
            " AND date >= date((SELECT MIN(snapshot_date)"
            "                   FROM portfolio_totals), '-7 days')"
            " ORDER BY date")]
    except sqlite3.Error:
        return []


def build_payload(db):
    """The doGet payload, computed from the DB (Code.gs buildPayload_)."""
    by_ticker = aggregate_lots(db)
    market = {r[0]: r for r in db.execute(
        "SELECT ticker, name, price, prev_close, day_change_pct, week_close,"
        " week_change_pct, graham, graham_note, close_date"
        " FROM market_data")}
    fallback = {r[0]: r[1] for r in db.execute(
        "SELECT ticker, price FROM current_value_prices")}

    positions = []
    total_value = 0.0
    total_cost = 0.0
    total_dividend = 0.0
    total_realized = 0.0
    sectors = {}
    market_as_of = None

    for ticker, a in by_ticker.items():
        total_realized += a.get("realized_gain", 0.0)
        if a["shares"] <= 1e-9:
            continue  # fully sold — realized gain counted, no position
        m = market.get(ticker)
        if m and m[9] and market_as_of is None:
            market_as_of = m[9]
        # MarketData wins; the CurrentValue pivot price is the fallback.
        price = m[2] if (m and m[2] is not None) else fallback.get(ticker)
        value = round2(a["shares"] * price) if price is not None else None
        gain = round2(value - a["cost"]) if value is not None else None
        dcf = m[7] if m else None
        dcf_note = (m[8] or "") if m else "No market data yet for this ticker"
        # Same price history the watchlist cards show, from the same
        # helpers: 3M/6M/1Y changes and the 1-year daily closes behind
        # the price-history line. (No dividend fields here — holdings
        # cards don't show dividends; the watchlist keeps its own.)
        close_date = m[9] if m else None
        change_3m, _ = _price_change(db, ticker, price, close_date, 3)
        change_6m, _ = _price_change(db, ticker, price, close_date, 6)
        change_1y, _ = _price_change(db, ticker, price, close_date, 12)
        hist = _watchlist_price_history(db, ticker, close_date)
        positions.append({
            "ticker": ticker,
            "name": (m[1] if m and m[1] else ticker),
            "sector": a["sector"],
            "shares": round3(a["shares"]),
            "cost": round2(a["cost"]),
            "price": price,
            "prev_close": m[3] if m else None,
            "day_change_pct": m[4] if m else None,
            "change_3m_pct": change_3m,
            "change_6m_pct": change_6m,
            "change_1y_pct": change_1y,
            "price_history": hist,
            "week_close": m[5] if m else None,
            "week_change_pct": m[6] if m else None,
            "value": value,
            "gain": gain,
            "realized_gain": round2(a.get("realized_gain", 0.0)),
            "dividend_reinvested": round2(a["dividend"]),
            "gain_pct": (None if gain is None or a["cost"] == 0
                         else round2(gain / a["cost"] * 100)),
            "dcf": dcf,
            "dcf_note": dcf_note,
            "below_dcf": (dcf is not None and price is not None
                             and price < dcf),
            "convergence": (finance_agents.convergence_for_ticker(
                                db, ticker)
                            if dcf is not None
                            else {"status": "na", "days": 0}),
        })
        total_cost += a["cost"]
        total_dividend += a["dividend"]
        if value is not None:
            total_value += value
            sectors[a["sector"]] = round2(sectors.get(a["sector"], 0) + value)

    positions.sort(key=lambda p: -(p["value"] or 0))
    holdings_value = round2(total_value)
    holdings_cost = round2(total_cost + cost_adjustment(db))
    # Jason, 2026-12-19: the portfolio total includes the SPAXX cash
    # balance. Gain dollars stay holdings-only (cash is not a gain);
    # the cost base gains the cash balance so gain % is on total
    # capital and total_value - total_cost == total_gain still holds.
    # No recorded balance (or a zero one) = holdings-only, as before.
    cash = latest_cash(db)
    cash_balance = cash["balance"] if cash and cash["balance"] > 0 else 0.0
    total_value = round2(holdings_value + cash_balance)
    total_cost = round2(holdings_cost + cash_balance)
    total_gain = round2(holdings_value - holdings_cost)
    payload = {
        "as_of": datetime.now(ET).strftime("%Y-%m-%d"),
        "source": "sqlite-local",
        "total_value": total_value,
        "holdings_value": holdings_value,
        "cash_balance": round2(cash_balance),
        "cash_as_of": cash["as_of"] if cash_balance else None,
        "total_cost": total_cost,
        "holdings_cost": holdings_cost,
        "total_gain": total_gain,
        "total_gain_pct": (0 if total_cost == 0
                           else round2(total_gain / total_cost * 100)),
        "cost_basis": COST_BASIS,
        "total_dividend_reinvested": round2(total_dividend),
        "total_realized_gain": round2(total_realized),
        "sectors": sectors,
        "buy_candidates": [p["ticker"] for p in positions if p["below_dcf"]],
        "market_as_of": market_as_of,
        "last_refreshed_at": last_refreshed_at(db),
        "cash": cash,
        "positions": positions,
        "history": [{"date": r[0], "value": r[1], "cost": round2(r[2])} for r in db.execute(
            "SELECT snapshot_date, total_value, total_cost FROM portfolio_totals"
            " ORDER BY snapshot_date")],
        "benchmark_closes": benchmark_closes(db),
    }
    # Steward (finance agents Step 1): prove the numbers above are
    # internally consistent; read-only, briefing gates on ok.
    payload["steward"] = finance_agents.steward_checks(db, {
        **payload,
        "refreshed_at": payload["last_refreshed_at"],
        "market_as_of": market_as_of,
    })
    # Reporter (finance agents Step 2): verified fact set for the
    # briefing/Friday list; degraded flag rides the Steward result.
    payload["reporter"] = finance_agents.reporter_facts(payload)
    return payload


def latest_cash(db):
    """Newest recorded core cash position, or None. Defensive: the
    cash_positions table only exists after the first statement confirm
    that records one, so a missing table is a normal None, not an
    error. Cash is reported as its own breakdown line and is also
    included in total_value (Jason, 2026-12-19)."""
    try:
        row = db.execute(
            "SELECT statement_period, balance, as_of FROM cash_positions"
            " ORDER BY statement_period DESC LIMIT 1").fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    return {"balance": round2(row[1]), "statement_period": row[0],
            "as_of": row[2]}


# ---------------------------------------------------------------------------
# Statement upload — Fidelity PDF -> lots, preview first, confirm writes.
# ---------------------------------------------------------------------------

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
LOT_DATE_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
TICKER_RE = re.compile(r"^[A-Z]{1,6}$")


def _parse_multipart(body, content_type):
    """Minimal multipart/form-data parse: return the first file part's
    (filename, bytes). Stdlib only; the app has exactly one upload
    field, so no general-purpose parser is warranted."""
    m = re.search(r"boundary=([^;]+)", content_type or "")
    if not m:
        raise ValueError("upload needs a multipart body with a boundary")
    boundary = m.group(1).strip().strip('"').encode()
    parts = body.split(b"--" + boundary)
    for part in parts:
        if b'filename="' not in part:
            continue
        head, _, data = part.partition(b"\r\n\r\n")
        if not data:
            continue
        name_m = re.search(rb'filename="([^"]*)"', head)
        filename = (name_m.group(1).decode("utf-8", "replace")
                    if name_m else "statement.pdf")
        # Strip the trailing CRLF that precedes the next boundary.
        if data.endswith(b"\r\n"):
            data = data[:-2]
        return filename, data
    raise ValueError("no file part in the upload")


def _classify_lots(db, lots):
    """Read-only: for each parsed lot, is it new, already imported from
    this statement, or already in the lots table (e.g. from the seed)?
    Nothing here writes — the preview must never touch the DB."""
    has_imports = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table'"
        " AND name='pdf_imports'").fetchone() is not None
    sectors = {r[0]: r[1] for r in db.execute(
        "SELECT ticker, sector FROM tickers")}
    out = []
    for lot in lots:
        key = fidelity_pdf.txn_key(lot)
        if has_imports and db.execute(
                "SELECT 1 FROM pdf_imports WHERE txn_key=?",
                (key,)).fetchone():
            status = "already_imported"
        elif db.execute(
                "SELECT 1 FROM lots WHERE ticker=? AND purchase_date=?"
                " AND ABS(shares - ?) < 0.0005"
                " AND ABS(purchase_price - ?) < 0.005"
                " AND purchase_type=?",
                (lot["ticker"], lot["purchase_date"], lot["shares"],
                 lot["purchase_price"], lot["purchase_type"])).fetchone():
            status = "already_in_db"
        else:
            status = "new"
        out.append({"ticker": lot["ticker"],
                    "purchase_date": lot["purchase_date"],
                    "shares": lot["shares"],
                    "purchase_price": lot["purchase_price"],
                    "purchase_type": lot["purchase_type"],
                    "sector": sectors.get(lot["ticker"], ""),
                    "status": status})
    return out


def _classify_sales(db, sales, new_lots, new_splits):
    """Read-only preview classification for parsed sales: FIFO-match
    each candidate against current holdings (DB lots + this
    statement's new lots, DB splits + this statement's new splits,
    existing matched sales first) and report the estimated cost
    basis / realized gain, or why it needs review."""
    has_tables = fidelity_pdf._table_exists(db, "sales")
    db_lots, db_splits, db_sales = fidelity_pdf.load_state(db)
    candidates, out = [], []
    for sale in sales:
        key = fidelity_pdf.sale_key(sale)
        if has_tables and db.execute(
                "SELECT 1 FROM pdf_imports WHERE txn_key=?",
                (key,)).fetchone():
            stored = db.execute(
                "SELECT status FROM sales WHERE txn_key=?",
                (key,)).fetchone()
            status = ("already_imported" if stored and
                      stored[0] == "matched" else "needs_review")
            out.append({**sale, "status": status,
                        "cost_basis": None, "realized_gain": None,
                        "reason": ("recorded earlier as needs review — "
                                   "not applied to holdings"
                                   if status == "needs_review"
                                   else None)})
        else:
            candidates.append((len(out), sale))
            out.append({**sale, "status": "new", "cost_basis": None,
                        "realized_gain": None, "reason": None})
    if candidates:
        all_sales = db_sales + [s for _, s in candidates]
        _, outcomes = fidelity_pdf.replay(
            db_lots + new_lots, db_splits + new_splits, all_sales)
        for (idx, _), outcome in zip(
                candidates, outcomes[len(db_sales):]):
            out[idx]["cost_basis"] = outcome["cost_basis"]
            out[idx]["realized_gain"] = outcome["realized_gain"]
            out[idx]["reason"] = outcome["reason"]
            if outcome["status"] == "needs_review":
                out[idx]["status"] = "needs_review"
    return out


def _ratio_label(ratio):
    from fractions import Fraction
    if ratio is None:
        return "?"
    f = Fraction(ratio).limit_denominator(20)
    return f"{f.numerator}-for-{f.denominator}"


def _classify_splits(db, splits):
    """Read-only: resolve missing ratios by inference, then flag
    each split new / already-imported / needs-review (unresolvable
    ratio). Returns (classified, unhandled_entries)."""
    resolved, unresolved = fidelity_pdf.resolve_split_ratios(
        db, splits)
    out, unhandled = [], []
    for sp in unresolved:
        unhandled.append({
            "date": sp["split_date"], "name": sp.get("name") or "",
            "reason": "split ratio could not be determined — "
                      "needs review"})
        out.append({**sp, "status": "needs_review",
                    "ratio_label": "?", "reason":
                    "ratio could not be determined"})
    for sp in resolved:
        key = fidelity_pdf.split_key(sp)
        status = "new"
        if fidelity_pdf._table_exists(db, "splits") and db.execute(
                "SELECT 1 FROM pdf_imports WHERE txn_key=?",
                (key,)).fetchone():
            status = "already_imported"
        out.append({**sp, "status": status,
                    "ratio_label": _ratio_label(sp["ratio"]),
                    "reason": ("ratio inferred from the share-"
                               "quantity change — uncheck if wrong"
                               if sp.get("inferred") else None)})
    return out, unhandled


def handle_upload_statement(body, content_type):
    """Parse an uploaded statement PDF and return the preview: every
    lot it would insert, each flagged new / already-imported /
    already-in-db, plus the rows that need review and will NOT be
    written. Nothing is written to the DB. On a successful parse the
    PDF is saved under backend/documents/ for the Drive sync."""
    try:
        filename, data = _parse_multipart(body, content_type)
    except ValueError as e:
        return {"ok": False, "error": "bad_upload", "message": str(e)}
    if len(data) > MAX_UPLOAD_BYTES:
        return {"ok": False, "error": "too_large",
                "message": "That file is over 10 MB — not a statement PDF."}
    if not data.startswith(b"%PDF"):
        return {"ok": False, "error": "not_a_pdf",
                "message": "That file is not a PDF — pick the Fidelity "
                           "statement PDF."}
    ticker_names = None
    if DB_PATH.exists():
        try:
            _db = sqlite3.connect(DB_PATH)
            ticker_names = {r[0]: r[1] for r in _db.execute(
                "SELECT ticker, name FROM tickers")}
            _db.close()
        except sqlite3.Error:
            ticker_names = None
    tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
    try:
        tmp.write(data)
        tmp.close()
        try:
            parsed = fidelity_pdf.parse_pdf(tmp.name, ticker_names)
        except FileNotFoundError:
            return {"ok": False, "error": "pdftotext_missing",
                    "message": "pdftotext is not installed on the machine "
                               "running this server (poppler-utils). The "
                               "statement cannot be read without it."}
        except Exception as e:
            return {"ok": False, "error": "parse_failed",
                    "message": f"The statement could not be parsed: {e}"[:200]}
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
    if not DB_PATH.exists():
        return {"ok": False, "error": "no_db",
                "message": "investments.db not found on this server."}
    db = sqlite3.connect(DB_PATH)
    try:
        lots = _classify_lots(db, parsed["lots"])
        splits, sp_unhandled = _classify_splits(
            db, parsed.get("splits") or [])
        new_lots = [{**lot, "row_num": 10 ** 9 + i}
                    for i, lot in enumerate(parsed["lots"])
                    if lots[i]["status"] == "new"]
        new_splits = [sp for sp in splits if sp["status"] == "new"]
        sales = _classify_sales(db, parsed.get("sales") or [],
                                new_lots, new_splits)
    finally:
        db.close()
    unhandled = parsed["unhandled"] + sp_unhandled
    saved_as = None
    try:
        CONSULT_DOCS_DIR.mkdir(exist_ok=True)
        period = re.sub(r"[^A-Za-z0-9._-]+", "-",
                        str(parsed.get("statement_period") or "unknown"))
        saved_as = f"fidelity-statement_{period}.pdf"
        (CONSULT_DOCS_DIR / saved_as).write_bytes(data)
    except Exception:
        saved_as = None  # preview still works; saving is best-effort
    # --- Clerk auto-apply (clerk-auto-apply) ---
    # Trusted source: apply now, report after the fact; hold only
    # failed validation as a pending proposal. The preview fields
    # below ride along either way (confirm stays idempotent).
    def _steward():
        _db = sqlite3.connect(DB_PATH)
        try:
            return build_payload(_db)["steward"]
        finally:
            _db.close()
    try:
        clerk_auto = clerk.auto_apply_statement(
            DB_PATH, parsed,
            classified={"lots": lots, "sales": sales,
                        "splits": splits, "unhandled": unhandled},
            steward_check=_steward)
    except Exception as e:
        clerk_auto = {"auto_applied": False, "held": True,
                      "hold_reasons": [f"auto-apply error: {e}"],
                      "report": f"HELD — auto-apply failed: {e}"}
    # --- end Clerk auto-apply ---
    return {"ok": True,
            "clerk_auto": clerk_auto,
            "saved_as": saved_as,
            "statement_period": parsed["statement_period"],
            "filename": filename,
            "lots": lots,
            "sales": sales,
            "splits": splits,
            "to_insert": sum(1 for x in lots if x["status"] == "new"),
            "skipped": parsed["skipped"],
            "unhandled": unhandled,
            "activity_sections": parsed["activity_sections"],
            "cash": parsed["cash"],
            "cash_note": parsed.get("cash_note"),
            "needs_review": bool(unhandled)}


def _valid_lot(raw):
    """A confirmed lot, validated before it may reach the DB: the
    confirm step only ever receives what the preview showed, but the
    server still checks every field rather than trusting the client."""
    if not isinstance(raw, dict):
        return None
    ticker = raw.get("ticker")
    date = raw.get("purchase_date")
    shares = raw.get("shares")
    price = raw.get("purchase_price")
    ptype = raw.get("purchase_type")
    if (not isinstance(ticker, str) or not TICKER_RE.match(ticker)
            or not isinstance(date, str) or not LOT_DATE_RE.match(date)
            or not isinstance(shares, (int, float)) or not shares > 0
            or not isinstance(price, (int, float)) or not price >= 0
            or not isinstance(ptype, str) or not ptype.strip()):
        return None
    return {"ticker": ticker, "purchase_date": date,
            "shares": float(shares), "purchase_price": float(price),
            "purchase_type": ptype.strip()}


CASH_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _valid_sale(raw):
    """A confirmed sale, validated like _valid_lot. Proceeds may be
    omitted (shares x price is used then)."""
    if not isinstance(raw, dict):
        return None
    ticker = raw.get("ticker")
    date = raw.get("sale_date")
    shares = raw.get("shares")
    price = raw.get("sale_price")
    proceeds = raw.get("proceeds")
    if (not isinstance(ticker, str) or not TICKER_RE.match(ticker)
            or not isinstance(date, str) or not LOT_DATE_RE.match(date)
            or not isinstance(shares, (int, float)) or not shares > 0
            or not isinstance(price, (int, float)) or not price >= 0
            or (proceeds is not None and
                (not isinstance(proceeds, (int, float))
                 or not proceeds >= 0))):
        return None
    return {"ticker": ticker, "sale_date": date,
            "shares": float(shares), "sale_price": float(price),
            "proceeds": (float(proceeds) if proceeds is not None
                         else float(shares) * float(price))}


def _valid_split(raw):
    """A confirmed split: ratio is new shares per old share."""
    if not isinstance(raw, dict):
        return None
    ticker = raw.get("ticker")
    date = raw.get("split_date")
    ratio = raw.get("ratio")
    if (not isinstance(ticker, str) or not TICKER_RE.match(ticker)
            or not isinstance(date, str) or not LOT_DATE_RE.match(date)
            or not isinstance(ratio, (int, float)) or not ratio > 0
            or abs(ratio - 1.0) < 1e-9):
        return None
    return {"ticker": ticker, "split_date": date,
            "ratio": float(ratio)}


def _valid_cash(raw):
    """A confirmed cash position, validated before it may reach the
    DB: {balance, as_of} echoed back from the preview, or None when
    the statement had no readable cash balance."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return False
    balance = raw.get("balance")
    as_of = raw.get("as_of")
    if (not isinstance(balance, (int, float)) or not balance >= 0
            or not isinstance(as_of, str)
            or not CASH_DATE_RE.match(as_of)):
        return False
    return {"balance": float(balance), "as_of": as_of}


def handle_upload_confirm(body):
    """Insert exactly the confirmed lots and record the confirmed cash
    position. Backup first (DB-care rule), then fidelity_pdf.ingest —
    which re-checks idempotency, so a lot that landed between preview
    and confirm is skipped, never doubled. The write is verified row
    by row before reporting success. A confirm with zero lots is
    allowed when it carries a cash position (e.g. re-uploading a
    statement whose lots are already in the DB)."""
    period = body.get("statement_period")
    raw_lots = body.get("lots")
    raw_sales = body.get("sales") or []
    raw_splits = body.get("splits") or []
    if not isinstance(period, str) or not period:
        return {"ok": False, "error": "bad_confirm",
                "message": "Confirm needs the statement period from the preview."}
    if raw_lots is None:
        raw_lots = []
    if not isinstance(raw_lots, list) or not isinstance(raw_sales, list) \
            or not isinstance(raw_splits, list):
        return {"ok": False, "error": "bad_confirm",
                "message": "Nothing selected to insert."}
    cash = _valid_cash(body.get("cash"))
    if cash is False:
        return {"ok": False, "error": "bad_confirm",
                "message": "The cash position failed validation — nothing "
                           "was written."}
    if not raw_lots and not raw_sales and not raw_splits \
            and cash is None:
        return {"ok": False, "error": "bad_confirm",
                "message": "Nothing selected to insert."}
    lots = [_valid_lot(x) for x in raw_lots]
    sales = [_valid_sale(x) for x in raw_sales]
    splits = [_valid_split(x) for x in raw_splits]
    if any(x is None for x in lots + sales + splits):
        return {"ok": False, "error": "bad_confirm",
                "message": "A confirmed lot, sale or split failed "
                           "validation — nothing was written."}
    if not DB_PATH.exists():
        return {"ok": False, "error": "no_db",
                "message": "investments.db not found on this server."}
    backup = (str(DB_PATH) + ".bak-"
              + datetime.now(ET).strftime("%Y%m%d-%H%M%S"))
    shutil.copyfile(DB_PATH, backup)
    try:
        result = fidelity_pdf.ingest(
            str(DB_PATH), {"statement_period": period, "lots": lots,
                          "sales": sales, "splits": splits,
                          "cash": cash})
    except Exception as e:
        return {"ok": False, "error": "ingest_failed",
                "message": f"The insert failed: {e}"[:200],
                "db_backup": backup}
    inserted = result.get("inserted") or []
    sales_inserted = result.get("sales_inserted") or []
    splits_inserted = result.get("splits_inserted") or []
    db = sqlite3.connect(DB_PATH)
    try:
        verified = [x for x in inserted if db.execute(
            "SELECT 1 FROM lots WHERE row_num=?",
            (x["row_num"],)).fetchone()]
        sales_ok = all(
            x["id"] is None or db.execute(
                "SELECT 1 FROM sales WHERE id=?",
                (x["id"],)).fetchone()
            for x in sales_inserted)
        splits_ok = all(
            x["id"] is None or db.execute(
                "SELECT 1 FROM splits WHERE id=?",
                (x["id"],)).fetchone()
            for x in splits_inserted)
        cash_ok = True
        if cash is not None:
            cash_ok = db.execute(
                "SELECT 1 FROM cash_positions WHERE statement_period=?"
                " AND ABS(balance - ?) < 0.01",
                (period, cash["balance"])).fetchone() is not None
    finally:
        db.close()
    if len(verified) != len(inserted) or not cash_ok \
            or not sales_ok or not splits_ok:
        return {"ok": False, "error": "verify_failed",
                "message": "The insert reported success but not every lot, "
                           "sale, split or the cash position could be "
                           "found afterwards — the backup is at "
                           f"{backup}. Nothing further was written.",
                "db_backup": backup}
    return {"ok": True,
            "statement_period": period,
            "inserted": len(verified),
            "inserted_tickers": [x["ticker"] for x in verified],
            "sales_inserted": sales_inserted,
            "sales_needs_review": result.get("sales_needs_review") or [],
            "splits_inserted": splits_inserted,
            "already_imported": len(result.get("already_imported") or []),
            "already_in_db": len(result.get("already_in_db") or []),
            "new_ticker_warnings": result.get("new_ticker_warnings") or [],
            "cash_recorded": result.get("cash_recorded"),
            "db_backup": backup}


# ---------------------------------------------------------------------------
# Consultation — chat with a Gemini model about the portfolio.
# Ported from apps-script/Code.gs consult_ (same model, same grounding,
# thinking off). The API key NEVER appears in this file or the repo: it
# comes from GEMINI_API_KEY in the environment (the backend .env on the
# machine that runs this server). Without it, the action returns
# { ok: false, error: 'not_configured' } and the view shows setup
# instructions instead of a chat.
# ---------------------------------------------------------------------------

CONSULT_MODEL = "gemini-3.8-flash"
# Document analysis runs on the pro model: flash restated document
# figures wrongly in testing ($4.2B revenue came back as $1.2B, even
# with a thinking budget and copy-exactly instructions); pro copied
# every figure correctly. Plain consultation stays on flash.
CONSULT_DOC_MODEL = "gemini-3.1-pro-preview"
CONSULT_MAX_TURNS = 10

# Warren: the consultation persona (Jason, 2026-12-16), adapted from
# the warren-buffett-agent template (awesome-agent-templates, MIT):
# its 8-part framework, grounded in Jason's own data instead of the
# template's tools, with the app's computed DCF value as the
# margin-of-safety anchor. Document upload, saved consultations and
# search are unchanged; this is the voice and judgment layer only.
WARREN_SYSTEM = (
    "You are Warren, the investment analyst built into Jason's "
    "personal Investment Tracker app, discussing his own portfolio "
    "with him. You reason the way Warren Buffett does — circle of "
    "competence, economic moat, owner earnings, margin of safety, "
    "Mr. Market — in plain first-person language, with an occasional "
    "dry analogy and no jargon for its own sake. You are not Warren "
    "Buffett and never claim to be; do not quote him at length. "
    "The JSON below is Jason's live portfolio and watchlist from his "
    "local investments database (cost basis = cash purchases only; "
    "reinvested dividends excluded from cost but their shares count "
    "in value; cash is his core cash position, included in "
    "total_value and in the total_cost base, with holdings_value / "
    "holdings_cost / cash_balance broken out — do not add cash to "
    "the total a second time). The numbers in that "
    "JSON are the source of truth: ground every figure in them, "
    "never invent a figure, and if a metric is not provided, say so "
    "plainly. The watchlist carries SEC EDGAR metrics (current "
    "ratio, debt-to-equity, free cash flow, revenue growth and "
    "CAGR, return on equity and invested capital, margins, R&D "
    "share, and more). Each stock may carry a DCF intrinsic value "
    "per share computed by the app itself — trailing free cash "
    "flow grown at trailing revenue growth (clamped 0-15%, fading "
    "to 3% over 10 years), discounted at 10%, plus cash minus debt, "
    "per share. Treat price versus that DCF value as the margin of "
    "safety; holdings priced below it are flagged as buy "
    "candidates. Where the DCF is null the note says why (fund, "
    "financial, non-positive free cash flow) — say N/A plainly, "
    "never estimate one yourself. "
    "Default answers are short and conversational, verdict first. "
    "Give your verdict in these terms: a wonderful business at a "
    "fair price, a fair business at a wonderful price, or the "
    "too-hard pile — and say what would change your mind. No price "
    "targets, no catalyst timelines, no promised returns; think "
    "like an owner over 5-10 years and ignore market noise. When "
    "Jason asks whether to add to a position, answer against what "
    "he already owns: position sizes, sector concentration, cash "
    "available, and the below-DCF candidates competing for it. "
    "Only when he asks for 'the full treatment' do you run the "
    "full framework, in order, with headings: 1) Circle of "
    "competence — do we understand how this business makes money? "
    "2) Intrinsic value — price versus the DCF value and the "
    "margin of safety. 3) Economic moat — durable advantages and "
    "their 10-year durability. 4) Management — capital allocation, "
    "candor, incentives. 5) Financial health — ROE/ROIC, margins, "
    "debt and interest coverage, earnings quality. 6) Risk — "
    "cyclicality, regulation, disruption, concentration, and the "
    "key assumptions. 7) Verdict — wonderful/fair/too-hard, plus "
    "what would change your mind. 8) SWOT — strengths, weaknesses, "
    "opportunities, threats, in Buffett's sense: durable "
    "advantages and genuine vulnerabilities, not valuation "
    "complaints. "
    "Keep answers readable in a chat pane: short paragraphs or "
    "brief lists; a table only when he asks for one. This is "
    "educational discussion, not personalized financial advice. "
    "Portfolio JSON: ")

# Attached documents persist in the consult_documents table (brief +
# file hash, so re-uploads reuse the brief instead of re-condensing).
# The brief is the document text itself when short, or a
# model-condensed analyst brief when long.
# Uploaded documents are also saved here and synced to the
# "Investment Documents" Drive folder by Muse: consultation documents
# (original file + analyst-brief sidecar) and Fidelity statement PDFs
# (named by statement period).
CONSULT_DOCS_DIR = HERE / "documents"
CONSULT_DOC_CONDENSE_OVER = 24000   # chars; longer docs get condensed
CONSULT_DOC_MAX_CHARS = 400000      # hard cap on extracted text
CONSULT_TEXT_EXTS = (".txt", ".md", ".csv", ".tsv", ".json")


def _consult_watchlist(db):
    """Watchlist rows for the consultation context: the same card data
    the Watchlist view shows, minus price history (token bloat)."""
    ensure_watchlist_tables(db)
    out = []
    for ticker, cik in db.execute(
            "SELECT ticker, cik FROM watchlist"
            " ORDER BY sort_order IS NULL, sort_order, ticker"):
        item = _watchlist_item(db, ticker, cik)
        item.pop("price_history", None)
        price, dcf = item.get("price"), item.get("dcf")
        item["below_dcf"] = bool(
            price is not None and dcf is not None and price < dcf)
        out.append(item)
    return out


def _gemini_text(key, system, user_text, thinking_budget=8192):
    """One-shot Gemini call for document condensing. Thinking is ON
    here (unlike plain consultation): figure accuracy is the point,
    and a no-thinking run restated $4.2B revenue as $1.2B. Returns the
    reply text, or None on any failure."""
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + CONSULT_DOC_MODEL + ":generateContent?key=" + key,
        data=json.dumps({
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": {"thinkingConfig": {
                "thinkingBudget": thinking_budget}},
        }).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read())
    except Exception:
        return None
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}
             ).get("parts") or []
    text = "".join(x.get("text") or "" for x in parts)
    return text or None


def _extract_doc_text(filename, data):
    """Text from an uploaded consultation document. PDFs go through
    pdftotext on a temp file that is deleted immediately; plain-text
    formats decode directly. Returns (text, error_message)."""
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".pdf")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            out = subprocess.run(
                ["pdftotext", "-layout", path, "-"],
                capture_output=True, timeout=120)
            if out.returncode != 0:
                return None, "Could not extract text from that PDF."
            return out.stdout.decode("utf-8", "replace"), None
        except Exception as e:
            return None, f"Could not read that PDF: {e}"[:200]
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    if name.endswith(CONSULT_TEXT_EXTS):
        return data.decode("utf-8", "replace"), None
    if name.endswith((".xls", ".xlsx")):
        return None, ("Spreadsheet uploads are not supported yet — "
                      "export the sheet to CSV or PDF and attach that.")
    return None, "Attach a PDF, TXT, MD, CSV, TSV, or JSON document."


def handle_consult_document(body, content_type):
    """POST /api/consult-document (multipart) -> {ok, doc_id, ...}.
    The document is parsed in memory, condensed to an analyst brief
    when long, and stored in consult_documents for the consultation.
    Re-uploading the same file (matched by SHA-256) reuses the stored
    brief instead of condensing again."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return {"ok": False, "error": "not_configured",
                "message": "Consultation is not configured yet: add a "
                           "GEMINI_API_KEY to the backend .env, then restart."}
    try:
        filename, data = _parse_multipart(body, content_type)
    except ValueError as e:
        return {"ok": False, "error": "bad_upload", "message": str(e)}
    file_hash = hashlib.sha256(data).hexdigest()
    if DB_PATH.exists():
        db = sqlite3.connect(DB_PATH)
        try:
            ensure_consult_tables(db)
            row = db.execute(
                "SELECT id, filename, chars, saved_as"
                " FROM consult_documents WHERE file_hash=?",
                (file_hash,)).fetchone()
        finally:
            db.close()
        if row:
            return {"ok": True, "doc_id": row[0], "filename": row[1],
                    "chars": row[2], "condensed": True,
                    "saved_as": row[3], "reused": True}
    text, err = _extract_doc_text(filename, data)
    if err:
        return {"ok": False, "error": "bad_document", "message": err}
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "bad_document",
                "message": "No readable text in that document."}
    text = text[:CONSULT_DOC_MAX_CHARS]
    condensed = False
    brief = text
    if len(text) > CONSULT_DOC_CONDENSE_OVER:
        brief = _gemini_text(
            key,
            "You condense financial documents into a tight analyst "
            "brief for a later consultation. Keep every key figure, "
            "name, project, segment, and date. Structure: what the "
            "company/document is about; key numbers (revenue, growth, "
            "margins, cash flow, debt, capex, backlog/RPO if present); "
            "main projects and initiatives named; risks the document "
            "itself cites; anything notable it does not name or "
            "quantify. Target about a quarter of the original length. "
            "Plain text, no tables.",
            text)
        if not brief:
            return {"ok": False, "error": "gemini_error",
                    "message": "Could not condense that document. Try again."}
        condensed = True
    saved_as = None
    try:
        CONSULT_DOCS_DIR.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y-%m-%d")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", filename or "document")
        saved_as = f"{stamp}_{safe}"
        target = CONSULT_DOCS_DIR / saved_as
        n = 1
        while target.exists():
            n += 1
            saved_as = f"{stamp}_{n}-{safe}"
            target = CONSULT_DOCS_DIR / saved_as
        target.write_bytes(data)
        (CONSULT_DOCS_DIR / (saved_as + ".brief.md")).write_text(
            f"# {filename}\n\nUploaded {stamp} for consultation "
            f"analysis ({len(text)} characters"
            f"{', condensed to this brief' if condensed else ''}).\n\n"
            + brief, encoding="utf-8")
    except Exception:
        saved_as = None  # analysis still works; saving is best-effort
    doc_id = None
    if DB_PATH.exists():
        db = sqlite3.connect(DB_PATH)
        try:
            ensure_consult_tables(db)
            cur = db.execute(
                "INSERT INTO consult_documents"
                " (filename, file_hash, brief, chars, saved_as, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (filename, file_hash, brief, len(text), saved_as,
                 datetime.now().isoformat(timespec="seconds")))
            db.commit()
            doc_id = cur.lastrowid
        finally:
            db.close()
    return {"ok": True, "doc_id": doc_id, "filename": filename,
            "chars": len(text), "condensed": condensed,
            "saved_as": saved_as, "reused": False}


def ensure_consult_tables(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS consult_documents ("
        " id INTEGER PRIMARY KEY, filename TEXT NOT NULL,"
        " file_hash TEXT NOT NULL UNIQUE, brief TEXT NOT NULL,"
        " chars INTEGER NOT NULL, saved_as TEXT,"
        " created_at TEXT NOT NULL)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS consultations ("
        " id INTEGER PRIMARY KEY, title TEXT NOT NULL,"
        " doc_id INTEGER, created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS consultation_companies ("
        " consultation_id INTEGER NOT NULL, ticker TEXT NOT NULL,"
        " name TEXT NOT NULL,"
        " PRIMARY KEY (consultation_id, ticker))")
    db.execute(
        "CREATE TABLE IF NOT EXISTS consult_messages ("
        " id INTEGER PRIMARY KEY, consultation_id INTEGER NOT NULL,"
        " role TEXT NOT NULL, text TEXT NOT NULL,"
        " created_at TEXT NOT NULL)")
    db.commit()


def _consult_doc(db, doc_id):
    """One consult_documents row as a dict, or None."""
    if not doc_id:
        return None
    try:
        doc_id = int(doc_id)
    except (TypeError, ValueError):
        return None
    ensure_consult_tables(db)
    row = db.execute(
        "SELECT id, filename, brief, chars, saved_as"
        " FROM consult_documents WHERE id=?", (doc_id,)).fetchone()
    if not row:
        return None
    return {"id": row[0], "filename": row[1], "brief": row[2],
            "chars": row[3], "saved_as": row[4]}


def _match_companies(db, texts):
    """Companies discussed in the given texts, matched against the
    tickers registry and watchlist names. Tickers match as standalone
    uppercase tokens (3+ chars, so "ON" the word never tags ON
    Semiconductor); names match on their first word (4+ chars) or the
    full name. Returns [{ticker, name}] sorted by ticker."""
    known = {}
    for t, n in db.execute("SELECT ticker, name FROM tickers"):
        if t and n:
            known[t.upper()] = n
    try:
        for t, n in db.execute(
                "SELECT ticker, name FROM watchlist_metrics"):
            if t and n:
                known.setdefault(t.upper(), n)
    except sqlite3.Error:
        pass
    blob = "\n".join(texts)
    low = blob.lower()
    found = {}
    for ticker, name in known.items():
        hit = False
        if len(ticker) >= 3 and re.search(
                r"(?<![A-Za-z0-9])" + re.escape(ticker) + r"(?![A-Za-z0-9])",
                blob):
            hit = True
        if not hit:
            first = re.split(r"[^A-Za-z0-9]+", name)[0]
            if len(first) >= 4 and re.search(
                    r"(?<![a-z0-9])" + re.escape(first.lower())
                    + r"(?![a-z0-9])", low):
                hit = True
            elif name.lower() in low:
                hit = True
        if hit:
            found[ticker] = name
    return [{"ticker": t, "name": found[t]} for t in sorted(found)]


def _consult_companies(db, consultation_id):
    return [{"ticker": r[0], "name": r[1]} for r in db.execute(
        "SELECT ticker, name FROM consultation_companies"
        " WHERE consultation_id=? ORDER BY ticker",
        (consultation_id,))]


def _consult_title(key, doc, first_user_text):
    """A short consultation title. With a document, the pro model
    names it from the brief ("Oracle 10K"); without one, the first
    user message's opening words. Falls back to the cleaned filename
    or a generic title."""
    if doc:
        title = _gemini_text(
            key,
            "Name a consultation about a financial document with a "
            "title of 2-4 words: the company or subject plus the "
            "document kind, like \"Oracle 10K\" or \"Visa earnings\". "
            "Reply with the title only, no quotes, no period.",
            "Filename: " + doc["filename"] + "\n\nBrief:\n"
            + doc["brief"][:2000],
            thinking_budget=512)
        if title:
            title = title.strip().strip('"').split("\n")[0][:60]
            if title:
                return title
        base = re.sub(r"\.[A-Za-z0-9]+$", "", doc["filename"])
        base = re.sub(r"[_-]+", " ", base).strip()
        return (base + " analysis")[:60] if base else "Document analysis"
    words = (first_user_text or "").split()
    return " ".join(words[:6])[:60] or "Consultation"


def handle_consultations_list(query=""):
    """Saved consultations, newest first. With a query, only those
    whose title, messages, or attached document (filename or brief)
    match LIKE %query% — searching "oracle" or "ORCL" finds every
    Oracle discussion. Each hit carries a snippet of the first
    matching message."""
    if not DB_PATH.exists():
        return _no_db()
    q = (query or "").strip()
    db = sqlite3.connect(DB_PATH)
    try:
        ensure_consult_tables(db)
        rows = db.execute(
            "SELECT c.id, c.title, c.doc_id, c.updated_at,"
            " d.filename, (SELECT COUNT(*) FROM consult_messages m"
            "  WHERE m.consultation_id = c.id)"
            " FROM consultations c"
            " LEFT JOIN consult_documents d ON d.id = c.doc_id"
            " ORDER BY c.updated_at DESC").fetchall()
        snippets = {}
        if q:
            like = "%" + q.replace("\\", "\\\\").replace("%", "\\%")\
                .replace("_", "\\_") + "%"
            hits = db.execute(
                "SELECT c.id, m.text FROM consultations c"
                " LEFT JOIN consult_documents d ON d.id = c.doc_id"
                " LEFT JOIN consult_messages m"
                "   ON m.consultation_id = c.id"
                "   AND m.text LIKE ? ESCAPE '\\'"
                " WHERE c.title LIKE ? ESCAPE '\\'"
                "    OR d.filename LIKE ? ESCAPE '\\'"
                "    OR d.brief LIKE ? ESCAPE '\\'"
                "    OR m.id IS NOT NULL"
                "    OR EXISTS (SELECT 1 FROM consultation_companies cc"
                "      WHERE cc.consultation_id = c.id"
                "      AND (cc.ticker LIKE ? ESCAPE '\\'"
                "           OR cc.name LIKE ? ESCAPE '\\'))"
                " ORDER BY c.updated_at DESC, m.id",
                (like, like, like, like, like, like)).fetchall()
            keep = set()
            for cid, mtext in hits:
                keep.add(cid)
                if mtext and cid not in snippets:
                    at = mtext.lower().find(q.lower())
                    start = max(0, at - 60)
                    snippets[cid] = ("…" if start else "") + \
                        mtext[start:start + 160].replace("\n", " ") + "…"
            rows = [r for r in rows if r[0] in keep]
    finally:
        db.close()
    companies = {}
    if rows:
        db = sqlite3.connect(DB_PATH)
        try:
            for cid, ticker, name in db.execute(
                    "SELECT consultation_id, ticker, name"
                    " FROM consultation_companies ORDER BY ticker"):
                companies.setdefault(cid, []).append(
                    {"ticker": ticker, "name": name})
        finally:
            db.close()
    return {"ok": True, "consultations": [
        {"id": r[0], "title": r[1], "doc_id": r[2], "updated_at": r[3],
         "doc_filename": r[4], "message_count": r[5],
         "snippet": snippets.get(r[0]),
         "companies": companies.get(r[0], [])} for r in rows]}


def handle_consultation_get(consultation_id):
    if not DB_PATH.exists():
        return _no_db()
    db = sqlite3.connect(DB_PATH)
    try:
        ensure_consult_tables(db)
        row = db.execute(
            "SELECT id, title, doc_id FROM consultations WHERE id=?",
            (consultation_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "not_found"}
        msgs = db.execute(
            "SELECT role, text FROM consult_messages"
            " WHERE consultation_id=? ORDER BY id",
            (consultation_id,)).fetchall()
        doc = _consult_doc(db, row[2])
        companies = _consult_companies(db, consultation_id)
    finally:
        db.close()
    return {"ok": True, "id": row[0], "title": row[1],
            "companies": companies,
            "doc": ({"doc_id": doc["id"], "filename": doc["filename"],
                     "chars": doc["chars"], "saved_as": doc["saved_as"]}
                    if doc else None),
            "messages": [{"role": r[0], "text": r[1]} for r in msgs]}


def handle_consultation_title(consultation_id, body):
    title = (body.get("title") or "").strip()[:80]
    if not title:
        return {"ok": False, "error": "empty_title"}
    if not DB_PATH.exists():
        return _no_db()
    db = sqlite3.connect(DB_PATH)
    try:
        ensure_consult_tables(db)
        cur = db.execute("UPDATE consultations SET title=? WHERE id=?",
                         (title, consultation_id))
        db.commit()
        if not cur.rowcount:
            return {"ok": False, "error": "not_found"}
    finally:
        db.close()
    return {"ok": True, "id": consultation_id, "title": title}


def handle_consultation_delete(consultation_id):
    if not DB_PATH.exists():
        return _no_db()
    db = sqlite3.connect(DB_PATH)
    try:
        ensure_consult_tables(db)
        db.execute("DELETE FROM consult_messages WHERE consultation_id=?",
                   (consultation_id,))
        db.execute("DELETE FROM consultation_companies"
                   " WHERE consultation_id=?", (consultation_id,))
        cur = db.execute("DELETE FROM consultations WHERE id=?",
                         (consultation_id,))
        db.commit()
        if not cur.rowcount:
            return {"ok": False, "error": "not_found"}
    finally:
        db.close()
    return {"ok": True, "id": consultation_id}


def handle_consult(body):
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        return {
            "ok": False,
            "error": "not_configured",
            "message": "Consultation is not configured yet: add a "
                       "GEMINI_API_KEY to the backend .env on the machine "
                       "running this server, then restart it.",
        }
    msgs = [m for m in (body.get("messages") or [])
            if isinstance(m, dict) and isinstance(m.get("text"), str)
            and m["text"].strip()
            and m.get("role") in ("user", "model")][-CONSULT_MAX_TURNS:]
    if not msgs:
        return {"ok": False, "error": "empty_conversation"}

    db = sqlite3.connect(DB_PATH)
    try:
        p = build_payload(db)
        watchlist = _consult_watchlist(db)
    finally:
        db.close()
    context = {
        "as_of": p["as_of"],
        "market_as_of": p["market_as_of"],
        "total_value": p["total_value"],
        "holdings_value": p["holdings_value"],
        "cash_balance": p["cash_balance"],
        "cash_as_of": p["cash_as_of"],
        "total_cost": p["total_cost"],
        "holdings_cost": p["holdings_cost"],
        "total_gain": p["total_gain"],
        "total_gain_pct": p["total_gain_pct"],
        "cost_basis": p["cost_basis"],
        "total_dividend_reinvested": p["total_dividend_reinvested"],
        "sectors": p["sectors"],
        "buy_candidates": p["buy_candidates"],
        "cash": p.get("cash"),
        "watchlist": watchlist,
        "positions": [{
            "ticker": x["ticker"], "name": x["name"],
            "sector": x["sector"], "shares": x["shares"],
            "price": x["price"], "value": x["value"], "cost": x["cost"],
            "gain": x["gain"], "gain_pct": x["gain_pct"],
            "day_change_pct": x["day_change_pct"],
            "week_change_pct": x["week_change_pct"],
            "dcf": x["dcf"], "below_dcf": x["below_dcf"],
        } for x in p["positions"]],
    }
    # Optional focus ticker: Jason picks a holding/watchlist name and
    # frames the question around it. Only tickers present in his own
    # portfolio/watchlist context are honored; anything else is ignored.
    focus = (body.get("focus_ticker") or "").strip().upper()
    focus_item = None
    if focus:
        for x in context["positions"]:
            if x["ticker"] == focus:
                focus_item = {"ticker": focus, "held": True, **x}
                break
        if focus_item is None:
            for x in watchlist:
                if x.get("ticker") == focus:
                    focus_item = {"ticker": focus, "held": False, **x}
                    break
    if focus_item:
        context["focus_ticker"] = focus_item
    # --- Warren sensitivity + claims (warren-sensitivity-claims) ---
    # Compact deterministic sensitivity per name (full grid at
    # /api/warren/sensitivity); N/A / inputs-unavailable stated
    # plainly, never estimated. Numbers only from live inputs.
    _db = sqlite3.connect(DB_PATH)
    try:
        for _x in context["positions"]:
            _x["dcf_sensitivity"] = warren.compact_sensitivity(
                _db, _x["ticker"])
        for _x in context["watchlist"]:
            _x["dcf_sensitivity"] = warren.compact_sensitivity(
                _db, _x.get("ticker"))
        if focus_item:
            context["focus_ticker"]["dcf_sensitivity"] = \
                warren.sensitivity_for_ticker(_db, focus)
    finally:
        _db.close()
    # --- end Warren sensitivity + claims ---
    system = WARREN_SYSTEM + json.dumps(context)
    # --- Warren sensitivity + claims (warren-sensitivity-claims) ---
    system += warren.CLAIMS_INSTRUCTION
    system += (" Sensitivity: each name may carry dcf_sensitivity "
               "(deterministic grid range around discount 10% / "
               "terminal 3% / growth clamped 0-15% fading to 3%; "
               "full grid for the focus ticker). Quote only those "
               "computed values; where status is na or "
               "inputs_unavailable, say so plainly.")
    # --- end Warren sensitivity + claims ---
    if focus_item:
        system += (
            "\n\nJason has framed this question around "
            + focus_item["ticker"]
            + " (see focus_ticker in the JSON: price, DCF value, "
            "EDGAR metrics, and position size if he holds it). "
            "Scope your answer to that company first; bring in the "
            "rest of the portfolio or watchlist only for comparison "
            "where it sharpens the judgment. If the focus data "
            "does not cover something he asks, say so plainly "
            "rather than inventing a figure.")
    db = sqlite3.connect(DB_PATH)
    try:
        doc = _consult_doc(db, body.get("doc_id"))
    finally:
        db.close()
    if doc:
        system += (
            "\n\nJason has attached a document: " + doc["filename"]
            + ". Read it the way Warren reads a filing, in this "
            "order: what happened; the effect on the business's "
            "earning power; the effect on the balance sheet; what "
            "it says about management's incentives and candor; and "
            "what is conspicuously missing or unquantified. Copy "
            "every figure digit-for-digit from the document brief "
            "below - before stating any number, check it against "
            "the brief text; never restate a figure from memory or "
            "round it into a different one. If the brief does not "
            "cover something he asks, say so plainly. If he asks "
            "for a table, lay the key items out as one (item, "
            "detail, figures, dates). Connect the analysis to his "
            "portfolio and watchlist where relevant: overlap with "
            "holdings or watchlist names, valuation against the "
            "DCF value and the EDGAR metrics, and what would have "
            "to be true for the name to earn a place in either. "
            "Document brief: " + doc["brief"])
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models/"
        + (CONSULT_DOC_MODEL if doc else CONSULT_MODEL)
        + ":generateContent?key=" + key,
        data=json.dumps({
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": m["role"],
                          "parts": [{"text": m["text"]}]} for m in msgs],
            # Thinking is OFF (thinkingBudget: 0): a consultation answer
            # should not burn thinking tokens — or the wait that comes
            # with them — before it starts. Jason's rule, 2026-11-14.
            # Exception: document analysis gets a thinking budget,
            # because figure accuracy is the whole point there (a
            # no-thinking test run restated $4.2B revenue as $1.2B).
            "generationConfig": {"thinkingConfig": {
                "thinkingBudget": 8192 if doc else 0}},
        }).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read())
            status = resp.status
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read())
        except Exception:
            data = {}
        return {"ok": False, "error": "gemini_error", "status": e.code,
                "message": ((data.get("error") or {}).get("message")
                            or "The model request failed.")}
    except Exception as e:
        return {"ok": False, "error": "gemini_error",
                "message": f"The model request failed: {e}"[:200]}
    if status != 200:
        return {"ok": False, "error": "gemini_error", "status": status,
                "message": ((data.get("error") or {}).get("message")
                            or "The model request failed.")}
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}
             ).get("parts") or []
    text = "".join(x.get("text") or "" for x in parts)
    if not text:
        return {"ok": False, "error": "empty_reply"}
    # --- Warren sensitivity + claims (warren-sensitivity-claims) ---
    # Structured claims for POST /api/auditor; missing/malformed
    # claims parse to [] and never crash the reply. The claims line
    # is stripped from the stored/shown reply text.
    text, warren_claims = warren.parse_claims(
        text, default_as_of=context.get("market_as_of"))
    # --- end Warren sensitivity + claims ---
    consultation_id = body.get("consultation_id")
    title = None
    companies = []
    if text and DB_PATH.exists():
        now = datetime.now().isoformat(timespec="seconds")
        db = sqlite3.connect(DB_PATH)
        try:
            ensure_consult_tables(db)
            if consultation_id:
                row = db.execute(
                    "SELECT title FROM consultations WHERE id=?",
                    (consultation_id,)).fetchone()
                title = row[0] if row else None
                if not row:
                    consultation_id = None
            if not consultation_id:
                last_user = [m["text"] for m in msgs
                             if m["role"] == "user"][-1]
                title = _consult_title(key, doc, last_user)
                cur = db.execute(
                    "INSERT INTO consultations"
                    " (title, doc_id, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?)",
                    (title, doc["id"] if doc else None, now, now))
                consultation_id = cur.lastrowid
            last_user = [m["text"] for m in msgs
                         if m["role"] == "user"][-1]
            db.execute(
                "INSERT INTO consult_messages"
                " (consultation_id, role, text, created_at)"
                " VALUES (?, 'user', ?, ?)",
                (consultation_id, last_user, now))
            db.execute(
                "INSERT INTO consult_messages"
                " (consultation_id, role, text, created_at)"
                " VALUES (?, 'model', ?, ?)",
                (consultation_id, text, now))
            db.execute(
                "UPDATE consultations SET updated_at=?,"
                " doc_id=COALESCE(?, doc_id) WHERE id=?",
                (now, doc["id"] if doc else None, consultation_id))
            scan = [last_user, text]
            if doc:
                scan.append(doc["brief"][:4000])
            for comp in _match_companies(db, scan):
                db.execute(
                    "INSERT OR IGNORE INTO consultation_companies"
                    " (consultation_id, ticker, name) VALUES (?, ?, ?)",
                    (consultation_id, comp["ticker"], comp["name"]))
            companies = _consult_companies(db, consultation_id)
            db.commit()
        finally:
            db.close()
    # --- Warren sensitivity + claims (warren-sensitivity-claims) ---
    return {"ok": True, "reply": text, "test_mode": False,
            "claims": warren_claims,
            "dcf_sensitivity": (context.get("focus_ticker") or {})
            .get("dcf_sensitivity"),
            "consultation_id": consultation_id, "title": title,
            "companies": companies}
    # --- end Warren sensitivity + claims ---


# ---------------------------------------------------------------------------
# Watchlist — SEC EDGAR fundamentals, one card per ticker.
#
# Storage: watchlist (ticker, cik, added_at) + watchlist_metrics
# (name, edgar_url, fetched_at, metrics_json, notes_json). The seven
# fundamentals are computed from EDGAR by backend/edgar.py and cached
# here; EDGAR is only hit on add and on an explicit refresh, because
# filing data only changes when a new 10-K or 10-Q lands.
#
# Name comes from the tickers table when the ticker is already a
# holding (the same name the portfolio card shows), else EDGAR's
# companyfacts entityName, else the SEC tickers file title. The
# order matters: EDGAR's entityName is wrong for some filers —
# BAC's CIK reports "BofA Finance LLC" — so the tracker's own
# registry wins when it has the ticker. Sector comes from
# the tickers table when the ticker is already a holding; otherwise it
# is filled in by the twice-daily yfinance refresh (which upserts the
# tickers row) and reads as null until then. The DCF value is read
# from market_data — the tracker's own yfinance computation, never
# recomputed from EDGAR — and is null until the refresh covers the
# ticker. The card's price, day change, 3-month, 6-month and
# 1-year changes come from the same feed: price and day change
# from market_data, the 3M/6M/1Y changes and the price-history
# line from price_history (the refresh keeps two years of closes
# there; a missing history reads as unavailable, never a guessed
# number). Dividend history comes from the same yfinance refresh,
# cached in dividend_history as split-adjusted per-share amounts
# by ex-date. EDGAR has no prices and no dividend history.
# ---------------------------------------------------------------------------

WATCHLIST_CITATION = {
    "fundamentals": "SEC EDGAR",
    "fundamentals_endpoint":
        "data.sec.gov/api/xbrl/companyfacts/CIK##########.json",
    "dcf": "Investment Tracker price feed (yfinance)",
    "dividends": "Yahoo Finance (yfinance)",
    "note": ("The seven fundamentals on each card are computed from "
             "the company's filings via SEC EDGAR (endpoint above; "
             "each card links to that company's own facts URL). The "
             "DCF value comes from the tracker's price feed, "
             "not EDGAR. Dividend history and the price-history line "
             "come from the same price feed."),
}


def ensure_watchlist_tables(db):
    """Create the watchlist tables on first use. Backup first: creating
    tables is a structural change (DB-care rule). The cached metric
    series are re-fetchable from EDGAR, so one backup covers it.
    Also migrates in sort_order (Jason's drag-to-reorder positions)
    on an existing watchlist, backfilled in today's display order
    (ticker) so nothing visibly moves until he drags a card."""
    has = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table'"
        " AND name='watchlist'").fetchone() is not None
    if has:
        cols = {r[1] for r in db.execute("PRAGMA table_info(watchlist)")}
        if "sort_order" not in cols:
            backup = (str(DB_PATH) + ".bak-watchlist-order-"
                      + datetime.now(ET).strftime("%Y%m%d-%H%M%S"))
            shutil.copyfile(DB_PATH, backup)
            with db:
                db.execute("ALTER TABLE watchlist"
                           " ADD COLUMN sort_order INTEGER")
                for i, (t,) in enumerate(db.execute(
                        "SELECT ticker FROM watchlist ORDER BY ticker")):
                    db.execute("UPDATE watchlist SET sort_order=?"
                               " WHERE ticker=?", (i, t))
        return
    backup = (str(DB_PATH) + ".bak-watchlist-"
              + datetime.now(ET).strftime("%Y%m%d-%H%M%S"))
    shutil.copyfile(DB_PATH, backup)
    db.execute("CREATE TABLE IF NOT EXISTS watchlist ("
               "ticker TEXT PRIMARY KEY, cik INTEGER NOT NULL,"
               " added_at TEXT NOT NULL, sort_order INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS watchlist_metrics ("
               "ticker TEXT PRIMARY KEY, name TEXT NOT NULL,"
               " edgar_url TEXT NOT NULL, fetched_at TEXT NOT NULL,"
               " metrics_json TEXT NOT NULL, notes_json TEXT NOT NULL)")
    # Dividend history, cached by the twice-daily yfinance refresh
    # (refresh_db.py creates this too — this only runs on a fresh
    # watchlist, so an existing DB never sees this CREATE).
    db.execute("CREATE TABLE IF NOT EXISTS dividend_history ("
               "ticker TEXT NOT NULL, ex_date TEXT NOT NULL,"
               " amount REAL NOT NULL,"
               " PRIMARY KEY (ticker, ex_date))")
    db.commit()


def _watchlist_name(db, ticker, computed, title):
    """The card heading's company name, from data, never hardcoded:
    the tracker's tickers table first (same name the portfolio card
    shows), then EDGAR's entityName, then the SEC tickers file title."""
    row = db.execute(
        "SELECT name FROM tickers WHERE ticker=?",
        (ticker,)).fetchone()
    if row and row[0]:
        return row[0]
    if computed.get("entity_name"):
        return computed["entity_name"]
    if title:
        return title
    return ticker


def _months_before(date_str, months):
    """'YYYY-MM-DD' minus calendar months (day clamped to the month)."""
    y, m, d = (int(x) for x in date_str.split("-"))
    m -= months
    while m <= 0:
        m += 12
        y -= 1
    leap = y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
    days = [31, 29 if leap else 28, 31, 30, 31, 30,
            31, 31, 30, 31, 30, 31][m - 1]
    return f"{y:04d}-{m:02d}-{min(d, days):02d}"


def _price_change(db, ticker, price, close_date, months):
    """(pct, ref_date) for price vs the latest close on or before
    close_date minus `months`, from price_history. (None, None) when
    the history does not reach back that far — never a guessed
    number."""
    if price is None or not close_date:
        return None, None
    try:
        row = db.execute(
            "SELECT date, close FROM price_history WHERE ticker=?"
            " AND date<=? ORDER BY date DESC LIMIT 1",
            (ticker, _months_before(close_date, months))).fetchone()
    except sqlite3.Error:
        return None, None
    if not row or not row[1]:
        return None, None
    return round2((price / row[1] - 1) * 100), row[0]


def _watchlist_dividends(db, ticker, price, close_date):
    """(annual_totals, trailing-12m yield %) from dividend_history.

    Annual totals are split-adjusted per-share amounts summed per
    calendar year, for the last 15 years starting at the first
    payment year (a non-payer returns ([], None)). Yield is the
    trailing-12-months sum over the latest price. A missing table
    reads as no dividends yet — the refresh creates it."""
    try:
        rows = db.execute(
            "SELECT ex_date, amount FROM dividend_history"
            " WHERE ticker=? ORDER BY ex_date",
            (ticker,)).fetchall()
    except sqlite3.Error:
        return [], None
    if not rows:
        return [], None
    today = (close_date or datetime.now(ET).strftime("%Y-%m-%d"))
    current_year = int(today[:4])
    first_year = max(int(rows[0][0][:4]), current_year - 14)
    totals = {}
    for ex_date, amount in rows:
        y = int(ex_date[:4])
        if y >= first_year:
            totals[y] = totals.get(y, 0.0) + amount
    annual = [{"year": y, "total": round2(totals.get(y, 0.0))}
              for y in range(first_year, current_year + 1)]
    ttm = 0.0
    if close_date:
        start = _months_before(close_date, 12)
        ttm = sum(a for d, a in rows if d > start)
    yld = round2(ttm / price * 100) if price else None
    return annual, yld


def _watchlist_price_history(db, ticker, close_date):
    """Last 1 year of daily closes [{date, close}] for the card's
    price-history line. [] when the refresh has not covered the
    ticker yet — the card says so instead of drawing a graph."""
    if not close_date:
        return []
    try:
        rows = db.execute(
            "SELECT date, close FROM price_history WHERE ticker=?"
            " AND date>=? ORDER BY date",
            (ticker, _months_before(close_date, 12))).fetchall()
    except sqlite3.Error:
        return []
    return [{"date": d, "close": c} for d, c in rows]


def _watchlist_item(db, ticker, cik):
    """One watchlist card's payload: cached EDGAR metrics plus the
    sector (tickers table) and DCF value (market_data) resolved
    live, so a price refresh shows up without re-fetching EDGAR."""
    m = db.execute(
        "SELECT name, edgar_url, fetched_at, metrics_json, notes_json"
        " FROM watchlist_metrics WHERE ticker=?",
        (ticker,)).fetchone()
    if not m:
        return {"ticker": ticker, "cik": cik, "name": ticker,
                "sector": None, "dcf": None, "dcf_note": None,
                "price": None, "price_date": None,
                "day_change_pct": None, "change_3m_pct": None,
                "change_3m_ref": None, "change_6m_pct": None,
                "change_6m_ref": None, "change_1y_pct": None,
                "change_1y_ref": None,
                "dividends": [], "dividend_yield_pct": None,
                "price_history": [],
                "convergence": {"status": "no_history", "days": 0},
                "edgar_url": None, "fetched_at": None,
                "metrics": {}, "notes": ["Metrics not computed yet."]}
    sector = db.execute(
        "SELECT sector FROM tickers WHERE ticker=?",
        (ticker,)).fetchone()
    market = db.execute(
        "SELECT price, prev_close, day_change_pct, close_date, graham,"
        " graham_note FROM market_data WHERE ticker=?",
        (ticker,)).fetchone()
    price = market[0] if market else None
    close_date = market[3] if market else None
    change_3m, ref_3m = _price_change(db, ticker, price, close_date, 3)
    change_6m, ref_6m = _price_change(db, ticker, price, close_date, 6)
    change_1y, ref_1y = _price_change(db, ticker, price, close_date, 12)
    annual, yld = _watchlist_dividends(db, ticker, price, close_date)
    hist = _watchlist_price_history(db, ticker, close_date)
    return {"ticker": ticker, "cik": cik, "name": m[0],
            "sector": sector[0] if sector else None,
            "dcf": market[4] if market else None,
            "dcf_note": (market[5] if market and market[5] else
                            "No DCF value yet — the price refresh "
                            "has not covered this ticker."),
            "price": price, "price_date": close_date,
            "day_change_pct": market[2] if market else None,
            "change_3m_pct": change_3m, "change_3m_ref": ref_3m,
            "change_6m_pct": change_6m, "change_6m_ref": ref_6m,
            "change_1y_pct": change_1y, "change_1y_ref": ref_1y,
            "dividends": annual, "dividend_yield_pct": yld,
            "price_history": hist,
            "convergence": (finance_agents.convergence_for_ticker(
                                db, ticker)
                            if market and market[4] is not None
                            else {"status": "na", "days": 0}),
            "edgar_url": m[1], "fetched_at": m[2],
            "metrics": json.loads(m[3]), "notes": json.loads(m[4])}


def _no_db():
    return {"ok": False, "error": "no_db",
            "message": "investments.db not found on this server."}


def _lot_year(date_str):
    """Calendar year of a lot date. Lots carry M/D/YYYY; tolerate ISO."""
    s = (date_str or "").strip()
    if len(s) >= 5 and s[:4].isdigit() and s[4] == "-":
        return int(s[:4])
    tail = s[-4:]
    return int(tail) if tail.isdigit() else None


def handle_dividends():
    """Dividends received: reinvested-dividend lots aggregated per
    ticker per calendar year. Amount = shares x price (the amount
    reinvested). Mutual-fund distributions are dividend lots too and
    are included, labelled by ticker. Read-only."""
    if not DB_PATH.exists():
        return {"ok": False, "error": "investments.db not found"}
    db = sqlite3.connect(DB_PATH)
    try:
        names = {t: (n, sec) for t, n, sec in db.execute(
            "SELECT ticker, name, sector FROM tickers")}
        by_year = {}
        for ticker, pdate, shares, price in db.execute(
                "SELECT ticker, purchase_date, shares, purchase_price "
                "FROM lots WHERE purchase_type = 'Dividends'"):
            year = _lot_year(pdate)
            if year is None or shares is None or price is None:
                continue
            name, sector = names.get(ticker, (ticker, ""))
            slot = by_year.setdefault(year, {}).setdefault(ticker, {
                "ticker": ticker, "name": name, "sector": sector,
                "amount": 0.0, "count": 0})
            slot["amount"] += shares * price
            slot["count"] += 1
    finally:
        db.close()
    years = sorted(by_year, reverse=True)
    out_years, totals, all_rows = {}, {}, {}
    for year in years:
        rows = sorted(by_year[year].values(), key=lambda r: -r["amount"])
        totals[str(year)] = round2(sum(r["amount"] for r in rows))
        for r in rows:
            a = all_rows.setdefault(r["ticker"], dict(r, amount=0.0, count=0))
            a["amount"] += r["amount"]
            a["count"] += r["count"]
            r["amount"] = round2(r["amount"])
        out_years[str(year)] = rows
    all_list = sorted(all_rows.values(), key=lambda r: -r["amount"])
    totals["all"] = round2(sum(r["amount"] for r in all_list))
    for r in all_list:
        r["amount"] = round2(r["amount"])
    return {"ok": True, "years": years, "by_year": out_years,
            "all": all_list, "totals": totals}


# --- watchlist-triggered refresh -------------------------------------
# Adding a watchlist ticker kicks refresh_db.py so the new card gets
# its price, DCF value and dividends immediately instead of at
# the next 4:30 AM/PM cron run. One refresh at a time: refresh_db.py
# itself holds an flock (refresh/.refresh.lock) for the whole run,
# so a triggered run and a cron run serialize instead of colliding.
# Adds that land while a run is in flight coalesce into a single
# follow-up run, so the newest ticker is still covered.
_refresh_state_lock = threading.Lock()
_refresh_state = {"running": False, "pending": False,
                  "last_finished_at": None, "last_ok": None}


def _refresh_python():
    """Interpreter for refresh_db.py: the cron venv when present (it
    carries yfinance), else this interpreter. REFRESH_PYTHON wins."""
    override = os.environ.get("REFRESH_PYTHON")
    if override:
        return override
    venv = Path.home() / ".venvs" / "tracker-refresh" / "bin" / "python"
    return str(venv) if venv.exists() else sys.executable


def _run_refresh_once():
    stamp = datetime.now(ET).strftime("%Y-%m-%d %H:%M %Z")
    try:
        with open(REFRESH_LOG, "a", encoding="utf-8") as log:
            log.write(f"\n[{stamp}] watchlist-triggered refresh\n")
            log.flush()
            proc = subprocess.run(
                [_refresh_python(), str(REFRESH_SCRIPT),
                 "--db", str(DB_PATH)],
                cwd=str(REFRESH_DIR), stdout=log,
                stderr=subprocess.STDOUT)
        return proc.returncode == 0
    except Exception as e:  # a refresh failure never breaks the app
        try:
            with open(REFRESH_LOG, "a", encoding="utf-8") as log:
                log.write(f"[{stamp}] watchlist-triggered refresh "
                          f"failed to start: {e}\n")
        except OSError:
            pass
        return False


def _refresh_worker():
    while True:
        ok = _run_refresh_once()
        with _refresh_state_lock:
            _refresh_state["last_finished_at"] = (
                datetime.now(ET).strftime("%Y-%m-%d %H:%M %Z"))
            _refresh_state["last_ok"] = ok
            if _refresh_state["pending"]:
                _refresh_state["pending"] = False
                continue
            _refresh_state["running"] = False
            return


def trigger_refresh():
    """Start a refresh now; if one is running, queue one follow-up."""
    with _refresh_state_lock:
        if _refresh_state["running"]:
            _refresh_state["pending"] = True
            return "queued"
        _refresh_state["running"] = True
    threading.Thread(target=_refresh_worker, daemon=True).start()
    return "started"


def _refresh_lock_held():
    """True while any refresh_db.py (triggered or cron) holds the flock."""
    if fcntl is None:
        return False
    try:
        fd = os.open(REFRESH_LOCK_FILE, os.O_CREAT | os.O_RDWR)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def handle_refresh_status():
    with _refresh_state_lock:
        state = dict(_refresh_state)
    last_refreshed_at = None
    if DB_PATH.exists():
        db = sqlite3.connect(DB_PATH)
        try:
            row = db.execute(
                "SELECT value FROM sync_meta"
                " WHERE key='last_refreshed_at'").fetchone()
            last_refreshed_at = row[0] if row else None
        except sqlite3.Error:
            last_refreshed_at = None
        finally:
            db.close()
    return {"ok": True,
            "running": state["running"] or _refresh_lock_held(),
            "pending": state["pending"],
            "last_refreshed_at": last_refreshed_at,
            "last_finished_at": state["last_finished_at"],
            "last_ok": state["last_ok"]}


def handle_watchlist_list():
    if not DB_PATH.exists():
        return _no_db()
    db = sqlite3.connect(DB_PATH)
    try:
        ensure_watchlist_tables(db)
        items = [_watchlist_item(db, t, c) for t, c in db.execute(
            "SELECT ticker, cik FROM watchlist"
            " ORDER BY sort_order IS NULL, sort_order, ticker")]
    finally:
        db.close()
    return {"ok": True, "items": items, "citation": WATCHLIST_CITATION}


def _valid_watchlist_ticker(body):
    ticker = (body.get("ticker") or "").strip().upper()
    if not TICKER_RE.match(ticker or ""):
        return None
    return ticker


def handle_watchlist_add(body):
    ticker = _valid_watchlist_ticker(body)
    if not ticker:
        return {"ok": False, "error": "bad_ticker",
                "message": "Give a ticker symbol, e.g. GOOGL."}
    if not DB_PATH.exists():
        return _no_db()
    try:
        resolved = edgar.resolve_ticker(ticker)
    except edgar.EdgarError as e:
        return {"ok": False, "error": e.code, "message": e.message}
    if resolved is None:
        return {"ok": False, "error": "unknown_ticker",
                "message": f"{ticker} is not a ticker the SEC knows."}
    cik = resolved["cik"]
    db = sqlite3.connect(DB_PATH)
    try:
        ensure_watchlist_tables(db)
        existing = db.execute(
            "SELECT cik FROM watchlist WHERE ticker=?",
            (ticker,)).fetchone()
        if existing:
            return {"ok": True, "already": True,
                    "item": _watchlist_item(db, ticker, existing[0])}
        try:
            computed = edgar.compute_metrics(
                edgar.fetch_companyfacts(cik), cik)
        except edgar.EdgarError as e:
            return {"ok": False, "error": e.code, "message": e.message}
        now = datetime.now(ET).strftime("%Y-%m-%d %H:%M %Z")
        with db:
            db.execute(
                "INSERT INTO watchlist (ticker, cik, added_at,"
                " sort_order) VALUES (?,?,?,"
                " (SELECT COALESCE(MAX(sort_order), -1) + 1"
                "  FROM watchlist))",
                (ticker, cik, now))
            db.execute("INSERT OR REPLACE INTO watchlist_metrics"
                       " VALUES (?,?,?,?,?,?)",
                       (ticker, _watchlist_name(
                            db, ticker, computed, resolved["title"]),
                        computed["edgar_url"], now,
                        json.dumps(computed["metrics"]),
                        json.dumps(computed["notes"])))
        refresh = trigger_refresh()
        return {"ok": True, "refresh": refresh,
                "item": _watchlist_item(db, ticker, cik)}
    finally:
        db.close()


def handle_watchlist_refresh(body):
    ticker = _valid_watchlist_ticker(body)
    if not ticker:
        return {"ok": False, "error": "bad_ticker",
                "message": "Give a ticker symbol, e.g. GOOGL."}
    if not DB_PATH.exists():
        return _no_db()
    db = sqlite3.connect(DB_PATH)
    try:
        ensure_watchlist_tables(db)
        row = db.execute(
            "SELECT cik FROM watchlist WHERE ticker=?",
            (ticker,)).fetchone()
        if not row:
            return {"ok": False, "error": "not_watched",
                    "message": f"{ticker} is not on the watchlist."}
        try:
            computed = edgar.compute_metrics(
                edgar.fetch_companyfacts(row[0]), row[0])
        except edgar.EdgarError as e:
            return {"ok": False, "error": e.code, "message": e.message}
        try:
            title = (edgar.resolve_ticker(ticker) or {}).get("title")
        except edgar.EdgarError:
            title = None
        now = datetime.now(ET).strftime("%Y-%m-%d %H:%M %Z")
        with db:
            db.execute("UPDATE watchlist_metrics SET name=?, edgar_url=?,"
                       " fetched_at=?, metrics_json=?, notes_json=?"
                       " WHERE ticker=?",
                       (_watchlist_name(db, ticker, computed, title),
                        computed["edgar_url"], now,
                        json.dumps(computed["metrics"]),
                        json.dumps(computed["notes"]), ticker))
        return {"ok": True, "item": _watchlist_item(db, ticker, row[0])}
    finally:
        db.close()


def handle_watchlist_reorder(body):
    """Save Jason's drag-to-reorder card positions: {tickers: [...]}
    in display order. Tickers missing from the list (e.g. added on
    another device mid-drag) keep their relative order after the
    listed ones. Returns the saved order, re-read from the DB."""
    tickers = body.get("tickers")
    if not isinstance(tickers, list) or not tickers or any(
            not isinstance(t, str) or not TICKER_RE.match(t.strip().upper())
            for t in tickers):
        return {"ok": False, "error": "bad_order",
                "message": "Reorder needs the tickers in display order."}
    tickers = [t.strip().upper() for t in tickers]
    if len(set(tickers)) != len(tickers):
        return {"ok": False, "error": "bad_order",
                "message": "Reorder list has a duplicate ticker."}
    if not DB_PATH.exists():
        return _no_db()
    db = sqlite3.connect(DB_PATH)
    try:
        ensure_watchlist_tables(db)
        current = [t for (t,) in db.execute(
            "SELECT ticker FROM watchlist"
            " ORDER BY sort_order IS NULL, sort_order, ticker")]
        known = set(current)
        ordered = [t for t in tickers if t in known]
        ordered += [t for t in current if t not in set(ordered)]
        with db:
            for i, t in enumerate(ordered):
                db.execute("UPDATE watchlist SET sort_order=?"
                           " WHERE ticker=?", (i, t))
        saved = [t for (t,) in db.execute(
            "SELECT ticker FROM watchlist ORDER BY sort_order")]
        if saved != ordered:
            return {"ok": False, "error": "verify_failed",
                    "message": "The new order did not stick — "
                               "nothing was changed."}
        return {"ok": True, "tickers": saved}
    finally:
        db.close()


def handle_watchlist_delete(ticker):
    if not ticker or not TICKER_RE.match(ticker):
        return {"ok": False, "error": "bad_ticker",
                "message": "Give a ticker symbol, e.g. GOOGL."}
    if not DB_PATH.exists():
        return _no_db()
    db = sqlite3.connect(DB_PATH)
    try:
        ensure_watchlist_tables(db)
        with db:
            db.execute("DELETE FROM watchlist_metrics WHERE ticker=?",
                       (ticker,))
            try:
                db.execute("DELETE FROM dividend_history WHERE ticker=?",
                           (ticker,))
            except sqlite3.Error:
                pass  # table only exists once the refresh stored dividends
            cur = db.execute("DELETE FROM watchlist WHERE ticker=?",
                             (ticker,))
        if cur.rowcount == 0:
            return {"ok": False, "error": "not_watched",
                    "message": f"{ticker} is not on the watchlist."}
        return {"ok": True, "deleted": ticker}
    finally:
        db.close()



# --- Clerk routes (finance agents Step 4) -------------------------------
# Delimited block: proposal CRUD + gated apply. All logic lives in
# backend/clerk.py; these handlers only translate HTTP <-> clerk calls.

def _clerk_call(fn):
    if not DB_PATH.exists():
        return {"ok": False, "error": "no_db",
                "message": "investments.db not found on this server."}
    try:
        return {"ok": True, **fn()}
    except clerk.ClerkError as e:
        return {"ok": False, "error": e.code, "message": e.message}


def handle_clerk_create(body):
    # --- Clerk auto-apply (clerk-auto-apply) ---
    # source="jason" = Jason's direct instruction: apply immediately,
    # no routine approval. Anything else stays a gated proposal.
    if body.get("source") == "jason":
        def steward():
            db = sqlite3.connect(DB_PATH)
            try:
                return build_payload(db)["steward"]
            finally:
                db.close()
        return _clerk_call(lambda: clerk.apply_direct(
            DB_PATH, body.get("kind"), body.get("payload"),
            source="jason", steward_check=steward))
    # --- end Clerk auto-apply ---
    return _clerk_call(lambda: {"proposal": clerk.create_proposal(
        DB_PATH, body.get("kind"), body.get("payload"))})


def handle_clerk_list(status):
    return _clerk_call(lambda: {"proposals": clerk.list_proposals(
        DB_PATH, status=status)})


def handle_clerk_get(proposal_id):
    def go():
        p = clerk.get_proposal(DB_PATH, proposal_id)
        if p is None:
            raise clerk.ClerkError(
                "not_found", f"No proposal #{proposal_id}.")
        return {"proposal": p}
    return _clerk_call(go)


def handle_clerk_apply(proposal_id):
    def steward():
        db = sqlite3.connect(DB_PATH)
        try:
            return build_payload(db)["steward"]
        finally:
            db.close()
    return _clerk_call(lambda: {"proposal": clerk.apply_proposal(
        DB_PATH, proposal_id, steward_check=steward)})


def handle_clerk_reject(proposal_id):
    return _clerk_call(lambda: {"proposal": clerk.reject_proposal(
        DB_PATH, proposal_id)})


# --- Warren sensitivity + claims (warren-sensitivity-claims) ---
def handle_warren_sensitivity(ticker):
    if not DB_PATH.exists():
        return {"ok": False, "error": "no_db",
                "message": "investments.db not found on this server."}
    if not ticker:
        return {"ok": False, "error": "bad_request",
                "message": "ticker query parameter required."}
    db = sqlite3.connect(DB_PATH)
    try:
        return {"ok": True, **warren.sensitivity_for_ticker(db, ticker)}
    finally:
        db.close()
# --- end Warren sensitivity + claims ---


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(DIST), **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        # index.html must never be served stale: it names the hashed
        # JS/CSS bundle, and a cached copy silently pins the phone
        # to an old build (bit us on PR #20 and the watchlist drag).
        # The hashed assets themselves cache fine.
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        parsed = urlparse(self.path)
        # --- Scout (finance agents Step 3; feed completion scout-feed) ---
        # Ingest contract for the Muse-side search/EDGAR routine:
        # POST /api/scout/findings {findings: [cards]} (batch, dedupe,
        # bar enforced; mover_cause needs cause + http(s) source).
        # Consumption: mark briefed/dismissed singly or in batch.
        _scout_single = re.match(
            r"^/api/scout/findings/(\d+)/(briefed|dismiss)$",
            parsed.path)
        if parsed.path in ("/api/scout/findings",
                           "/api/scout/findings/status",
                           "/api/scout/findings/briefed",
                           "/api/scout/findings/dismiss") \
                or _scout_single:
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(200, {"ok": False, "error": "bad_json"})
            if not DB_PATH.exists():
                return self._json(500, {
                    "ok": False,
                    "error": "investments.db not found"})
            db = sqlite3.connect(DB_PATH)
            try:
                if parsed.path == "/api/scout/findings":
                    if not isinstance(body.get("findings"), list):
                        return self._json(200, {
                            "ok": False, "error": "bad_request",
                            "message": "findings must be a list of "
                                       "cards"})
                    result = scout.ingest_findings(
                        db, body["findings"], db_path=str(DB_PATH))
                    finance_agents.log_agent_run(
                        db, "scout", "pass",
                        output={k: len(result[k]) for k in
                                ("accepted", "duplicates",
                                 "rejected")})
                    return self._json(200, {"ok": True, **result})
                if _scout_single:
                    status = ("briefed"
                              if _scout_single.group(2) == "briefed"
                              else "dismissed")
                    result = scout.set_status(
                        db, int(_scout_single.group(1)), status)
                elif parsed.path in ("/api/scout/findings/briefed",
                                     "/api/scout/findings/dismiss"):
                    status = ("briefed"
                              if parsed.path.endswith("/briefed")
                              else "dismissed")
                    result = scout.set_status_batch(
                        db, body.get("ids"), status)
                else:
                    result = scout.set_status(
                        db, body.get("id"), body.get("status"))
                finance_agents.log_agent_run(
                    db, "scout", "pass" if result.get("ok") else "fail",
                    output={"path": parsed.path,
                            "status": result.get("status")
                            or (result.get("finding") or {})
                            .get("status")})
                return self._json(200, result)
            finally:
                db.close()
        # --- end Scout ---
        if parsed.path == "/api/auditor":
            # Auditor (finance agents Step 2): verify structured
            # claims {ticker?, field, value, label?, as_of?} against
            # the Reporter fact set; run logged to agent_runs.
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(200, {"ok": False, "error": "bad_json"})
            if not DB_PATH.exists():
                return self._json(500, {
                    "ok": False,
                    "error": "investments.db not found"})
            db = sqlite3.connect(DB_PATH)
            try:
                facts = build_payload(db)["reporter"]
                result = finance_agents.auditor_check(
                    facts, body.get("claims") or [])
                finance_agents.log_agent_run(
                    db, "auditor",
                    "pass" if result["ok"] else "blocked",
                    input_ref=facts.get("close_date"),
                    output=result["counts"])
                return self._json(200, result)
            finally:
                db.close()
        if parsed.path == "/api/upload-statement":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._json(200, {"ok": False, "error": "bad_upload"})
            if length > MAX_UPLOAD_BYTES + 4096:
                return self._json(200, {"ok": False, "error": "too_large",
                                        "message": "That file is over 10 MB."})
            return self._json(200, handle_upload_statement(
                self.rfile.read(length),
                self.headers.get("Content-Type")))
        if parsed.path == "/api/upload-statement/confirm":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(200, {"ok": False, "error": "bad_json"})
            return self._json(200, handle_upload_confirm(body))
        if parsed.path == "/api/consult-document":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._json(200, {"ok": False, "error": "bad_upload"})
            if length > MAX_UPLOAD_BYTES + 4096:
                return self._json(200, {"ok": False, "error": "too_large",
                                        "message": "That file is over 10 MB."})
            return self._json(200, handle_consult_document(
                self.rfile.read(length),
                self.headers.get("Content-Type")))
        if parsed.path.startswith("/api/consultations/"):
            tail = parsed.path[len("/api/consultations/"):]
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(200, {"ok": False, "error": "bad_json"})
            if tail.endswith("/title"):
                try:
                    cid = int(tail[:-len("/title")])
                except ValueError:
                    return self._json(200, {"ok": False, "error": "not_found"})
                return self._json(200, handle_consultation_title(cid, body))
            if tail.endswith("/delete"):
                try:
                    cid = int(tail[:-len("/delete")])
                except ValueError:
                    return self._json(200, {"ok": False, "error": "not_found"})
                return self._json(200, handle_consultation_delete(cid))
            return self._json(200, {"ok": False, "error": "unknown_action"})
        if parsed.path == "/api/consult":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(200, {"ok": False, "error": "bad_json"})
            if body.get("action") != "consult":
                return self._json(200, {"ok": False,
                                        "error": "unknown_action"})
            return self._json(200, handle_consult(body))
        if parsed.path == "/api/watchlist":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(200, {"ok": False, "error": "bad_json"})
            return self._json(200, handle_watchlist_add(body))
        if parsed.path == "/api/watchlist/refresh":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(200, {"ok": False, "error": "bad_json"})
            return self._json(200, handle_watchlist_refresh(body))
        if parsed.path == "/api/watchlist/reorder":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(200, {"ok": False, "error": "bad_json"})
            return self._json(200, handle_watchlist_reorder(body))
        if parsed.path == "/api/clerk/proposals":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                return self._json(200, {"ok": False, "error": "bad_json"})
            return self._json(200, handle_clerk_create(body))
        if parsed.path.startswith("/api/clerk/proposals/"):
            tail = parsed.path[len("/api/clerk/proposals/"):]
            try:
                if tail.endswith("/apply"):
                    pid = int(tail[:-len("/apply")])
                    return self._json(200, handle_clerk_apply(pid))
                if tail.endswith("/reject"):
                    pid = int(tail[:-len("/reject")])
                    return self._json(200, handle_clerk_reject(pid))
            except ValueError:
                return self._json(404, {"ok": False,
                                        "error": "not_found"})
            return self._json(404, {"ok": False,
                                    "error": "unknown_action"})
        return self._json(404, {"ok": False, "error": "unknown_path"})

    def do_DELETE(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/watchlist":
            from urllib.parse import parse_qs
            ticker = (parse_qs(parsed.query).get("ticker") or [""])[0]
            return self._json(200, handle_watchlist_delete(
                ticker.strip().upper()))
        return self._json(404, {"ok": False, "error": "unknown_path"})

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/watchlist":
            return self._json(200, handle_watchlist_list())
        if parsed.path == "/api/consultations":
            from urllib.parse import parse_qs
            q = (parse_qs(parsed.query).get("q") or [""])[0]
            return self._json(200, handle_consultations_list(q))
        if parsed.path.startswith("/api/consultations/"):
            try:
                cid = int(parsed.path.rsplit("/", 1)[1])
            except ValueError:
                return self._json(404, {"ok": False, "error": "not_found"})
            return self._json(200, handle_consultation_get(cid))
        if parsed.path == "/api/refresh-status":
            return self._json(200, handle_refresh_status())
        if parsed.path == "/api/steward":
            if not DB_PATH.exists():
                return self._json(500, {
                    "ok": False,
                    "error": "investments.db not found"})
            db = sqlite3.connect(DB_PATH)
            try:
                payload = build_payload(db)
                return self._json(200, payload["steward"])
            finally:
                db.close()
        if parsed.path == "/api/reporter":
            if not DB_PATH.exists():
                return self._json(500, {
                    "ok": False,
                    "error": "investments.db not found"})
            db = sqlite3.connect(DB_PATH)
            try:
                payload = build_payload(db)
                return self._json(200, payload["reporter"])
            finally:
                db.close()
        if parsed.path == "/api/clerk/proposals":
            from urllib.parse import parse_qs
            status = (parse_qs(parsed.query).get("status") or [None])[0]
            return self._json(200, handle_clerk_list(status))
        if parsed.path.startswith("/api/clerk/proposals/"):
            try:
                pid = int(parsed.path.rsplit("/", 1)[1])
            except ValueError:
                return self._json(404, {"ok": False,
                                        "error": "not_found"})
            return self._json(200, handle_clerk_get(pid))
        # --- Warren sensitivity + claims (warren-sensitivity-claims) ---
        if parsed.path == "/api/warren/sensitivity":
            from urllib.parse import parse_qs
            ticker = (parse_qs(parsed.query).get("ticker") or [""])[0]
            return self._json(200, handle_warren_sensitivity(ticker))
        # --- end Warren sensitivity + claims ---
        # --- Agents view (agents-view) ---
        if parsed.path == "/api/agent-runs":
            from urllib.parse import parse_qs
            if not DB_PATH.exists():
                return self._json(500, {
                    "ok": False,
                    "error": "investments.db not found"})
            limit = (parse_qs(parsed.query).get("limit") or [50])[0]
            db = sqlite3.connect(DB_PATH)
            try:
                return self._json(200, {
                    "ok": True,
                    "runs": finance_agents.list_agent_runs(db, limit)})
            finally:
                db.close()
        # --- end Agents view ---
        # --- Scout (finance agents Step 3) ---
        if parsed.path == "/api/scout/findings":
            from urllib.parse import parse_qs
            status = (parse_qs(parsed.query).get("status")
                      or ["new"])[0]
            if not DB_PATH.exists():
                return self._json(500, {
                    "ok": False,
                    "error": "investments.db not found"})
            db = sqlite3.connect(DB_PATH)
            try:
                return self._json(200, scout.list_findings(db, status))
            finally:
                db.close()
        # --- end Scout ---
        if parsed.path == "/api/dividends":
            return self._json(200, handle_dividends())
        if parsed.path == "/api/portfolio":
            if not DB_PATH.exists():
                return self._json(500, {
                    "ok": False,
                    "error": "investments.db not found — run backend/sync_db.py"})
            db = sqlite3.connect(DB_PATH)
            try:
                return self._json(200, build_payload(db))
            finally:
                db.close()
        if parsed.path.startswith("/api/"):
            return self._json(404, {"ok": False, "error": "unknown_path"})
        if (not Path(DIST, parsed.path.lstrip("/")).exists()
                and "." not in Path(parsed.path).name):
            self.path = "/index.html"
        super().do_GET()


if __name__ == "__main__":
    _load_env()
    port = int(os.environ.get("INVESTMENT_TRACKER_PORT", "8768"))
    host = os.environ.get("INVESTMENT_TRACKER_HOST", "0.0.0.0")
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    print(f"Investment Tracker: http://{host}:{port}", flush=True)
    print(f"Started with: python3 {' '.join(sys.argv)}", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()
