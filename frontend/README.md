# Investment Tracker — Frontend

A React single-page app for Jason's investments. The **local SQLite
store (`backend/investments.db`) is the backend data source**; this is
the frontend. Five views (design document: [`../README.md`](../README.md)):

- **Portfolio** — every holding highlighted on its own card (price, day/week
  movement, shares, value, cost, signed gain/loss, DCF value, and a
  below-DCF buy-candidate highlight), plus visualizations: an
  allocation-by-sector donut and a signed gain/loss bar chart per holding.
  The core cash position from the latest uploaded statement shows as its
  own line, and the portfolio total **includes** that cash (gain dollars
  holdings-only; cash never added twice). A gain/loss-by-period chart
  (Quarterly/Annual toggle, horizontal paired bars against the S&P 500
  with % in fixed columns; tap a row for the period detail) shows the
  gain or loss earned within each quarter and each year since Mar 2024 —
  new money added during a period is excluded, so each bar is that
  period's own gain, not the cumulative margin. A muted "Last updated"
  line at the top shows the last successful refresh.
- **Watchlist** — tickers added by symbol, one card each with the
  SEC EDGAR fundamentals (sixteen metrics: current ratio, debt/equity,
  free cash flow, 10-year revenue CAGR, quarterly revenue growth YoY
  for the last four quarters, return on equity, R&D as share of
  revenue, net margin, gross/operating margin, interest coverage,
  ROIC, FCF margin, net debt/EBITDA, dividend payout ratio, 5-year
  share-count change — latest value plus the history behind it), the
  DCF value, and the current price with day, 6-month and 1-year changes
  in the card header. Clicking the 10-year revenue CAGR opens a line
  chart of annual revenue over ten years (per-point tooltips: year
  and value); clicking quarterly revenue growth opens a bar chart of
  the last four quarters' YoY growth. A reference dropdown at the top
  of the page explains the five headline metrics (name, formula,
  narrative, in Jason's wording). Cards are grouped in sector
  accordions and can be drag-reordered. Data-quality notes from EDGAR are
  stored in the database but no longer shown on the card. The page
  carries a visible SEC EDGAR citation with the endpoint. See
  `backend/edgar.py` for the tag mapping.
- **Upload statement** — upload a monthly Fidelity statement PDF.
  **Clerk auto-apply**: a trusted, unambiguous statement applies
  immediately (backup, ingest, read-back, Steward check, after-the-fact
  report; preview fields ride along), and only failed validation holds
  as a pending proposal for Jason to apply/reject — no routine
  approvals. Cash buys from a "Securities Bought & Sold" section are
  inserted as Cash lots, sales are FIFO-matched, splits replay at read
  time, and the statement's core cash balance is recorded too. The PDF
  is saved under `backend/documents/` (gitignored) and synced to Drive
  by Muse.
- **Consultation** — Warren: chat with a Gemini model about the
  portfolio (see below), with deterministic DCF sensitivity and
  Auditor-checkable structured claims.
- **Agents** — read-only tab: Steward checks, Reporter totals/movers/
  buy candidates, Scout findings, Clerk proposals/decisions, and
  recent `agent_runs`.

## Data

`src/data-portfolio.js` is the data layer, with ONE source: the local
backend (`backend/server.py`), which computes the portfolio JSON from
`investments.db` — holdings, shares and cost aggregated from the lots
table (cost = cash lots only; reinvested dividends add shares/value,
not cost), prices/DCF/day-week moves from yfinance. There is no
baked-in seed and no fallback: if the backend does not answer, the
Portfolio view says so instead of showing stale numbers.

Prices, DCF values and day/week moves come from yfinance via the
Python functions in `refresh/market_data/` — one file per function
(`dcf.py`: `get_dcf_value`; `prices.py`: latest/prev/week closes;
`names.py`: company name/sector). The DCF is deterministic code
(trailing FCF grown at trailing revenue growth clamped 0–15%, fading
to 3% terminal over 10 years, discounted at 10%, plus cash minus debt,
per share); it is N/A, with a stated reason and never estimated, for
funds/ETFs, financials, and non-positive/unavailable FCF or shares.
Legacy `graham` / `below_graham` field names still exist in the schema
and `latest.json` aliases — since PR #32 they hold the DCF values.
The twice-daily refresh (`refresh/refresh_db.py`, Pro crontab 04:30 +
16:30) writes the fresh market data into the database; the backend
serves whatever the last refresh wrote.

## Credentials — there are none in this repo

- **No app-level auth.** The backend binds `0.0.0.0:8768` and Jason
  reaches it over Tailscale; network reachability (the tailnet) is the
  access boundary — there is no login in the code.

- The backend reads the database file on disk; no Google credentials
  exist anywhere in this app, by design, and never add one.
- The Gemini API key for Consultation lives only in the backend's
  environment (see below) — never in this repo, the frontend, or the
  backend source.
- `VITE_API_URL` (optional, same-origin by default) is not a secret; it
  is just an origin. It still lives in a gitignored `.env` when set, so
  a local setup never leaks into git history.

## Run it

```bash
npm install
npm run dev      # local dev server (Vite) — point it at a backend with VITE_API_URL
npm run build    # production build into dist/
```

The backend serves the built frontend and the API from one port:

```bash
python3 backend/server.py            # serves dist/ + /api/* on :8768
python3 backend/server.py --port 8791
```

No `.env` is needed for the app itself. The backend reads
`GEMINI_API_KEY` from its environment only for Consultation; without it
the view shows setup guidance instead of a chat.

## Consultation view (Warren)

The Consultation tab chats with a Gemini model (Warren) about the
portfolio, grounded in the live portfolio + watchlist JSON with
deterministic DCF sensitivity per name; replies end in a
machine-checked claims line the Auditor can verify. The browser
talks only to the local backend (POST `/api/consult`); the backend
grounds the model in the live portfolio payload and calls Gemini
server-side. **The API key lives only in the backend's environment —
never in this repo, the frontend, or the backend source.**

One-time setup, on the machine that runs the backend:

1. Create a **dedicated** AI Studio API key for this app at
   aistudio.google.com/apikey (do not reuse other keys — e.g. a teaching
   key — here).
2. Add it to the backend's environment — e.g. a gitignored
   `backend/.env` with `GEMINI_API_KEY=...`, exported before starting
   the server (or set it in the service's environment on the host).
3. Restart the backend.

Until the key exists, the backend answers
`{ ok: false, error: 'not_configured' }` and the view shows setup guidance
instead of failing. The model is `gemini-3.8-flash` (`CONSULT_MODEL` in
`backend/server.py`), with thinking off.

## Getting new lots into the database

**Upload statement** — pick the monthly Fidelity statement PDF in the
app. The backend parses it (`backend/fidelity_pdf.py`) and the Clerk
auto-applies a trusted, unambiguous statement immediately (preview
fields included; a backup of `investments.db` is taken before the
write and the insert is verified row by row, with a Steward re-check
and after-the-fact report). Only failed validation holds as a pending
proposal for Jason to apply/reject. The PDF is saved under
`backend/documents/` and synced to Drive by Muse. The same parser
runs from the command line (`python3 backend/fidelity_pdf.py
statement.pdf`).

## Lots: where they come from

New lots arrive from the monthly Fidelity statement PDF, not from a
form: `python3 backend/fidelity_pdf.py statement.pdf` parses the
statement's dividend-reinvestment and cash-buy rows into the lots
table (idempotent — re-running a statement inserts nothing; sales
FIFO-matched, splits replayed at read time). See the module's
docstring for the layout it expects; the buy/sell/split parsers remain
unverified until a real statement contains them. The old Google Sheet
and its Apps Script read endpoint are retired;
`frontend/apps-script/Code.gs` remains in the repo as the record of
the old read path.
