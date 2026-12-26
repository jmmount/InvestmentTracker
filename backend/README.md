# Investment Tracker — Backend

Stdlib-only Python. Serves the built frontend (`frontend/dist`) and the
portfolio API from `investments.db` — no sheet, no Google credentials.
Design document, schedules, DB model and agent inputs/outputs:
[`../README.md`](../README.md).

**No app-level auth.** The server binds `0.0.0.0:8768` by default and
Jason reaches it over Tailscale; network reachability (the tailnet) is
the access boundary — there is no login in the code.

## Run

```bash
python3 backend/server.py              # :8768, binds 0.0.0.0
python3 backend/server.py --port 8791
INVESTMENT_TRACKER_HOST=127.0.0.1 python3 backend/server.py
```

`investments.db` lives next to `server.py` and is **not in git** (it is
rebuilt by the refresh; see below). The server reads it on every
request, so a refresh shows up on the next page load — no restart.

## Endpoints

- `GET /api/portfolio` — the portfolio JSON (same shape the old Apps
  Script `doGet` returned): totals, positions, sectors, buy candidates,
  history, plus a `cash` block (`{ balance, statement_period, as_of }`
  from the latest recorded statement, or `null`). The portfolio total
  **includes** the SPAXX cash balance (total = holdings + cash; gain
  dollars are holdings-only and the gain-% cost base includes the cash
  balance — cash is never added twice). Per-position DCF convergence
  and the Steward result are embedded. History
  points are `{ date, value, cost }` — `cost` is the total cost (cash
  lots only, with the +$0.12 adjustment) at that snapshot, so the
  frontend can compute the gain or loss earned within each quarter/year.
  Cost basis is cash lots only; reinvested-dividend lots
  add shares/value, never cost. Total cost carries the frozen +$0.12
  adjustment on the Nov 2026 seed lots (raw cash sum $4,956.17 vs
  Jason's settled $4,956.29), read from `sync_meta`.
- `POST /api/upload-statement` — multipart Fidelity statement PDF;
  **Clerk auto-apply** (Jason, 2026-12-25): a trusted, unambiguous
  statement applies immediately (DB backup, `fidelity_pdf.ingest`,
  read-back verification, Steward re-check, after-the-fact report in
  the `clerk_auto` response field; preview fields — lots, sales and
  splits with per-item status, core cash balance, rows needing review
  — ride along either way). Only failed validation (duplicate lot,
  totals that don't reconcile, unmatched ticker, unmatched sale /
  unresolved split) holds as a pending `statement_import` proposal
  for Jason to apply/reject; nothing is applied on a hold. Uploaded
  PDFs are saved under `backend/documents/` (named by statement
  period) and synced to Drive by Muse. Needs `pdftotext` (poppler)
  on the machine running the server.
- `POST /api/upload-statement/confirm` — `{ statement_period, lots,
  sales, splits, cash }`; backs up `investments.db`, inserts exactly
  the confirmed items via `fidelity_pdf.ingest` (idempotent) and
  records the cash balance in `cash_positions` (one row per
  statement period, re-uploads replace it), verifies the write row
  by row. Sales land in `sales` (matched sales reduce holdings
  FIFO and carry cost basis/realized gain; unmatched ones are
  recorded `needs_review` and never applied), splits in `splits`
  (applied at read time by `fidelity_pdf.replay`, which the refresh
  shares — lots are never rewritten). A confirm with zero lots is
  allowed when it carries sales, splits or a cash position.
- `POST /api/consult` — Warren: `{ action: "consult", messages: [...] }`.
  Gemini chat grounded in the live payload (`gemini-3.8-flash`,
  thinking off), with deterministic DCF sensitivity per name in context
  and a machine-checked `CLAIMS_JSON` line returned as `claims` for
  Auditor verification. Needs `GEMINI_API_KEY` in the environment /
  gitignored `backend/.env`; without it the action answers
  `{ ok: false, error: "not_configured" }`.
- Agents (see root README for inputs/outputs): `GET /api/steward`,
  `GET /api/reporter`, `POST /api/auditor` (structured claims),
  `GET /api/agent-runs?limit=50` (Agents view),
  `GET /api/warren/sensitivity?ticker=X` (deterministic DCF grid;
  N/A / `inputs_unavailable` stated, never estimated),
  Scout findings `GET/POST /api/scout/findings` plus
  `/{id}/briefed`, `/{id}/dismiss` and batch `/briefed`, `/dismiss`,
  Clerk `GET/POST /api/clerk/proposals` plus `/{id}`, `/{id}/apply`,
  `/{id}/reject` (`source="jason"` direct instructions auto-apply;
  other proposals are gated until Jason confirms),
  `GET /api/dividends`, `GET /api/refresh-status`.
- `GET /api/watchlist` — the watchlist: one item per ticker (name from
  the `tickers` table first, then EDGAR, sector from the `tickers`
  table, DCF value from `market_data`, current price with day,
  6-month and 1-year changes — day change from `market_data`, the
  6M/1Y changes from `price_history`, unavailable when the history
  does not reach back that far — the EDGAR fundamentals with their
  histories, data-quality notes stored but no longer rendered, per-card
  EDGAR facts URL) plus the source citation block. No EDGAR calls on
  read — the metrics are cached in `watchlist_metrics`.
- `POST /api/watchlist` — `{ ticker }`; resolves the ticker to its CIK
  via the SEC tickers file, fetches its EDGAR companyfacts, computes
  the metrics (`backend/edgar.py`) and stores them. Idempotent:
  re-adding returns the existing item. Unknown ticker →
  `{ ok: false, error: "unknown_ticker" }`.
- `POST /api/watchlist/refresh` — `{ ticker }`; re-fetches EDGAR and
  recomputes the stored metrics for a watched ticker.
- `POST /api/watchlist/reorder` — `{ tickers: [...] }`; saves Jason's
  drag-to-reorder card positions (`watchlist.sort_order`).
- `DELETE /api/watchlist?ticker=X` — removes the ticker and its cached
  metrics.

## Watchlist (SEC EDGAR fundamentals)

`backend/edgar.py` (stdlib only) is the EDGAR client: the SEC tickers
file maps ticker → CIK (cached a day, never hardcoded), then
`data.sec.gov/api/xbrl/companyfacts/CIK##########.json` supplies the
XBRL facts. Every request sends a User-Agent header identifying the
app operator and stays well under the SEC's 10 requests/second limit.
The metrics: current ratio (`AssetsCurrent` /
`LiabilitiesCurrent`), debt/equity (total debt =
`DebtCurrent` + `LongTermDebt` + `LongTermDebtCurrent`, over
`StockholdersEquity`), free cash flow
(`NetCashProvidedByUsedInOperatingActivities` −
`PaymentsToAcquirePropertyPlantAndEquipment`), 10-year revenue CAGR
(`Revenues`, latest year vs 10 years earlier) and quarterly revenue
growth YoY for the last four quarters only (`Revenues`, same quarter
prior year), return on equity (`NetIncomeLoss` / average
`StockholdersEquity`), R&D as share of revenue
(`ResearchAndDevelopmentExpense` / `Revenues`), net margin
(`NetIncomeLoss` / `Revenues`) — plus, since PR #30, eight more:
gross margin, operating margin, interest coverage, ROIC (effective
tax rate, 21% statutory fallback noted), FCF margin, net debt/EBITDA,
dividend payout ratio, and 5-year share-count change (sixteen metrics
in all). Revenue falls back to
`RevenueFromContractWithCustomerExcludingAssessedTax` where a filer
does not tag plain `Revenues`. Every series is keyed by the year of
the `end` date, never by `fy` — `fy` is the filing year, so a 2015
10-K carries its 2013–2015 comparatives all with fy=2015; keying by
`fy` mislabels every series by up to two years. Restatements resolve
to the latest-filed 10-K / 10-Q per period. A Q2/Q3 10-Q usually tags
both YTD cumulative and single-quarter revenue — the tagged
single-quarter entry wins, and a cumulative-only filer is differenced
within the year (Q2 = H1 − Q1, Q3 = 9M − H1) before YoY is computed.
Known limit: short-term debt (`DebtCurrent`) is tagged only
sporadically (Alphabet: FY2014–16 only), so the debt total uses what
is tagged and the note is stored with the metrics (no longer shown on
the card). EDGAR has no prices and no dividend history by period —
the DCF value and the card header's price with day, 6-month and
1-year changes come from the tracker's own price feed (`market_data`
for price and day change, `price_history` for the 6M/1Y changes),
cited separately.
Sector for a ticker that is not already a holding is filled in by the
twice-daily refresh (see below), which upserts the `tickers` row from
yfinance; until then the card shows no sector chip. Name resolution:
`tickers` table first (same name the portfolio card shows), then
EDGAR's `entityName`, then the SEC tickers-file title — EDGAR's
entityName can be wrong for a filer (BAC's CIK reports "BofA Finance
LLC", not Bank of America).

## Refresh (twice daily, on the Pro)

The Pro crontab runs this repo's `refresh/refresh_db.py` at **04:30 and
16:30 daily** against `backend/investments.db` directly (verified
2026-12-25; venv python `~/.venvs/tracker-refresh`, log
`refresh/refresh.log`) — it no longer runs on the VM, and the old
merge/push-to-server step is not scheduled. It reads the lots, fetches
prices / DCF / names from yfinance, and writes `market_data`,
`portfolio_totals` and `portfolio_snapshots` for the prices' trading
date, plus `refresh/latest.json` (with Steward, Reporter and Scout
detector results embedded), `dcf_history` / `dcf_inputs`, agent-run
rows, and the briefing charts; an flock serializes cron and
watchlist-triggered runs. Legacy column/field names `graham`,
`graham_note`, `below_graham` still exist in the schema and in
`latest.json` aliases — since PR #32 they hold the **DCF** values,
never Graham numbers. It never touches the lots. It also writes one `price_history` row per holding per run (the
watchlist card's 6M/1Y changes read from there) and backfills each
holding with daily closes once (the sheet-era weekly rows match no
daily close and would skew the changes) — the backfill prunes the
weekly rows inside the 2y window, since they are dated Sundays and
would shadow the Friday close in the server's lookup; weekly rows
before Nov 2024 are left alone — and refreshes market
data for watchlist tickers (price, DCF, name/sector into
`market_data` / `tickers`, latest close into `price_history`, plus a
one-time 2y backfill for a watched ticker with no history) in a
guarded step after the holdings commit, so a watchlist fetch failure
can never fail the holdings refresh. The sheet-era scripts (`snapshot.py`,
`populate_market_data.py`, `update_app_data.py`) are retired — do not run them.

## New lots: Fidelity statement PDF

```bash
python3 backend/fidelity_pdf.py statement.pdf [--db PATH] [--dry-run]
```

Parses the statement's dividend-reinvestment rows into lots
(idempotent — re-running a statement inserts nothing; a backup copy of
the DB is taken before any write). Cash buys from a "Securities Bought
& Sold" section become Cash lots; sales are FIFO-matched into `sales`
(unmatched stay `needs_review` and are never applied) and splits into
`splits` (applied at read time by replay). Through the app, a trusted
statement auto-applies via the Clerk (above) and only ambiguity holds;
the buy/sell/split parsers remain unverified until a real statement
contains them. Ticker names resolve from the statement's Holdings section
first, then from the DB's `tickers` names — no hardcoded alias map
remains except the core-fund classification (SPAXX is never a lot).
The statement's core cash balance is recorded per period in
`cash_positions` (no backfill — recording starts with the next upload).
See the module docstring for the layout it expects and what it reports
as needing review. Uploaded PDFs are saved under `backend/documents/`
(gitignored, synced to Drive by Muse) — never commit one to the repo.
The Upload statement tab in the app drives this same parser through
`POST /api/upload-statement` (Clerk auto-apply or hold, preview fields
included) and `POST /api/upload-statement/confirm` (idempotent
confirm) — the CLI is the same parser without the app screen.
