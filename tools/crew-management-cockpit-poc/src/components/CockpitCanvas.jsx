import { useEffect, useRef, useCallback } from "react"
import {
  Engine,
  Scene,
  ArcRotateCamera,
  Vector3,
  Color3,
  HemisphericLight,
  DirectionalLight,
  PointLight,
  MeshBuilder,
  StandardMaterial,
  DynamicTexture,
  TransformNode,
  PointerEventTypes,
  Plane,
  Matrix,
} from "@babylonjs/core"
import { updateCrewMember } from "../services/crewApi"

const ZONES = {
  available: { key: "available", label: "Available", color: "#2F80ED", cx: -8.2, cz: 2.2, w: 9.2, d: 9.2 },
  station:   { key: "station",   label: "On Station", color: "#22C55E", cx: 0.4,  cz: -4.2, w: 12.2, d: 7.4 },
  training:  { key: "training",  label: "Training",   color: "#E59A2B", cx: 8.4,  cz: 2.2, w: 8.8, d: 9.2 },
}

const MACHINES = [
  { id: "M-HERMLE", name: "Hermle C400", label: "5-Axis Cell", minLevel: 3, reqSkill: "5-Axis", cx: -4.2, cz: -1.8, w: 3.1, d: 2.6, h: 2.2 },
  { id: "M-KUKA",   name: "Kuka KR-16",  label: "Robot Cell",  minLevel: 2, reqSkill: "Robotics", cx: 0.0, cz: 2.6, w: 2.8, d: 2.6, h: 2.0 },
  { id: "M-DMG",    name: "DMG Mori NLX", label: "Turning Cell", minLevel: 3, reqSkill: "Turning", cx: 4.2, cz: -1.8, w: 3.0, d: 2.6, h: 2.1 },
]

export default function CockpitCanvas({ crew = [], focusedId = null, layoutMode = "ring", activeQuickFilter = "all", searchQuery = "" }) {
  const canvasRef = useRef(null)
  const statuesRef = useRef(new Map())
  const machineMeshesRef = useRef(new Map())
  const draggingIdRef = useRef(null)
  const hoverZoneKeyRef = useRef(null)
  const hoverMachineIdRef = useRef(null)
  const carouselAngleRef = useRef(0)
  const targetCarouselAngleRef = useRef(0)
  const lodElsRef = useRef(new Map())

  const zonePlatesRef = useRef(new Map())

    const isEligibleForMachine = useCallback((member, machine) => {
    if (!member || !machine) return false
    if (member.clearance_level < machine.minLevel) return false
    if (member.zone === "training" && machine.minLevel >= 3) return false
    return true
  }, [])

  const matchesFilter = useCallback((m) => {
    if (activeQuickFilter === "available" && m.zone !== "available") return false
    if (activeQuickFilter === "station" && m.zone !== "station") return false
    if (activeQuickFilter === "training" && m.zone !== "training") return false
    if (activeQuickFilter === "lvl3" && m.clearance_level < 3) return false
    if (activeQuickFilter === "machine" && !MACHINES.some((mc) => mc.assignedId === m.member_id)) return false
    const q = searchQuery.trim().toLowerCase()
    if (q && !`${m.name || ""} ${(m.skills || []).join(" ")}`.toLowerCase().includes(q)) return false
    return true
  }, [activeQuickFilter, searchQuery])

  const createStatue = useCallback((member, scene) => {
    const root = new TransformNode(`ped_${member.member_id}`, scene)
    root.metadata = { crewId: member.member_id }

    const z = ZONES[member.zone || "available"]
    const zoneCol = Color3.FromHexString(z.color)

    // Plinth base
    const baseBottom = MeshBuilder.CreateCylinder(
      `pb_${member.member_id}`,
      { diameterTop: 1.48, diameterBottom: 1.66, height: 0.2, tessellation: 32 },
      scene
    )
    baseBottom.position.y = 0.1
    baseBottom.parent = root
    baseBottom.isPickable = true

    const plinthMat = new StandardMaterial(`pm_${member.member_id}`, scene)
    plinthMat.diffuseColor = new Color3(0.07, 0.11, 0.14)
    baseBottom.material = plinthMat

    const baseTop = MeshBuilder.CreateCylinder(
      `pt_${member.member_id}`,
      { diameterTop: 1.18, diameterBottom: 1.32, height: 0.22, tessellation: 32 },
      scene
    )
    baseTop.position.y = 0.31
    baseTop.parent = root
    baseTop.isPickable = true
    baseTop.material = plinthMat

    // Status ring
    const ring = MeshBuilder.CreateTorus(
      `pr_${member.member_id}`,
      { diameter: 1.46, thickness: 0.06, tessellation: 36 },
      scene
    )
    ring.position.y = 0.21
    ring.parent = root
    ring.isPickable = true
    const ringMat = new StandardMaterial(`prm_${member.member_id}`, scene)
    ringMat.emissiveColor = zoneCol
    ring.material = ringMat

    // Statue body
    const statueMat = new StandardMaterial(`sm_${member.member_id}`, scene)
    statueMat.diffuseColor = new Color3(0.21, 0.29, 0.34)
    statueMat.specularColor = new Color3(0.45, 0.58, 0.68)

    const leftLeg = MeshBuilder.CreateCylinder(
      `ll_${member.member_id}`,
      { diameterTop: 0.16, diameterBottom: 0.12, height: 0.62, tessellation: 12 },
      scene
    )
    leftLeg.position.set(-0.12, 0.72, 0)
    leftLeg.parent = root
    leftLeg.isPickable = true
    leftLeg.material = statueMat

    const rightLeg = MeshBuilder.CreateCylinder(
      `rl_${member.member_id}`,
      { diameterTop: 0.16, diameterBottom: 0.12, height: 0.62, tessellation: 12 },
      scene
    )
    rightLeg.position.set(0.12, 0.72, 0)
    rightLeg.parent = root
    rightLeg.isPickable = true
    rightLeg.material = statueMat

    const pelvis = MeshBuilder.CreateBox(
      `pv_${member.member_id}`,
      { width: 0.38, height: 0.16, depth: 0.22 },
      scene
    )
    pelvis.position.set(0, 1.06, 0)
    pelvis.parent = root
    pelvis.isPickable = true
    pelvis.material = statueMat

    const torso = MeshBuilder.CreateCylinder(
      `tr_${member.member_id}`,
      { diameterTop: 0.56, diameterBottom: 0.36, height: 0.54, tessellation: 14 },
      scene
    )
    torso.scaling.z = 0.58
    torso.position.set(0, 1.38, 0)
    torso.parent = root
    torso.isPickable = true
    torso.material = statueMat

    const head = MeshBuilder.CreateSphere(
      `hd_${member.member_id}`,
      { diameterX: 0.26, diameterY: 0.32, diameterZ: 0.28, segments: 14 },
      scene
    )
    head.position.set(0, 1.94, 0)
    head.parent = root
    head.isPickable = true
    head.material = statueMat

    // Drop beam under statue
    const dropBeam = MeshBuilder.CreateCylinder(
      `db_${member.member_id}`,
      { diameterTop: 0.9, diameterBottom: 0.16, height: 3.6, tessellation: 18, openEnded: true },
      scene
    )
    dropBeam.position.y = -1.8
    dropBeam.parent = root
    const dropBeamMat = new StandardMaterial(`dbm_${member.member_id}`, scene)
    dropBeamMat.emissiveColor = zoneCol
    dropBeamMat.alpha = 0.0
    dropBeamMat.backFaceCulling = false
    dropBeam.material = dropBeamMat
    dropBeam.isPickable = false

    return { root, ringMat, dropBeamMat, zoneCol }
  }, [])

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return

    const engine = new Engine(canvas, true, { preserveDrawingBuffer: true, stencil: true })
    const scene = new Scene(engine)
    scene.clearColor = Color3.FromHexString("#080D11FF")

    // Camera
    const camera = new ArcRotateCamera(
      "cam",
      Math.PI / 2,
      Math.PI / 3.1,
      26,
      new Vector3(0, 0.8, 0),
      scene
    )
    camera.lowerRadiusLimit = 9
    camera.upperRadiusLimit = 44
    camera.lowerBetaLimit = 0.35
    camera.upperBetaLimit = Math.PI / 2.12
    camera.panningSensibility = 380
    camera.inertia = 0.86
    camera.attachControl(canvas, true)

    const setCameraForMode = (mode) => {
      if (mode === "carousel") {
        camera.beta = Math.PI / 2.28
        camera.radius = 23.5
      } else if (mode === "overlay") {
        camera.beta = Math.PI / 3.1
        camera.radius = 28
      } else if (mode === "ring") {
        camera.beta = Math.PI / 3.1
        camera.radius = 26
      } else if (mode === "unified") {
        camera.beta = Math.PI / 3.1
        camera.radius = 26
      } else {
        // zones
        camera.beta = Math.PI / 3.1
        camera.radius = 26
      }
    }

    setCameraForMode(layoutMode)

    // Lighting
    const hemi = new HemisphericLight("hemi", new Vector3(0, 1, 0), scene)
    hemi.intensity = 0.72
    hemi.groundColor = new Color3(0.03, 0.06, 0.09)

    const keyLight = new DirectionalLight(
      "keyLight",
      new Vector3(-0.35, -1, -0.45),
      scene
    )
    keyLight.intensity = 1.05
    keyLight.diffuse = new Color3(0.85, 0.94, 1.0)

    const rimLight = new PointLight("rimLight", new Vector3(0, 7, 10), scene)
    rimLight.intensity = 1.4
    rimLight.diffuse = Color3.FromHexString("#18C4D8")

    // Ground with grid texture
    const ground = MeshBuilder.CreateGround("ground", { width: 64, height: 64 }, scene)
    const dynamicTex = new DynamicTexture("groundTex", 1024, scene, true)
    const gCtx = dynamicTex.getContext()
    gCtx.fillStyle = "#080D11"
    gCtx.fillRect(0, 0, 1024, 1024)
    gCtx.strokeStyle = "rgba(32, 50, 62, 0.42)"
    gCtx.lineWidth = 1
    for (let i = 0; i <= 1024; i += 32) {
      gCtx.beginPath()
      gCtx.moveTo(i, 0)
      gCtx.lineTo(i, 1024)
      gCtx.stroke()
      gCtx.beginPath()
      gCtx.moveTo(0, i)
      gCtx.lineTo(1024, i)
      gCtx.stroke()
    }
    dynamicTex.update()
    const groundMat = new StandardMaterial("groundMat", scene)
    groundMat.diffuseTexture = dynamicTex
    groundMat.emissiveTexture = dynamicTex
    groundMat.emissiveColor = new Color3(0.28, 0.34, 0.38)
    groundMat.specularColor = new Color3(0.05, 0.08, 0.1)
    ground.material = groundMat

    // Ground plane for raycasting
    const groundPlane = Plane.FromPositionAndNormal(Vector3.Zero(), Vector3.Up())
    const getGroundPoint = () => {
      const ray = scene.createPickingRay(scene.pointerX, scene.pointerY, Matrix.Identity(), camera)
      const dist = ray.intersectsPlane(groundPlane)
      return dist == null ? null : ray.origin.add(ray.direction.scale(dist))
    }

    // LOD tag DOM layer
    const lodLayer = document.getElementById("lod-layer")
    const ensureLodEl = (m) => {
      if (lodElsRef.current.has(m.member_id)) return lodElsRef.current.get(m.member_id)
      const el = document.createElement("div")
      el.className = "lod-tag"
      el.style.position = "fixed"
      el.style.transform = "translate(-50%, -100%)"
      el.style.pointerEvents = "auto"
      el.style.cursor = "pointer"
      el.style.transition = "opacity 150ms ease, border-color 150ms ease, transform 150ms ease"
      el.style.backdropFilter = "blur(8px)"
      el.style.WebkitBackdropFilter = "blur(8px)"
      el.addEventListener("click", (e) => {
        e.stopPropagation()
        // Focus handled by parent via click on statue; here just bring to front
      })
      lodLayer.appendChild(el)
      lodElsRef.current.set(m.member_id, el)
      return el
    }

    const updateLodTags = () => {
      const showDetail = camera.radius < 29
      const rw = engine.getRenderWidth()
      const rh = engine.getRenderHeight()
      const vp = camera.viewport.toGlobal(rw, rh)

      crew.forEach((m) => {
        const obj = statuesRef.current.get(m.member_id)
        if (!obj) return
        const el = ensureLodEl(m)
        const worldPos = obj.root.position.clone()
        worldPos.y += 2.32
        const proj = Vector3.Project(worldPos, Matrix.Identity(), scene.getTransformMatrix(), vp)

        if (proj.z < 0 || proj.z > 1) {
          el.style.opacity = "0"
          el.style.pointerEvents = "none"
          return
        }

        // Read zone color from material
        const zone = ZONES[m.zone || "available"]
        const dotCol = zone.color
        const isFocused = m.member_id === focusedId
        const filterMatch = matchesFilter(m)

        el.style.left = `${(proj.x / rw) * window.innerWidth}px`
        el.style.top = `${(proj.y / rh) * window.innerHeight}px`
        el.style.opacity = isFocused ? "1" : filterMatch ? "0.88" : "0.14"
        el.style.pointerEvents = filterMatch || isFocused ? "auto" : "none"
        el.style.zIndex = isFocused ? "22" : filterMatch ? "12" : "8"
        el.style.borderColor = isFocused ? "#18C4D8" : "#20323E"

        el.innerHTML = showDetail
          ? `<div style="display:flex;align-items:center;gap:6px;font-family:'Space Grotesk',sans-serif;font-weight:600;color:#E6EFF4;font-size:11px;white-space:nowrap">
               <span style="display:inline-block;width:6px;height:6px;border-radius:50%;background:${dotCol};flex-shrink:0"></span>${m.name}
             </div>
             <div style="font-family:'Space Grotesk',sans-serif;font-size:9px;color:rgba(140,163,178,0.8);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:110px">${m.role || ""}</div>`
          : `<div style="display:flex;align-items:center;gap:4px;font-family:'Space Grotesk',sans-serif;font-weight:600;color:#E6EFF4;font-size:11px;white-space:nowrap">
               <span style="display:inline-block;width:6px;height:6px;border-radius:50%;background:${dotCol};flex-shrink:0"></span>${(m.name || "").split(" ").pop() || ""}
             </div>`
      })

      // Remove tags for crew no longer present
      const currentIds = new Set(crew.map((m) => m.member_id))
      lodElsRef.current.forEach((el, id) => {
        if (!currentIds.has(id)) {
          el.remove()
          lodElsRef.current.delete(id)
        }
      })
    }

    // Zone plates
    Object.values(ZONES).forEach((z) => {
      const plate = MeshBuilder.CreateBox(`zone_${z.key}`, { width: z.w, height: 0.06, depth: z.d }, scene)
      plate.position.set(z.cx, 0.03, z.cz)
      plate.isPickable = false
      const col = Color3.FromHexString(z.color)
      const mat = new StandardMaterial(`zmat_${z.key}`, scene)
      mat.diffuseColor = col.scale(0.22)
      mat.emissiveColor = col.scale(0.18)
      mat.alpha = 0.55
      plate.material = mat
      zonePlatesRef.current.set(z.key, { plate, mat, col })
    })

    // Machine bays
    MACHINES.forEach((mc) => {
      const base = MeshBuilder.CreateBox(`mc_base_${mc.id}`, { width: mc.w, height: 0.14, depth: mc.d }, scene)
      base.position.set(mc.cx, 0.07, mc.cz)
      const baseMat = new StandardMaterial(`mc_bmat_${mc.id}`, scene)
      baseMat.diffuseColor = new Color3(0.06, 0.10, 0.13)
      baseMat.emissiveColor = Color3.FromHexString("#18C4D8").scale(0.18)
      base.material = baseMat

      const body = MeshBuilder.CreateBox(`mc_body_${mc.id}`, { width: mc.w * 0.72, height: mc.h, depth: mc.d * 0.62 }, scene)
      body.position.set(mc.cx, mc.h / 2 + 0.14, mc.cz - 0.18)
      const bodyMat = new StandardMaterial(`mc_mat_${mc.id}`, scene)
      bodyMat.diffuseColor = new Color3(0.11, 0.16, 0.20)
      bodyMat.specularColor = new Color3(0.35, 0.48, 0.55)
      body.material = bodyMat

      const frame = MeshBuilder.CreateTorus(`mc_ring_${mc.id}`, { diameter: Math.max(mc.w, mc.d) * 1.15, thickness: 0.09, tessellation: 48 }, scene)
      frame.position.set(mc.cx, 0.15, mc.cz)
      const frameMat = new StandardMaterial(`mc_rmat_${mc.id}`, scene)
      frameMat.emissiveColor = Color3.FromHexString("#18C4D8").scale(0.45)
      frame.material = frameMat

      machineMeshesRef.current.set(mc.id, { base, baseMat, body, frame, frameMat, mc })
    })

    // Detect zone at ground point
    const detectZoneAt = (pt) => {
      for (const z of Object.values(ZONES)) {
        if (Math.abs(pt.x - z.cx) <= z.w / 2 && Math.abs(pt.z - z.cz) <= z.d / 2) {
          return z.key
        }
      }
      return null
    }

    // Detect machine at ground point
    const detectMachineAt = (pt) => {
      for (const mc of MACHINES) {
        if (Math.abs(pt.x - mc.cx) <= mc.w * 0.72 && Math.abs(pt.z - mc.cz) <= mc.d * 0.78) {
          return mc.id
        }
      }
      return null
    }

    // Handle zone change via API
    const handleZoneChange = async (memberId, newZone) => {
      const m = crew.find((x) => x.member_id === memberId)
      if (!m || m.zone === newZone) return
      try {
        await updateCrewMember(memberId, { zone: newZone })
        hoverZoneKeyRef.current = null
        hoverMachineIdRef.current = null
      } catch (err) {
        console.error("Zone change failed:", err)
      }
    }

    // Layout all statues
    const layoutCrew = () => {
      const counts = { available: 0, station: 0, training: 0 }
      const colsUnified = 6
      const spacingX = 2.65
      const spacingZ = 2.55
      const rowsUnified = Math.ceil(crew.length / colsUnified)
      const ringMembers = crew.filter((c) => c.member_id !== draggingIdRef.current)
      const crowdRadius = Math.max(9.8, ringMembers.length * 0.46)
      const carouselRadius = Math.max(9.8, crew.length * 0.48)

      const lucidHoverMode = layoutMode === "overlay" || layoutMode === "carousel"
      const hoverHeight = 3.9
      const timeSec = performance.now() * 0.0014
      const breath = Math.sin(timeSec * 0.9) * 0.08

      let ringIdx = 0

      crew.forEach((m) => {
        const zoneKey = m.zone || "available"
        counts[zoneKey] += 1
        let obj = statuesRef.current.get(m.member_id)
        if (!obj) {
          obj = createStatue(m, scene)
          statuesRef.current.set(m.member_id, obj)
        }

        let pos
        let rotY = 0
        let isFrontCarousel = false
        let isHovering = false

        if (m.member_id === draggingIdRef.current && (layoutMode === "ring" || layoutMode === "overlay")) {
          pos = new Vector3(0, 0.42, 0)
          rotY = Math.PI
        } else if (layoutMode === "overlay") {
          const assignedMc = MACHINES.find((mc) => mc.assignedId === m.member_id)
          if (assignedMc) {
            pos = new Vector3(assignedMc.cx, 0.16, assignedMc.cz + assignedMc.d * 0.46)
            rotY = Math.PI
          } else {
            const step = (Math.PI * 2) / Math.max(1, ringMembers.length)
            const angle = ringIdx * step
            ringIdx += 1
            const bob = Math.sin(timeSec + ringIdx * 0.6) * 0.18
            pos = new Vector3(Math.cos(angle) * crowdRadius, hoverHeight + bob, Math.sin(angle) * crowdRadius)
            rotY = -angle - Math.PI / 2
            isHovering = true
          }
        } else if (layoutMode === "ring") {
          const step = (Math.PI * 2) / Math.max(1, ringMembers.length)
          const angle = ringIdx * step
          ringIdx += 1
          pos = new Vector3(Math.cos(angle) * crowdRadius, 0, Math.sin(angle) * crowdRadius)
          rotY = -angle - Math.PI / 2
        } else if (layoutMode === "carousel") {
          const step = (Math.PI * 2) / Math.max(1, crew.length)
          const angle = ringIdx * step + carouselAngleRef.current + Math.PI / 2
          ringIdx += 1
          const bob = Math.sin(timeSec + ringIdx * 0.55) * 0.2
          pos = new Vector3(Math.cos(angle) * carouselRadius, hoverHeight + bob, Math.sin(angle) * carouselRadius)
          rotY = -angle + Math.PI / 2
          isFrontCarousel = Math.sin(angle) > 0.9
          isHovering = true
        } else if (layoutMode === "unified") {
          const r = Math.floor(ringIdx / colsUnified)
          const c = ringIdx % colsUnified
          ringIdx += 1
          const ox = -((colsUnified - 1) * spacingX) / 2
          const oz = -((rowsUnified - 1) * spacingZ) / 2
          pos = new Vector3(ox + c * spacingX, 0, oz + r * spacingZ + 0.2)
        } else {
          // zones
          const cols = zoneKey === "station" ? 5 : 3
          const sx = 2.25
          const sz = 2.35
          const idx2 = counts[zoneKey] - 1
          const r2 = Math.floor(idx2 / cols)
          const c2 = idx2 % cols
          const rowsEst = Math.max(1, Math.ceil(crew.filter((x) => x.zone === zoneKey).length / cols))
          const ox2 = -((cols - 1) * sx) / 2
          const oz2 = -((rowsEst - 1) * sz) / 2
          const z = ZONES[zoneKey]
          pos = new Vector3(z.cx + ox2 + c2 * sx, 0, z.cz + oz2 + r2 * sz)
        }

        if (m.member_id !== draggingIdRef.current) {
          obj.root.position.x += (pos.x - obj.root.position.x) * 0.22
          obj.root.position.z += (pos.z - obj.root.position.z) * 0.22
          obj.root.position.y += (pos.y - obj.root.position.y) * 0.22
        } else {
          obj.root.position.copyFrom(pos)
        }

        const targetScale = m.member_id === draggingIdRef.current ? 1.18 : 1.0
        const curScale = obj.root.scaling.x
        const nextScale = curScale + (targetScale - curScale) * 0.14
        obj.root.scaling.setAll(nextScale)
        obj.root.rotation.y = rotY

        const col = Color3.FromHexString(ZONES[zoneKey].color)
        const highlight =
          m.member_id === focusedId ||
          m.member_id === draggingIdRef.current ||
          isFrontCarousel ||
          m.member_id === draggingIdRef.current

        obj.ringMat.emissiveColor = highlight
          ? Color3.FromHexString("#18C4D8")
          : col

        const isDraftStage = m.member_id === draggingIdRef.current
        const filterMatch = matchesFilter(m)
        const isFilteredOut = !filterMatch && !highlight && m.member_id !== draggingIdRef.current
        const isLucid = (isHovering && !highlight && m.member_id !== draggingIdRef.current) || isDraftStage
        obj.root.getChildMeshes().forEach((child) => {
          if (child.name.startsWith("sm_")) {
            child.material.alpha = isDraftStage ? 0.34 : isFilteredOut ? 0.16 : isLucid ? 0.44 : isHovering ? 0.88 : 1.0
            child.material.emissiveColor = isDraftStage
              ? Color3.FromHexString("#18C4D8").scale(0.55)
              : isHovering
              ? highlight
              ? Color3.FromHexString("#18C4D8").scale(0.38)
              : col.scale(0.24)
              : new Color3(0, 0, 0)
          }
          if (child.name.startsWith("pm_")) {
            child.material.alpha = isDraftStage ? 0.28 : isFilteredOut ? 0.14 : isLucid ? 0.34 : isHovering ? 0.78 : 1.0
          }
        })
        obj.dropBeamMat.alpha = isHovering ? (highlight ? 0.24 : isFilteredOut ? 0.02 : 0.1) : 0.0
        obj.dropBeamMat.emissiveColor = highlight ? Color3.FromHexString("#18C4D8") : col
      })

      // Update zone plate highlights
      Object.values(ZONES).forEach((z) => {
        const plateObj = zonePlatesRef.current.get(z.key)
        if (!plateObj) return
        const isHover = draggingIdRef.current && hoverZoneKeyRef.current === z.key
        plateObj.mat.emissiveColor = isHover
          ? Color3.FromHexString(z.color).scale(0.55)
          : plateObj.col.scale(0.18)
        plateObj.mat.alpha = isHover ? 0.85 : layoutMode === "zones" ? 0.55 : 0.0
      })

      // Update machine highlights
      const showMachines = layoutMode === "overlay"
      machineMeshesRef.current.forEach((obj) => {
        // base/frame visibility
      })
    }

    // Wheel -> spin carousel
    const onWheel = (e) => {
      if (layoutMode !== "carousel") return
      e.preventDefault()
      targetCarouselAngleRef.current += e.deltaY * 0.0018
    }
    canvas.addEventListener("wheel", onWheel, { passive: false })

    // Pointer events
    scene.onPointerObservable.add((pi) => {
      if (pi.type === PointerEventTypes.POINTERDOWN) {
        const pick = pi.pickInfo
        if (pick && pick.hit && pick.pickedMesh && pick.pickedMesh.metadata && pick.pickedMesh.metadata.crewId) {
          const cid = pick.pickedMesh.metadata.crewId
          draggingIdRef.current = cid
          camera.detachControl(canvas)
          const obj = statuesRef.current.get(cid)
          if (obj) obj.root.position.y = 0.85
          hoverZoneKeyRef.current = null
          hoverMachineIdRef.current = null
          pi.skipOnPointerObservable = true
        }
      } else if (pi.type === PointerEventTypes.POINTERMOVE) {
        if (!draggingIdRef.current) return
        const pt = getGroundPoint()
        if (pt) {
          const obj = statuesRef.current.get(draggingIdRef.current)
          if (obj) obj.root.position.set(pt.x, 0.85, pt.z)
          const zone = detectZoneAt(pt)
          const machine = detectMachineAt(pt)
          hoverZoneKeyRef.current = zone
          hoverMachineIdRef.current = machine
        }
      } else if (pi.type === PointerEventTypes.POINTERUP) {
        if (draggingIdRef.current) {
          const m = crew.find((x) => x.member_id === draggingIdRef.current)
          if (m) {
            if (hoverMachineIdRef.current) {
              const targetMc = MACHINES.find((mc) => mc.id === hoverMachineIdRef.current)
              if (targetMc && isEligibleForMachine(m, targetMc)) {
                MACHINES.forEach((mc) => { if (mc.assignedId === m.member_id) mc.assignedId = null })
                targetMc.assignedId = m.member_id
                handleZoneChange(m.member_id, "station")
              }
            } else if (hoverZoneKeyRef.current && hoverZoneKeyRef.current !== m.zone) {
              handleZoneChange(m.member_id, hoverZoneKeyRef.current)
            }
          }
          draggingIdRef.current = null
          hoverZoneKeyRef.current = null
          hoverMachineIdRef.current = null
          camera.attachControl(canvas, true)
        }
      }
    })

    // Render loop
    engine.runRenderLoop(() => {
      if (layoutMode === "carousel") {
        if (Math.abs(targetCarouselAngleRef.current - carouselAngleRef.current) > 0.0005) {
          carouselAngleRef.current += (targetCarouselAngleRef.current - carouselAngleRef.current) * 0.1
        }
      }
      layoutCrew()
      updateLodTags()
      scene.render()
    })

    const handleResize = () => engine.resize()
    window.addEventListener("resize", handleResize)

    return () => {
      window.removeEventListener("resize", handleResize)
      engine.dispose()
    }
  }, [crew, focusedId, layoutMode, isEligibleForMachine, matchesFilter])

  return <canvas ref={canvasRef} className="render-canvas" />
}
