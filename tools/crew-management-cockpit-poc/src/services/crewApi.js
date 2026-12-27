const API_BASE = "http://localhost:8888/api/v1"
const TENANT_ID = "schwarzwald-metallwaren"
const LOV_CACHE = { roleIdByName: null, loaded: false }

export async function fetchRoleLov() {
  if (LOV_CACHE.loaded && LOV_CACHE.roleIdByName) return LOV_CACHE.roleIdByName
  const res = await fetch(`${API_BASE}/shopfloor/lov?lov_type=crew_role&lang=en`)
  if (!res.ok) throw new Error(`lov HTTP ${res.status}`)
  const data = await res.json()
  const map = {}
  ;(data.items || []).forEach((item) => {
    map[item.value] = item.id
  })
  LOV_CACHE.roleIdByName = map
  LOV_CACHE.loaded = true
  return map
}

export async function fetchCrewMembers() {
  const res = await fetch(`${API_BASE}/crew?tenant_id=${encodeURIComponent(TENANT_ID)}`)
  if (!res.ok) throw new Error(`crew list HTTP ${res.status}`)
  const data = await res.json()
  return data.members || []
}

export async function createCrewMember(payload) {
  const res = await fetch(`${API_BASE}/crew`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tenant_id: TENANT_ID, ...payload }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.error || `create crew HTTP ${res.status}`)
  }
  const data = await res.json()
  return data.member
}

export async function updateCrewMember(memberId, changes) {
  const res = await fetch(`${API_BASE}/crew/${encodeURIComponent(memberId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tenant_id: TENANT_ID, ...changes }),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.error || `update crew HTTP ${res.status}`)
  }
  const data = await res.json()
  return data.member
}

export async function deleteCrewMember(memberId) {
  const res = await fetch(`${API_BASE}/crew/${encodeURIComponent(memberId)}?tenant_id=${encodeURIComponent(TENANT_ID)}`, {
    method: "DELETE",
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.error || `delete crew HTTP ${res.status}`)
  }
  return true
}

// onConnected runs on every (re)connect: events sent in between are lost, so reload then
export function subscribeCrewEvents(onCrewEvent, onStatusChange, onConnected) {
  let eventSource = null
  let retryTimer = null

  function connectSSE() {
    if (eventSource) {
      eventSource.close()
      eventSource = null
    }

    const es = new EventSource(`${API_BASE}/shopfloor/stream?tenant_id=${encodeURIComponent(TENANT_ID)}`)
    eventSource = es

    es.addEventListener("connected", () => {
      if (onStatusChange) onStatusChange("SSE verbunden")
      if (onConnected) onConnected()
    })

    es.addEventListener("message", (event) => {
      try {
        const payload = JSON.parse(event.data)
        const data = payload.data || {}
        if (data.tenant_id && data.tenant_id !== TENANT_ID) return

        if (payload.type === "crew_event" && onCrewEvent) {
          onCrewEvent(payload)
        }
      } catch (err) {
        console.error("[Crew SSE Parse Error]", err)
      }
    })

    es.onerror = () => {
      if (onStatusChange) onStatusChange("SSE unterbrochen")
      // The browser retries lost connections itself, but gives up after an HTTP error
      if (es.readyState === EventSource.CLOSED) {
        clearTimeout(retryTimer)
        retryTimer = setTimeout(connectSSE, 3000)
      }
    }
  }

  connectSSE()

  return {
    close: () => {
      clearTimeout(retryTimer)
      if (eventSource) {
        eventSource.close()
        eventSource = null
      }
      if (onStatusChange) onStatusChange("disconnected")
    },
  }
}
