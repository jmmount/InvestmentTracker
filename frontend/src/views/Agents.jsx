import { useEffect, useState } from 'react'
import { API_BASE } from '../config.js'

// Agents view: one read-only page for the finance agents — Steward
// checks, Reporter fact set (totals / movers / buy candidates, with
// the degraded warning up front), Scout findings (new first), Clerk
// proposals + decision journal entries, and recent agent_runs.
// Read-only by design: approvals/applies stay on their own flows.
// Percentages sit in fixed-width right-aligned columns; no labels
// are overlaid on bars (there are no bars here).

const money = (v) =>
  v == null ? '—' : `$${Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
const pct = (v) => (v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}%`)

async function getJson(path) {
  const res = await fetch(`${API_BASE}${path}`)
  return res.json()
}

function Section({ title, state, children }) {
  return (
    <section className="card agents-section">
      <h2>{title}</h2>
      {state.loading && <p className="muted">Loading…</p>}
      {state.error && <p className="error">{state.error}</p>}
      {!state.loading && !state.error && children}
    </section>
  )
}

export default function Agents() {
  const [steward, setSteward] = useState({ loading: true })
  const [reporter, setReporter] = useState({ loading: true })
  const [scout, setScout] = useState({ loading: true })
  const [clerk, setClerk] = useState({ loading: true })
  const [runs, setRuns] = useState({ loading: true })

  useEffect(() => {
    let live = true
    const load = (path, set, pick) =>
      getJson(path)
        .then((d) => live && set({ loading: false, data: pick(d) }))
        .catch(() => live && set({ loading: false, error: 'Could not reach the backend.' }))
    load('/api/steward', setSteward, (d) => d)
    load('/api/reporter', setReporter, (d) => d)
    load('/api/scout/findings?status=all', setScout, (d) => d.findings || [])
    load('/api/clerk/proposals', setClerk, (d) => d.proposals || [])
    load('/api/agent-runs?limit=50', setRuns, (d) => d.runs || [])
    return () => { live = false }
  }, [])

  const findings = [...(scout.data || [])].sort((a, b) => {
    const rank = (f) => (f.status === 'new' ? 0 : f.status === 'briefed' ? 1 : 2)
    return rank(a) - rank(b) || String(b.published_date).localeCompare(String(a.published_date))
  })
  const proposals = clerk.data || []
  const decisions = proposals.filter((p) => p.kind === 'decision')
  const rep = reporter.data
  const totals = rep?.totals || {}

  return (
    <>
      <Section title="Steward" state={steward}>
        {steward.data && (
          <>
            <p className={steward.data.ok ? 'notice' : 'error'}>
              {steward.data.ok ? 'All checks pass' : `Failed: ${steward.data.summary}`}
              {steward.data.checked_at ? ` — checked ${steward.data.checked_at}` : ''}
            </p>
            <div className="table-wrap">
              <table className="agents-table">
                <thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead>
                <tbody>
                  {(steward.data.checks || []).map((c) => (
                    <tr key={c.name}>
                      <td>{c.name}</td>
                      <td className={c.ok ? 'up' : 'down'}>{c.ok ? 'pass' : 'FAIL'}</td>
                      <td>{c.detail}{(c.offenders || []).length ? ` (${c.offenders.join(', ')})` : ''}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </Section>

      <Section title="Reporter" state={reporter}>
        {rep && (
          <>
            {rep.degraded && <p className="error">{rep.warning || 'Degraded: steward checks failed.'}</p>}
            <p className="hint">
              Close {rep.close_date || '—'} · total {money(totals.total_value)} (holdings{' '}
              {money(totals.holdings_value)} + cash {money(totals.cash_balance)}) · gain{' '}
              {money(totals.total_gain)} holdings-only
            </p>
            <h3>Movers (&gt;2%)</h3>
            <div className="table-wrap">
              <table className="agents-table">
                <thead><tr><th>Ticker</th><th>Price</th><th className="agents-pct">Day %</th></tr></thead>
                <tbody>
                  {(rep.movers || []).map((m) => (
                    <tr key={m.ticker}>
                      <td>{m.ticker}</td><td>{money(m.price)}</td>
                      <td className={`agents-pct ${m.day_change_pct >= 0 ? 'up' : 'down'}`}>{pct(m.day_change_pct)}</td>
                    </tr>
                  ))}
                  {(rep.movers || []).length === 0 && (
                    <tr><td colSpan="3" className="muted">No movers over 2%.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
            <h3>Buy candidates (price &lt; DCF)</h3>
            <div className="table-wrap">
              <table className="agents-table">
                <thead><tr><th>Ticker</th><th>Price</th><th>DCF</th><th className="agents-pct">Gap %</th></tr></thead>
                <tbody>
                  {(rep.buy_candidates || []).map((b) => (
                    <tr key={b.ticker}>
                      <td>{b.ticker}</td><td>{money(b.price)}</td><td>{money(b.dcf)}</td>
                      <td className="agents-pct">{pct(b.gap_pct)}</td>
                    </tr>
                  ))}
                  {(rep.buy_candidates || []).length === 0 && (
                    <tr><td colSpan="4" className="muted">None below DCF.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </>
        )}
      </Section>

      <Section title="Scout findings" state={scout}>
        <div className="table-wrap">
          <table className="agents-table">
            <thead><tr><th>Status</th><th>Ticker</th><th>Finding</th><th>Date</th></tr></thead>
            <tbody>
              {findings.map((f) => (
                <tr key={f.id}>
                  <td>{f.status}</td>
                  <td>{f.ticker}</td>
                  <td>
                    {f.source_url && f.source_url.startsWith('http')
                      ? <a href={f.source_url} target="_blank" rel="noreferrer">{f.headline}</a>
                      : f.headline}
                    {f.relevance ? <div className="hint">{f.relevance}</div> : null}
                    <div className="hint">{f.kind} · next: {f.suggested_next_step}</div>
                  </td>
                  <td>{f.published_date}</td>
                </tr>
              ))}
              {findings.length === 0 && (
                <tr><td colSpan="4" className="muted">No findings yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </Section>

      <Section title="Clerk proposals & decisions" state={clerk}>
        <div className="table-wrap">
          <table className="agents-table">
            <thead><tr><th>#</th><th>Kind</th><th>Status</th><th>Summary</th><th>Created</th></tr></thead>
            <tbody>
              {proposals.map((p) => (
                <tr key={p.id}>
                  <td>{p.id}</td><td>{p.kind}</td><td>{p.status}</td>
                  <td>{p.applied_summary || p.preview?.summary || ''}</td>
                  <td>{p.created_at}</td>
                </tr>
              ))}
              {proposals.length === 0 && (
                <tr><td colSpan="5" className="muted">No proposals yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
        {decisions.length > 0 && (
          <p className="hint">
            Decision journal: {decisions.map((p) =>
              `${p.payload?.action} ${p.payload?.ticker} ${p.payload?.date} (${p.status})`).join(' · ')}
          </p>
        )}
      </Section>

      <Section title="Recent agent runs" state={runs}>
        <div className="table-wrap">
          <table className="agents-table">
            <thead><tr><th>Agent</th><th>Status</th><th>When</th><th>Ref</th></tr></thead>
            <tbody>
              {(runs.data || []).map((r) => (
                <tr key={r.id}>
                  <td>{r.agent}</td><td>{r.status}</td>
                  <td>{r.finished_at || r.started_at}</td>
                  <td>{r.input_ref || ''}</td>
                </tr>
              ))}
              {(runs.data || []).length === 0 && (
                <tr><td colSpan="4" className="muted">No agent runs recorded yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </Section>
    </>
  )
}
