#!/usr/bin/env python3
"""Warren upgrade (Jason, 2026-12-25): DCF sensitivity + structured
claims. Deterministic code only — the model never computes these
numbers, it reads them.

Sensitivity: the same DCF the refresh computes (refresh/market_data/
dcf.py — trailing FCF, revenue growth clamped 0-15% fading linearly
to terminal growth over 10 years, discount 10%, terminal 3%, plus
cash minus debt, per share), re-run over a grid around the base
assumptions: discount rate, terminal growth, and revenue growth.
Inputs are the live inputs the refresh stored in dcf_inputs; where
DCF is N/A (BAC/financials, funds, non-positive FCF) sensitivity is
N/A with the same note — never estimated. Where inputs have not
been stored yet (pre-upgrade refresh), sensitivity says so plainly
instead of fabricating a grid from the final value alone.

Claims: Warren's reply ends with a CLAIMS_JSON line listing every
portfolio number it stated, {ticker, field, value, label, as_of},
in the exact shape POST /api/auditor verifies. Parsing is
defensive: missing/malformed claims = empty list, never a crash.
"""
import json
import re
import sqlite3

BASE_DISCOUNT = 0.10
BASE_TERMINAL = 0.03
MAX_GROWTH = 0.15
YEARS = 10
DISCOUNT_GRID = (0.08, 0.09, 0.10, 0.11, 0.12)
TERMINAL_GRID = (0.01, 0.02, 0.03, 0.04)
GROWTH_OFFSETS = (-0.05, -0.025, 0.0, 0.025, 0.05)

# Fields the Auditor can verify (finance_agents._TOTAL_FIELDS +
# _POSITION_FIELDS). A claim outside these is dropped at parse time.
TOTAL_FIELDS = ("total_value", "holdings_value", "cash_balance",
                "total_cost", "holdings_cost", "total_gain",
                "total_gain_pct")
POSITION_FIELDS = ("price", "value", "day_change_pct",
                   "week_change_pct", "dcf")
TICKER_RE = re.compile(r"^[A-Z]{1,6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CLAIMS_INSTRUCTION = (
    "\n\nStructured claims (required): end your reply with exactly "
    "one final line of the form CLAIMS_JSON: [{\"ticker\": \"NVO\", "
    "\"field\": \"dcf\", \"value\": 134.58, \"label\": \"DCF\", "
    "\"as_of\": \"YYYY-MM-DD\"}, ...] listing every portfolio number "
    "you stated, copied exactly from the JSON above. ticker is null "
    "for portfolio totals. field is one of: "
    + ", ".join(TOTAL_FIELDS + POSITION_FIELDS)
    + ". label is \"DCF\" for the DCF anchor — never Graham. as_of is "
    "the market close date from the JSON. If you stated no portfolio "
    "numbers, end with CLAIMS_JSON: []. The claims line is machine-"
    "checked by the Auditor; a number you cannot ground in the JSON "
    "must not appear in your reply or your claims.")


def dcf_value(fcf, initial_growth, cash, debt, shares,
              discount=BASE_DISCOUNT, terminal=BASE_TERMINAL):
    """Pure math, identical to refresh/market_data/dcf.py at base
    assumptions; discount/terminal parameterized for the grid.
    Growth fades linearly from the clamped initial rate (year 1) to
    terminal (year 10)."""
    if discount <= terminal:
        return None
    g0 = min(max(initial_growth or 0.0, 0.0), MAX_GROWTH)
    pv = 0.0
    flow = fcf
    for year in range(1, YEARS + 1):
        g = g0 + (terminal - g0) * (year - 1) / (YEARS - 1)
        flow = flow * (1 + g)
        pv += flow / (1 + discount) ** year
    pv += (flow * (1 + terminal) / (discount - terminal)
           / (1 + discount) ** YEARS)
    return (pv + (cash or 0) - (debt or 0)) / shares


def _r2(v):
    return round(v, 2) if v is not None else None


def sensitivity(inputs, dcf=None, dcf_note=None):
    """Grid around base assumptions from live DCF inputs
    {fcf, revenue_growth, cash, debt, shares}. -> {status: ok|na|
    inputs_unavailable, base, axes, series, matrix, range}."""
    if dcf is None and dcf_note:
        return {"status": "na", "dcf": None, "note": dcf_note,
                "base": None, "range": None}
    if not inputs or not inputs.get("fcf") or inputs["fcf"] <= 0 \
            or not inputs.get("shares") or inputs["shares"] <= 0:
        return {"status": "inputs_unavailable", "dcf": dcf,
                "note": ("DCF inputs not stored yet — sensitivity "
                         "lands with the next refresh; not "
                         "estimated from the final value alone."),
                "base": None, "range": None}
    fcf, growth = inputs["fcf"], inputs.get("revenue_growth")
    cash, debt, shares = (inputs.get("cash"), inputs.get("debt"),
                          inputs["shares"])
    base = dcf_value(fcf, growth, cash, debt, shares)
    g0 = min(max(growth or 0.0, 0.0), MAX_GROWTH)

    def at(discount=BASE_DISCOUNT, terminal=BASE_TERMINAL, g=growth):
        return _r2(dcf_value(fcf, g, cash, debt, shares,
                             discount, terminal))

    matrix = {f"{d:.0%}": {f"{t:.0%}": at(d, t)
                           for t in TERMINAL_GRID}
              for d in DISCOUNT_GRID}
    values = [v for row in matrix.values() for v in row.values()
              if v is not None]
    return {
        "status": "ok",
        "dcf": dcf,
        "base": {"discount_rate": BASE_DISCOUNT,
                 "terminal_growth": BASE_TERMINAL,
                 "revenue_growth": round(g0, 4),
                 "value": _r2(base)},
        "inputs": {"fcf": fcf, "revenue_growth": growth,
                   "cash": cash, "debt": debt, "shares": shares,
                   "as_of": inputs.get("as_of")},
        "discount_series": [{"discount_rate": d, "value": at(d)}
                            for d in DISCOUNT_GRID],
        "terminal_series": [{"terminal_growth": t,
                             "value": at(terminal=t)}
                            for t in TERMINAL_GRID],
        "growth_series": [
            {"revenue_growth": round(min(max(g0 + o, 0.0),
                                         MAX_GROWTH), 4),
             "offset": o, "value": at(g=g0 + o)}
            for o in GROWTH_OFFSETS],
        "matrix_discount_x_terminal": matrix,
        "range": {"low": min(values), "high": max(values)},
        "note": ("Deterministic DCF sensitivity (never Graham): "
                 "discount 8-12%, terminal 1-4%, revenue growth "
                 "+/-5pts clamped 0-15% fading to terminal."),
    }


def sensitivity_for_ticker(db, ticker):
    """Live read: market_data DCF/note + dcf_inputs (refresh-stored).
    Missing tables read as inputs_unavailable / N/A, never a guess."""
    ticker = (ticker or "").strip().upper()
    dcf = dcf_note = None
    try:
        row = db.execute(
            "SELECT graham, graham_note FROM market_data"
            " WHERE ticker=?", (ticker,)).fetchone()
        if row:
            dcf, dcf_note = row
    except sqlite3.Error:
        pass
    inputs = None
    try:
        row = db.execute(
            "SELECT fcf, revenue_growth, cash, debt, shares, as_of"
            " FROM dcf_inputs WHERE ticker=?", (ticker,)).fetchone()
        if row:
            inputs = {"fcf": row[0], "revenue_growth": row[1],
                      "cash": row[2], "debt": row[3],
                      "shares": row[4], "as_of": row[5]}
    except sqlite3.Error:
        inputs = None
    out = sensitivity(inputs, dcf=dcf,
                      dcf_note=dcf_note if dcf is None else None)
    out["ticker"] = ticker
    return out


def compact_sensitivity(db, ticker):
    """Context-sized read for Warren: base + range, or the N/A /
    unavailable status. Full grid lives at the endpoint."""
    s = sensitivity_for_ticker(db, ticker)
    if s["status"] != "ok":
        return {"status": s["status"], "note": s.get("note")}
    return {"status": "ok", "base_value": s["base"]["value"],
            "low": s["range"]["low"], "high": s["range"]["high"],
            "base_assumptions": "discount 10%, terminal 3%, "
                                "growth clamped 0-15% fading to 3%",
            "grid": "discount 8-12% x terminal 1-4%, growth +/-5pts"}


# --- structured claims -----------------------------------------------------

def _valid_claim(c, default_as_of=None):
    if not isinstance(c, dict):
        return None
    field = c.get("field")
    value = c.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    ticker = c.get("ticker")
    if ticker is not None:
        if not isinstance(ticker, str) \
                or not TICKER_RE.match(ticker.strip().upper()):
            return None
        ticker = ticker.strip().upper()
        if field not in POSITION_FIELDS:
            return None
    elif field not in TOTAL_FIELDS:
        return None
    label = c.get("label")
    if not isinstance(label, str) or not label.strip():
        label = "DCF" if field == "dcf" else field
    if "graham" in label.lower():
        return None  # DCF never Graham; drop, Auditor would block
    as_of = c.get("as_of") or default_as_of
    if as_of is not None and not (isinstance(as_of, str)
                                  and DATE_RE.match(as_of)):
        as_of = default_as_of
    return {"ticker": ticker, "field": field, "value": float(value),
            "label": label.strip(), "as_of": as_of}


def parse_claims(text, default_as_of=None):
    """-> (clean_text, claims). Finds the final CLAIMS_JSON: line,
    parses defensively, strips it from the reply. Missing or
    malformed = (text, []). Never raises."""
    if not isinstance(text, str):
        return text, []
    m = None
    for m in re.finditer(r"CLAIMS_JSON:\s*(\[.*?\])\s*$", text,
                         re.MULTILINE | re.DOTALL):
        pass
    if not m:
        # Also accept a bare final JSON array after the marker with
        # trailing prose stripped by the model — no: keep it strict
        # and simple, missing claims are empty by design.
        return text, []
    try:
        raw = json.loads(m.group(1))
    except Exception:
        return text[:m.start()].rstrip(), []
    claims = []
    if isinstance(raw, list):
        for c in raw:
            v = _valid_claim(c, default_as_of)
            if v:
                claims.append(v)
    return text[:m.start()].rstrip(), claims
