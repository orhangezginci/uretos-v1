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

export default function CockpitCanvas({ crew = [], focusedId = null, layoutMode = "ring", activeQuickFilter = "all", searchQuery = "", onStatueClick, onFocusedScreenPos }) {
  const canvasRef = useRef(null)
  const statuesRef = useRef(new Map())
  const draggingIdRef = useRef(null)
  const hoverZoneKeyRef = useRef(null)
  const carouselAngleRef = useRef(0)
  const targetCarouselAngleRef = useRef(0)
  const zonePlatesRef = useRef(new Map())
  const wobbleRefs = new Map()
  const pointerDownRef = useRef({ cid: null, x: 0, y: 0, t: 0 })
  const lastFocusedIdRef = useRef(null)
  const DRAG_THRESHOLD_PX = 8

  // Refs for values that change during interaction, so the effect does not rebuild
  const crewRef = useRef(crew)
  crewRef.current = crew
  const focusedIdRef = useRef(focusedId)
  focusedIdRef.current = focusedId
  const layoutModeRef = useRef(layoutMode)
  layoutModeRef.current = layoutMode
  const activeQuickFilterRef = useRef(activeQuickFilter)
  activeQuickFilterRef.current = activeQuickFilter
  const searchQueryRef = useRef(searchQuery)
  searchQueryRef.current = searchQuery
  const onStatueClickRef = useRef(onStatueClick)
  onStatueClickRef.current = onStatueClick
  const onFocusedScreenPosRef = useRef(onFocusedScreenPos)
  onFocusedScreenPosRef.current = onFocusedScreenPos

  const matchesFilter = useCallback((m) => {
    if (activeQuickFilterRef.current === "available" && m.zone !== "available") return false
    if (activeQuickFilterRef.current === "station" && m.zone !== "station") return false
    if (activeQuickFilterRef.current === "training" && m.zone !== "training") return false
    if (activeQuickFilterRef.current === "lvl3" && m.clearance_level < 3) return false
    const q = searchQueryRef.current.trim().toLowerCase()
    if (q && !`${m.name || ""} ${(m.skills || []).join(" ")}`.toLowerCase().includes(q)) return false
    return true
  }, [])

  const createStatue = useCallback((member, scene) => {
    const root = new TransformNode(`ped_${member.member_id}`, scene)
    root.metadata = { crewId: member.member_id }

    const tagMeta = (mesh) => {
      mesh.metadata = { crewId: member.member_id }
      mesh.isPickable = true
    }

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
    tagMeta(baseBottom)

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
    tagMeta(baseTop)
    baseTop.material = plinthMat

    // Status ring
    const ring = MeshBuilder.CreateTorus(
      `pr_${member.member_id}`,
      { diameter: 1.46, thickness: 0.06, tessellation: 36 },
      scene
    )
    ring.position.y = 0.21
    ring.parent = root
    tagMeta(ring)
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
    tagMeta(leftLeg)
    leftLeg.material = statueMat

    const rightLeg = MeshBuilder.CreateCylinder(
      `rl_${member.member_id}`,
      { diameterTop: 0.16, diameterBottom: 0.12, height: 0.62, tessellation: 12 },
      scene
    )
    rightLeg.position.set(0.12, 0.72, 0)
    rightLeg.parent = root
    tagMeta(rightLeg)
    rightLeg.material = statueMat

    const pelvis = MeshBuilder.CreateBox(
      `pv_${member.member_id}`,
      { width: 0.38, height: 0.16, depth: 0.22 },
      scene
    )
    pelvis.position.set(0, 1.06, 0)
    pelvis.parent = root
    tagMeta(pelvis)
    pelvis.material = statueMat

    const torso = MeshBuilder.CreateCylinder(
      `tr_${member.member_id}`,
      { diameterTop: 0.56, diameterBottom: 0.36, height: 0.54, tessellation: 14 },
      scene
    )
    torso.scaling.z = 0.58
    torso.position.set(0, 1.38, 0)
    torso.parent = root
    tagMeta(torso)
    torso.material = statueMat

    const head = MeshBuilder.CreateSphere(
      `hd_${member.member_id}`,
      { diameterX: 0.26, diameterY: 0.32, diameterZ: 0.28, segments: 14 },
      scene
    )
    head.position.set(0, 1.94, 0)
    head.parent = root
    tagMeta(head)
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
      } else {
        camera.beta = Math.PI / 3.1
        camera.radius = mode === "overlay" ? 28 : 26
      }
    }

    setCameraForMode(layoutModeRef.current)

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

    // === Central beaming podium (emitter + holo beam) ===
    const emitterGroup = new TransformNode("carouselEmitter", scene)

    const emitterBase = MeshBuilder.CreateCylinder(
      "emitterBase",
      { diameterTop: 3.4, diameterBottom: 4.4, height: 0.32, tessellation: 48 },
      scene
    )
    emitterBase.position.y = 0.16
    emitterBase.parent = emitterGroup
    const emitterBaseMat = new StandardMaterial("emitterBaseMat", scene)
    emitterBaseMat.diffuseColor = Color3.FromHexString("#0E171D")
    emitterBaseMat.specularColor = new Color3(0.25, 0.4, 0.48)
    emitterBase.material = emitterBaseMat

    const emitterRing = MeshBuilder.CreateTorus(
      "emitterRing",
      { diameter: 2.9, thickness: 0.12, tessellation: 48 },
      scene
    )
    emitterRing.position.y = 0.34
    emitterRing.parent = emitterGroup
    const emitterRingMat = new StandardMaterial("emitterRingMat", scene)
    emitterRingMat.emissiveColor = Color3.FromHexString("#18C4D8")
    emitterRing.material = emitterRingMat

    const holoBeam = MeshBuilder.CreateCylinder(
      "holoBeam",
      { diameterTop: 3.1, diameterBottom: 2.5, height: 2.8, tessellation: 32, openEnded: true },
      scene
    )
    holoBeam.position.y = 1.72
    holoBeam.parent = emitterGroup
    const holoBeamMat = new StandardMaterial("holoBeamMat", scene)
    holoBeamMat.emissiveColor = Color3.FromHexString("#18C4D8")
    holoBeamMat.alpha = 0.11
    holoBeamMat.backFaceCulling = false
    holoBeam.material = holoBeamMat

    emitterGroup.setEnabled(layoutModeRef.current === "ring" || layoutModeRef.current === "carousel")

    // === Zone plates ===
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

    // Ground plane for raycasting
    const groundPlane = Plane.FromPositionAndNormal(Vector3.Zero(), Vector3.Up())
    const getGroundPoint = () => {
      const ray = scene.createPickingRay(scene.pointerX, scene.pointerY, Matrix.Identity(), camera)
      const dist = ray.intersectsPlane(groundPlane)
      return dist == null ? null : ray.origin.add(ray.direction.scale(dist))
    }

    // Handle zone change via API
    const handleZoneChange = async (memberId, newZone) => {
      const m = crewRef.current.find((x) => x.member_id === memberId)
      if (!m || m.zone === newZone) return
      try {
        await updateCrewMember(memberId, { zone: newZone })
        hoverZoneKeyRef.current = null
      } catch (err) {
        console.error("Zone change failed:", err)
      }
    }

    // Wobble animation for a focused statue
    const startWobble = (memberId, root) => {
      if (wobbleRefs.has(memberId)) return
      const startY = root.position.y
      const cancelled = { value: false }
      const tick = () => {
        if (cancelled.value) return
        const t = performance.now() * 0.005
        root.position.y = startY + Math.sin(t * 4) * 0.12
        root.rotation.z = Math.sin(t * 3) * 0.06
        requestAnimationFrame(tick)
      }
      tick()
      wobbleRefs.set(memberId, cancelled)
    }
    const stopWobble = (memberId) => {
      const cancelled = wobbleRefs.get(memberId)
      if (cancelled) {
        cancelled.value = true
        wobbleRefs.delete(memberId)
      }
    }

    // Layout all statues
    const layoutCrew = () => {
      const counts = { available: 0, station: 0, training: 0 }
      const colsUnified = 6
      const spacingX = 2.65
      const spacingZ = 2.55
      const rowsUnified = Math.ceil(crewRef.current.length / colsUnified)
      const ringMembers = crewRef.current.filter((c) => c.member_id !== draggingIdRef.current)
      const crowdRadius = Math.max(9.8, ringMembers.length * 0.46)
      const carouselRadius = Math.max(9.8, crewRef.current.length * 0.48)

      const lucidHoverMode = layoutModeRef.current === "overlay" || layoutModeRef.current === "carousel"
      const hoverHeight = 3.9
      const timeSec = performance.now() * 0.0014
      const breath = Math.sin(timeSec * 0.9) * 0.08

      let ringIdx = 0

      crewRef.current.forEach((m) => {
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

        if (m.member_id === draggingIdRef.current && (layoutModeRef.current === "ring" || layoutModeRef.current === "overlay")) {
          pos = new Vector3(0, 0.42, 0)
          rotY = Math.PI
        } else if (layoutModeRef.current === "overlay") {
          const step = (Math.PI * 2) / Math.max(1, ringMembers.length)
          const angle = ringIdx * step
          ringIdx += 1
          const bob = Math.sin(timeSec + ringIdx * 0.6) * 0.18
          pos = new Vector3(Math.cos(angle) * crowdRadius, hoverHeight + bob, Math.sin(angle) * crowdRadius)
          rotY = -angle - Math.PI / 2
          isHovering = true
        } else if (layoutModeRef.current === "ring") {
          const step = (Math.PI * 2) / Math.max(1, ringMembers.length)
          const angle = ringIdx * step
          ringIdx += 1
          pos = new Vector3(Math.cos(angle) * crowdRadius, 0, Math.sin(angle) * crowdRadius)
          rotY = -angle - Math.PI / 2
        } else if (layoutModeRef.current === "carousel") {
          const step = (Math.PI * 2) / Math.max(1, crewRef.current.length)
          const angle = ringIdx * step + carouselAngleRef.current + Math.PI / 2
          ringIdx += 1
          const bob = Math.sin(timeSec + ringIdx * 0.55) * 0.2
          pos = new Vector3(Math.cos(angle) * carouselRadius, hoverHeight + bob, Math.sin(angle) * carouselRadius)
          rotY = -angle + Math.PI / 2
          isFrontCarousel = Math.sin(angle) > 0.9
          isHovering = true
        } else if (layoutModeRef.current === "unified") {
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
          const rowsEst = Math.max(1, Math.ceil(crewRef.current.filter((x) => x.zone === zoneKey).length / cols))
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
        const focused = m.member_id === focusedIdRef.current
        const highlight =
          focused ||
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

        // Wobble only the statue whose HUD is open; stop immediately when HUD closes
        const isWobbling = m.member_id === focusedIdRef.current && focusedIdRef.current !== null
        if (isWobbling) {
          startWobble(m.member_id, obj.root)
        } else {
          stopWobble(m.member_id)
        }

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
        plateObj.mat.alpha = isHover ? 0.85 : layoutModeRef.current === "zones" ? 0.55 : 0.0
      })

      // Podium visibility: ring + carousel only
      emitterGroup.setEnabled(layoutModeRef.current === "ring" || layoutModeRef.current === "carousel")
      if (emitterGroup.isEnabled()) {
        emitterRing.rotation.y += 0.015
        holoBeam.rotation.y -= 0.012
      }
    }

    // Wheel -> spin carousel
    const onWheel = (e) => {
      if (layoutModeRef.current !== "carousel") return
      e.preventDefault()
      targetCarouselAngleRef.current += e.deltaY * 0.0018
    }
    canvas.addEventListener("wheel", onWheel, { passive: false })

    // Pointer events for drag & drop between zones + click to focus
    scene.onPointerObservable.add((pi) => {
      if (pi.type === PointerEventTypes.POINTERDOWN) {
        const pick = pi.pickInfo
        if (pick && pick.hit && pick.pickedMesh && pick.pickedMesh.metadata && pick.pickedMesh.metadata.crewId) {
          const cid = pick.pickedMesh.metadata.crewId
          if (onStatueClickRef.current) onStatueClickRef.current(cid)
          const obj = statuesRef.current.get(cid)
          if (obj) startWobble(cid, obj.root)
          pointerDownRef.current = { cid, x: pi.event.clientX, y: pi.event.clientY, t: performance.now() }
          camera.detachControl(canvas)
          pi.skipOnPointerObservable = true
        }
      } else if (pi.type === PointerEventTypes.POINTERMOVE) {
        const pd = pointerDownRef.current
        if (!pd.cid) return
        const dx = Math.abs(pi.event.clientX - pd.x)
        const dy = Math.abs(pi.event.clientY - pd.y)
        const dt = performance.now() - pd.t
        // Only start dragging after moving past the threshold (so a pure click stays a focus click)
        if (!draggingIdRef.current && (dx > DRAG_THRESHOLD_PX || dy > DRAG_THRESHOLD_PX) && dt > 80) {
          draggingIdRef.current = pd.cid
          const obj = statuesRef.current.get(pd.cid)
          if (obj) obj.root.position.y = 0.85
          hoverZoneKeyRef.current = null
        }
        if (draggingIdRef.current) {
          const pt = getGroundPoint()
          if (pt) {
            const obj = statuesRef.current.get(draggingIdRef.current)
            if (obj) obj.root.position.set(pt.x, 0.85, pt.z)
            const zone = detectZoneAt(pt)
            hoverZoneKeyRef.current = zone
          }
        }
      } else if (pi.type === PointerEventTypes.POINTERUP) {
        if (draggingIdRef.current) {
          const m = crewRef.current.find((x) => x.member_id === draggingIdRef.current)
          if (m && hoverZoneKeyRef.current && hoverZoneKeyRef.current !== m.zone) {
            handleZoneChange(draggingIdRef.current, hoverZoneKeyRef.current)
          }
          draggingIdRef.current = null
          hoverZoneKeyRef.current = null
          camera.attachControl(canvas, true)
        }
        pointerDownRef.current = { cid: null, x: 0, y: 0, t: 0 }
      }
    })

    const detectZoneAt = (pt) => {
      for (const z of Object.values(ZONES)) {
        if (Math.abs(pt.x - z.cx) <= z.w / 2 && Math.abs(pt.z - z.cz) <= z.d / 2) {
          return z.key
        }
      }
      return null
    }

    // Render loop
    engine.runRenderLoop(() => {
      if (layoutModeRef.current === "carousel") {
        if (Math.abs(targetCarouselAngleRef.current - carouselAngleRef.current) > 0.0005) {
          carouselAngleRef.current += (targetCarouselAngleRef.current - carouselAngleRef.current) * 0.1
        }
      }
      layoutCrew()
      // Project focused statue to screen coords for HUD placement — only when focusedId changes
      // so the HUD stays fixed while the statue wobbles behind it
      const focusedIdNow = focusedIdRef.current
      if (focusedIdNow !== lastFocusedIdRef.current) {
        lastFocusedIdRef.current = focusedIdNow
        if (focusedIdNow && onFocusedScreenPosRef.current) {
          const focused = crewRef.current.find((m) => m.member_id === focusedIdNow)
          if (focused) {
            const obj = statuesRef.current.get(focused.member_id)
            if (obj) {
              const worldPos = obj.root.position.clone()
              worldPos.y += 2.6
              const rw = engine.getRenderWidth()
              const rh = engine.getRenderHeight()
              const vp = camera.viewport.toGlobal(rw, rh)
              const proj = Vector3.Project(worldPos, Matrix.Identity(), scene.getTransformMatrix(), vp)
              if (proj.z >= 0 && proj.z <= 1) {
                onFocusedScreenPos({
                  x: (proj.x / rw) * window.innerWidth,
                  y: (proj.y / rh) * window.innerHeight,
                  visible: true,
                })
              } else {
                onFocusedScreenPos({ visible: false })
              }
            } else {
              onFocusedScreenPos({ visible: false })
            }
          } else {
            onFocusedScreenPos({ visible: false })
          }
        } else {
          onFocusedScreenPos({ visible: false })
        }
      }
      scene.render()
    })

    const handleResize = () => engine.resize()
    window.addEventListener("resize", handleResize)

    return () => {
      canvas.removeEventListener("wheel", onWheel)
      window.removeEventListener("resize", handleResize)
      engine.dispose()
    }
  }, [createStatue, matchesFilter])

  return <canvas ref={canvasRef} className="render-canvas" />
}
