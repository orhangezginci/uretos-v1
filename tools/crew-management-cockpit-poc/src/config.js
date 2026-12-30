// Den Kunden bestimmt die Anmeldung, siehe services/session.js.
export const API_BASE = (import.meta.env.VITE_API_URL || `http://${window.location.hostname}:8888/api/v1`).replace(/\/+$/, "")
