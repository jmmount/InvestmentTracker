import { useState } from 'react'
import { MiniBars, MiniLine } from './charts.jsx'

// Shared by the watchlist cards and the holdings cards: the same
// Price history and Dividends sections, same look and behavior.
// Price history is a tap-to-unfold row: the four period changes
// (1D / 3M / 6M / 1Y) plus a 1-year line of daily closes. Dividends
// are annual per-share totals as a bar chart, with the trailing
// 12-month yield beside the heading. Both read their data off the
// item (day_change_pct, change_3m/6m/1y_pct, price_history,
// dividends, dividend_yield_pct, price) — the backend fills those
// fields for watchlist items and for portfolio positions alike.

function PriceChange({ label, value }) {
  if (value == null) return <span className="muted">{label} —</span>
  const up = value >= 0
  return (
    <span className={up ? 'up' : 'down'}>
      {label} {up ? '+' : '−'}{Math.abs(value).toFixed(2)}%
    </span>
  )
}

// Tap-to-unfold row under the price: the four period changes, each
// on its own line, plus a 1-year line of daily closes. Follows the
// card's own unfold pattern (label + chevron, content below).
export function PriceHistorySection({ item }) {
  const [open, setOpen] = useState(false)
  const points = (item.price_history || []).map((p) => ({ period: p.date, value: p.close }))
  return (
    <div>
      <button type="button" className="price-history-toggle" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span>Price history</span>
        <span className="metric-period">{open ? '▾' : '▸'}</span>
      </button>
      {open && (
        <div className="price-history-detail">
          <div className="price-history-changes">
            <PriceChange label="1D" value={item.day_change_pct} />
            <PriceChange label="3M" value={item.change_3m_pct} />
            <PriceChange label="6M" value={item.change_6m_pct} />
            <PriceChange label="1Y" value={item.change_1y_pct} />
          </div>
          {points.length >= 2 ? (
            <MiniLine points={points} formatValue={(v) => `$${v.toFixed(2)}`} />
          ) : (
            <p className="muted">No price history yet.</p>
          )}
        </div>
      )}
    </div>
  )
}

// Dividends: annual per-share totals as a bar chart, with the
// trailing-12-month yield beside the heading. A ticker the refresh
// has not covered yet says so; a covered non-payer just says none.
export function DividendsSection({ item }) {
  const annual = item.dividends || []
  return (
    <div className="dividends-section">
      <p className="dividends-head">
        <span>Dividends</span>
        {item.dividend_yield_pct != null && (
          <span>Yield (trailing 12 mo): <strong>{item.dividend_yield_pct.toFixed(2)}%</strong></span>
        )}
      </p>
      {annual.length > 0 ? (
        <MiniBars
          points={annual.map((a) => ({ period: String(a.year), value: a.total }))}
          formatValue={(v) => `$${v.toFixed(2)}`}
        />
      ) : (
        <p className="muted">
          {item.price != null
            ? 'No dividends.'
            : 'No dividends yet — the price refresh has not covered this ticker.'}
        </p>
      )}
      <p className="muted">Source: Yahoo Finance (yfinance).</p>
    </div>
  )
}
