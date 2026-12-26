import { useEffect, useState } from "react"
import {
  fetchCrewMembers,
  createCrewMember,
  updateCrewMember,
  deleteCrewMember,
  subscribeCrewEvents,
} from "./services/crewApi"
import CockpitCanvas from "./components/CockpitCanvas"
import "./App.css"

const TENANT_ID = "schwarzwald-metallwaren"

export default function App() {
  const [members, setMembers] = useState([])
  const [status, setStatus] = useState("Lädt…")
  const [error, setError] = useState(null)

  useEffect(() => {
    let cancelled = false
    let stream

    async function load() {
      try {
        setStatus("Verbinde…")
        const list = await fetchCrewMembers()
        if (!cancelled) {
          setMembers(list)
          setStatus(`${list.length} Mitglieder geladen`)
        }
      } catch (err) {
        if (!cancelled) {
          setError(err.message)
          setStatus("Fehler beim Laden")
        }
      }
    }

    load()

    stream = subscribeCrewEvents(
      (payload) => {
        const data = payload.data || {}
        if (!cancelled) {
          setStatus(`Crew-Event: ${payload.type}`)
          console.log("[crew event]", payload)
        }
      },
      (s) => {
        if (!cancelled) setStatus(s)
      },
    )

    return () => {
      cancelled = true
      stream.close()
    }
  }, [])

  async function handleCreate() {
    try {
      const member = await createCrewMember({
        name: "Neue Person",
        role_id: 102,
        clearance_level: 1,
        skills: [],
        zone: "available",
        focus: "Onboarding",
        progress: 0,
      })
      setMembers((prev) => [...prev, member])
      setStatus(`Erstellt: ${member.name}`)
    } catch (err) {
      setError(err.message)
    }
  }

  return (
    <div className="app-container">
      <CockpitCanvas crew={members} />
      <aside className="cockpit-hud">
        <header className="hud-bar">
          <h1>uretOS Crew Management Cockpit POC</h1>
          <div className="hud-right">
            <span className={`status-badge ${status.includes("Fehler") ? "error" : "ok"}`}>{status}</span>
            <button className="btn-add" onClick={handleCreate}>+ Mitglied</button>
          </div>
        </header>
        {error && <div className="error-banner">{error}</div>}
        <div className="crew-list">
          {members.map((m) => (
            <article key={m.member_id} className="crew-card">
              <div className="card-head">
                <span className={`chip zone-${m.zone}`}>{m.zone}</span>
                <span className="chip">L{m.clearance_level}</span>
              </div>
              <h2 className="card-name">{m.name}</h2>
              <p className="card-role">Role ID: {m.role_id}</p>
              <p className="card-skills">{m.skills?.join(", ") || "—"}</p>
              <p className="card-focus">{m.focus || "—"}</p>
              <div className="card-progress">
                <span>Progress</span>
                <div className="progress-track">
                  <div
                    className="progress-bar"
                    style={{ width: `${Math.max(0, Math.min(100, m.progress || 0))}%` }}
                  />
                </div>
                <span className="progress-value">{m.progress || 0}%</span>
              </div>
            </article>
          ))}
          {members.length === 0 && <p className="empty">Noch keine Crew-Mitglieder.</p>}
        </div>
      </aside>
    </div>
  )
}
