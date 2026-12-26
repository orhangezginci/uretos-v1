import { useEffect, useRef, useState } from "react"
import {
  fetchCrewMembers,
  createCrewMember,
  updateCrewMember,
  subscribeCrewEvents,
} from "./services/crewApi"
import CockpitCanvas from "./components/CockpitCanvas"
import "./App.css"

const TENANT_ID = "schwarzwald-metallwaren"

export default function App() {
  const [members, setMembers] = useState([])
  const [status, setStatus] = useState("Lädt…")
  const [error, setError] = useState(null)
  const [searchQuery, setSearchQuery] = useState("")
  const [activeQuickFilter, setActiveQuickFilter] = useState("all")
  const [layoutMode, setLayoutMode] = useState("ring")
  const [focusedId, setFocusedId] = useState("CR-4409")
  const [eventsOpen, setEventsOpen] = useState(false)
  const [eventLog, setEventLog] = useState([])
  const [eventCount, setEventCount] = useState(0)
  const [searchOpen, setSearchOpen] = useState(false)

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
          const evt = {
            id: `evt-${Date.now()}`,
            type: payload.type,
            subject: data.member?.name || data.machine || "crew",
            time: new Date().toLocaleTimeString([], { hour12: false }),
            data,
          }
          setEventLog((prev) => [evt, ...prev].slice(0, 30))
          setEventCount((c) => c + 1)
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

  const zones = { available: 0, station: 0, training: 0 }
  members.forEach((m) => { zones[m.zone || "available"] += 1 })

  const filtered = members.filter((m) => {
    if (activeQuickFilter === "available" && m.zone !== "available") return false
    if (activeQuickFilter === "station" && m.zone !== "station") return false
    if (activeQuickFilter === "training" && m.zone !== "training") return false
    if (activeQuickFilter === "lvl3" && m.clearance_level < 3) return false
    const q = searchQuery.trim().toLowerCase()
    if (q && !`${m.name} ${m.skills?.join(" ")}`.toLowerCase().includes(q)) return false
    return true
  })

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

  const m = members.find((x) => x.member_id === focusedId)

  return (
    <div className="app-container">
      {/* FULL-SCREEN BABYLON CANVAS */}
      <CockpitCanvas
        crew={members}
        focusedId={focusedId}
        layoutMode={layoutMode}
        activeQuickFilter={activeQuickFilter}
        searchQuery={searchQuery}
      />

      {/* PROJECTED 2D LOD TAGS LAYER */}
      <div id="lod-layer" className="lod-layer" />

      {/* TOP STATUS BAR */}
      <header className="header">
        <div className="brand">
          <div className="brand-icon">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <polygon points="12 2 22 8 22 16 12 22 2 16 2 8 12 2" />
              <path d="M12 22V12M22 8l-10 4L2 8" />
            </svg>
          </div>
          <div className="brand-text">
            <div className="brand-name">
              <span className="brand-uret">uretOS</span>
              <span className="brand-pipe">|</span>
              <span className="brand-crew">CREW FORMATION</span>
            </div>
            <span className="brand-sub" id="hdr-sub">
              {members.length} Shopfloor Personas • 3D Drag & Drop
            </span>
          </div>
        </div>

        <div className="zone-summary">
          <span className="pill pill-available">
            <span className="dot"></span> Available: <strong>{zones.available}</strong>
          </span>
          <span className="pill pill-station">
            <span className="dot"></span> On Station: <strong>{zones.station}</strong>
          </span>
          <span className="pill pill-training">
            <span className="dot"></span> Training: <strong>{zones.training}</strong>
          </span>
        </div>

        <div className="controls">
          <button className="btn-icon" title="Filter crew">🔍</button>
          <button
            className="btn-layout"
            title="Switch layout"
            onClick={() => {
              const modes = ["ring", "overlay", "zones", "unified", "carousel"]
              setLayoutMode((m) => modes[(modes.indexOf(m) + 1) % modes.length])
            }}
          >
            View: {layoutMode === "ring" ? "Ring" : layoutMode === "overlay" ? "Overlay Spike" : layoutMode === "carousel" ? "Carousel" : layoutMode === "unified" ? "KMU (1 Crew)" : "Zones"}
          </button>
          <button className="btn-add" onClick={handleCreate}>+ Draft</button>
        </div>
      </header>

      {/* SEARCH BAR */}
      <div className={`search-bar ${searchOpen ? "" : "hidden"}`}>
        <input
          id="search-input"
          type="text"
          placeholder="Search name, role, skill…"
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
        />
      </div>

      {/* QUICK FILTER SHORTCUTS */}
      <div className="filter-shortcuts">
        {[
          { key: "all", label: "All" },
          { key: "available", label: "Available" },
          { key: "station", label: "On Station" },
          { key: "training", label: "Training" },
          { key: "lvl3", label: "L3+ Clearance" },
          { key: "machine", label: "On Machine" },
        ].map((f) => {
          const isActive = activeQuickFilter === f.key
          return (
            <button
              key={f.key}
              className={`qf-btn ${isActive ? "active" : ""}`}
              onClick={() => setActiveQuickFilter(f.key)}
              data-qf={f.key}
            >
              {f.label}
            </button>
          )
        })}
      </div>

      {/* DRAG HINT BANNER */}
      <div id="drag-hint" className="drag-hint hidden">
        Drop onto a glowing Machine Bay (green = eligible, amber = restricted)
      </div>

      {/* BOTTOM-LEFT ZOOM & CAMERA CONTROLS */}
      <div className="camera-controls">
        <div className="zoom-group">
          <button className="zoom-btn">−</button>
          <span className="zoom-pct" id="zoom-pct">100%</span>
          <button className="zoom-btn">+</button>
        </div>
        <button className="reset-btn" title="Reset Camera">Reset</button>
        <div className="carousel-nav hidden">
          <button className="car-btn">◀</button>
          <span className="car-counter" id="car-counter">1 / 24</span>
          <button className="car-btn">▶</button>
        </div>
      </div>

      {/* BOTTOM-RIGHT ZONE LEGEND + EVENTS LOG TOGGLE */}
      <div className="bottom-right">
        <div className="zone-legend">
          <span className="legend-title">Zone Legend</span>
          <span className="legend-item"><span className="legend-dot avail"></span> Available</span>
          <span className="legend-item"><span className="legend-dot station"></span> On Station</span>
          <span className="legend-item"><span className="legend-dot training"></span> Training</span>
        </div>

        <button
          className="events-toggle"
          onClick={() => setEventsOpen((v) => !v)}
        >
          <span className="evt-dot pulse-live"></span>
          Events <span className="evt-count" id="evt-count">({eventLog.length})</span>
        </button>
      </div>

      {/* COLLAPSIBLE CLOUDEVENTS STREAM */}
      <div className={`events-drawer ${eventsOpen ? "" : "hidden"}`}>
        <div className="events-header">
          <span className="events-title">CloudEvents Stream</span>
          <button className="btn-close-events" onClick={() => setEventsOpen(false)}>✕</button>
        </div>
        <div className="events-list" id="events-list">
          {eventLog.map((e) => (
            <div key={e.id} className="event-entry">
              <div className="event-head">
                <span className="event-type">{e.type}</span>
                <span className="event-time">{e.time}</span>
              </div>
              <span className="event-subject">
                {e.subject} {Object.keys(e.data).length ? JSON.stringify(e.data) : ""}
              </span>
            </div>
          ))}
        </div>
      </div>

      {/* FOCUSED IN-PLACE INSPECTOR CARD */}
      {m && (
        <aside id="focused-card" className="focused-card flex">
          <div className="fc-head">
            <div className="fc-meta">
              <div className="fc-id-row">
                <span className="fc-dot pulse-live"></span>
                <span id="fc-id">{m.member_id}</span>
                <span className="fc-focused-badge">FOCUSED</span>
              </div>
              <input
                id="fc-name"
                type="text"
                defaultValue={m.name}
                onChange={(e) => {
                  setMembers((prev) => prev.map((x) => x.member_id === m.member_id ? { ...x, name: e.target.value } : x))
                }}
              />
              <select
                id="fc-role"
                defaultValue={m.role || ""}
                onChange={(e) => {
                  setMembers((prev) => prev.map((x) => x.member_id === m.member_id ? { ...x, role: e.target.value } : x))
                }}
              >
                <option value="">Select role…</option>
                <option value="Material Handler">Material Handler</option>
                <option value="Line Operator">Line Operator</option>
                <option value="Setup Technician">Setup Technician</option>
                <option value="Quality Inspector">Quality Inspector</option>
                <option value="Quality Engineer">Quality Engineer</option>
                <option value="CNC Machinist">CNC Machinist</option>
                <option value="CNC Specialist">CNC Specialist</option>
                <option value="5-Axis Lead">5-Axis Lead</option>
                <option value="Lead Mfg. Engineer">Lead Mfg. Engineer</option>
                <option value="Assembler">Assembler</option>
                <option value="Automation Tech">Automation Tech</option>
                <option value="Maintenance Tech">Maintenance Tech</option>
                <option value="OPC UA Lead">OPC UA Lead</option>
                <option value="OPC UA Trainee">OPC UA Trainee</option>
                <option value="LOTO Master">LOTO Master</option>
                <option value="Robotics Trainee">Robotics Trainee</option>
                <option value="Tooling Trainee">Tooling Trainee</option>
                <option value="Multi-Cell Float">Multi-Cell Float</option>
                <option value="Shift Relief">Shift Relief</option>
                <option value="Junior Relief">Junior Relief</option>
                <option value="QA Float">QA Float</option>
                <option value="Trainee">Trainee</option>
              </select>
            </div>
            <button className="fc-close" onClick={() => setFocusedId(null)}>✕</button>
          </div>

          {/* Zone Assignment */}
          <div className="fc-section">
            <span className="fc-label">Zone / Status</span>
            <div className="fc-zone-btns">
              {[
                { key: "available", label: "Available" },
                { key: "station", label: "On Station" },
                { key: "training", label: "Training" },
              ].map((z) => (
                <button
                  key={z.key}
                  className={`fc-zone-btn ${m.zone === z.key ? "active" : ""}`}
                  style={
                    m.zone === z.key
                      ? { borderColor: z.color ? "#000" : "", color: z.color ? "#000" : "" }
                      : {}
                  }
                  onClick={() => {
                    if (m.zone !== z.key) {
                      updateCrewMember(m.member_id, { zone: z.key }).then(() => {
                        setMembers((prev) => prev.map((x) => x.member_id === m.member_id ? { ...x, zone: z.key } : x))
                      })
                    }
                  }}
                >
                  {z.label.replace("On ", "")}
                </button>
              ))}
            </div>
          </div>

          {/* Clearance Level */}
          <div className="fc-clearance">
            <span className="fc-label">Clearance</span>
            <div className="fc-lvl-btns">
              {[1, 2, 3, 4].map((l) => (
                <button
                  key={l}
                  className={`fc-lvl-btn ${m.clearance_level === l ? "active" : ""}`}
                  onClick={() => {
                    updateCrewMember(m.member_id, { clearance_level: l }).then(() => {
                      setMembers((prev) => prev.map((x) => x.member_id === m.member_id ? { ...x, clearance_level: l } : x))
                    })
                  }}
                >
                  L{l}
                </button>
              ))}
            </div>
          </div>

          {/* Expertise Tags */}
          <div className="fc-section">
            <span className="fc-label">Expertise</span>
            <div className="fc-skills">
              {(m.skills || []).map((s) => (
                <span key={s} className="fc-skill">{s}</span>
              ))}
            </div>
          </div>

          {/* Current Focus Progress */}
          <div className="fc-section">
            <div className="fc-focus-row">
              <span className="fc-label-small">Current Focus</span>
              <span className="fc-focus-pct">{m.progress || 0}%</span>
            </div>
            <div className="fc-progress-track">
              <div className="fc-progress-bar" style={{ width: `${Math.max(0, Math.min(100, m.progress || 0))}%` }} />
            </div>
            <span className="fc-focus-label">{m.focus || ""}</span>
          </div>

          <div className="fc-footer">
            <span className="fc-draft-hint">Auto-persisted live</span>
            <span className="fc-saved-badge">No Save Button</span>
          </div>
        </aside>
      )}
    </div>
  )
}
