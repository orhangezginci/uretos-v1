import { API_BASE } from '../config'

/** Es ist niemand angemeldet: abgemeldet, gesperrt, abgelaufen oder PC nicht aktiviert. */
export class NotLoggedIn extends Error {}

const listeners = new Set()
let renewing = null

/** Meldet nach jeder Prüfung, wer angemeldet ist: listener(user), oder listener(null) ohne Anmeldung. */
export function onSession(listener) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/**
 * Wer ist an diesem PC angemeldet? Erneuert dabei die Sitzung, die nach 15 Minuten abläuft.
 * → { tenant_id, user_id, name, role, must_change_password }
 * Die Cookies setzt die Shell; sie gelten nur, wenn Modul und uretOS unter demselben Rechnernamen laufen.
 */
export function renewSession() {
  renewing ??= requestSession().finally(() => { renewing = null })
  return renewing
}

async function requestSession() {
  const res = await fetch(`${API_BASE}/auth/refresh`, { method: 'POST', credentials: 'include', signal: AbortSignal.timeout(30000) })
  const user = res.ok ? (await res.json()).user : null
  if (res.status === 401 || res.status === 403 || user?.must_change_password) { // das neue Passwort verlangt die Shell
    listeners.forEach((listener) => listener(null))
    throw new NotLoggedIn('Bitte neu anmelden')
  }
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  listeners.forEach((listener) => listener(user))
  return user
}

/**
 * fetch mit Anmeldung. uretOS liefert immer die Daten des angemeldeten Kunden; tenantId ist der Kunde, den dieses
 * Fenster zeigt. Hat sich inzwischen ein anderer angemeldet, lehnt uretOS ab, statt fremde Daten zu mischen.
 */
export async function apiFetch(path, { tenantId, headers, ...options } = {}) {
  const send = () => fetch(`${API_BASE}${path}`, {
    ...options, credentials: 'include', headers: { ...headers, ...(tenantId && { 'X-Expected-Tenant': tenantId }) },
  })
  let res = await send()
  if (res.status === 401) { // z. B. nach dem Ruhezustand
    await renewSession()
    res = await send()
  }
  if (res.status === 409 && (await res.clone().json().catch(() => ({}))).error_code === 'other_customer') {
    await renewSession() // damit öffnet SessionGate das Modul für den neuen Kunden
    throw new Error('Es ist ein anderer Kunde angemeldet')
  }
  return res
}

/** Live-Daten des angemeldeten Kunden. uretOS beendet den Stream mit der Sitzung, der Browser verbindet sich dann neu. */
export function openStream() {
  return new EventSource(`${API_BASE}/shopfloor/stream`, { withCredentials: true })
}
