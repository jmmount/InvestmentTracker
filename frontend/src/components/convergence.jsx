// DCF convergence line + gap sparkline (finance agents Step 1b).
// Data: item.convergence from the backend — deterministic Python,
// never estimated in the browser. Under 20 days of DCF history the
// honest state is "collecting history"; N/A tickers render nothing
// (the DCF note already says why).
const signed = (v) => `${v >= 0 ? '+' : '−'}${Math.abs(v).toFixed(0)}%`

function GapSparkline({ series }) {
  if (!series || series.length < 2) return null
  const w = 120
  const h = 28
  const vals = series.map((s) => s.gap_pct)
  const min = Math.min(0, ...vals)
  const max = Math.max(0, ...vals)
  const span = max - min || 1
  const x = (i) => (i / (series.length - 1)) * (w - 2) + 1
  const y = (v) => h - 2 - ((v - min) / span) * (h - 4)
  const points = series.map((s, i) => `${x(i)},${y(s.gap_pct)}`).join(' ')
  return (
    <svg
      className="gap-sparkline"
      viewBox={`0 0 ${w} ${h}`}
      role="img"
      aria-label="Gap to DCF over time"
      preserveAspectRatio="none"
    >
      <line x1="0" x2={w} y1={y(0)} y2={y(0)} className="gap-zero" />
      <polyline points={points} className="gap-line" fill="none" />
      {series.map((s, i) =>
        s.dcf_revision ? (
          <line
            key={s.date}
            x1={x(i)}
            x2={x(i)}
            y1="0"
            y2={h}
            className="gap-revision"
          />
        ) : null,
      )}
    </svg>
  )
}

export function ConvergenceLine({ item }) {
  const c = item.convergence
  if (!c || c.status === 'na') return null
  if (c.status !== 'ok' || !c.primary) {
    return (
      <p className="holding-foot convergence">
        <span className="muted">
          {c.gap_pct != null && <>Gap {signed(c.gap_pct)} · </>}
          collecting DCF history ({c.days || 0} day{c.days === 1 ? '' : 's'})
        </span>
      </p>
    )
  }
  const p = c.primary
  const verb =
    p.classification === 'Converging'
      ? 'closing'
      : p.classification === 'Diverging'
        ? 'widening'
        : 'flat'
  return (
    <div className="convergence">
      <p className="holding-foot">
        <span>
          Gap {signed(c.gap_pct)} · {verb}{' '}
          {Math.abs(p.closing_pts_wk).toFixed(1)} pts/wk ({p.window}d, R²{' '}
          {p.r2.toFixed(2)})
          {p.eta_weeks != null && <> · ETA ~{Math.round(p.eta_weeks)} wks naive</>}
        </span>
      </p>
      <GapSparkline series={c.series} />
    </div>
  )
}
