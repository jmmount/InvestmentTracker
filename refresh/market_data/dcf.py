#!/usr/bin/env python3
"""DCF intrinsic value per share for a single ticker, via yfinance.

One function, one file — run it standalone to troubleshoot:
    python3 dcf.py BAC
    python3 dcf.py BAC GOOGL NVO FBNDX

Replaces the Graham number (Jason, 2026-12-16): the app's valuation
anchor is now a deterministic discounted-cash-flow estimate computed
here in code, never by the consultation model.

Assumptions (explicit, same for every ticker):
  - Base cash flow: trailing-twelve-month free cash flow
    (yfinance freeCashflow).
  - Initial growth: trailing revenue growth, clamped to 0-15%,
    fading linearly to the terminal rate over 10 years.
  - Discount rate 10%; terminal growth 3% (Gordon growth on
    year-10 FCF).
  - Equity value = PV of 10 years of FCF + terminal value
    + total cash - total debt, divided by shares outstanding.

Returns None (with a note) for mutual funds/ETFs, for financials
(banks/insurers: free cash flow is not meaningful there), and when
FCF, shares, or the inputs are unavailable or non-positive. N/A is
shown plainly in the app; nothing is fabricated.
"""
import sys

DISCOUNT_RATE = 0.10
TERMINAL_GROWTH = 0.03
MAX_INITIAL_GROWTH = 0.15
YEARS = 10


def dcf_value(fcf, initial_growth, cash, debt, shares):
    """Pure math, split out so it can be unit-checked without
    yfinance: -> intrinsic value per share (float)."""
    g0 = min(max(initial_growth or 0.0, 0.0), MAX_INITIAL_GROWTH)
    pv = 0.0
    flow = fcf
    for year in range(1, YEARS + 1):
        # Growth fades linearly from g0 (year 1) to terminal (year 10).
        g = g0 + (TERMINAL_GROWTH - g0) * (year - 1) / (YEARS - 1)
        flow = flow * (1 + g)
        pv += flow / (1 + DISCOUNT_RATE) ** year
    terminal = flow * (1 + TERMINAL_GROWTH) / (
        DISCOUNT_RATE - TERMINAL_GROWTH)
    pv += terminal / (1 + DISCOUNT_RATE) ** YEARS
    equity = pv + (cash or 0) - (debt or 0)
    return equity / shares


def get_dcf_value(ticker):
    """-> {"ticker", "dcf", "dcf_note"}"""
    import yfinance as yf
    t = ticker.strip().upper()
    try:
        info = yf.Ticker(t).info
        # Fund detection comes from the data (yfinance quoteType),
        # never a hardcoded ticker list: DCF does not apply to funds.
        if info.get("quoteType") in ("MUTUALFUND", "ETF"):
            return {"ticker": t, "dcf": None,
                    "dcf_note": "fund — DCF N/A"}
        if info.get("sector") == "Financial Services":
            return {"ticker": t, "dcf": None,
                    "dcf_note": "financial — FCF-based DCF N/A"}
        fcf = info.get("freeCashflow")
        shares = info.get("sharesOutstanding")
        if not fcf or fcf <= 0:
            return {"ticker": t, "dcf": None,
                    "dcf_note": "free cash flow unavailable or "
                                "non-positive — DCF N/A"}
        if not shares or shares <= 0:
            return {"ticker": t, "dcf": None,
                    "dcf_note": "shares outstanding unavailable — "
                                "DCF N/A"}
        value = dcf_value(fcf, info.get("revenueGrowth"),
                          info.get("totalCash"), info.get("totalDebt"),
                          shares)
        if value <= 0:
            return {"ticker": t, "dcf": None,
                    "dcf_note": "DCF equity value non-positive — N/A"}
        # Live inputs ride along so Warren's sensitivity grid
        # (backend/warren.py) recomputes from the same numbers,
        # never from the final value alone.
        return {"ticker": t, "dcf": round(value, 2), "dcf_note": "",
                "dcf_inputs": {"fcf": fcf,
                               "revenue_growth":
                                   info.get("revenueGrowth"),
                               "cash": info.get("totalCash"),
                               "debt": info.get("totalDebt"),
                               "shares": shares}}
    except Exception as e:
        return {"ticker": t, "dcf": None,
                "dcf_note": f"lookup failed: {e}"[:80]}


if __name__ == "__main__":
    for tk in sys.argv[1:]:
        r = get_dcf_value(tk)
        print(f"{r['ticker']}: dcf={r['dcf']} {r['dcf_note']}")
