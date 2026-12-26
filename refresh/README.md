# Investment Tracker refresh

The twice-daily portfolio refresh. It runs **on the MacBook Pro
itself**: the Pro crontab runs this repo's `refresh/refresh_db.py` at
**04:30 and 16:30 daily** against `backend/investments.db` directly
(verified in `crontab -l`, 2026-12-25; venv python
`~/.venvs/tracker-refresh`, log `refresh/refresh.log`). It no longer
runs on the VM, and there is no merge/push-to-server step in the
scheduled pipeline. Design document and schedules:
[`../README.md`](../README.md).

## What it does

1. **`refresh_db.py`** (the scheduled job) — reads lots from
   `backend/investments.db`, fetches prices, DCF values and company
   names from yfinance (`market_data/dcf.py`; DCF replaced the Graham
   number in PR #32 — legacy `graham` / `graham_note` / `below_graham`
   columns and `latest.json` aliases still exist and hold the DCF
   values), and writes `market_data`, `portfolio_totals` and
   `portfolio_snapshots` keyed by the prices' actual trading date,
   plus `latest.json`, the dated snapshot JSON and the briefing
   charts. It also keeps `price_history` current (including the
   `^GSPC` benchmark), records `dcf_history` / `dcf_inputs`, fills in
   price/DCF rows for watchlist tickers that are not holdings, then
   runs the Steward, Reporter and Scout detectors and logs agent runs
   (guarded: an agent failure surfaces in `latest.json` and never
   loses the refresh). An flock (`refresh/.refresh.lock`) serializes
   cron and watchlist-triggered runs.
2. **`merge_pro_tables.py` / `refresh_and_push.sh`** — legacy scripts
   from when the refresh ran off-server (mirror server-only tables,
   refresh, `scp` the DB back). They remain in the repo but are **not
   part of the scheduled pipeline** since the refresh moved onto the
   Pro; do not run them as part of the twice-daily refresh.

Cost basis is frozen by design: cash lots only, plus a $0.12
`COST_ADJUSTMENT` so headline totals keep matching Jason's settled
$4,956.29 (the seed lots sum to $4,956.17 at raw precision; the 12¢ is
display rounding — see `COST_ADJUSTMENT` in `refresh_db.py`). Do not
"fix" that number; it is pinned in `sync_meta` so the app backend reads
the same value.

## Running it

```sh
# On the Pro, by hand (normally cron 04:30 + 16:30):
~/.venvs/tracker-refresh/bin/python refresh/refresh_db.py --db backend/investments.db

# Fresh checkout / new venv:
python3 -m venv .venv && . .venv/bin/activate
pip install -r refresh/requirements.txt
python3 refresh/refresh_db.py   # refresh only, local DB
```

On minimal Linux images, `refresh_db.py` needs timezone data for
`zoneinfo` — install the system `tzdata` package (or `pip install
tzdata`).

## Configuration

Paths are env vars; the defaults assume the standard layout (this
folder at the repo root, the app and DB in `backend/`). The `PRO_*` /
`SSH_*` variables below are used only by the legacy merge/push
scripts, not by the scheduled Pro refresh.

| Variable | Default |
|---|---|
| `INVESTMENTS_DB` | `../backend/investments.db` (relative to `refresh/`) |
| `REFRESH_BASE` | this directory (outputs: `latest.json`, `snapshots/`, `charts/`, `backups/`) |
| `PRO_HOST` | `jasonmount@100.104.64.65` (the server's tailnet IP; the Tailscale hostname `jasons-macbook-pro` works too if the host key is pinned under that name) |
| `PRO_DB_PATH` | `~/code/InvestmentTracker/backend/investments.db` |
| `PRO_DIR` | `~/code/InvestmentTracker/backend` (used by the push script) |
| `SSH_KEY` | `~/.ssh/id_ed25519` |
| `SSH_KNOWN_HOSTS` | ssh default (set it to pin a known-hosts file) |
| `SSH_PROXY_COMMAND` | none — plain ssh by default; set it only if the refresh host needs a proxy to reach the server |

## Schedule and outputs

- **The schedule has moved.** The twice-daily cron (04:30 and 16:30,
  Pro local time; Jason is ET) runs on the Pro against the same DB
  the app serves, so the merge and push steps have dropped away.
- **No secrets, no database in git.** `investments.db`, `latest.json`,
  snapshots, charts and backups are outputs, not sources — they are
  gitignored (see `.gitignore`) and never committed.
