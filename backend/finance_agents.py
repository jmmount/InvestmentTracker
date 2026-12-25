#!/usr/bin/env python3
"""Finance agents Steps 1 + 1b (Jason, 2026-12-25): Steward + DCF
convergence tracker. Deterministic code only — no LLM, no trading,
no portfolio mutation. The Steward proves the snapshot numbers are
internally consistent before the briefing consumes them; the
convergence tracker measures whether price is moving toward or away
from the DCF value over time. Design:
~/workspace/investments/finance-agents-design-2026-12-25.md
"""
import hashlib
import json
import math
import os
import shutil
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
WINDOWS = (20, 60, 120, 250)
PRIMARY_WINDOW = 60
DEAD_BAND_PTS_WK = 0.2
ETA_MIN_R2 = 0.4
# Twice-daily refresh, weekdays: Friday 4:30 PM to Monday 5:00 AM is
# ~60h, a holiday weekend ~84h. Older than that is genuinely stale.
MAX_REFRESH_AGE = timedelta(days=4)
BENCHMARK_MAX_LAG_DAYS = 4
DCF_NA_MARKERS = ("n/a", "fund", "financial", "unavailable",
                  "non-positive")


# --- tables ---------------------------------------------------------------

def ensure_agent_tables(db, db_path=None):
    """Create agent_runs + dcf_history on first use. Backup first when
    the DB file is known (structural change, DB-care rule); creating
    empty tables is the only write this module ever makes besides
    agent_runs / dcf_history rows themselves."""
    have = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
        " AND name IN ('agent_runs', 'dcf_history')")}
    if len(have) == 2:
        return
    if db_path and os.path.exists(db_path):
        backup = (str(db_path) + ".bak-finance-agents-"
                  + datetime.now(ET).strftime("%Y%m%d-%H%M%S"))
        shutil.copyfile(db_path, backup)
    db.execute(
        "CREATE TABLE IF NOT EXISTS agent_runs ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT NOT NULL,"
        " started_at TEXT NOT NULL, finished_at TEXT, status TEXT,"
        " input_ref TEXT, output_ref TEXT, model TEXT,"
        " tokens INTEGER, cost REAL)")
    db.execute(
        "CREATE TABLE IF NOT EXISTS dcf_history ("
        "ticker TEXT NOT NULL, date TEXT NOT NULL, dcf REAL NOT NULL,"
        " inputs_hash TEXT, PRIMARY KEY (ticker, date))")
    db.commit()


def log_agent_run(db, agent, status, input_ref=None, output=None):
    """One row per agent run. output is stored as JSON in output_ref
    (small summaries only). Model/tokens/cost stay NULL for the
    deterministic agents."""
    now = datetime.now(ET).strftime("%Y-%m-%d %H:%M %Z")
    ensure_agent_tables(db)
    with db:
        db.execute(
            "INSERT INTO agent_runs (agent, started_at, finished_at,"
            " status, input_ref, output_ref) VALUES (?,?,?,?,?,?)",
            (agent, now, now, status, input_ref,
             json.dumps(output) if output is not None else None))


def record_dcf_history(db, rows, db_path=None):
    """rows: iterable of (ticker, date, dcf, dcf_note). Only real DCF
    values are recorded — N/A tickers (BAC, funds) get no rows, and
    there is no backfill: history starts at deploy. inputs_hash
    fingerprints the value+note the refresh produced, so a DCF
    revision day is detectable even if the value rounds the same."""
    ensure_agent_tables(db, db_path)
    out = []
    for ticker, date, dcf, note in rows:
        if not dcf or dcf <= 0 or not date:
            continue
        digest = hashlib.sha256(
            f"{ticker}|{dcf}|{note or ''}".encode()).hexdigest()[:16]
        out.append((ticker, date, float(dcf), digest))
    with db:
        db.executemany(
            "INSERT OR REPLACE INTO dcf_history VALUES (?,?,?,?)", out)
    return len(out)


# --- convergence math -----------------------------------------------------

def _regression(ys):
    """Least-squares slope/intercept/R² of ys on x=0..n-1."""
    n = len(ys)
    mx = (n - 1) / 2
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in range(n))
    if sxx == 0:
        return 0.0, my, 0.0
    slope = sum((x - mx) * (y - my) for x, y in enumerate(ys)) / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2
                 for x, y in enumerate(ys))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 0.0
    return slope, intercept, max(0.0, min(1.0, r2))


def _window_stats(points, window):
    """points: [(date, price, dcf)] oldest first, len >= window.
    Velocity is the log_gap regression slope in points/week
    (5 trading days). Classification is by movement of |gap|:
    below DCF (log_gap > 0) closing means a negative slope; above
    DCF closing means a positive slope."""
    pts = points[-window:]
    log_gaps = [math.log(dcf / price) for _, price, dcf in pts]
    slope, _, r2 = _regression(log_gaps)
    velocity = slope * 5 * 100  # log points per week
    gap_pct = (pts[-1][1] / pts[-1][2] - 1) * 100
    # Toward zero: slope sign opposite the current log_gap sign.
    closing_rate = -velocity if log_gaps[-1] >= 0 else velocity
    if abs(closing_rate) < DEAD_BAND_PTS_WK:
        classification = "Flat"
    elif closing_rate > 0:
        classification = "Converging"
    else:
        classification = "Diverging"
    eta = None
    if classification == "Converging" and r2 >= ETA_MIN_R2:
        eta = round(abs(gap_pct) / closing_rate, 1)
    # Acceleration: second-half slope minus first-half slope, in the
    # same closing-positive convention (positive = closing faster).
    half = window // 2
    s1, _, _ = _regression(log_gaps[:half])
    s2, _, _ = _regression(log_gaps[half:])
    accel = (s2 - s1) * 5 * 100
    if log_gaps[-1] >= 0:
        accel = -accel
    # Decomposition over the window: Δlog_gap = Δln(dcf) − Δln(price),
    # in points. dcf_pts is the estimate-revision component,
    # price_pts the price-move component.
    dcf_pts = math.log(pts[-1][2] / pts[0][2]) * 100
    price_pts = -math.log(pts[-1][1] / pts[0][1]) * 100
    return {
        "window": window,
        "velocity_pts_wk": round(velocity, 3),
        "closing_pts_wk": round(closing_rate, 3),
        "r2": round(r2, 3),
        "classification": classification,
        "eta_weeks": eta,
        "acceleration_pts_wk": round(accel, 3),
        "decomposition": {
            "dcf_revision_pts": round(dcf_pts, 2),
            "price_move_pts": round(price_pts, 2),
            "total_pts": round(dcf_pts + price_pts, 2),
        },
    }


def convergence(points):
    """points: [(date, price, dcf)] oldest first (valid rows only).
    -> card payload. Under 20 points the honest answer is
    'collecting history' — no velocity is fabricated."""
    points = [(d, float(p), float(v)) for d, p, v in points
              if p and v and p > 0 and v > 0]
    if not points:
        return {"status": "no_history", "days": 0}
    date, price, dcf = points[-1]
    gap_pct = round((price / dcf - 1) * 100, 2)
    series = []
    prev_dcf = None
    for d, p, v in points[-250:]:
        series.append({
            "date": d,
            "gap_pct": round((p / v - 1) * 100, 2),
            "dcf_revision": bool(
                prev_dcf and abs(v / prev_dcf - 1) > 0.005),
        })
        prev_dcf = v
    base = {"status": "collecting", "days": len(points),
            "gap_pct": gap_pct, "as_of": date, "series": series,
            "windows": {}, "primary": None}
    for w in WINDOWS:
        if len(points) >= w:
            base["windows"][str(w)] = _window_stats(points, w)
    if not base["windows"]:
        return base
    primary_w = (PRIMARY_WINDOW if str(PRIMARY_WINDOW) in base["windows"]
                 else max(int(w) for w in base["windows"]
                          if int(w) <= PRIMARY_WINDOW))
    base["status"] = "ok"
    base["primary"] = base["windows"][str(primary_w)]
    return base


def convergence_for_ticker(db, ticker):
    """Join dcf_history to price_history on date. Before the first
    refresh that records DCF history this returns no_history — the
    card says collecting, never a guessed trend."""
    try:
        rows = db.execute(
            "SELECT d.date, p.close, d.dcf FROM dcf_history d"
            " JOIN price_history p"
            "   ON p.ticker = d.ticker AND p.date = d.date"
            " WHERE d.ticker=? ORDER BY d.date", (ticker,)).fetchall()
    except sqlite3.Error:
        return {"status": "no_history", "days": 0}
    return convergence(rows)


# --- Steward ---------------------------------------------------------------

def _parse_refresh_stamp(stamp):
    if not stamp:
        return None
    # Stamps are ET wall time with an EST/EDT suffix strptime can't
    # parse reliably — strip the suffix, attach ET.
    core = stamp.rsplit(" ", 1)[0] if stamp[-1].isalpha() else stamp
    try:
        return datetime.strptime(core, "%Y-%m-%d %H:%M").replace(
            tzinfo=ET)
    except ValueError:
        return None


def _check(name, ok, detail, offenders=None):
    return {"name": name, "ok": bool(ok), "detail": detail,
            "offenders": offenders or []}


def steward_checks(db, snapshot, now=None):
    """Verify a portfolio snapshot (refresh latest.json shape or the
    /api/portfolio payload — same field names) against the DB.
    Read-only: reports pass/fail per check with offending tickers,
    never mutates portfolio data. The briefing gates on `ok`."""
    now = now or datetime.now(ET)
    positions = snapshot.get("positions") or []
    checks = []

    stamp = (snapshot.get("refreshed_at")
             or snapshot.get("last_refreshed_at"))
    refreshed = _parse_refresh_stamp(stamp)
    if refreshed is None:
        checks.append(_check("refresh_fresh", False,
                             "no refresh timestamp recorded"))
    else:
        age = now - refreshed
        checks.append(_check(
            "refresh_fresh",
            timedelta(hours=-1) <= age <= MAX_REFRESH_AGE,
            f"last refresh {stamp} ({age.days}d {age.seconds // 3600}h ago)"))

    unpriced = [p["ticker"] for p in positions
                if not p.get("price") or p.get("value") is None]
    checks.append(_check(
        "positions_priced", bool(positions) and not unpriced,
        f"{len(positions) - len(unpriced)}/{len(positions)} priced",
        unpriced))

    cash = snapshot.get("cash_balance") or 0
    cash_as_of = snapshot.get("cash_as_of")
    checks.append(_check(
        "cash_present_dated", cash > 0 and bool(cash_as_of),
        f"cash ${cash:,.2f} as of {cash_as_of or 'unknown'}"))

    total = snapshot.get("total_value") or 0
    holdings = snapshot.get("holdings_value") or 0
    checks.append(_check(
        "total_is_holdings_plus_cash",
        abs(total - (holdings + cash)) <= 0.02,
        f"total ${total:,.2f} = holdings ${holdings:,.2f}"
        f" + cash ${cash:,.2f}"))

    gain = snapshot.get("total_gain") or 0
    holdings_cost = snapshot.get("holdings_cost") or 0
    checks.append(_check(
        "gain_holdings_only",
        abs(gain - (holdings - holdings_cost)) <= 0.02,
        f"gain ${gain:,.2f} = holdings ${holdings:,.2f}"
        f" − holdings cost ${holdings_cost:,.2f}"))

    bad_dcf = []
    for p in positions:
        if p.get("dcf"):
            continue
        note = (p.get("dcf_note") or "").lower()
        if not any(m in note for m in DCF_NA_MARKERS):
            bad_dcf.append(p["ticker"])
    checks.append(_check(
        "dcf_present_or_na", not bad_dcf,
        "every position has a DCF or a stated N/A reason", bad_dcf))

    bench_date = None
    try:
        row = db.execute(
            "SELECT MAX(date) FROM price_history"
            " WHERE ticker='^GSPC'").fetchone()
        bench_date = row[0] if row else None
    except sqlite3.Error:
        bench_date = None
    market_as_of = snapshot.get("market_as_of")
    if not bench_date:
        checks.append(_check("benchmark_current", False,
                             "no ^GSPC closes recorded"))
    elif market_as_of:
        lag = (datetime.strptime(market_as_of, "%Y-%m-%d")
               - datetime.strptime(bench_date, "%Y-%m-%d")).days
        checks.append(_check(
            "benchmark_current", lag <= BENCHMARK_MAX_LAG_DAYS,
            f"benchmark close {bench_date}, market close"
            f" {market_as_of} (lag {lag}d)"))
    else:
        checks.append(_check("benchmark_current", True,
                             f"benchmark close {bench_date}"))

    ok = all(c["ok"] for c in checks)
    failed = [c["name"] for c in checks if not c["ok"]]
    return {
        "ok": ok,
        "checked_at": now.strftime("%Y-%m-%d %H:%M %Z"),
        "checks": checks,
        "summary": ("all checks pass" if ok
                    else "failed: " + ", ".join(failed)),
    }
