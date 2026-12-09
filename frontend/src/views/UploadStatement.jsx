import { useState } from 'react'
import { API_BASE } from '../config.js'

// Upload statement view: monthly Fidelity statement PDF -> lots.
//
// Upload -> the backend parses the PDF and returns a PREVIEW of
// exactly what would be written (each lot with ticker, date, shares,
// price and type, plus any rows that need review and will NOT be
// written). Nothing is written until Confirm is tapped, and only the
// checked lots go in. The PDF is also saved to the Investment
// Documents folder in Google Drive (via the backend documents folder
// and Muse's sync).
const UPLOAD_URL = `${API_BASE}/api/upload-statement`
const CONFIRM_URL = `${API_BASE}/api/upload-statement/confirm`

export default function UploadStatement() {
  const [file, setFile] = useState(null)
  const [phase, setPhase] = useState('idle') // idle | uploading | preview | confirming | done
  const [preview, setPreview] = useState(null)
  const [checked, setChecked] = useState({})
  const [salesChecked, setSalesChecked] = useState({})
  const [splitsChecked, setSplitsChecked] = useState({})
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')

  function reset() {
    setFile(null)
    setPhase('idle')
    setPreview(null)
    setChecked({})
    setSalesChecked({})
    setSplitsChecked({})
    setResult(null)
    setError('')
  }

  async function upload() {
    if (!file || phase === 'uploading') return
    setError('')
    setPhase('uploading')
    try {
      const form = new FormData()
      form.append('statement', file)
      const res = await fetch(UPLOAD_URL, { method: 'POST', body: form })
      const data = await res.json()
      if (!data.ok) {
        setError(data.message || 'The upload failed. Try again.')
        setPhase('idle')
        return
      }
      const initial = {}
      ;(data.lots || []).forEach((lot, i) => {
        initial[i] = lot.status === 'new'
      })
      const initialSales = {}
      ;(data.sales || []).forEach((sale, i) => {
        // needs_review sales are recorded (not applied) so they
        // don't re-flag on the next upload; already-imported ones
        // stay unchecked.
        initialSales[i] = sale.status === 'new' || sale.status === 'needs_review'
      })
      const initialSplits = {}
      ;(data.splits || []).forEach((sp, i) => {
        initialSplits[i] = sp.status === 'new'
      })
      setPreview(data)
      setChecked(initial)
      setSalesChecked(initialSales)
      setSplitsChecked(initialSplits)
      setPhase('preview')
    } catch (err) {
      setError('Could not reach the backend. Start it with python3 backend/server.py and refresh.')
      setPhase('idle')
    }
  }

  async function confirm() {
    if (!preview || phase === 'confirming') return
    const lots = (preview.lots || []).filter((lot, i) => checked[i])
    const sales = (preview.sales || []).filter((sale, i) => salesChecked[i])
    const splits = (preview.splits || []).filter((sp, i) => splitsChecked[i])
    const cash = preview.cash && preview.cash.balance != null ? preview.cash : null
    if (lots.length === 0 && sales.length === 0 && splits.length === 0 && !cash) {
      setError('Nothing selected to insert — check at least one new lot, sale or split.')
      return
    }
    setError('')
    setPhase('confirming')
    try {
      const res = await fetch(CONFIRM_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain;charset=utf-8' },
        body: JSON.stringify({ statement_period: preview.statement_period, lots, sales, splits, cash }),
      })
      const data = await res.json()
      if (!data.ok) {
        setError(data.message || 'The insert failed — nothing was written.')
        setPhase('preview')
        return
      }
      setResult(data)
      setPhase('done')
    } catch (err) {
      setError('Could not reach the backend — nothing was written. Try again.')
      setPhase('preview')
    }
  }

  const selected = preview ? (preview.lots || []).filter((lot, i) => checked[i]).length : 0
  const selectedSales = preview ? (preview.sales || []).filter((sale, i) => salesChecked[i]).length : 0
  const selectedSplits = preview ? (preview.splits || []).filter((sp, i) => splitsChecked[i]).length : 0
  const selectedTotal = selected + selectedSales + selectedSplits
  const reviewRows = preview ? [...(preview.unhandled || [])] : []

  return (
    <section className="card">
      <h2>Upload statement</h2>
      <p className="hint">
        Pick a monthly Fidelity statement PDF. The app shows you exactly
        what it would write to the database first — nothing is inserted
        until you confirm. The PDF is also saved to the Investment
        Documents folder in Google Drive.
      </p>

      {phase === 'idle' || phase === 'uploading' ? (
        <>
          <div className="field">
            <label htmlFor="statement-file">Fidelity statement PDF</label>
            <input
              id="statement-file"
              type="file"
              accept=".pdf,application/pdf"
              disabled={phase === 'uploading'}
              onChange={(e) => setFile(e.target.files && e.target.files[0] ? e.target.files[0] : null)}
            />
          </div>
          <p>
            <button type="button" className="submit" disabled={!file || phase === 'uploading'} onClick={upload}>
              {phase === 'uploading' ? 'Reading the statement…' : 'Upload and preview'}
            </button>
          </p>
          {error && <p className="error">{error}</p>}
        </>
      ) : null}

      {phase === 'preview' && preview && (
        <>
          <p className="notice">
            Statement {preview.statement_period} — {preview.to_insert} lot{preview.to_insert === 1 ? '' : 's'} to
            insert, {(preview.lots || []).filter((l) => l.status !== 'new').length} already in the database
            {(preview.sales || []).length > 0 ? `, ${(preview.sales || []).filter((s) => s.status === 'new').length} sale${(preview.sales || []).filter((s) => s.status === 'new').length === 1 ? '' : 's'} to record` : ''}
            {(preview.splits || []).length > 0 ? `, ${(preview.splits || []).filter((s) => s.status === 'new').length} split${(preview.splits || []).filter((s) => s.status === 'new').length === 1 ? '' : 's'} to record` : ''}.
            Check exactly what will be written, then confirm.
          </p>
          {preview.cash && preview.cash.balance != null ? (
            <p className="notice">
              Cash position in this statement: ${preview.cash.balance.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} (as of {preview.cash.as_of}) — it will be recorded when you confirm.
            </p>
          ) : (
            <p className="notice">
              No cash balance could be read from this statement{preview.cash_note ? ` (${preview.cash_note})` : ''} — the lots above are unaffected.
            </p>
          )}
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th></th><th>Ticker</th><th>Date</th><th>Shares</th><th>Price</th><th>Type</th><th>Status</th></tr>
              </thead>
              <tbody>
                {(preview.lots || []).map((lot, i) => (
                  <tr key={i}>
                    <td>
                      <input
                        type="checkbox"
                        checked={!!checked[i]}
                        disabled={lot.status !== 'new'}
                        onChange={(e) => setChecked({ ...checked, [i]: e.target.checked })}
                        aria-label={`Insert ${lot.ticker} ${lot.purchase_date}`}
                      />
                    </td>
                    <td>{lot.ticker}</td>
                    <td>{lot.purchase_date}</td>
                    <td>{lot.shares}</td>
                    <td>${lot.purchase_price}</td>
                    <td>{lot.purchase_type}</td>
                    <td>{lot.status === 'new' ? 'New' : lot.status === 'already_imported' ? 'Already imported' : 'Already in database'}</td>
                  </tr>
                ))}
                {(preview.lots || []).length === 0 && (
                  <tr><td colSpan="7" className="muted">No lots found in this statement.</td></tr>
                )}
              </tbody>
            </table>
          </div>
          {(preview.sales || []).length > 0 && (
            <>
              <h3>Sales</h3>
              <p className="hint">
                Sales are matched oldest-lot-first (FIFO). A sale that
                can't be matched is recorded for review only and does
                not change your holdings.
              </p>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th></th><th>Ticker</th><th>Date</th><th>Shares</th><th>Price</th><th>Proceeds</th><th>Cost basis</th><th>Gain</th><th>Status</th></tr>
                  </thead>
                  <tbody>
                    {(preview.sales || []).map((sale, i) => (
                      <tr key={i}>
                        <td>
                          <input
                            type="checkbox"
                            checked={!!salesChecked[i]}
                            disabled={sale.status === 'already_imported'}
                            onChange={(e) => setSalesChecked({ ...salesChecked, [i]: e.target.checked })}
                            aria-label={`Record sale ${sale.ticker} ${sale.sale_date}`}
                          />
                        </td>
                        <td>{sale.ticker}</td>
                        <td>{sale.sale_date}</td>
                        <td>{sale.shares}</td>
                        <td>${sale.sale_price}</td>
                        <td>${Number(sale.proceeds).toFixed(2)}</td>
                        <td>{sale.cost_basis != null ? `$${Number(sale.cost_basis).toFixed(2)}` : '—'}</td>
                        <td>{sale.realized_gain != null ? `${sale.realized_gain >= 0 ? '+' : '−'}$${Math.abs(Number(sale.realized_gain)).toFixed(2)}` : '—'}</td>
                        <td>{sale.status === 'new' ? 'New' : sale.status === 'already_imported' ? 'Already imported' : `Needs review${sale.reason ? ` — ${sale.reason}` : ''}`}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          {(preview.splits || []).length > 0 && (
            <>
              <h3>Stock splits</h3>
              <p className="hint">
                Splits adjust share counts at read time — your lots
                themselves are never rewritten.
              </p>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th></th><th>Ticker</th><th>Date</th><th>Split</th><th>Status</th></tr>
                  </thead>
                  <tbody>
                    {(preview.splits || []).map((sp, i) => (
                      <tr key={i}>
                        <td>
                          <input
                            type="checkbox"
                            checked={!!splitsChecked[i]}
                            disabled={sp.status !== 'new'}
                            onChange={(e) => setSplitsChecked({ ...splitsChecked, [i]: e.target.checked })}
                            aria-label={`Record split ${sp.ticker} ${sp.split_date}`}
                          />
                        </td>
                        <td>{sp.ticker}</td>
                        <td>{sp.split_date}</td>
                        <td>{sp.ratio_label}</td>
                        <td>{sp.status === 'new' ? (sp.inferred ? 'New — ratio inferred, uncheck if wrong' : 'New') : sp.status === 'already_imported' ? 'Already imported' : `Needs review${sp.reason ? ` — ${sp.reason}` : ''}`}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          {reviewRows.length > 0 && (
            <>
              <h3>Needs review — will NOT be written</h3>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Date</th><th>Row</th><th>Reason</th></tr></thead>
                  <tbody>
                    {reviewRows.map((r, i) => (
                      <tr key={i}>
                        <td>{r.date || ''}</td>
                        <td>{r.name || r.line || ''}</td>
                        <td>{r.reason || ''}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
          {error && <p className="error">{error}</p>}
          <p>
            <button type="button" className="submit" disabled={(selectedTotal === 0 && !(preview.cash && preview.cash.balance != null)) || phase === 'confirming'} onClick={confirm}>
              {phase === 'confirming' ? 'Inserting…' : selectedTotal > 0 ? `Insert ${selectedTotal} item${selectedTotal === 1 ? '' : 's'}` : 'Record cash position'}
            </button>
            {' '}
            <button type="button" onClick={reset}>Start over</button>
          </p>
        </>
      )}

      {phase === 'done' && result && (
        <>
          <p className="notice">
            Done — {result.inserted} lot{result.inserted === 1 ? '' : 's'} inserted
            {result.inserted_tickers && result.inserted_tickers.length > 0 ? ` (${result.inserted_tickers.join(', ')})` : ''}
            {result.sales_inserted && result.sales_inserted.length > 0 ? `, ${result.sales_inserted.length} sale${result.sales_inserted.length === 1 ? '' : 's'} recorded` : ''}
            {result.splits_inserted && result.splits_inserted.length > 0 ? `, ${result.splits_inserted.length} split${result.splits_inserted.length === 1 ? '' : 's'} recorded` : ''}
            {result.already_in_db > 0 ? `, ${result.already_in_db} already in the database` : ''}
            {result.already_imported > 0 ? `, ${result.already_imported} already imported` : ''}.
            A backup of the database was taken before the write.
          </p>
          {result.sales_needs_review && result.sales_needs_review.length > 0 && (
            <p className="error">
              {result.sales_needs_review.length} sale{result.sales_needs_review.length === 1 ? '' : 's'} recorded as needs review (not applied to holdings):
              {' '}{result.sales_needs_review.map((s) => `${s.ticker}${s.reason ? ` — ${s.reason}` : ''}`).join('; ')}
            </p>
          )}
          {result.cash_recorded && (
            <p className="notice">
              Cash position recorded: ${result.cash_recorded.balance.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} for {result.cash_recorded.statement_period}.
            </p>
          )}
          {result.new_ticker_warnings && result.new_ticker_warnings.length > 0 && (
            <p className="error">
              New ticker{result.new_ticker_warnings.length === 1 ? '' : 's'} with no sector yet: {result.new_ticker_warnings.join(', ')}.
            </p>
          )}
          <p>
            <button type="button" className="submit" onClick={reset}>Upload another statement</button>
          </p>
        </>
      )}
    </section>
  )
}
