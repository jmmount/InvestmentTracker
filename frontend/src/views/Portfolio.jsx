import { useEffect, useState } from 'react'
import { API_BASE } from '../config.js'
import { DividendBars, DonutChart, GainBars, HistoryChart, MarginBars, sectorColor } from '../components/charts.jsx'
import { PriceHistorySection } from '../components/history.jsx'
import { ConvergenceLine } from '../components/convergence.jsx'

const money = (v, digits = 2) =>
  `$${v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`
const signedPct = (v) => `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(2)}%`
// '2026-12-23 16:30 EST' (sync_meta last_refreshed_at) ->
// 'Dec 23, 2026, 4:30 PM ET'. Falls back to the market close date
// when no refresh timestamp is recorded yet.
const lastUpdated = (d) => {
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
  const fmtDate = (y, m, day) => `${months[parseInt(m, 10) - 1]} ${parseInt(day, 10)}, ${y}`
  const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2})/.exec(d.last_refreshed_at || '')
  if (m) {
    const h = parseInt(m[4], 10)
    const hour = h % 12 || 12
    return `${fmtDate(m[1], m[2], m[3])}, ${hour}:${m[5]} ${h >= 12 ? 'PM' : 'AM'} ET`
  }
  const date = d.market_as_of || d.as_of
  const dm = /^(\d{4})-(\d{2})-(\d{2})/.exec(date || '')
  return dm ? fmtDate(dm[1], dm[2], dm[3]) : null
}
const monthName = (period) => {
  if (!period) return ''
  const [y, m] = period.split('-')
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
  const i = parseInt(m, 10) - 1
  return months[i] ? `${months[i]} ${y}` : period
}

function HoldingCard({ p, isBuyCandidate }) {
  return (
    <article className={isBuyCandidate ? 'holding buy' : 'holding'}>
      <div className="holding-head">
        <span className="holding-ticker">{p.ticker}</span>
        <span className="chip-sector" style={{ borderColor: sectorColor(p.sector), color: sectorColor(p.sector) }}>
          {p.sector}
        </span>
      </div>
      <p className="holding-name">{p.name.trim()}</p>
      <p className="holding-price">
        {money(p.price)}{' '}
        {p.day_change_pct != null && (
          <span className={p.day_change_pct >= 0 ? 'delta up' : 'delta down'}>
            {signedPct(p.day_change_pct)} today
          </span>
        )}
      </p>
      <dl className="holding-stats">
        <div><dt>Shares</dt><dd>{p.shares}</dd></div>
        <div><dt>Value</dt><dd>{money(p.value)}</dd></div>
        <div><dt>Cost</dt><dd>{money(p.cost)}</dd></div>
        <div>
          <dt>Gain</dt>
          <dd className={p.gain >= 0 ? 'up' : 'down'}>
            {p.gain >= 0 ? '+' : '−'}{money(Math.abs(p.gain))} ({signedPct(p.gain_pct)})
          </dd>
        </div>
        {p.realized_gain ? (
          <div>
            <dt>Realized</dt>
            <dd className={p.realized_gain >= 0 ? 'up' : 'down'}>
              {p.realized_gain >= 0 ? '+' : '−'}{money(Math.abs(p.realized_gain))}
            </dd>
          </div>
        ) : null}
      </dl>
      <p className="holding-foot">
        {p.dcf != null ? (
          <>DCF value: <strong>{money(p.dcf)}</strong></>
        ) : (
          <span className="muted">{p.dcf_note}</span>
        )}
        {isBuyCandidate && <span className="badge">Below DCF · buy candidate</span>}
      </p>
      <ConvergenceLine item={p} />
      <PriceHistorySection item={p} />
    </article>
  )
}

// Dividends received, by ticker, filterable by calendar year (or
// all time). Data: GET /api/dividends — reinvested-dividend lots
// aggregated per ticker per year of the lot date. The card hides
// itself if the endpoint does not answer.
function DividendsCard() {
  const [data, setData] = useState(null)
  const [period, setPeriod] = useState('all')
  useEffect(() => {
    fetch(`${API_BASE}/api/dividends`)
      .then((r) => r.json())
      .then((d) => { if (d && d.ok) setData(d) })
      .catch(() => {})
  }, [])
  if (!data) return null
  const rows = period === 'all' ? data.all : data.by_year[period] || []
  const total = data.totals[period] ?? 0
  return (
    <div className="card history-card">
      <h2>Dividends received</h2>
      <div className="tabs div-tabs" role="group" aria-label="Dividend period">
        <button
          type="button"
          className={period === 'all' ? 'tab active' : 'tab'}
          onClick={() => setPeriod('all')}
        >All time</button>
        {data.years.map((y) => (
          <button
            key={y}
            type="button"
            className={period === String(y) ? 'tab active' : 'tab'}
            onClick={() => setPeriod(String(y))}
          >{y}</button>
        ))}
      </div>
      <p className="div-total">
        Total received: <strong>{money(total)}</strong>
      </p>
      {rows.length ? (
        <DividendBars rows={rows} />
      ) : (
        <p className="muted">No dividends recorded for {period}.</p>
      )}
      <p className="muted">
        Reinvested dividends and fund distributions from statement lots,
        grouped by the year each payment landed.
      </p>
    </div>
  )
}

export default function Portfolio({ data: d, loading }) {
  const positions = [...d.positions].sort((a, b) => b.value - a.value)
  // Cash (SPAXX) is included in the stat total and gets its own donut
  // slice (Jason, 2026-12-19); d.total_value already contains it, so
  // the donut total is d.total_value as-is — never add cash again.
  const cash = d.cash && d.cash.balance > 0 ? d.cash.balance : 0
  const allocation = cash ? { ...d.sectors, Cash: cash } : d.sectors
  const updated = lastUpdated(d)
  return (
    <section>
      {updated && <p className="muted">Last updated {updated}</p>}
      <div className="stats">
        <div className="stat">
          <span className="stat-label">Total value</span>
          <span className="stat-value">{money(d.total_value)}</span>
        </div>
        <div className="stat">
          <span className="stat-label">Total gain</span>
          <span className={d.total_gain >= 0 ? 'stat-value up' : 'stat-value down'}>
            {d.total_gain >= 0 ? '+' : '−'}{money(Math.abs(d.total_gain))} ({signedPct(d.total_gain_pct)})
          </span>
        </div>
        <div className="stat">
          <span className="stat-label">Cost basis</span>
          <span className="stat-value">{money(d.total_cost)}</span>
        </div>
        {d.total_realized_gain ? (
          <div className="stat">
            <span className="stat-label">Realized gains</span>
            <span className={d.total_realized_gain >= 0 ? 'stat-value up' : 'stat-value down'}>
              {d.total_realized_gain >= 0 ? '+' : '−'}{money(Math.abs(d.total_realized_gain))}
            </span>
          </div>
        ) : null}
      </div>

      {d.cash && (
        <p className="cash-line">
          Of which cash: <strong>{money(d.cash.balance)}</strong>{' '}
          <span className="muted">— {monthName(d.cash.statement_period)} statement</span>
        </p>
      )}

      <div className="charts">
        <div className="card">
          <h2>Allocation</h2>
          <DonutChart sectors={allocation} total={d.total_value} />
        </div>
        <div className="card">
          <h2>Gain / loss by holding</h2>
          <GainBars positions={d.positions} />
        </div>
      </div>

      <div className="card history-card">
        <h2>Total value history</h2>
        <HistoryChart history={d.history} />
      </div>

      <div className="card history-card">
        <h2>Gain / loss by period</h2>
        <MarginBars history={d.history} benchmark={d.benchmark_closes} />
      </div>

      <DividendsCard />

      <h2 className="section-title">Holdings</h2>
      {loading && <p className="muted">Fetching live data from the local database…</p>}
      <div className="holdings">
        {positions.map((p) => (
          <HoldingCard key={p.ticker} p={p} isBuyCandidate={d.buy_candidates.includes(p.ticker)} />
        ))}
      </div>

      <p className="footnote">
        Live from the local investments database — holdings, shares and cost aggregated from the
        lots table by the backend. Cost basis: {d.cost_basis}{' '}
        Reinvested dividends excluded from cost: {money(d.total_dividend_reinvested)}.
        {d.market_as_of ? (
          <> Prices, DCF values and day/week moves come from yfinance (close of {d.market_as_of}). Price history comes from the same price feed.</>
        ) : (
          <> Prices and DCF values update with the next refresh.</>
        )}
      </p>
    </section>
  )
}
