import { API_BASE } from '../config'

/** Es ist niemand angemeldet: abgemeldet, gesperrt, abgelaufen oder PC nicht aktiviert. */
export class NotLoggedIn extends Error {}

/**
 * Wer ist an diesem PC angemeldet? Erneuert dabei die Sitzung, die nach 15 Minuten abläuft.
 * → { tenant_id, user_id, name, role, must_change_password }
 * Die Cookies setzt die Shell; sie gelten nur, wenn Modul und uretOS unter demselben Rechnernamen laufen.
 */
export async function renewSession() {
  const res = await fetch(`${API_BASE}/auth/refresh`, { method: 'POST', credentials: 'include', signal: AbortSignal.timeout(30000) })
  if (res.status === 401 || res.status === 403) throw new NotLoggedIn()
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  const { user } = await res.json()
  if (user.must_change_password) throw new NotLoggedIn() // das neue Passwort verlangt die Shell
  return user
}
