import React, { useEffect, useState } from 'react'
import { NotLoggedIn, onSession, renewSession } from '../services/session'

const RENEW_MS = 10 * 60 * 1000 // die Sitzung gilt 15 Minuten
const RETRY_MS = 10 * 1000

const TEXT = {
  loading: 'uretOS wird geladen …',
  'logged-out': 'Bitte melden Sie sich zuerst in uretOS an.',
  unavailable: 'uretOS ist gerade nicht erreichbar. Neuer Versuch in wenigen Sekunden …',
}

const PAGE_STYLE = {
  margin: 0, padding: 32, minHeight: '100vh', boxSizing: 'border-box',
  background: '#0d1117', color: '#e6edf3', font: '18px system-ui, sans-serif',
}

/** Zeigt das Modul nur mit Anmeldung und übergibt den Kunden: children(tenantId). */
export default function SessionGate({ children }) {
  const [state, setState] = useState({ page: 'loading' })

  useEffect(() => {
    let timer = null
    let running = false
    let stopped = false

    const check = async () => {
      if (running) return
      running = true
      clearTimeout(timer)
      let next = RETRY_MS
      try {
        await renewSession()
        next = RENEW_MS
      } catch (err) {
        if (stopped) return
        // Bei einer Störung bleibt ein geöffnetes Modul offen
        if (!(err instanceof NotLoggedIn)) setState((prev) => (prev.page === 'ready' ? prev : { page: 'unavailable' }))
      } finally {
        running = false
      }
      if (!stopped) timer = setTimeout(check, next)
    }

    // Auch wenn eine Anfrage des Moduls die Sitzung geprüft hat
    const unsubscribe = onSession((user) => {
      setState(user ? { page: 'ready', tenantId: user.tenant_id } : { page: 'logged-out' })
    })
    // Zurück aus der Shell oder dem Ruhezustand: sofort nachsehen
    const onVisible = () => { if (document.visibilityState === 'visible') check() }
    check()
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      stopped = true
      unsubscribe()
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [])

  // Meldet sich ein anderer Kunde an, beginnt das Modul ganz neu
  if (state.page === 'ready') return <React.Fragment key={state.tenantId}>{children(state.tenantId)}</React.Fragment>
  return <p role="status" style={PAGE_STYLE}>{TEXT[state.page]}</p>
}
