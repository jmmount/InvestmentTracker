import { useEffect, useRef, useState } from 'react'
import { API_BASE } from '../config.js'

// Consultation view: chat with Warren, the app's value-investing
// analyst (a Gemini model behind the backend), about the portfolio.
// The browser talks ONLY to the local backend (POST /api/consult); the
// backend holds the Gemini API key in its environment and calls the
// model server-side, grounding the conversation in the live portfolio
// payload. The key never reaches this code.
const CONSULT_URL = `${API_BASE}/api/consult`
const DOC_URL = `${API_BASE}/api/consult-document`
const LIST_URL = `${API_BASE}/api/consultations`
const PORTFOLIO_URL = `${API_BASE}/api/portfolio`
const WATCHLIST_URL = `${API_BASE}/api/watchlist`
const SUGGESTIONS = [
  'How concentrated is my portfolio by sector?',
  'Which holdings are below their DCF value, and what does that mean?',
  'Where is my biggest concentration risk right now?',
  'Walk me through my biggest winners and losers.',
  'What are the main risks in this portfolio?',
]

export default function Consultation() {
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [doc, setDoc] = useState(null) // { doc_id, filename, chars, condensed }
  const [attaching, setAttaching] = useState(false)
  const [saved, setSaved] = useState([]) // past consultations from the backend
  const [search, setSearch] = useState('')
  const [consultationId, setConsultationId] = useState(null)
  const [title, setTitle] = useState('')
  const [companies, setCompanies] = useState([])
  const [tickers, setTickers] = useState([]) // holdings + watchlist, for the focus picker
  const [focusTicker, setFocusTicker] = useState('')
  const logRef = useRef(null)
  const fileRef = useRef(null)

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [messages, busy])

  async function loadSaved(q) {
    try {
      const url = q ? `${LIST_URL}?q=${encodeURIComponent(q)}` : LIST_URL
      const res = await fetch(url)
      const data = await res.json()
      if (data.ok) setSaved(data.consultations)
    } catch (err) { /* list is best-effort; chat still works */ }
  }

  useEffect(() => { loadSaved() }, [])

  // Ticker picker options: holdings first, then watchlist names he
  // does not already hold. Best-effort — chat works without it.
  useEffect(() => {
    async function loadTickers() {
      const seen = new Map()
      try {
        const pf = await (await fetch(PORTFOLIO_URL)).json()
        for (const x of pf.positions || []) seen.set(x.ticker, `${x.ticker} — held`)
      } catch (err) { /* picker is optional */ }
      try {
        const wl = await (await fetch(WATCHLIST_URL)).json()
        for (const x of wl.items || []) {
          if (!seen.has(x.ticker)) seen.set(x.ticker, `${x.ticker} — watchlist`)
        }
      } catch (err) { /* picker is optional */ }
      setTickers([...seen.entries()].map(([ticker, label]) => ({ ticker, label })))
    }
    loadTickers()
  }, [])

  async function resume(id) {
    if (busy) return
    setNotice('')
    try {
      const res = await fetch(`${LIST_URL}/${id}`)
      const data = await res.json()
      if (!data.ok) { setNotice('Could not reopen that consultation.'); return }
      setMessages(data.messages)
      setConsultationId(data.id)
      setTitle(data.title)
      setCompanies(data.companies || [])
      setDoc(data.doc ? { ...data.doc, condensed: true } : null)
    } catch (err) {
      setNotice('Could not reach the backend to reopen that consultation.')
    }
  }

  function newConsultation() {
    setMessages([])
    setConsultationId(null)
    setTitle('')
    setCompanies([])
    setDoc(null)
    setNotice('')
  }

  async function rename() {
    const next = window.prompt('Consultation title', title)
    if (next == null || !next.trim() || !consultationId) return
    try {
      const res = await fetch(`${LIST_URL}/${consultationId}/title`, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain;charset=utf-8' },
        body: JSON.stringify({ title: next.trim() }),
      })
      const data = await res.json()
      if (data.ok) { setTitle(data.title); loadSaved() }
    } catch (err) { setNotice('Could not rename that consultation.') }
  }

  async function remove(id) {
    if (!window.confirm('Delete this saved consultation?')) return
    try {
      await fetch(`${LIST_URL}/${id}/delete`, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain;charset=utf-8' },
        body: '{}',
      })
      if (id === consultationId) newConsultation()
      loadSaved()
    } catch (err) { setNotice('Could not delete that consultation.') }
  }

  async function attach(file) {
    if (!file || attaching) return
    setAttaching(true)
    setNotice('')
    try {
      const form = new FormData()
      form.append('document', file)
      const res = await fetch(DOC_URL, { method: 'POST', body: form })
      const data = await res.json()
      if (data.ok) {
        setDoc(data)
      } else {
        setNotice(data.message || 'Could not attach that document.')
      }
    } catch (err) {
      setNotice('Could not reach the backend to attach the document.')
    } finally {
      setAttaching(false)
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  async function send(text) {
    const trimmed = (text || '').trim()
    if (!trimmed || busy) return
    const history = [...messages, { role: 'user', text: trimmed }]
    setMessages(history)
    setInput('')
    setNotice('')
    setBusy(true)
    try {
      // text/plain keeps this a CORS "simple request" for cross-origin
      // backends; same-origin it is just a plain POST.
      const res = await fetch(CONSULT_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'text/plain;charset=utf-8' },
        body: JSON.stringify({ action: 'consult', messages: history, doc_id: doc ? doc.doc_id : undefined, consultation_id: consultationId || undefined, focus_ticker: focusTicker || undefined }),
      })
      const data = await res.json()
      if (data.ok) {
        setMessages([...history, { role: 'model', text: data.reply }])
        if (data.consultation_id) {
          setConsultationId(data.consultation_id)
          if (data.title) setTitle(data.title)
          if (data.companies) setCompanies(data.companies)
          loadSaved()
        }
      } else if (data.error === 'not_configured') {
        setNotice(data.message || 'Consultation is not configured yet.')
        setMessages(messages)
      } else {
        setNotice(data.message || 'The model request failed. Try again.')
        setMessages(messages)
      }
    } catch (err) {
      setNotice('Could not reach the backend. Start it with python3 backend/server.py and refresh.')
      setMessages(messages)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="card">
      <h2>Warren</h2>
      <p className="hint">
        Discuss the portfolio and watchlist with Warren — he sees the same
        live numbers as the Portfolio and Watchlist views, DCF values
        included. Attach a document (8-K, 10-K, earnings release, article)
        and he will read it like a filing. Attached documents are also
        saved to the Investment Documents folder in Google Drive.
      </p>
      <div className="field">
        <input
          type="search"
          value={search}
          placeholder="Search past consultations — try oracle or ORCL"
          onChange={(e) => { setSearch(e.target.value); loadSaved(e.target.value.trim()) }}
        />
      </div>
      {saved.length > 0 && (
        <div>
          {saved.map((c) => (
            <p key={c.id} className="hint">
              <button type="button" className="chip" disabled={busy} onClick={() => resume(c.id)}>
                {c.title}
              </button>{' '}
              <button type="button" className="chip" aria-label={`Delete ${c.title}`} onClick={() => remove(c.id)}>×</button>
              {c.companies && c.companies.length > 0 && (
                <><br />{c.companies.map((co) => (
                  <span key={co.ticker} className="chip">{co.ticker}</span>
                ))}</>
              )}
              {c.snippet && <><br />{c.snippet}</>}
            </p>
          ))}
        </div>
      )}
      {search.trim() && saved.length === 0 && (
        <p className="hint">No saved consultations match “{search.trim()}”.</p>
      )}
      {consultationId && (
        <p className="hint">
          <strong>{title}</strong>{' '}
          <button type="button" className="chip" onClick={rename}>Rename</button>{' '}
          <button type="button" className="chip" onClick={newConsultation}>New consultation</button>
          {companies.length > 0 && (
            <><br />Companies: {companies.map((co) => (
              <span key={co.ticker} className="chip">{co.ticker} · {co.name}</span>
            ))}</>
          )}
        </p>
      )}
      <div className="chat-log" ref={logRef}>
        {messages.length === 0 && (
          <p className="hint">Ask a question, or start with one of these:</p>
        )}
        {messages.map((m, i) => (
          <div key={i} className={m.role === 'user' ? 'msg user' : 'msg model'}>
            {m.text.split('\n').map((line, j) => (
              <span key={j}>{line}<br /></span>
            ))}
          </div>
        ))}
        {busy && <div className="msg model muted">Thinking…</div>}
      </div>
      {messages.length === 0 && (
        <div className="chips">
          {SUGGESTIONS.map((s) => (
            <button key={s} type="button" className="chip" onClick={() => send(s)}>
              {s}
            </button>
          ))}
          {doc && (
            <button type="button" className="chip" onClick={() => send('Analyze the attached document as a financial analyst: what the company is doing, the key numbers, the risks it cites, and how it connects to my portfolio and watchlist.')}>
              Analyze this document
            </button>
          )}
        </div>
      )}
      {(messages.length > 0 || doc) && (
        <div className="chips">
          <button type="button" className="chip" disabled={busy}
            onClick={() => send('Give me the full treatment.')}>
            Give me the full treatment
          </button>
        </div>
      )}
      {notice && <p className="notice">{notice}</p>}
      {doc && (
        <p className="hint">
          Attached: {doc.filename} ({doc.chars.toLocaleString()} characters
          {doc.condensed ? ', condensed to an analyst brief' : ''})
          {doc.saved_as ? ' — saved for Drive sync' : ''}{' '}
          <button type="button" className="chip" onClick={() => setDoc(null)}>Remove</button>
        </p>
      )}
      <div className="ticker-picker">
        <label htmlFor="focus-ticker">Frame question around:</label>
        <select
          id="focus-ticker"
          value={focusTicker}
          onChange={(e) => setFocusTicker(e.target.value)}
          disabled={busy}
        >
          <option value="">Whole portfolio</option>
          {tickers.map((t) => (
            <option key={t.ticker} value={t.ticker}>{t.label}</option>
          ))}
        </select>
        {focusTicker && (
          <button type="button" className="chip" onClick={() => setFocusTicker('')}>
            {focusTicker} × clear
          </button>
        )}
      </div>
      <form
        className="chat-form"
        onSubmit={(e) => { e.preventDefault(); send(input) }}
      >
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder={focusTicker ? `Ask Warren about ${focusTicker}…` : 'Ask Warren about your portfolio…'}
          disabled={busy}
        />
        <button type="submit" className="submit" disabled={busy || !input.trim()}>
          Send
        </button>
        <button type="button" className="chip" disabled={attaching || busy} onClick={() => fileRef.current && fileRef.current.click()}>
          {attaching ? 'Attaching…' : 'Attach document'}
        </button>
        <input
          ref={fileRef}
          type="file"
          accept=".pdf,.txt,.md,.csv,.tsv,.json"
          style={{ display: 'none' }}
          onChange={(e) => attach(e.target.files && e.target.files[0])}
        />
      </form>
      <p className="hint">Educational discussion, not financial advice.</p>
    </section>
  )
}
