import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { API_BASE } from '../config.js'
import { DividendsSection, PriceHistorySection } from '../components/history.jsx'
import { MiniBars, MiniLine } from '../components/charts.jsx'
import { ConvergenceLine } from '../components/convergence.jsx'

// Watchlist view: tickers Jason adds by symbol, one accordion card
// each — collapsed it shows ticker, company name and sector; tap the
// header to expand the price, the DCF value, a Price history
// section (day / 3-month / 6-month / 1-year changes plus a 1-year
// price line from the tracker's price feed), a Dividends section
// (15-year annual totals and trailing yield from Yahoo Finance),
// and the EDGAR fundamentals (latest value plus the history behind
// it). Revenue growth shows as two figures:
// the 10-year revenue CAGR (whose history is the annual revenue
// series, shown as a line chart on click) and quarterly YoY for the
// last four quarters (shown as a bar chart on click); the other
// metrics expand to a history table. Cards sit behind sector
// accordions — tap a sector to show its companies. A reference
// dropdown at the top of the page explains the sixteen headline
// metrics (name, formula, narrative — the first five in Jason's
// wording, the rest drafted the same way and approved by him). Fundamentals come from
// SEC EDGAR; price, changes and the DCF value come from the
// tracker's own price feed — the citation at the bottom of this view
// says exactly that, and each card links to its company's own EDGAR
// facts URL. The data-quality notes EDGAR returns are stored in the
// DB but no longer shown on the card.
const WATCHLIST_URL = `${API_BASE}/api/watchlist`
const REFRESH_URL = `${API_BASE}/api/watchlist/refresh`
const REFRESH_STATUS_URL = `${API_BASE}/api/refresh-status`
const REORDER_URL = `${API_BASE}/api/watchlist/reorder`

const METRIC_ORDER = [
  'current_ratio',
  'debt_to_equity',
  'interest_coverage',
  'net_debt_ebitda',
  'free_cash_flow',
  'fcf_margin',
  'revenue_cagr_10y',
  'revenue_growth_yoy',
  'gross_margin',
  'operating_margin',
  'net_margin',
  'return_on_equity',
  'roic',
  'rnd_share',
  'payout_ratio',
  'share_count_5y',
]

// Reference definitions for the sixteen headline metrics. The first
// five are in Jason's wording verbatim; the rest were drafted the
// same way and approved by him (Nov 27 and Dec 9, 2026). They name Yahoo Finance tabs as places to find
// the metrics — the numbers on the cards still come from SEC EDGAR
// (see the citation at the bottom of the page), never from Yahoo.
const REFERENCE_CARDS = [
  {
    name: 'Current Ratio (Most Recent Quarter / MRQ)',
    formula: 'Current Ratio = Total Current Assets / Total Current Liabilities',
    narrative: 'The current ratio measures whether a company has enough short-term assets (cash, receivables, inventory) to cover liabilities due within a year. On Yahoo Finance, you can find this directly under the Statistics tab or calculate it from the Balance Sheet. For financial health, a ratio comfortably above 1.0 signals near-term cushion against operational hiccups, though an unusually high ratio can sometimes point to slow-moving inventory or idle cash. For growth potential, healthy liquidity reduces the risk of a cash crunch while the business scales or absorbs working-capital swings.',
  },
  {
    name: 'Total Debt-to-Equity Ratio (MRQ)',
    formula: "Total Debt-to-Equity = Total Debt / Total Stockholders' Equity",
    narrative: 'This leverage ratio compares borrowed capital (short- and long-term debt) against shareholder equity. Note that Yahoo Finance often displays this figure as a percentage (for example, 150% equals 1.5x). For financial health, heavy debt increases fixed interest obligations and vulnerability during downturns or higher-rate environments. For growth potential, moderate leverage can fund expansion without diluting shareholders, whereas excessive debt can force management to prioritize interest payments over R&D or market expansion.',
  },
  {
    name: 'Free Cash Flow (FCF, Trailing Twelve Months / TTM)',
    formula: 'Free Cash Flow = Operating Cash Flow - Capital Expenditures (CapEx)',
    narrative: 'Free cash flow represents the actual cash a business generates after funding day-to-day operations and maintaining or expanding physical/capital assets. You can pull Operating Cash Flow and Capital Expenditures from the Yahoo Finance Cash Flow statement (or check Levered Free Cash Flow under Statistics). For financial health, consistent positive FCF is harder to manipulate than accounting earnings and shows true self-sufficiency. For growth potential, strong FCF gives a company internal "dry powder" to fund new products, acquisitions, or expansion without relying on expensive outside financing.',
  },
  {
    name: 'Quarterly Revenue Growth (Year-over-Year / YoY)',
    formula: 'YoY Revenue Growth = (Revenue Current Quarter - Revenue Same Quarter Prior Year) / Revenue Same Quarter Prior Year',
    narrative: 'YoY quarterly revenue growth tracks how quickly top-line sales are expanding compared with the same period a year earlier, smoothing out seasonal patterns. You can inspect quarterly revenue trends on the Yahoo Finance Income Statement or Analysis tab. For growth potential, sustained top-line expansion proves customer demand and market traction — without growing sales, cost cuts alone have a ceiling. For financial health, pairing revenue growth with healthy margins and cash flow confirms the expansion is durable rather than bought through unsustainable discounting.',
  },
  {
    name: 'Return on Equity (ROE, TTM)',
    formula: 'Return on Equity = Net Income / Average Stockholders\' Equity',
    narrative: "ROE measures how much profit a company generates for each dollar of shareholders' equity, listed on Yahoo Finance's Statistics tab. For growth potential, a solid, consistent ROE indicates that management deploys capital effectively into profitable opportunities. For financial health, always cross-check ROE against Total Debt-to-Equity: high debt shrinks the equity base and can inflate ROE artificially even when underlying operational health is average.",
  },
  {
    name: 'Revenue CAGR (10-yr)',
    formula: 'Revenue CAGR (10-yr) = (Revenue Latest Year / Revenue 10 Years Earlier)^(1/10) − 1',
    narrative: "The 10-year revenue CAGR is the smoothed annual growth rate of a company's sales over a decade — the steady rate that would take revenue from ten years ago to today. You can check the annual revenue series on the Yahoo Finance Income Statement. For growth potential, a high sustained CAGR shows the business compounding rather than growing in fits and starts. For financial health, read it against the endpoints: a depressed base year ten years ago can flatter the number, and revenue growth alone says nothing about profitability — pair it with net margin before concluding the growth is any good.",
  },
  {
    name: 'R&D as Share of Revenue',
    formula: 'R&D as Share of Revenue = Research & Development Expense / Revenue',
    narrative: 'This shows how much of each revenue dollar a company plows back into research and development. You can find R&D expense on the Yahoo Finance Income Statement. For growth potential, a steady R&D share funds the next products in the pipeline — in tech and pharma, underinvestment today is a thin pipeline tomorrow. For financial health, the right level depends on the sector: a software company at 20% and a retailer at 1% can both be sensible, so compare against peers, not an absolute number, and watch whether heavy spending is actually producing revenue growth.',
  },
  {
    name: 'Net Margin',
    formula: 'Net Margin = Net Income / Revenue',
    narrative: "Net margin is the profit a company keeps from each dollar of sales after all costs, interest, and taxes. You can find net income and revenue on the Yahoo Finance Income Statement. For financial health, a stable or expanding margin signals pricing power and cost control, while a shrinking one warns that growth is being bought at the expense of profit. For growth potential, high margins fund reinvestment from within — the company can grow without borrowing or diluting shareholders. One caution: a single year's margin can be distorted by one-off gains or charges, so look at the trend across years rather than one figure alone.",
  },
  {
    name: 'Gross Margin',
    formula: 'Gross Margin = Gross Profit / Revenue',
    narrative: 'Gross margin is what remains of each sales dollar after the direct cost of making the product or delivering the service. You can find gross profit and revenue on the Yahoo Finance Income Statement. For financial health, a high and stable gross margin signals pricing power — the company can hold its prices while input costs move. For growth potential, gross margin is the ceiling every other margin lives under: a business that keeps only 20 cents of gross profit per sales dollar has little room to fund R&D, marketing, and profit, while one keeping 70 cents can reinvest aggressively and still earn. Compare within a sector — software and retail live in different worlds here.',
  },
  {
    name: 'Operating Margin',
    formula: 'Operating Margin = Operating Income / Revenue',
    narrative: 'Operating margin is the profit from the core business itself, after operating expenses like R&D and selling costs but before interest and taxes. You can find operating income on the Yahoo Finance Income Statement. For financial health, it strips out financing choices and one-off items, so it shows whether the underlying operation earns money. For growth potential, a rising operating margin as revenue grows means the business is gaining operating leverage — each new sales dollar costs less to serve than the last. Read it next to gross margin: the gap between them is what the company spends running itself.',
  },
  {
    name: 'Interest Coverage',
    formula: 'Interest Coverage = Operating Income / Interest Expense',
    narrative: 'Interest coverage asks whether operating earnings comfortably pay the interest bill. You can find operating income and interest expense on the Yahoo Finance Income Statement. For financial health, coverage above roughly 3x is comfortable; near 1x, a bad year puts debt payments in question. For growth potential, strong coverage means the company could borrow for expansion if it wanted to — the option is valuable even unused. Two cautions: for banks and insurers, interest is a raw material rather than a burden, so the ratio means little there; and a company with almost no debt can show an enormous coverage number that says more about its balance sheet than its earnings.',
  },
  {
    name: 'Net Debt / EBITDA',
    formula: 'Net Debt / EBITDA = (Total Debt − Cash) / (Operating Income + Depreciation & Amortization)',
    narrative: 'Net debt to EBITDA expresses leverage in years of cash earnings: how long it would take to repay net debt if every dollar of EBITDA went to lenders. You can build it from the Yahoo Finance Balance Sheet and Income Statement. For financial health, under about 3x is generally comfortable; a negative number means the company holds more cash than debt. For growth potential, low leverage leaves room to fund expansion or survive a downturn without issuing shares at a bad price. Read it beside debt-to-equity: that ratio compares debt to the equity cushion, this one compares debt to the earnings that must service it.',
  },
  {
    name: 'Return on Invested Capital (ROIC)',
    formula: 'ROIC = Operating Income × (1 − Tax Rate) / Average (Equity + Total Debt)',
    narrative: 'ROIC measures the after-tax return a company earns on all the capital tied up in the business — shareholders\' equity plus borrowed money. It is harder to find precomputed on Yahoo Finance; build it from the Income Statement and Balance Sheet. For growth potential, a business earning a high ROIC can reinvest its profits at that same high rate, which is how compounding machines are made; growth at a low ROIC destroys value even while revenue climbs. For financial health, compare ROIC with the cost of capital (roughly 8–10% for most companies): above it, the business creates value; below it, it quietly consumes it. Unlike ROE, debt cannot inflate ROIC, because borrowed capital counts in the denominator.',
  },
  {
    name: 'Free Cash Flow Margin',
    formula: 'Free Cash Flow Margin = Free Cash Flow / Revenue',
    narrative: 'FCF margin turns free cash flow into a rate: how many cents of spendable cash each sales dollar produces after capital expenditures. You can build it from the Yahoo Finance Cash Flow statement and Income Statement. For financial health, a positive and stable FCF margin means the business funds itself with room to spare. For growth potential, it shows whether growth pays for itself — a company growing revenue 20% at a negative FCF margin is buying growth with outside money, while one growing at a 20% FCF margin finances its own expansion. Capital-heavy buildout phases (new data centers, new plants) can depress it for a few years; judge whether the spending is building something.',
  },
  {
    name: 'Dividend Payout Ratio',
    formula: 'Dividend Payout Ratio = Dividends Paid / Net Income',
    narrative: 'The payout ratio is the share of profit handed back to shareholders as dividends. You can find dividends paid on the Yahoo Finance Cash Flow statement and net income on the Income Statement. For financial health, a payout comfortably under 100% leaves a cushion for a bad year; a payout above earnings means the dividend is funded from cash reserves or borrowing, which cannot last. For growth potential, a low payout in a profitable company means most earnings are being reinvested — good if the ROIC is high, wasteful if it is not. Mature, slow-growth companies often pay out most of their earnings by design, so judge the ratio against the company\'s stage, not an absolute line.',
  },
  {
    name: 'Share Count Change (5-yr)',
    formula: 'Share Count Change (5-yr) = Shares Outstanding Latest Year / Shares Outstanding 5 Years Earlier − 1',
    narrative: 'This tracks whether the share count is shrinking or growing over five years — buybacks on one side, dilution on the other. You can find shares outstanding on the Yahoo Finance Statistics tab and in the Income Statement share counts. For growth potential, a shrinking count means each remaining share claims a bigger slice of the same business, quietly compounding per-share value. For financial health, steady dilution — especially from stock compensation — is a real cost transferred from owners to employees, and it can erase the benefit of earnings growth per share. Read it with free cash flow: buybacks funded by genuine FCF are discipline; buybacks funded by debt while the count still grows are theatre.',
  },
  {
    name: 'DCF Gap & Convergence',
    formula: 'Gap = Price / DCF − 1 · velocity = regression slope of ln(DCF / Price), pts/week',
    narrative: 'How far the price sits from the DCF value, and whether that distance is closing or widening. Example: "Gap −38% · closing 0.8 pts/wk (60d, R² 0.62) · ETA ~48 wks naive". Gap −38% means price is 38% below DCF (e.g. $62 vs a $100 DCF); negative is below fair value, positive above, and −15% to +15% counts as approximately fairly priced because DCF error bars are wide. Closing 0.8 pts/wk means the gap is shrinking by 0.8 percentage points per week — the trend velocity from a regression over daily gap values; "widening" means moving away from DCF, and closing can come from price rising or from the DCF estimate being cut. (60d, R² 0.62) means measured over the last 60 trading days, with R² showing how much of the movement the trend explains — 0.62 is a fairly clean trend, below about 0.2 the velocity is mostly noise. ETA ~48 wks naive is gap divided by velocity if the trend continued unchanged; it will not, so use it comparatively, never as a predicted date, and it only shows when converging with R² at least 0.4. In one sentence: how cheap, which direction, how fast, how trustworthy, how long. N/A for BAC and funds, which have no DCF. History starts when the tracker began recording daily DCF values, so early on the card reads "collecting DCF history" instead of inventing a trend.',
  },
]

const REFERENCE_VIDEO = {
  title: 'Corporate Finance Explained | The Power of Financial Ratios',
  url: 'https://www.youtube.com/watch?v=Tom1rCDEY0g',
}

function formatValue(metric, value) {
  if (value == null) return '—'
  if (metric.format === 'x') return `${value.toFixed(2)}×`
  if (metric.format === 'pct') return `${value >= 0 ? '+' : '−'}${Math.abs(value).toFixed(1)}%`
  if (metric.format === 'shares') {
    const abs = Math.abs(value)
    if (abs >= 1e9) return `${(value / 1e9).toFixed(2)}B sh`
    if (abs >= 1e6) return `${(value / 1e6).toFixed(1)}M sh`
    return `${value.toLocaleString('en-US')} sh`
  }
  if (metric.format === 'usd') {
    const abs = Math.abs(value)
    if (abs >= 1e9) return `$${(value / 1e9).toFixed(2)}B`
    if (abs >= 1e6) return `$${(value / 1e6).toFixed(2)}M`
    return `$${value.toLocaleString('en-US')}`
  }
  return String(value)
}

function MetricRow({ metric, chart }) {
  const [open, setOpen] = useState(false)
  const seriesFmt = (v) =>
    formatValue({ ...metric, format: metric.history_format || metric.format }, v)
  return (
    <div className="metric-row">
      <button type="button" className="metric-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span>{metric.label}</span>
        <strong>{metric.latest ? formatValue(metric, metric.latest.value) : '—'}</strong>
        <span className="metric-period">
          {metric.latest ? metric.latest.period : 'not tagged'}
        </span>
      </button>
      {open && metric.series.length > 0 && chart === 'bars' && (
        <MiniBars points={metric.series} formatValue={(v) => formatValue(metric, v)} />
      )}
      {open && metric.series.length > 0 && chart === 'line' && (
        <MiniLine points={metric.series} formatValue={seriesFmt} />
      )}
      {open && metric.series.length > 0 && !chart && (
        <table className="metric-history">
          <tbody>
            {metric.series.map((p) => (
              <tr key={p.period}>
                <td>{p.period}</td>
                <td>{formatValue({ ...metric, format: metric.history_format || metric.format }, p.value)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}

function GripIcon() {
  return (
    <svg width="12" height="20" viewBox="0 0 12 20" aria-hidden="true">
      {[3, 10, 17].map((cy) => [3, 9].map((cx) => (
        <circle key={`${cx}-${cy}`} cx={cx} cy={cy} r="1.8" fill="currentColor" />
      )))}
    </svg>
  )
}

function WatchlistCard({ item, onDelete, onRefresh, busy, dragging, onGripDown, cardRef }) {
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [open, setOpen] = useState(false)
  return (
    <article
      className={`holding watchlist-card${dragging ? ' dragging' : ''}`}
      ref={cardRef}
      style={dragging ? { zIndex: 5, position: 'relative' } : undefined}
    >
      <div className="watchlist-head">
        <span
          className="watchlist-grip"
          role="button"
          aria-label={`Drag ${item.ticker} to reorder`}
          title="Drag to reorder"
          onPointerDown={onGripDown}
          onContextMenu={(e) => e.preventDefault()}
        >
          <GripIcon />
        </span>
        <button
          type="button"
          className="watchlist-toggle"
          onClick={() => setOpen(!open)}
          aria-expanded={open}
        >
          <span className="watchlist-toggle-main">
            <span className="holding-ticker">{item.ticker}</span>
            <span className="holding-name">{item.name}</span>
            {item.sector && <span className="watchlist-sector">{item.sector}</span>}
          </span>
          <span className="watchlist-chevron" aria-hidden="true">{open ? '▾' : '▸'}</span>
        </button>
      </div>
      {open && (
        <div className="watchlist-detail">
          <div className="watchlist-detail-actions">
            <span className="watchlist-icon-actions">
              {confirmDelete ? (
                <>
                  <button type="button" className="icon-confirm danger" onClick={onDelete} disabled={busy}>
                    Delete
                  </button>
                  <button type="button" className="icon-confirm" onClick={() => setConfirmDelete(false)} disabled={busy}>
                    Cancel
                  </button>
                </>
              ) : (
                <>
                  <button type="button" className="icon-btn" onClick={onRefresh} disabled={busy} aria-label={`Refresh ${item.ticker}`} title="Refresh from EDGAR">
                    ↻
                  </button>
                  <button type="button" className="icon-btn" onClick={() => setConfirmDelete(true)} aria-label={`Delete ${item.ticker}`} title="Delete from watchlist">
                    ×
                  </button>
                </>
              )}
            </span>
          </div>
          <p className="holding-foot watchlist-price">
            {item.price != null ? (
              <>
                <strong>${item.price.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</strong>
                {item.price_date && <span className="muted">as of {item.price_date}</span>}
              </>
            ) : (
              <span className="muted">No price yet — the price refresh has not covered this ticker.</span>
            )}
          </p>
          <p className="holding-foot">
            {item.dcf != null ? (
              <>DCF value: <strong>${item.dcf.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</strong></>
            ) : (
              <span className="muted">{item.dcf_note || 'No DCF value yet.'}</span>
            )}
          </p>
          <ConvergenceLine item={item} />
          <PriceHistorySection item={item} />
          <DividendsSection item={item} />
          <div className="watchlist-metrics">
            {METRIC_ORDER.filter((k) => item.metrics[k]).map((k) => (
              <MetricRow
                key={k}
                metric={item.metrics[k]}
                chart={k === 'revenue_growth_yoy' ? 'bars' : (k === 'revenue_cagr_10y' || k === 'share_count_5y') ? 'line' : undefined}
              />
            ))}
          </div>
          <p className="holding-foot">
            {item.edgar_url && (
              <a href={item.edgar_url} target="_blank" rel="noreferrer">EDGAR facts</a>
            )}
            {item.fetched_at && <span className="muted">Fetched {item.fetched_at}</span>}
          </p>
        </div>
      )}
    </article>
  )
}

const sectorOf = (item) => item.sector || 'Unclassified'

// Cards grouped behind sector accordions: sectors alphabetical,
// Unclassified last; within a sector the saved card order stands.
function sectorGroups(items) {
  const bySector = new Map()
  for (const item of items) {
    const sector = sectorOf(item)
    if (!bySector.has(sector)) bySector.set(sector, [])
    bySector.get(sector).push(item)
  }
  return [...bySector.entries()]
    .sort(([a], [b]) => (a === 'Unclassified') - (b === 'Unclassified')
      || a.localeCompare(b))
    .map(([sector, group]) => ({ sector, items: group }))
}

export default function Watchlist() {
  const [items, setItems] = useState(null)
  const [openSectors, setOpenSectors] = useState(() => new Set())
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [ticker, setTicker] = useState('')
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  const [dragTicker, setDragTicker] = useState(null)
  const [refreshing, setRefreshing] = useState(false)
  const pollRef = useRef(null)
  const cardEls = useRef(new Map())
  const dragRef = useRef(null)
  const flipRef = useRef(null) // sibling rects captured before a reorder

  // Drag-to-reorder: grip pointerdown starts it; move/up listen on
  // the window natively (pointer capture on the grip proved
  // unreliable on iOS Safari — the drag died before it started).
  // Live reorder as the card crosses siblings (reading order, so
  // the multi-column grid works too), edge auto-scroll, and the new
  // order saved on drop. The dragged card's transform is written
  // straight to the DOM (never through React state — re-rendering
  // 17 chart cards per pointer move is what made the first version
  // janky), moves are batched per animation frame, and siblings
  // glide to their new slots with a FLIP transition instead of
  // snapping. While dragging, a non-passive touchmove listener
  // stops iOS from scrolling the page out from under the drag.
  function gripDown(e, symbol) {
    if (busy || !items || dragRef.current) return
    e.preventDefault()
    // Dragging reorders within the card's sector group; the saved
    // order is the groups flattened back together.
    const dragged = items.find((i) => i.ticker === symbol)
    const groupItems = items.filter((i) => sectorOf(i) === sectorOf(dragged))
    const rects = groupItems.map((i) => {
      const el = cardEls.current.get(i.ticker)
      const r = el ? el.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 }
      return { ticker: i.ticker, left: r.left, top: r.top, width: r.width, height: r.height,
               cx: r.left + r.width / 2, cy: r.top + r.height / 2 }
    })
    const startIndex = groupItems.findIndex((i) => i.ticker === symbol)
    const d = {
      ticker: symbol, pointerId: e.pointerId, sector: sectorOf(dragged),
      startX: e.clientX, startY: e.clientY, lastX: e.clientX, lastY: e.clientY,
      startIndex, rects, shiftX: 0, shiftY: 0, moved: false, raf: 0,
    }
    dragRef.current = d
    const onMove = (ev) => {
      if (ev.pointerId !== d.pointerId) return
      d.lastX = ev.clientX
      d.lastY = ev.clientY
      if (!d.raf) d.raf = requestAnimationFrame(() => { d.raf = 0; applyDrag(d) })
    }
    const onUp = (ev) => {
      if (ev.pointerId !== d.pointerId) return
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      document.removeEventListener('touchmove', blockScroll, { passive: false })
      finishDrag(d)
    }
    const blockScroll = (ev) => { ev.preventDefault() }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
    document.addEventListener('touchmove', blockScroll, { passive: false })
    setDragTicker(symbol)
  }

  function dragTarget(d) {
    // Insertion index for the dragged card's center, in reading
    // order over the rects captured at drag start.
    const r0 = d.rects[d.startIndex]
    const cx = r0.cx + (d.lastX - d.startX)
    const cy = r0.cy + (d.lastY - d.startY)
    const others = d.rects.filter((r) => r.ticker !== d.ticker)
    let idx = others.length
    for (let i = 0; i < others.length; i++) {
      const r = others[i]
      const rowBand = Math.max(r.height, r0.height) / 2
      const before = cy < r.cy - rowBand || (Math.abs(cy - r.cy) <= rowBand && cx < r.cx)
      if (before) { idx = i; break }
    }
    return idx
  }

  function paintDrag(d) {
    const el = cardEls.current.get(d.ticker)
    if (el) {
      el.style.transform =
        `translate3d(${(d.lastX - d.startX) - d.shiftX}px, ${(d.lastY - d.startY) - d.shiftY}px, 0)`
    }
  }

  function applyDrag(d) {
    const target = dragTarget(d)
    setItems((prev) => {
      if (!prev) return prev
      const group = prev.filter((i) => sectorOf(i) === d.sector)
      const from = group.findIndex((i) => i.ticker === d.ticker)
      if (from === -1 || from === target) return prev
      // FLIP: remember where every sibling sits before the reorder.
      flipRef.current = new Map([...cardEls.current].map(([t, el]) => {
        const r = el.getBoundingClientRect()
        return [t, { left: r.left, top: r.top }]
      }))
      const nextGroup = [...group]
      const [moved] = nextGroup.splice(from, 1)
      nextGroup.splice(target, 0, moved)
      const slotFrom = d.rects[d.startIndex]
      const slotTo = d.rects[target]
      d.shiftX = slotTo.left - slotFrom.left
      d.shiftY = slotTo.top - slotFrom.top
      d.moved = true
      return sectorGroups(prev).flatMap((g) =>
        g.sector === d.sector ? nextGroup : g.items)
    })
    paintDrag(d)
  }

  // FLIP play: after a reorder renders, slide each sibling from its
  // old slot to its new one.
  useLayoutEffect(() => {
    const before = flipRef.current
    if (!before) return
    flipRef.current = null
    const d = dragRef.current
    for (const [t, el] of cardEls.current) {
      if (d && t === d.ticker) continue
      const old = before.get(t)
      if (!old) continue
      const r = el.getBoundingClientRect()
      const dx = old.left - r.left
      const dy = old.top - r.top
      if (!dx && !dy) continue
      el.style.transition = 'none'
      el.style.transform = `translate3d(${dx}px, ${dy}px, 0)`
      el.getBoundingClientRect() // reflow so the transition takes
      el.style.transition = 'transform 160ms ease'
      el.style.transform = ''
      setTimeout(() => { el.style.transition = '' }, 180)
    }
    if (d) paintDrag(d)
  }, [items])

  async function finishDrag(d) {
    if (d.raf) cancelAnimationFrame(d.raf)
    dragRef.current = null
    const el = cardEls.current.get(d.ticker)
    if (el) el.style.transform = ''
    setDragTicker(null)
    if (!d.moved) return
    setItems((prev) => {
      if (prev) saveOrder(prev.map((i) => i.ticker))
      return prev
    })
  }

  async function saveOrder(order) {
    try {
      const data = await post(REORDER_URL, { tickers: order })
      if (!data.ok) throw new Error(data.message || 'reorder failed')
    } catch (err) {
      setFormError('Could not save the new order — restored the saved order.')
      load()
    }
  }

  // Edge auto-scroll while dragging (long lists on the phone).
  useEffect(() => {
    if (!dragTicker) return undefined
    let raf = 0
    const step = () => {
      const d = dragRef.current
      if (d) {
        const vh = window.innerHeight
        if (d.lastY < 90) { window.scrollBy(0, -14); applyDrag(d) }
        else if (d.lastY > vh - 90) { window.scrollBy(0, 14); applyDrag(d) }
      }
      raf = requestAnimationFrame(step)
    }
    raf = requestAnimationFrame(step)
    return () => cancelAnimationFrame(raf)
  }, [dragTicker])

  async function load(quiet = false) {
    if (!quiet) {
      setLoading(true)
      setError('')
    }
    try {
      const res = await fetch(WATCHLIST_URL)
      const data = await res.json()
      if (!data.ok) throw new Error(data.message || 'The watchlist failed to load.')
      setItems(data.items || [])
    } catch (err) {
      if (!quiet) setError(String(err.message || err))
    } finally {
      if (!quiet) setLoading(false)
    }
  }

  // Adding a ticker kicks a full data refresh on the backend; poll
  // its status and reload the cards when it lands, so the new card's
  // price, DCF value and dividends appear without a manual
  // refresh. Also picks up a refresh already running on page load
  // (the 4:30 runs, or an add from another device).
  function stopPolling() {
    if (pollRef.current) {
      clearInterval(pollRef.current)
      pollRef.current = null
    }
  }

  function startPolling() {
    stopPolling()
    pollRef.current = setInterval(async () => {
      try {
        const res = await fetch(REFRESH_STATUS_URL)
        const data = await res.json()
        if (!data.running) {
          stopPolling()
          setRefreshing(false)
          load(true)
        }
      } catch {
        stopPolling()
        setRefreshing(false)
      }
    }, 3000)
  }

  useEffect(() => {
    load()
    fetch(REFRESH_STATUS_URL)
      .then((r) => r.json())
      .then((d) => {
        if (d.running) {
          setRefreshing(true)
          startPolling()
        }
      })
      .catch(() => {})
    return stopPolling
  }, [])

  async function post(url, body) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'text/plain;charset=utf-8' },
      body: JSON.stringify(body),
    })
    return res.json()
  }

  async function add() {
    const symbol = ticker.trim().toUpperCase()
    if (!symbol || busy) return
    setBusy(true)
    setFormError('')
    try {
      const data = await post(WATCHLIST_URL, { ticker: symbol })
      if (!data.ok) {
        setFormError(data.message || 'Could not add that ticker.')
        return
      }
      setTicker('')
      setItems((prev) => {
        const rest = (prev || []).filter((i) => i.ticker !== data.item.ticker)
        return [...rest, data.item]
      })
      if (!data.already) {
        setRefreshing(true)
        startPolling()
      }
    } catch (err) {
      setFormError('Could not reach the backend. Start it with python3 backend/server.py and refresh.')
    } finally {
      setBusy(false)
    }
  }

  async function refreshItem(symbol) {
    if (busy) return
    setBusy(true)
    setFormError('')
    try {
      const data = await post(REFRESH_URL, { ticker: symbol })
      if (!data.ok) {
        setFormError(data.message || 'The refresh failed.')
        return
      }
      setItems((prev) => (prev || []).map((i) => (i.ticker === symbol ? data.item : i)))
    } catch (err) {
      setFormError('Could not reach the backend. Start it with python3 backend/server.py and refresh.')
    } finally {
      setBusy(false)
    }
  }

  async function deleteItem(symbol) {
    if (busy) return
    setBusy(true)
    setFormError('')
    try {
      const res = await fetch(`${WATCHLIST_URL}?ticker=${encodeURIComponent(symbol)}`, { method: 'DELETE' })
      const data = await res.json()
      if (!data.ok) {
        setFormError(data.message || 'The delete failed.')
        return
      }
      setItems((prev) => (prev || []).filter((i) => i.ticker !== symbol))
    } catch (err) {
      setFormError('Could not reach the backend. Start it with python3 backend/server.py and refresh.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section>
      <details className="watchlist-reference">
        <summary>Metric reference — what each card measures</summary>
        <div className="reference-cards">
          {REFERENCE_CARDS.map((c) => (
            <article key={c.name} className="reference-card">
              <h3>{c.name}</h3>
              <p className="reference-formula"><code>{c.formula}</code></p>
              <p>{c.narrative}</p>
            </article>
          ))}
        </div>
        <p className="muted">
          These are reference definitions — the numbers on the cards come
          from SEC EDGAR, not Yahoo Finance. Watching this helps clarify
          how the ratios connect profitability, leverage, and cash flow:{' '}
          <a href={REFERENCE_VIDEO.url} target="_blank" rel="noreferrer">{REFERENCE_VIDEO.title}</a>
        </p>
      </details>
      <form
        className="watchlist-add"
        onSubmit={(e) => { e.preventDefault(); add() }}
      >
        <label htmlFor="watchlist-ticker">Add a ticker</label>
        <input
          id="watchlist-ticker"
          value={ticker}
          onChange={(e) => setTicker(e.target.value.toUpperCase())}
          placeholder="GOOGL"
          autoCapitalize="characters"
          autoComplete="off"
        />
        <button type="submit" disabled={busy || !ticker.trim()}>Add</button>
      </form>
      {formError && <p className="error">{formError}</p>}
      {refreshing && (
        <p className="muted" role="status">
          Refreshing prices, DCF values and dividends…
        </p>
      )}
      {loading && <p className="muted">Loading the watchlist…</p>}
      {error && !loading && (
        <section className="card">
          <h2>Couldn’t load the watchlist</h2>
          <p>{error}</p>
          <p>
            The backend answers <code>/api/watchlist</code> from the same
            machine that serves this page. Start it with{' '}
            <code>python3 backend/server.py</code> and refresh.
          </p>
        </section>
      )}
      {!loading && !error && items && items.length === 0 && (
        <p className="muted">No tickers on the watchlist yet — add one above.</p>
      )}
      {!loading && !error && items && items.length > 0 && (
        <>
          <p className="muted watchlist-drag-hint">Tap a sector to see its companies. Drag a card's grip to reorder within its sector — the app remembers your order.</p>
          {sectorGroups(items).map(({ sector, items: group }) => {
            const open = openSectors.has(sector)
            const below = group.filter((i) =>
              i.price != null && i.dcf != null && i.price < i.dcf).length
            return (
              <section key={sector} className="sector-group">
                <button
                  type="button"
                  className="sector-head"
                  aria-expanded={open}
                  onClick={() => setOpenSectors((prev) => {
                    const next = new Set(prev)
                    if (next.has(sector)) next.delete(sector)
                    else next.add(sector)
                    return next
                  })}
                >
                  <span className="sector-head-main">
                    <span className="sector-name">{sector}</span>
                    <span className="sector-meta">
                      {group.length} {group.length === 1 ? 'company' : 'companies'}
                      {below > 0 && ` · ${below} below DCF`}
                    </span>
                    {!open && (
                      <span className="sector-tickers">
                        {group.map((i) => i.ticker).join(' · ')}
                      </span>
                    )}
                  </span>
                  <span className="watchlist-chevron" aria-hidden="true">{open ? '▾' : '▸'}</span>
                </button>
                {open && (
                  <div className="holdings">
                    {group.map((item) => (
                      <WatchlistCard
                        key={item.ticker}
                        item={item}
                        onDelete={() => deleteItem(item.ticker)}
                        onRefresh={() => refreshItem(item.ticker)}
                        busy={busy}
                        dragging={dragTicker === item.ticker}
                        onGripDown={(e) => gripDown(e, item.ticker)}
                        cardRef={(el) => {
                          if (el) cardEls.current.set(item.ticker, el)
                          else cardEls.current.delete(item.ticker)
                        }}
                      />
                    ))}
                  </div>
                )}
              </section>
            )
          })}
        </>
      )}
      <p className="footnote">
        Source: SEC EDGAR — the fundamentals on each card are
        computed from the company’s filings at{' '}
        <code>data.sec.gov/api/xbrl/companyfacts/CIK##########.json</code>{' '}
        (each card links to that company’s own facts URL). The DCF
        value is computed by the tracker from the price feed
        (yfinance): trailing free cash flow grown at trailing revenue
        growth (clamped 0–15%, fading to 3% over 10 years), discounted
        at 10%, plus cash minus debt, per share — N/A for funds,
        financials, and non-positive free cash flow. Dividend history
        and the price-history line come from that price feed too.
      </p>
    </section>
  )
}
