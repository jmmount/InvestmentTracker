# Investment Tracker

Jason's personal portfolio tracker: holdings, watchlist, valuation (DCF),
statement import, an AI consultation ("Warren"), and a set of deterministic
finance agents (Steward, Reporter, Scout, Auditor, Clerk) that verify and
guard the numbers. It runs on Jason's MacBook Pro and is reached over
Tailscale on port **8768**.

This README is the design document for the app (Jason, 2026-12-25):
architecture, system diagram, schedules, services used, the full database
data model, and an agent inputs/outputs table. It was written against
`main` at `350fc0a` (PRs #43, #44, #47, #48 merged) and the live
`backend/investments.db` schema (read-only, schema only) on 2026-12-25.
Component detail lives in the sub-READMEs, which this document does not
replace: [`backend/README.md`](backend/README.md),
[`refresh/README.md`](refresh/README.md),
[`frontend/README.md`](frontend/README.md). Where those disagree with this
document or the code, the code wins — known stale spots are listed at the
end.

## Architecture

Four parts, one database:

| Component | Where | What it is |
|---|---|---|
| Frontend | `frontend/` | React 18 + Vite single-page app. Views: Portfolio, Watchlist, Upload statement, Consultation (Warren), Agents. Built to `frontend/dist/` (`npm run build`); the backend serves the built files. |
| Backend | `backend/server.py` | Python **stdlib only** (`http.server.ThreadingHTTPServer`), binds `0.0.0.0:8768` by default (`INVESTMENT_TRACKER_HOST` / `INVESTMENT_TRACKER_PORT` / `--port`). Serves the SPA and the JSON API; reads SQLite on every request, so a refresh shows up on the next page load with no restart. Agent modules sit beside it: `finance_agents.py` (Steward, convergence, Reporter, Auditor), `scout.py`, `clerk.py`, `warren.py` (DCF sensitivity + claims), `edgar.py` (SEC EDGAR), `fidelity_pdf.py` (statement parser/ingest). |
| Database | `backend/investments.db` | SQLite, the system of record. **Not in git.** Lots, market data, snapshots, watchlist, consultations, findings, proposals, agent runs — full model below. |
| Refresh | `refresh/refresh_db.py` | Twice-daily job (cron, below). Fetches prices/DCF/names via yfinance, writes market data + snapshots + `dcf_history`/`dcf_inputs`, runs Steward/Reporter/Scout detectors, and writes `refresh/latest.json`, a dated snapshot JSON, and briefing charts. Serialized by an flock (`refresh/.refresh.lock`) so cron and watchlist-triggered runs never write at once. |
| Muse-side routines | Outside this repo | The 5:00 AM ET morning briefing (Muse cron `inbox-morning-briefing`, daily 05:00 America/New_York, verified 2026-12-25) consumes `latest.json` (Reporter fact set gated on Steward, plus Scout `new_findings`, batch-marking consumed findings briefed); a Scout news search can post finding cards to the API (no separate fixed Scout-search cron); uploaded documents are synced to a Google Drive folder by Muse. None of this code is in the repo. |

### System diagram

```mermaid
flowchart TB
    subgraph ext["External services"]
        YF["Yahoo Finance via yfinance<br/>prices, DCF inputs, names, dividends"]
        EDGAR["SEC EDGAR<br/>company_tickers + companyfacts XBRL"]
        GEM["Google Gemini API<br/>Warren consultation"]
        FID["Fidelity statement PDF<br/>(Jason uploads)"]
    end

    subgraph pro["MacBook Pro (Tailscale, port 8768)"]
        CRON["cron 04:30 + 16:30 daily<br/>refresh_db.py"]
        FE["Frontend SPA<br/>React + Vite (frontend/dist)<br/>Portfolio / Watchlist / Upload /<br/>Consultation / Agents"]
        BE["Backend server.py<br/>Python stdlib HTTP API"]
        subgraph agents["Finance agents (deterministic code)"]
            ST["Steward + DCF convergence"]
            RP["Reporter"]
            SC["Scout detectors + findings ingest"]
            AU["Auditor"]
            CK["Clerk (only writer agent)"]
            WA["Warren sensitivity + claims<br/>(+ Gemini persona)"]
        end
        subgraph db["SQLite: backend/investments.db"]
            T1["Holdings: lots, cash_positions,<br/>pdf_imports, tickers"]
            T2["Market: market_data, dcf_inputs,<br/>dcf_history, price_history,<br/>portfolio_snapshots/totals,<br/>dividend_history, sync_meta"]
            T3["Watchlist: watchlist,<br/>watchlist_metrics"]
            T4["Agents: findings, proposals,<br/>decisions, agent_runs"]
            T5["Consultation: consultations,<br/>consult_messages, consult_documents,<br/>consultation_companies"]
        end
        LJ["refresh/latest.json<br/>+ snapshots/ + charts/"]
    end

    subgraph Muse["Muse-side routines (outside repo)"]
        BR["Morning briefing<br/>5:00 AM ET"]
        SS["Scout news search<br/>(no separate fixed cron;<br/>briefing cron consumes findings)"]
        DR["Drive sync of uploaded<br/>documents"]
    end

    JASON["Jason (browser / phone)"]

    CRON -->|"fetch holdings + watchlist"| YF
    CRON -->|"writes market/snapshot/agent tables"| db
    CRON -->|"runs at each refresh"| ST
    CRON -->|"runs at each refresh"| RP
    CRON -->|"detectors at each refresh"| SC
    CRON -->|"writes"| LJ

    JASON -->|"HTTPS via Tailscale"| FE
    FE -->|"JSON API /api/*"| BE
    BE -->|"reads every request; writes on actions"| db
    BE --> ST & RP & SC & AU & CK & WA
    BE -->|"on watchlist add/refresh only"| EDGAR
    BE -->|"on consultation message"| GEM
    FID -->|"upload event"| BE
    BE -->|"Clerk auto-apply or hold"| CK
    CK -->|"validated writes, backup first"| db

    BR -->|"reads Reporter + Scout,<br/>gates on Steward ok"| LJ
    SS -->|"POST /api/scout/findings"| BE
    BR -->|"batch mark briefed/dismissed"| BE
    BE -.->|"documents saved locally"| DR
```

### Data flow

1. **Refresh (scheduled).** Cron runs `refresh_db.py` at 04:30 and 16:30
   daily (Pro crontab, verified 2026-12-25). It reads holdings from
   `lots` (replaying `sales`/`splits` if present — same
   `fidelity_pdf.replay` the backend uses), fetches prices, DCF inputs and
   names from yfinance for holdings and non-holding watchlist tickers,
   keeps `price_history` current (including the `^GSPC` benchmark and
   one-time 2-year backfills), caches watchlist dividend history, then
   writes `market_data`, `dcf_inputs`, `portfolio_snapshots`,
   `portfolio_totals`, `sync_meta`, records the day's DCF values in
   `dcf_history`, attaches convergence reads, runs the Steward, builds the
   Reporter fact set, runs the Scout detectors, logs each agent run to
   `agent_runs`, and writes `refresh/latest.json` (+ dated snapshot +
   charts). Agent failures are guarded: they surface in `latest.json`
   (e.g. `steward.ok = false`) and never lose the refresh.
2. **App reads (on request).** The SPA calls the API; `build_payload`
   recomputes the portfolio from `lots` × `market_data` (cash lots only
   for cost basis; SPAXX cash included in total value and in the cost
   base, so gain dollars are holdings-only), and embeds per-position
   convergence, the Steward result, and the Reporter fact set.
3. **Briefing (scheduled, Muse-side).** The 5:00 AM ET morning briefing
   (Muse cron `inbox-morning-briefing`, daily 05:00 America/New_York;
   Scout consumption is in that cron's instructions, verified
   2026-12-25) fetches `latest.json`, gates on `steward.ok` /
   `reporter.degraded`, reads movers / buy candidates / Friday list from
   the Reporter fact set and `scout.new_findings` (finding the actual
   sourced cause for any `mover_cause` flag before briefing it), then
   batch-marks consumed findings briefed via
   `POST /api/scout/findings/briefed`.
4. **Scout search (Muse-side, event/routine).** News search happens
   outside the repo; results arrive as structured finding cards via
   `POST /api/scout/findings`, where dedupe and the bar (closed kind list,
   dated, sourced) are enforced. There is no separate fixed
   Scout-search cron (checked 2026-12-25); the briefing cron's own
   holdings-news search and `mover_cause` cause-finding are consumption,
   not a scheduled findings ingest.
5. **Statement import (event).** Jason uploads a Fidelity PDF in the app.
   `fidelity_pdf.py` parses it (`pdftotext -layout`); the Clerk
   auto-applies trusted, unambiguous statements immediately (backup,
   ingest, read-back, Steward, after-the-fact report) and holds only
   ambiguity as a pending proposal (see Clerk row in the agent table).
6. **Watchlist (event).** Adding/refreshing a ticker hits SEC EDGAR once,
   caches computed fundamentals in `watchlist_metrics`, and kicks a
   background refresh so price/DCF/dividends land immediately. Reads
   never call EDGAR.
7. **Consultation (event).** A chat message sends the live portfolio +
   watchlist JSON (with deterministic DCF sensitivity per name) to Gemini
   as Warren; the reply's structured `CLAIMS_JSON` line is parsed and
   returned for Auditor verification, and the conversation is stored.

### Schedules and triggers

| When | What runs | Verified how |
|---|---|---|
| **04:30 and 16:30 daily** (Pro local time; Jason is ET) | `refresh_db.py` via Pro crontab: market refresh, then DCF history + convergence, Steward, Reporter, Scout detectors, `latest.json` | Pro `crontab -l`, 2026-12-25: `30 4 * * *` and `30 16 * * *`, venv python, `--db backend/investments.db`, log to `refresh/refresh.log` |
| **5:00 AM ET daily** | Muse morning briefing consumes `latest.json` (Reporter + Scout `new_findings`, gated on Steward; consumed findings batch-marked briefed) | Muse cron `inbox-morning-briefing`, daily 05:00 America/New_York, instructions verified 2026-12-25 (outside this repo) |
| On statement upload | Fidelity parse → Clerk auto-apply or hold | `backend/server.py` `POST /api/upload-statement` |
| On Jason's direct instruction (`source="jason"`) | Clerk applies immediately | `backend/clerk.py` `apply_direct` |
| On other/ambiguous proposal | Clerk holds as pending until Jason applies/rejects | `backend/clerk.py` |
| On request | Warren consultation (Gemini), Warren sensitivity endpoint, Auditor claim check, Steward/Reporter endpoints, Agents view reads | `backend/server.py` routes |
| On watchlist add | EDGAR fetch + background refresh kick | `backend/server.py` |
| Muse-side routine, **no separate fixed cron** | Scout news search → `POST /api/scout/findings` | `backend/scout.py` docstring: "The LLM search happens Muse-side"; Muse schedule list checked 2026-12-25 — Scout *consumption* is in the 5:00 AM briefing cron, a separate search ingest is not scheduled |

## Services used

| Service | Used for | Notes |
|---|---|---|
| Python 3 stdlib | Backend server, EDGAR client, Fidelity parser, all finance agents | No web framework; `ThreadingHTTPServer`. Backend needs no third-party packages. |
| SQLite | System of record (`backend/investments.db`) | Not in git. Structural changes (new tables) are backup-first in code. |
| React 18 + Vite 5 | Frontend SPA | `frontend/package.json`; build output `frontend/dist/` served by the backend. |
| yfinance (+ pandas, matplotlib) | Refresh only: prices, DCF inputs (FCF, revenue growth, cash, debt, shares), company names/sectors, dividend history, `^GSPC` closes; briefing charts | `refresh/requirements.txt` (yfinance, matplotlib, pandas), run from a dedicated venv on the Pro (`~/.venvs/tracker-refresh`). Yahoo Finance is the upstream source. |
| SEC EDGAR | Watchlist fundamentals: `https://www.sec.gov/files/company_tickers.json` (ticker → CIK, cached 24 h in memory) and `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json` (XBRL facts) | Stdlib client in `backend/edgar.py`; identifying User-Agent; 0.15 s request gap (SEC limit 10 req/s). Hit only on watchlist add/refresh. Sixteen metrics computed in code (the original seven — current ratio, debt/equity, FCF, revenue CAGR + quarterly YoY, ROE, R&D share, net margin — plus gross/operating margin, interest coverage, ROIC, FCF margin, net debt/EBITDA, dividend payout ratio, 5-year share-count change); see `backend/README.md`. |
| Google Gemini API | Warren consultation chat and document briefs | `generativelanguage.googleapis.com/v1beta`. Models in code: `gemini-3.8-flash` for chat (thinking off), `gemini-3.1-pro-preview` for document analysis/titles (thinking budget 8192). Key from `GEMINI_API_KEY` in the backend environment / gitignored `backend/.env` — backend-only, never in the repo or frontend. Without a key the endpoint returns `not_configured`. |
| poppler (`pdftotext`) | Fidelity statement PDF → text (`-layout`) | Must be installed on the machine running the server; missing binary returns a named error. |
| Tailscale | Private network access to the Pro | App binds `0.0.0.0:8768`; Jason reaches it over the tailnet. There is no app-level auth in the code — network reachability is the boundary. |
| Muse (outside repo) | Morning briefing consumption, Scout news search, Drive sync of uploaded documents, statement/consultation document handling | Consumes `latest.json` and the Scout/Clerk APIs; no Muse code in this repo. |
| GitHub | Source hosting (`jmmount/InvestmentTracker`), branch + PR workflow | Jason merges; nothing pushes straight to `main`. |

Valuation anchor: the **DCF** value is deterministic code
(`refresh/market_data/dcf.py`), never model-computed — trailing-twelve-month
free cash flow grown at trailing revenue growth (clamped 0–15%, fading
linearly to 3% terminal over 10 years), discounted at 10%, plus cash minus
debt, per share. DCF is **N/A** (with a stated reason, never estimated) for
funds/ETFs, financials, and non-positive/unavailable FCF or shares.
Legacy column/field names `graham`, `graham_note`, `below_graham` still
exist in the schema and in `latest.json` aliases; since PR #32 they hold
the DCF values. The Auditor blocks any claim labelled "Graham".

## Database data model

`backend/investments.db`, schema as of 2026-12-25 (after the refresh that
first stored `dcf_inputs`): **23 user tables** live, plus 2 code-defined
tables created lazily on first statement ingest (`sales`, `splits` — not
present in the live DB on 2026-12-25), plus SQLite's internal
`sqlite_sequence`. Dates/timestamps are TEXT (`YYYY-MM-DD`, or
`YYYY-MM-DD HH:MM EST/EDT` for run stamps). There are no foreign-key
constraints; relationships are by ticker / id convention, enforced in code.

| Table | Columns (type, key) | Purpose / main writer → reader |
|---|---|---|
| `lots` | `row_num` INTEGER PK, `timestamp` TEXT, `ticker` TEXT, `purchase_date` TEXT, `shares` REAL, `purchase_price` REAL, `sector` TEXT, `purchase_type` TEXT | Every purchase lot (cash buys and dividend reinvestments; `purchase_type` distinguishes them — cost basis counts cash lots only). Written by statement ingest / Clerk `lot_add`; read by refresh + backend aggregation. The refresh never touches lots. |
| `cash_positions` | `statement_period` TEXT PK (`YYYY-MM`), `balance` REAL, `as_of` TEXT | SPAXX core cash balance per statement period; latest row is the portfolio cash line. Written by statement ingest / Clerk `cash_update`. |
| `pdf_imports` | `statement_period` TEXT, `txn_key` TEXT PK, `lot_row_num` INTEGER, `imported_at` TEXT | Idempotency ledger for statement imports: one row per imported transaction key, so re-uploading a statement inserts nothing twice. |
| `tickers` | `ticker` TEXT PK, `name` TEXT, `sector` TEXT, `is_fund` INTEGER | Ticker registry (name/sector/fund flag). Refresh upserts watchlist tickers from yfinance; Clerk statement validation checks lots against it. |
| `market_data` | `ticker` TEXT PK, `name` TEXT, `price` REAL, `prev_close` REAL, `day_change_pct` REAL, `week_close` REAL, `week_change_pct` REAL, `graham` REAL, `graham_note` TEXT, `close_date` TEXT, `updated_at` TEXT | Latest market row per ticker (holdings + watchlist). `graham`/`graham_note` are legacy names holding the **DCF value / N/A reason**. Written by refresh; read by backend payload, watchlist, Warren sensitivity. |
| `dcf_inputs` | `ticker` TEXT PK, `fcf` REAL, `revenue_growth` REAL, `cash` REAL, `debt` REAL, `shares` REAL, `as_of` TEXT | The exact live inputs behind each stored DCF, so Warren's sensitivity grid recomputes from real inputs. Written by refresh (N/A tickers store nothing); read by `backend/warren.py`. Created lazily by the refresh. |
| `dcf_history` | `ticker` TEXT, `date` TEXT, `dcf` REAL, `inputs_hash` TEXT; PK (`ticker`, `date`) | One DCF value per ticker per close date, from deploy onward (no backfill; N/A tickers get no rows). `inputs_hash` fingerprints value+note so revision days are detectable. Feeds convergence + Scout crossing/convergence detectors. |
| `price_history` | `ticker` TEXT, `date` TEXT, `close` REAL; PK (`ticker`, `date`) | Daily closes per ticker, including `^GSPC` (S&P 500 benchmark, price return only). Written by refresh (latest close each run + one-time 2-year backfill, 5-year for `^GSPC`); read for 3M/6M/1Y changes, period benchmark bars, convergence joins. |
| `portfolio_snapshots` | `snapshot_date` TEXT, `ticker` TEXT, `shares` REAL, `cost` REAL, `price` REAL, `prev_close` REAL, `day_change_pct` REAL, `week_close` REAL, `week_change_pct` REAL, `value` REAL, `gain` REAL, `gain_pct` REAL, `dividend_reinvested` REAL, `graham` REAL, `graham_note` TEXT, `below_graham` INTEGER; PK (`snapshot_date`, `ticker`) | Per-position snapshot per price date (`graham`/`below_graham` = DCF value / below-DCF flag). Written by refresh; read for portfolio history charts. |
| `portfolio_totals` | `snapshot_date` TEXT PK, `total_value` REAL, `total_cost` REAL, `total_gain` REAL, `total_gain_pct` REAL, `total_dividend_reinvested` REAL | Portfolio totals per price date. Total value includes cash; total cost includes the cash balance in its base; gain dollars are holdings-only. |
| `dividend_history` | `ticker` TEXT, `ex_date` TEXT, `amount` REAL; PK (`ticker`, `ex_date`) | Split-adjusted per-share dividend payments for watchlist tickers, cached from yfinance by the refresh; shown on watchlist cards. |
| `current_value_prices` | `ticker` TEXT PK, `price` REAL | Legacy fallback prices (sheet-era CurrentValue pivot). Backend uses a row only when `market_data` has no price for a holding. No writer in current code. |
| `sync_meta` | `key` TEXT PK, `value` TEXT | Key/value metadata. Keys written by the refresh: `cost_adjustment` (frozen +$0.12 seed-lot adjustment, JSON) and `last_refreshed_at`. |
| `watchlist` | `ticker` TEXT PK, `cik` INTEGER NOT NULL, `added_at` TEXT NOT NULL, `sort_order` INTEGER | Watched tickers with SEC CIK and Jason's drag-to-reorder position. Written by watchlist API / Clerk; read by refresh (price/DCF companion) and backend. |
| `watchlist_metrics` | `ticker` TEXT PK, `name` TEXT NOT NULL, `edgar_url` TEXT NOT NULL, `fetched_at` TEXT NOT NULL, `metrics_json` TEXT NOT NULL, `notes_json` TEXT NOT NULL | Cached EDGAR fundamentals per watched ticker (computed metric series + data-quality notes as JSON). Written on add/refresh only; reads never call EDGAR. |
| `findings` | `id` INTEGER PK AUTOINCREMENT, `ticker` TEXT NOT NULL, `kind` TEXT NOT NULL, `headline` TEXT NOT NULL, `source_url` TEXT, `published_date` TEXT NOT NULL, `relevance` TEXT, `suggested_next_step` TEXT NOT NULL DEFAULT `'none'`, `status` TEXT NOT NULL DEFAULT `'new'`, `dedupe_key` TEXT NOT NULL UNIQUE, `created_at` TEXT NOT NULL | Scout finding cards. `kind` is a closed list (`earnings`, `guidance`, `dividend`, `analyst`, `filing`, `price_cross_dcf`, `mover_cause`); `status` is `new`/`briefed`/`dismissed`; `dedupe_key` UNIQUE enforces no-repeat. Written by Scout ingest/detectors; status updated by briefing/Jason. |
| `proposals` | `id` INTEGER PK AUTOINCREMENT, `kind` TEXT NOT NULL, `payload_json` TEXT NOT NULL, `preview_json` TEXT NOT NULL, `status` TEXT NOT NULL DEFAULT `'pending'`, `created_at` TEXT NOT NULL, `decided_at` TEXT, `applied_summary` TEXT | Clerk proposals with validated payload + preview diff. Kinds: `cash_update`, `watchlist_add`, `watchlist_remove`, `lot_add`, `decision`, `statement_import` (held statements). Pending proposals expire after 30 days (in code). |
| `decisions` | `id` INTEGER PK AUTOINCREMENT, `date` TEXT NOT NULL, `ticker` TEXT NOT NULL, `action` TEXT NOT NULL, `price` REAL, `dcf` REAL, `thesis` TEXT, `invalidation` TEXT, `reviewed_at` TEXT, `outcome_note` TEXT | Decision journal (`action`: `buy`/`pass`/`sell`/`hold`), written via Clerk `decision` proposals; review fields filled in later. |
| `agent_runs` | `id` INTEGER PK AUTOINCREMENT, `agent` TEXT NOT NULL, `started_at` TEXT NOT NULL, `finished_at` TEXT, `status` TEXT, `input_ref` TEXT, `output_ref` TEXT, `model` TEXT, `tokens` INTEGER, `cost` REAL | One row per agent run (steward/reporter/scout at refresh; auditor/clerk/scout-ingest on events). `output_ref` holds a small JSON summary. `model`/`tokens`/`cost` stay NULL for the deterministic agents. Read by `GET /api/agent-runs` (Agents view). |
| `consultations` | `id` INTEGER PK, `title` TEXT NOT NULL, `doc_id` INTEGER, `created_at` TEXT NOT NULL, `updated_at` TEXT NOT NULL | Saved Warren consultation threads; `doc_id` optionally links an attached document. |
| `consult_messages` | `id` INTEGER PK, `consultation_id` INTEGER NOT NULL, `role` TEXT NOT NULL, `text` TEXT NOT NULL, `created_at` TEXT NOT NULL | Messages in a consultation (`role`: `user`/`model`). The machine-checked claims line is stripped before storage. |
| `consult_documents` | `id` INTEGER PK, `filename` TEXT NOT NULL, `file_hash` TEXT NOT NULL UNIQUE, `brief` TEXT NOT NULL, `chars` INTEGER NOT NULL, `saved_as` TEXT, `created_at` TEXT NOT NULL | Uploaded consultation documents: analyst brief (full text when short, Gemini-condensed when long), deduped by file hash so re-uploads reuse the brief. Originals saved under `backend/documents/`. |
| `consultation_companies` | `consultation_id` INTEGER NOT NULL, `ticker` TEXT NOT NULL, `name` TEXT NOT NULL; PK (`consultation_id`, `ticker`) | Companies matched in a consultation's text/document, for listing/search. |
| `sales` *(code-defined, lazy)* | `id` INTEGER PK, `ticker` TEXT, `sale_date` TEXT, `shares` REAL, `sale_price` REAL, `proceeds` REAL, `cost_basis` REAL, `realized_gain` REAL, `status` TEXT, `statement_period` TEXT, `txn_key` TEXT UNIQUE | Statement sales, FIFO-matched (`status='matched'` reduces holdings at read time via replay; unmatched stay `needs_review` and are never applied). Created by `fidelity_pdf.ensure_schema` on first ingest; absent from the live DB on 2026-12-25. |
| `splits` *(code-defined, lazy)* | `id` INTEGER PK, `ticker` TEXT, `split_date` TEXT, `ratio` REAL, `statement_period` TEXT, `txn_key` TEXT UNIQUE | Stock splits applied at read time by replay (lots are never rewritten). Same lazy creation / absence note as `sales`. |

## Agents: inputs and outputs

All agents except Warren's chat persona are deterministic code — no LLM
computes portfolio numbers. The Clerk is the only agent allowed to change
portfolio data.

| Agent | Schedule / trigger | Inputs | Outputs | Writes? | Gate / approval |
|---|---|---|---|---|---|
| **Steward** (`finance_agents.steward_checks`) | Every refresh (04:30 + 16:30 cron); also on demand (`GET /api/steward`, embedded in `/api/portfolio`) and after every Clerk apply | Portfolio snapshot (refresh `latest.json` shape or API payload) + DB (`price_history` benchmark) | Pass/fail per check with offending tickers: `refresh_fresh` (≤4 days), `positions_priced`, `cash_present_dated`, `total_is_holdings_plus_cash`, `gain_holdings_only`, `dcf_present_or_na`, `benchmark_current` (lag ≤4 days); overall `ok` + summary | `agent_runs` row at refresh only; never portfolio data | Briefing gates on `ok`; a failure degrades the Reporter fact set instead of dressing stale numbers as fresh |
| **DCF convergence tracker** (`finance_agents.convergence*`) | Every refresh (records `dcf_history`, attaches reads); computed on read for API payload | `dcf_history` ⋈ `price_history` per ticker | Per position: status (`ok`/`collecting`/`na`/`no_history`), gap %, and at ≥20 points window stats (20/60/120/250d, primary 60d): classification Converging/Flat/Diverging, closing pts/week, R², ETA weeks (only if Converging and R² ≥ 0.4), acceleration, price-vs-DCF-revision decomposition. Under 20 points it says "collecting" — no fabricated velocity | `dcf_history` rows (refresh) | None (read-only math); N/A tickers get no history and no read |
| **Reporter** (`finance_agents.reporter_facts`) | Every refresh (embedded in `latest.json`); on demand `GET /api/reporter` | Snapshot + Steward result | One verified fact set for every surface: totals (with gain basis stated), movers (>2% day), buy candidates (price < DCF, with convergence summary), Friday list (stocks only, DCF or "DCF N/A", `needs_reason` under −7% week), per-position facts, close/refresh dates, `degraded` flag + warning when Steward failed | `agent_runs` row at refresh only | Degraded fact sets must be labelled with close date + failed checks; selects and labels, never interprets |
| **Scout — detectors** (`scout.run_detectors`) | Every refresh (04:30 + 16:30 cron) | Snapshot + `dcf_history`/`price_history` | Finding cards via the same ingest path: price crossing DCF (either direction), mover >2% flagged "cause needed" (`find_cause` — a flag, not news), convergence classification change / fair-band (price/DCF 0.85–1.15) entry | `findings` rows + `agent_runs` row | Dedupe + bar enforced at ingest; mover flags must never reach the briefing as a story |
| **Scout — news search** (Muse-side) | Muse-side routine; **no separate fixed cron** — findings arrive by `POST /api/scout/findings` whenever the routine runs; consumption (read `scout.new_findings`, batch-mark briefed) is in the 5:00 AM ET briefing cron | Holdings + watchlist news (earnings/guidance, dividend changes, major analyst actions, thesis-changing filings, sourced mover causes) | Structured finding cards `{ticker, kind, headline, source_url, published_date, relevance, suggested_next_step}`; ingest returns accepted / duplicates / rejected | `findings` rows (status `new`); briefing marks `briefed`/`dismissed` (single or batch endpoints) | Bar enforced at the door: closed kind list, real published date, http(s) source required (except `price_cross_dcf`), `mover_cause` requires an actual sourced cause; dedupe_key prevents repeating a briefed story; batch ≤100 |
| **Warren** (Gemini persona in `server.py` + `warren.py`) | On request: `POST /api/consult` (chat), `GET /api/warren/sensitivity?ticker=X` (grid) | Live portfolio + watchlist JSON (positions, EDGAR metrics, DCF, compact sensitivity per name; full grid for a focus ticker), optional attached document brief, chat history (last 10 turns) | Chat reply (verdict-first; full 8-part framework only on request) ending in a machine-checked `CLAIMS_JSON` line (stripped before display/storage, returned as `claims`); sensitivity endpoint returns deterministic grid: discount 8–12% × terminal 1–4% matrix, growth ±5 pts series, base + range — or `na` / `inputs_unavailable` stated plainly, never estimated | Consultation tables (`consultations`, `consult_messages`, `consultation_companies`); sensitivity is read-only | Numbers must come from the supplied JSON / computed grid; DCF N/A is stated, never estimated; claims are Auditor-checkable (the consult endpoint returns them — it does not itself run the Auditor) |
| **Auditor** (`finance_agents.auditor_check`) | On request: `POST /api/auditor` with structured claims (e.g. Warren's `claims`, briefing numbers) | Reporter fact set (rebuilt live) + claims `[{ticker?, field, value, label?, as_of?}]` | Per claim `verified` / `corrected` (with source value) / `blocked` (with reason), counts, cash-arithmetic check, `degraded_input` flag; `ok` false if anything blocked | `agent_runs` row only | Blocked means blocked: Graham-labelled anchors, numeric DCF where source is N/A, wrong `as_of`, unknown ticker/field all block; cash double-add is named as a correction |
| **Clerk** (`clerk.py`) | Event-driven: statement upload; Jason's direct instruction (`source="jason"`); other proposals via `POST /api/clerk/proposals` | Parsed Fidelity statement, or structured proposal `{kind, payload, source?}` — kinds `cash_update`, `watchlist_add`, `watchlist_remove`, `lot_add`, `decision`, `statement_import`; payloads validated field-by-field, unknown kinds/fields rejected, no LLM output ever executed as SQL | Applied change + after-the-fact report (inserted lots/sales/splits, cash recorded, verified read-back, backup path, Steward summary), or a held pending proposal with hold reasons + preview diff | **Yes — the only writer agent:** `lots`, `cash_positions`, `watchlist`, `decisions`, statement ingest tables, `proposals`, `agent_runs`. Every apply: stale-preview check, DB backup, single transaction under exclusive file lock, read-back verification, Steward re-check | **Auto-apply rule (Jason, 2026-12-25): trusted applies, ambiguity holds.** A Fidelity statement upload and Jason's own direct instructions apply immediately after deterministic validation — no routine approvals. Only failed validation holds (duplicate lot, totals that don't reconcile, unmatched ticker, unhandled/needs-review rows, unresolved split) as a pending `statement_import` proposal for Jason to apply/reject. Untrusted/ambiguous proposals keep the gated path: nothing written until Jason confirms via the apply endpoint |

## API surface (summary)

Full endpoint detail is in `backend/server.py`'s module docstring and
`backend/README.md`. Groups: portfolio (`GET /api/portfolio`,
`/api/dividends`, `/api/refresh-status`), agents (`GET /api/steward`,
`/api/reporter`, `/api/agent-runs`, `POST /api/auditor`), Scout
(`GET/POST /api/scout/findings`, status/briefed/dismiss single + batch),
Clerk (`GET/POST /api/clerk/proposals`, `/{id}`, `/{id}/apply`,
`/{id}/reject`), Warren (`POST /api/consult`, `GET /api/warren/sensitivity`,
consultation/document endpoints), watchlist (`GET/POST/DELETE
/api/watchlist`, `/refresh`, `/reorder`), statement upload
(`POST /api/upload-statement`, `/confirm`). Unknown `/api/*` paths return
404 JSON; other paths fall back to the SPA.

## Running it

```bash
# Frontend build (on the Pro)
cd frontend && npm run build

# Backend (serves SPA + API on :8768; detached, no terminal window)
python3 backend/server.py

# Refresh once, by hand (normally cron 04:30 + 16:30)
~/.venvs/tracker-refresh/bin/python refresh/refresh_db.py --db backend/investments.db
```

The server reads the DB per request, so refreshes need no restart; code
changes need a pull, a frontend rebuild if the SPA changed, and a backend
restart. Back up `backend/investments.db` before structural changes.

## Known stale spots / unverifiable from this repo

- The 5:00 AM ET briefing is a Muse-side routine outside this repo
  (cron `inbox-morning-briefing`, daily 05:00 America/New_York, with
  Scout consumption in its instructions — verified 2026-12-25). A
  separate Scout news-search ingest has no fixed cron; findings arrive
  by `POST /api/scout/findings` whenever that routine runs.
- `sales` and `splits` are defined in code but were not present in the
  live DB on 2026-12-25; they appear on the first statement ingest that
  creates them.
- `current_value_prices` has no writer in current code; it is a legacy
  fallback only.
- Gemini model names (`gemini-3.8-flash`, `gemini-3.1-pro-preview`) are
  as written in `backend/server.py`; whether the provider still serves
  those exact ids is not verifiable from the repo.
