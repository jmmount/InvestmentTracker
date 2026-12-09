import { useEffect, useRef, useState } from 'react'
import { API_BASE } from '../config.js'

// Consultation view: chat with a Gemini model about the portfolio.
// The browser talks ONLY to the local backend (POST /api/consult); the
// backend holds the Gemini API key in its environment and calls the
// model server-side, grounding the conversation in the live portfolio
// payload. The key never reaches this code.
const CONSULT_URL = `${API_BASE}/api/consult`
const DOC_URL = `${API_BASE}/api/consult-document`
const SUGGESTIONS = [
  'How concentrated is my portfolio by sector?',
  'Which holdings are below their Graham number, and what does that mean?',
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
  const logRef = useRef(null)
  const fileRef = useRef(null)

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [messages, busy])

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
        body: JSON.stringify({ action: 'consult', messages: history, doc_id: doc ? doc.doc_id : undefined }),
      })
      const data = await res.json()
      if (data.ok) {
        setMessages([...history, { role: 'model', text: data.reply }])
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
      <h2>Consultation</h2>
      <p className="hint">
        Discuss the portfolio and watchlist with the model — it sees the same
        live numbers as the Portfolio and Watchlist views. Attach a document
        (10-K, earnings release, article) and it will analyze it as a
        financial analyst. Attached documents are also saved to the
        Investment Documents folder in Google Drive. Educational
        discussion, not financial advice.
      </p>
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
      {notice && <p className="notice">{notice}</p>}
      {doc && (
        <p className="hint">
          Attached: {doc.filename} ({doc.chars.toLocaleString()} characters
          {doc.condensed ? ', condensed to an analyst brief' : ''})
          {doc.saved_as ? ' — saved for Drive sync' : ''}{' '}
          <button type="button" className="chip" onClick={() => setDoc(null)}>Remove</button>
        </p>
      )}
      <form
        className="chat-form"
        onSubmit={(e) => { e.preventDefault(); send(input) }}
      >
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask about your portfolio…"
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
    </section>
  )
}
