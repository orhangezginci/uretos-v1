import { useEffect, useLayoutEffect, useRef, useState } from "react"
import { flushSync } from "react-dom"
import {
  fetchCrewMembers,
  createCrewMember,
  updateCrewMember,
  deleteCrewMember,
  fetchRoleLov,
  subscribeCrewEvents,
} from "./services/crewApi"
import CockpitCanvas from "./components/CockpitCanvas"
import "./App.css"

// Text field that saves on blur or Enter; Escape discards the edit.
// onSave returns a promise. Afterwards the field shows the stored value again,
// which is the old one if saving failed. keepFocus: stay in the field after Enter.
function SavedInput({ value, onSave, keepFocus = false, ...props }) {
  const [draft, setDraft] = useState(null) // null = not being edited
  const draftRef = useRef(null)
  const savingRef = useRef(null)

  const change = (text) => {
    draftRef.current = text
    setDraft(text)
  }

  const commit = async () => {
    const text = draftRef.current
    if (text === null || text === savingRef.current) return
    if (text !== String(value)) {
      savingRef.current = text
      if (keepFocus) change(null) // empty the field at once for the next entry
      await onSave(text)
      savingRef.current = null
    }
    if (draftRef.current === text) change(null) // keep anything typed meanwhile
  }

  // Clicking another statue replaces the card before the field loses focus
  const commitRef = useRef(commit)
  commitRef.current = commit
  useEffect(() => () => { commitRef.current() }, [])

  return (
    <input
      {...props}
      value={draft ?? value}
      onChange={(e) => change(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => {
        if (e.nativeEvent.isComposing) return
        if (e.key === "Escape") change(null)
        if (e.key === "Enter" && keepFocus) commit()
        else if (e.key === "Enter" || e.key === "Escape") e.currentTarget.blur()
      }}
    />
  )
}

// Applies one live change to the member list
function applyCrewEvent(members, { event, member }) {
  if (!member) return members
  if (event === "deleted") return members.filter((x) => x.member_id !== member.member_id)
  if (event !== "created" && event !== "updated") return members
  return members.some((x) => x.member_id === member.member_id)
    ? members.map((x) => x.member_id === member.member_id ? { ...x, ...member } : x)
    : [...members, member]
}

const isComplete = (draft) => Boolean(draft?.name.trim() && draft.role_id)

export default function App({ tenantId }) {
  const [members, setMembers] = useState([])
  const membersRef = useRef(members)
  membersRef.current = members
  const skillQueueRef = useRef(Promise.resolve())
  // A new person exists only in the cockpit until name and role are set
  const [draft, setDraft] = useState(null)
  const draftRef = useRef(null)
  const draftNumberRef = useRef(0)
  const [creating, setCreating] = useState(false)
  const creatingRef = useRef(false)
  const [joined, setJoined] = useState(null) // { draftId, memberId } of the draft saved last
  const joinedRef = useRef(null)
  const [status, setStatus] = useState("Lädt…")
  const [loadError, setLoadError] = useState(null)
  const [loading, setLoading] = useState(false)
  const reloadRef = useRef(null)
  const [searchQuery, setSearchQuery] = useState("")
  const [activeQuickFilter, setActiveQuickFilter] = useState("all")
  const [layoutMode, setLayoutMode] = useState("ring")
  const [focusedId, setFocusedId] = useState("CR-4409")
  const [eventsOpen, setEventsOpen] = useState(false)
  const [eventLog, setEventLog] = useState([])
  const [eventCount, setEventCount] = useState(0)
  const [searchOpen, setSearchOpen] = useState(false)
  const [zoom, setZoom] = useState(100)
  const cameraControlsRef = useRef(null) // set by the canvas: zoomIn, zoomOut, reset
  const [roleIdByName, setRoleIdByName] = useState({})
  const [hudPos, setHudPos] = useState({ x: 0, y: 0, visible: false })
  const [hudVisible, setHudVisible] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState(null)
  const [saveError, setSaveError] = useState(null)

  // Never carry a half-confirmed delete over to another person's card
  useEffect(() => {
    setConfirmDelete(false)
    setDeleteError(null)
    setSaveError(null)
  }, [focusedId])

  // Smooth HUD entrance: hide one frame, then fade/slide in
  useEffect(() => {
    if (focusedId) {
      setHudVisible(false)
      const raf = requestAnimationFrame(() => setHudVisible(true))
      return () => cancelAnimationFrame(raf)
    } else {
      setHudVisible(false)
    }
  }, [focusedId])

  useEffect(() => {
    let cancelled = false
    let stream

    let latestLoad = 0
    let eventsWhileLoading = null // the list being loaded may be older than these
    let eventNumber = 0

    async function loadMembers() {
      const thisLoad = ++latestLoad
      eventsWhileLoading = []
      setLoading(true)
      try {
        setStatus("Verbinde…")
        const list = await fetchCrewMembers(tenantId)
        if (!cancelled && thisLoad === latestLoad) {
          setMembers(eventsWhileLoading.reduce(applyCrewEvent, list))
          setLoadError(null)
          setStatus(`${list.length} Mitglieder geladen`)
        }
      } catch (err) {
        if (!cancelled && thisLoad === latestLoad) {
          setLoadError(err.message)
          setStatus("Fehler beim Laden")
        }
      } finally {
        if (!cancelled && thisLoad === latestLoad) {
          eventsWhileLoading = null
          setLoading(false)
        }
      }
    }

    async function loadRoles() {
      try {
        const roles = await fetchRoleLov()
        if (!cancelled) setRoleIdByName(roles)
      } catch (err) {
        console.error("Role LOV load failed:", err)
      }
    }

    // Also runs on every reconnect and on "Try again"
    const loadAll = () => {
      loadMembers()
      loadRoles() // answered from the cache once loaded
    }
    reloadRef.current = loadAll
    loadAll()

    stream = subscribeCrewEvents(
      tenantId,
      (payload) => {
        const data = payload.data || {}
        if (!cancelled) {
          eventsWhileLoading?.push(data)
          setMembers((prev) => applyCrewEvent(prev, data))
          if (data.event === "deleted") setFocusedId((id) => (id === data.member?.member_id ? null : id))
          setStatus(`Crew-Event: ${data.event}`)
          const evt = {
            id: `evt-${++eventNumber}`,
            type: `crew ${data.event}`,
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
      loadAll,
    )

    return () => {
      cancelled = true
      stream.close()
    }
  }, [])

  const zones = { available: 0, station: 0, training: 0 }
  members.forEach((m) => { zones[m.zone || "available"] += 1 })

  // Members matching the quick filter and the search; the canvas dims all others
  const query = searchQuery.trim().toLowerCase()
  const roleNameById = Object.fromEntries(Object.entries(roleIdByName).map(([name, id]) => [id, name]))
  const matchingIds = new Set(members.filter((m) => {
    if (activeQuickFilter === "lvl3" && m.clearance_level < 3) return false
    if (["available", "station", "training"].includes(activeQuickFilter) && (m.zone || "available") !== activeQuickFilter) return false
    return [m.name, roleNameById[m.role_id], ...(m.skills || [])].join("\n").toLowerCase().includes(query)
  }).map((m) => m.member_id))

  // Carousel: step through the matching members only
  const carouselMembers = members.filter((x) => matchingIds.has(x.member_id))
  const carouselIndex = carouselMembers.findIndex((x) => x.member_id === focusedId)
  function stepCarousel(direction) {
    const count = carouselMembers.length
    if (!count) return
    const start = carouselIndex < 0 && direction < 0 ? 0 : carouselIndex // nobody open: first or last
    setFocusedId(carouselMembers[(start + direction + count) % count].member_id)
  }

  function changeDraft(next) {
    draftRef.current = next
    setDraft(next)
  }

  // Beams a new person in on the podium; nothing is stored yet
  function handleCreate() {
    if (!draftRef.current) {
      changeDraft({
        member_id: `draft-${++draftNumberRef.current}`,
        name: "",
        role_id: null,
        clearance_level: 1,
        skills: [],
        zone: "available",
        focus: "Onboarding",
        progress: 0,
      })
      setLayoutMode("ring")
      cameraControlsRef.current?.reset()
    }
    setFocusedId(draftRef.current.member_id)
    if (!Object.keys(roleIdByName).length) {
      fetchRoleLov().then(setRoleIdByName).catch((err) => setSaveError(`Roles not loaded: ${err.message}`))
    }
  }

  function discardDraft() {
    const id = draftRef.current.member_id
    changeDraft(null)
    setFocusedId((current) => (current === id ? null : current))
  }

  // Stores the draft once it has a name and a role; it then joins the crew
  async function createFromDraft() {
    const sent = draftRef.current
    if (creatingRef.current || !isComplete(sent)) return
    creatingRef.current = true
    setCreating(true)
    setSaveError(null)
    try {
      const { member_id: draftId, ...fields } = sent
      const member = await createCrewMember(tenantId, fields)
      const latest = draftRef.current
      const changedMeanwhile = Object.fromEntries(
        Object.keys(fields).filter((field) => latest[field] !== sent[field]).map((field) => [field, latest[field]])
      )
      joinedRef.current = { draftId, memberId: member.member_id }
      // flushSync: queued skill changes must see the new member
      flushSync(() => {
        setJoined(joinedRef.current)
        changeDraft(null)
        setMembers((prev) => applyCrewEvent(prev, { event: "created", member })) // the live event may be first
        setFocusedId((id) => (id === draftId ? member.member_id : id))
        setStatus(`Erstellt: ${member.name}`)
      })
      if (Object.keys(changedMeanwhile).length) await saveMember(member, changedMeanwhile)
    } catch (err) {
      setSaveError(`${sent.name} not created: ${err.message}`)
    } finally {
      creatingRef.current = false
      setCreating(false)
    }
  }

  // Finds a person by id; an id from before a draft was saved leads to the stored member
  function findPerson(id) {
    if (draftRef.current?.member_id === id) return draftRef.current
    const memberId = joinedRef.current?.draftId === id ? joinedRef.current.memberId : id
    return membersRef.current.find((x) => x.member_id === memberId)
  }

  // Saves the changed fields; the card keeps showing the old values until the server accepts them
  async function saveMember(person, changes) {
    const member = findPerson(person.member_id) || person
    if (member === draftRef.current) {
      changeDraft({ ...member, ...changes })
      return createFromDraft()
    }
    setSaveError(null)
    try {
      const saved = await updateCrewMember(tenantId, member.member_id, changes)
      const stored = Object.fromEntries(Object.keys(changes).map((field) => [field, saved[field]]))
      // flushSync: queued skill changes must see this result
      flushSync(() => {
        setMembers((prev) => prev.map((x) => x.member_id === member.member_id ? { ...x, ...stored } : x))
      })
    } catch (err) {
      setSaveError(`${member.name} not saved: ${err.message}`)
    }
  }

  // Skills are stored as one list, so changes run one after another, each on the latest list
  function changeSkills(memberId, change) {
    skillQueueRef.current = skillQueueRef.current.then(async () => {
      const member = findPerson(memberId)
      if (!member) return
      const skills = member.skills || []
      const next = change(skills)
      if (next !== skills) await saveMember(member, { skills: next })
    })
    return skillQueueRef.current
  }

  function addSkill(memberId, text) {
    const skill = text.trim()
    return changeSkills(memberId, (skills) => {
      const known = skills.some((s) => s.toLowerCase() === skill.toLowerCase())
      return !skill || known ? skills : [...skills, skill]
    })
  }

  function removeSkill(memberId, skill) {
    return changeSkills(memberId, (skills) => skills.includes(skill) ? skills.filter((s) => s !== skill) : skills)
  }

  async function handleDelete(member) {
    setDeleting(true)
    setDeleteError(null)
    try {
      await deleteCrewMember(tenantId, member.member_id)
      setMembers((prev) => prev.filter((x) => x.member_id !== member.member_id))
      setFocusedId((id) => (id === member.member_id ? null : id))
      setStatus(`Gelöscht: ${member.name}`)
    } catch (err) {
      setDeleteError(err.message)
    } finally {
      setDeleting(false)
    }
  }

  const isDraft = draft !== null && draft.member_id === focusedId
  const m = isDraft ? draft : members.find((x) => x.member_id === focusedId)
  // The card's fields keep their focus and typed text when the draft becomes a member
  const cardKey = joined && joined.memberId === m?.member_id ? joined.draftId : m?.member_id

  // Keep the whole card inside the window; its height changes with skills and messages
  const cardRef = useRef(null)
  useLayoutEffect(() => {
    const card = cardRef.current
    if (!card) return
    const lowest = window.innerHeight - card.offsetHeight - 12
    card.style.top = `${Math.max(0, Math.min((hudPos.y || 0) - 160, lowest))}px`
  })

  return (
    <div className="app-container">
      {/* FULL-SCREEN BABYLON CANVAS */}
      <CockpitCanvas
        crew={members}
        draft={draft}
        joined={joined}
        focusedId={focusedId}
        layoutMode={layoutMode}
        matchingIds={matchingIds}
        onStatueClick={(cid) => setFocusedId(cid)}
        onFocusedScreenPos={(pos) => setHudPos(pos)}
        onZoomChange={setZoom}
        cameraControlsRef={cameraControlsRef}
      />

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
              {members.length} Shopfloor Personas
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
          <button
            className="btn-icon"
            title="Search crew"
            aria-expanded={searchOpen}
            onClick={() => {
              if (searchOpen) setSearchQuery("") // no hidden search may keep dimming statues
              setSearchOpen(!searchOpen)
            }}
          >
            🔍
          </button>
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

      {/* BOTTOM-LEFT ZOOM & CAMERA CONTROLS */}
      <div className="camera-controls">
        <div className="zoom-group">
          <button className="zoom-btn" title="Zoom out" onClick={() => cameraControlsRef.current?.zoomOut()}>−</button>
          <span className="zoom-pct" id="zoom-pct">{zoom}%</span>
          <button className="zoom-btn" title="Zoom in" onClick={() => cameraControlsRef.current?.zoomIn()}>+</button>
        </div>
        <button className="reset-btn" title="Reset Camera" onClick={() => cameraControlsRef.current?.reset()}>Reset</button>
        <div className="carousel-nav" style={{ display: layoutMode === "carousel" ? "flex" : "none" }}>
          <button className="car-btn" title="Previous person" onClick={() => stepCarousel(-1)}>◀</button>
          <span className="car-counter" id="car-counter" style={{ whiteSpace: "nowrap" }}>
            {carouselIndex < 0 ? "–" : carouselIndex + 1} / {carouselMembers.length}
          </span>
          <button className="car-btn" title="Next person" onClick={() => stepCarousel(1)}>▶</button>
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

      {/* The crew list could not be loaded, or not be refreshed */}
      {loadError && (
        <div
          className="error-banner"
          role="alert"
          style={{ display: "flex", alignItems: "center", gap: 12, pointerEvents: "auto", background: "rgba(38, 14, 16, 0.95)" }}
        >
          <span>
            {members.length ? "Crew list may be out of date" : "Crew list could not be loaded"}: {loadError}
          </span>
          <button
            className="fc-zone-btn"
            style={{ borderColor: "#F85149", color: "#F85149", whiteSpace: "nowrap" }}
            disabled={loading}
            onClick={() => reloadRef.current()}
          >
            {loading ? "Loading…" : "Try again"}
          </button>
        </div>
      )}

      {/* Save failed after the card was closed */}
      {saveError && !m && (
        <div className="error-banner" role="alert" style={loadError ? { top: 180 } : undefined}>{saveError}</div>
      )}

      {/* FOCUSED IN-PLACE INSPECTOR CARD */}
      {m && focusedId && (
        <aside
          id="focused-card"
          ref={cardRef}
          className="focused-card flex"
          style={{
            left: Math.min(window.innerWidth - 340, Math.max(0, (hudPos.x || 0) + 20)),
            maxHeight: "100vh",
            overflowY: "auto",
            opacity: hudVisible ? 1 : 0,
            transform: hudVisible ? "translateY(0)" : "translateY(10px)",
            transition: "opacity 0.25s ease, transform 0.25s ease",
          }}
        >
          <div className="fc-head">
            <div className="fc-meta">
              <div className="fc-id-row">
                <span className="fc-dot pulse-live"></span>
                <span id="fc-id">{isDraft ? "New person" : m.member_id}</span>
                <span className="fc-focused-badge">{isDraft ? "DRAFT" : "FOCUSED"}</span>
              </div>
              <SavedInput
                key={`name-${cardKey}`}
                id="fc-name"
                type="text"
                aria-label="Name"
                placeholder="Name"
                autoFocus={isDraft}
                value={m.name || ""}
                onSave={(text) => saveMember(m, { name: text })}
              />
              <select
                id="fc-role"
                value={m.role_id ?? ""}
                onChange={(e) => saveMember(m, { role_id: Number(e.target.value) })}
              >
                <option value="" disabled>Select role…</option>
                {Object.entries(roleIdByName).map(([name, id]) => (
                  <option key={id} value={id}>{name}</option>
                ))}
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
                    if (m.zone !== z.key) saveMember(m, { zone: z.key })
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
                    if (m.clearance_level !== l) saveMember(m, { clearance_level: l })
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
                <span key={s} className="fc-skill" style={{ overflowWrap: "anywhere" }}>
                  {s}
                  <button
                    type="button"
                    aria-label={`Remove ${s}`}
                    title={`Remove ${s}`}
                    style={{ marginLeft: 4, padding: "0 3px", border: 0, background: "none", color: "inherit", font: "inherit", cursor: "pointer" }}
                    onClick={() => removeSkill(m.member_id, s)}
                  >
                    ✕
                  </button>
                </span>
              ))}
            </div>
            <SavedInput
              key={`skill-${cardKey}`}
              id="fc-skill-add"
              type="text"
              aria-label="Add skill"
              placeholder="Add skill, press Enter"
              keepFocus
              value=""
              onSave={(text) => addSkill(m.member_id, text)}
              style={{
                width: "100%", boxSizing: "border-box", padding: "4px 8px", borderRadius: 6, fontSize: 11,
                background: "rgba(8, 13, 17, 0.8)", border: "1px solid rgba(32, 50, 62, 0.6)", color: "#E6EFF4",
              }}
            />
          </div>

          {/* Current Focus */}
          <div className="fc-section">
            <div className="fc-focus-row">
              <span className="fc-label-small">Current Focus</span>
              <SavedInput
                key={`focus-${cardKey}`}
                id="fc-focus"
                type="text"
                value={m.focus || ""}
                onSave={(text) => saveMember(m, { focus: text.trim() || null })}
              />
            </div>
            <div className="fc-progress-row">
              <span className="fc-label-small">Progress</span>
              <SavedInput
                key={`progress-${cardKey}`}
                id="fc-progress"
                type="number"
                min="0"
                max="100"
                value={m.progress || 0}
                onSave={async (text) => {
                  if (text !== "") await saveMember(m, { progress: Number(text) }) // empty = keep the old value
                }}
              />
            </div>
            <div className="fc-progress-track">
              <div className="fc-progress-bar" style={{ width: `${Math.max(0, Math.min(100, m.progress || 0))}%` }} />
            </div>
            <span className="fc-focus-pct">{m.progress || 0}%</span>
          </div>

          <div className="fc-footer">
            {isDraft ? (
              <span className="fc-draft-hint">
                {creating ? "Joining the crew…" : `Name ${m.name.trim() ? "✓" : "○"} • Role ${m.role_id ? "✓" : "○"} → joins the crew`}
              </span>
            ) : (
              <>
                <span className="fc-draft-hint">Auto-persisted live</span>
                <span className="fc-saved-badge">No Save Button</span>
              </>
            )}
          </div>

          {saveError && (
            <span role="alert" style={{ fontSize: 11, color: "#F85149", overflowWrap: "anywhere" }}>{saveError}</span>
          )}

          {/* Delete with confirmation */}
          <div className="fc-section">
            {isDraft ? (
              <>
                {saveError && isComplete(m) && (
                  <button className="fc-zone-btn" disabled={creating} onClick={createFromDraft}>Try again</button>
                )}
                <button
                  className="fc-zone-btn"
                  style={{ borderColor: "rgba(248, 81, 73, 0.4)", color: "#F85149" }}
                  disabled={creating}
                  onClick={discardDraft}
                >
                  Discard draft
                </button>
              </>
            ) : confirmDelete ? (
              <>
                <span style={{ fontSize: 12, color: "#E6EFF4", overflowWrap: "anywhere" }}>Delete {m.name}?</span>
                <div style={{ display: "flex", gap: 6 }}>
                  <button
                    className="fc-zone-btn"
                    style={{ flex: 1, borderColor: "#F85149", color: "#F85149" }}
                    disabled={deleting}
                    onClick={() => handleDelete(m)}
                  >
                    {deleting ? "Deleting…" : "Delete"}
                  </button>
                  <button
                    className="fc-zone-btn"
                    style={{ flex: 1 }}
                    disabled={deleting}
                    onClick={() => {
                      setConfirmDelete(false)
                      setDeleteError(null)
                    }}
                  >
                    Cancel
                  </button>
                </div>
              </>
            ) : (
              <button
                className="fc-zone-btn"
                style={{ borderColor: "rgba(248, 81, 73, 0.4)", color: "#F85149" }}
                onClick={() => setConfirmDelete(true)}
              >
                Delete member
              </button>
            )}
            {deleteError && (
              <span role="alert" style={{ fontSize: 11, color: "#F85149" }}>Delete failed: {deleteError}</span>
            )}
          </div>
        </aside>
      )}
    </div>
  )
}
