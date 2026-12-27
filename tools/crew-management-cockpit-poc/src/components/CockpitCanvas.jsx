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

const ZONES = {
  available: { key: "available", label: "Available", color: "#2F80ED", cx: -8.2, cz: 2.2, w: 9.2, d: 9.2 },
  station:   { key: "station",   label: "On Station", color: "#22C55E", cx: 0.4,  cz: -4.2, w: 12.2, d: 7.4 },
  training:  { key: "training",  label: "Training",   color: "#E59A2B", cx: 8.4,  cz: 2.2, w: 8.8, d: 9.2 },
}

// Default camera for all views; its distance counts as 100% zoom
const CAMERA = { alpha: Math.PI / 2, beta: Math.PI / 3.1, radius: 26, target: [0, 0.8, 0] }
const ZOOM_STEP = 3.5
const PODIUM = [0, 0.42, 0] // where a draft stands until it joins the crew
const BEAM_IN_MS = 1400
const HOLO_BEAM_ALPHA = 0.11
const HOVER_HEIGHT = 3.9 // overlay and carousel
const carouselRadiusFor = (count) => Math.max(9.8, count * 0.48)

// Draws the member's name onto the label texture, shrinking long names to fit.
function drawName(texture, name) {
  const ctx = texture.getContext()
  const { width, height } = texture.getSize()
  ctx.clearRect(0, 0, width, height)
  let size = 66
  do {
    ctx.font = `600 ${size}px sans-serif`
    size -= 2
  } while (ctx.measureText(name).width > width - 40 && size > 40)
  const boxWidth = Math.min(width, ctx.measureText(name).width + 40)
  ctx.fillStyle = "rgba(8, 13, 17, 0.82)"
  ctx.fillRect((width - boxWidth) / 2, 12, boxWidth, height - 24)
  ctx.fillStyle = "#E8F1F5"
  ctx.textAlign = "center"
  ctx.textBaseline = "middle"
  ctx.fillText(name, width / 2, height / 2, width - 40) // squeezes very long names
  texture.update()
}

export default function CockpitCanvas({ crew = [], draft = null, joined = null, focusedId = null, layoutMode = "ring", matchingIds, onStatueClick, onFocusedScreenPos, onZoomChange, cameraControlsRef }) {
  const canvasRef = useRef(null)
  const statuesRef = useRef(new Map())
  const carouselAngleRef = useRef(0)
  const targetCarouselAngleRef = useRef(0)
  const zonePlatesRef = useRef(new Map())
  const wobbleRefs = new Map()
  const lastFocusedIdRef = useRef(null)

  // Refs for values that change during interaction, so the effect does not rebuild
  const crewRef = useRef(crew)
  crewRef.current = crew
  const draftRef = useRef(draft)
  draftRef.current = draft
  const joinedRef = useRef(joined) // { draftId, memberId } of the draft saved last
  joinedRef.current = joined
  const focusedIdRef = useRef(focusedId)
  focusedIdRef.current = focusedId
  const layoutModeRef = useRef(layoutMode)
  layoutModeRef.current = layoutMode
  const matchingIdsRef = useRef(matchingIds)
  matchingIdsRef.current = matchingIds
  const onStatueClickRef = useRef(onStatueClick)
  onStatueClickRef.current = onStatueClick
  const onFocusedScreenPosRef = useRef(onFocusedScreenPos)
  onFocusedScreenPosRef.current = onFocusedScreenPos
  const onZoomChangeRef = useRef(onZoomChange)
  onZoomChangeRef.current = onZoomChange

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

    // Name label above the head, always facing the camera
    const label = MeshBuilder.CreatePlane(`nl_${member.member_id}`, { width: 2.9, height: 0.6 }, scene)
    label.position.y = 2.52
    label.parent = root
    label.billboardMode = TransformNode.BILLBOARDMODE_ALL
    tagMeta(label)
    const labelTexture = new DynamicTexture(`nlt_${member.member_id}`, { width: 512, height: 106 }, scene, true)
    labelTexture.hasAlpha = true
    drawName(labelTexture, member.name || "")
    const labelMat = new StandardMaterial(`nlm_${member.member_id}`, scene)
    labelMat.emissiveTexture = labelTexture
    labelMat.opacityTexture = labelTexture
    labelMat.disableLighting = true
    labelMat.backFaceCulling = false
    label.material = labelMat

    return { root, statueMat, plinthMat, ringMat, dropBeamMat, zoneCol, label, labelTexture, labelName: member.name }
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
      CAMERA.alpha,
      CAMERA.beta,
      CAMERA.radius,
      new Vector3(...CAMERA.target),
      scene
    )
    camera.lowerRadiusLimit = 9
    camera.upperRadiusLimit = 44
    camera.lowerBetaLimit = 0.35
    camera.upperBetaLimit = Math.PI / 2.12
    camera.panningSensibility = 380
    camera.inertia = 0.86
    camera.attachControl(canvas, true)

    let shownZoom = null
    if (cameraControlsRef) {
      const zoomTo = (radius) => {
        camera.inertialRadiusOffset = 0
        camera.radius = Math.min(camera.upperRadiusLimit, Math.max(camera.lowerRadiusLimit, radius))
      }
      cameraControlsRef.current = {
        zoomIn: () => zoomTo(camera.radius - ZOOM_STEP),
        zoomOut: () => zoomTo(camera.radius + ZOOM_STEP),
        reset: () => {
          camera.inertialAlphaOffset = 0
          camera.inertialBetaOffset = 0
          camera.inertialPanningX = 0
          camera.inertialPanningY = 0
          camera.target = new Vector3(...CAMERA.target)
          camera.alpha = CAMERA.alpha
          camera.beta = CAMERA.beta
          zoomTo(CAMERA.radius)
        },
      }
    }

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
    holoBeamMat.alpha = HOLO_BEAM_ALPHA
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
      const draft = draftRef.current
      const people = draft ? [...crewRef.current, draft] : crewRef.current

      // A saved draft keeps its statue, which now walks from the podium to its place
      const joined = joinedRef.current
      const joinedStatue = joined && draft?.member_id !== joined.draftId && statuesRef.current.get(joined.draftId)
      if (joinedStatue) {
        const early = statuesRef.current.get(joined.memberId) // the live event may be first
        if (early) {
          stopWobble(joined.memberId)
          early.root.dispose(false, true)
        }
        statuesRef.current.delete(joined.draftId)
        statuesRef.current.set(joined.memberId, joinedStatue)
        joinedStatue.root.getChildMeshes().forEach((mesh) => {
          if (mesh.metadata?.crewId) mesh.metadata = { crewId: joined.memberId }
        })
        joinedStatue.joining = true
        if (lastFocusedIdRef.current === joined.draftId && focusedIdRef.current === joined.memberId) {
          lastFocusedIdRef.current = joined.memberId // the open card stays where it is
          if (layoutModeRef.current === "carousel") {
            rotateCarouselTo(crewRef.current.findIndex((m) => m.member_id === joined.memberId))
          }
        }
      }

      // Remove statues of deleted members (materials and label texture belong to one statue only)
      const currentIds = new Set(people.map((m) => m.member_id))
      statuesRef.current.forEach((obj, id) => {
        if (currentIds.has(id)) return
        stopWobble(id)
        obj.root.dispose(false, true)
        statuesRef.current.delete(id)
      })

      const counts = { available: 0, station: 0, training: 0 }
      const colsUnified = 6
      const spacingX = 2.65
      const spacingZ = 2.55
      const rowsUnified = Math.ceil(crewRef.current.length / colsUnified)
      const crowdRadius = Math.max(9.8, crewRef.current.length * 0.46)
      const carouselRadius = carouselRadiusFor(crewRef.current.length)

      const lucidHoverMode = layoutModeRef.current === "overlay" || layoutModeRef.current === "carousel"
      const hoverHeight = HOVER_HEIGHT
      const timeSec = performance.now() * 0.0014
      const breath = Math.sin(timeSec * 0.9) * 0.08

      let ringIdx = 0
      let beamIn = 1 // 0 = the draft starts to appear, 1 = it stands on the podium

      people.forEach((m) => {
        const isDraft = m === draft
        const zoneKey = m.zone || "available"
        counts[zoneKey] += 1
        let obj = statuesRef.current.get(m.member_id)
        if (!obj) {
          obj = createStatue(m, scene)
          statuesRef.current.set(m.member_id, obj)
          if (isDraft) obj.beamStart = performance.now()
        }
        if (isDraft) {
          const t = Math.min(1, (performance.now() - obj.beamStart) / BEAM_IN_MS)
          beamIn = 1 - (1 - t) ** 3
        }

        let pos
        let rotY = 0
        let isFrontCarousel = false
        let isHovering = false

        if (isDraft) {
          pos = new Vector3(...PODIUM)
          pos.y += (1 - beamIn) * 2.2
          rotY = Math.PI * (1 + (1 - beamIn) * 4)
        } else if (layoutModeRef.current === "overlay") {
          const step = (Math.PI * 2) / Math.max(1, crewRef.current.length)
          const angle = ringIdx * step
          ringIdx += 1
          const bob = Math.sin(timeSec + ringIdx * 0.6) * 0.18
          pos = new Vector3(Math.cos(angle) * crowdRadius, hoverHeight + bob, Math.sin(angle) * crowdRadius)
          rotY = -angle - Math.PI / 2
          isHovering = true
        } else if (layoutModeRef.current === "ring") {
          const step = (Math.PI * 2) / Math.max(1, crewRef.current.length)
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

        if (isDraft) {
          obj.root.position.copyFrom(pos)
          obj.root.scaling.setAll(1.18 * (0.3 + 0.7 * beamIn))
        } else {
          const pace = obj.joining ? 1 - Math.exp(-engine.getDeltaTime() * 0.004) : 0.22
          obj.root.position.addInPlace(pos.subtract(obj.root.position).scale(pace))
          const curScale = obj.root.scaling.x
          obj.root.scaling.setAll(curScale + (1 - curScale) * 0.14)
          if (obj.joining && Vector3.Distance(obj.root.position, pos) < 0.05) obj.joining = false
        }
        obj.root.rotation.y = rotY

        const col = Color3.FromHexString(ZONES[zoneKey].color)
        const focused = m.member_id === focusedIdRef.current
        const highlight =
          focused ||
          isFrontCarousel ||
          isDraft

        obj.ringMat.emissiveColor = highlight
          ? Color3.FromHexString("#18C4D8")
          : col

        const filterMatch = matchingIdsRef.current?.has(m.member_id) ?? true
        const isFilteredOut = !filterMatch && !focused && !isDraft // the open card's statue stays visible

        // Wobble only the statue whose HUD is open; stop immediately when HUD closes
        const isWobbling = focused && !isDraft && !obj.joining
        if (isWobbling) {
          startWobble(m.member_id, obj.root)
        } else {
          stopWobble(m.member_id)
        }

        const labelName = m.name || (isDraft ? "New person" : "")
        if (obj.labelName !== labelName) {
          drawName(obj.labelTexture, labelName)
          obj.labelName = labelName
        }
        obj.label.visibility = isFilteredOut ? 0.16 : 1

        const alpha = isFilteredOut ? 0.16 : isDraft ? beamIn : 1
        obj.statueMat.alpha = alpha
        obj.plinthMat.alpha = alpha
        obj.ringMat.alpha = alpha
        obj.dropBeamMat.alpha = isHovering ? (isFilteredOut ? 0.02 : highlight ? 0.24 : 0.1) : 0.0
        obj.dropBeamMat.emissiveColor = highlight ? Color3.FromHexString("#18C4D8") : col
      })

      // Zone plates show in the zones view only
      Object.values(ZONES).forEach((z) => {
        const plateObj = zonePlatesRef.current.get(z.key)
        if (!plateObj) return
        plateObj.mat.alpha = layoutModeRef.current === "zones" ? 0.55 : 0.0
      })

      // Podium visibility: ring + carousel, and wherever a draft stands on it
      emitterGroup.setEnabled(layoutModeRef.current === "ring" || layoutModeRef.current === "carousel" || !!draft)
      holoBeamMat.alpha = HOLO_BEAM_ALPHA + (draft ? 0.08 + 0.4 * (1 - beamIn) : 0)
      if (emitterGroup.isEnabled()) {
        emitterRing.rotation.y += 0.015
        holoBeam.rotation.y -= 0.012
      }
    }

    // Wheel -> spin carousel; capture + stop keep the camera from zooming as well
    const onWheel = (e) => {
      if (layoutModeRef.current !== "carousel") return
      e.preventDefault()
      e.stopImmediatePropagation()
      targetCarouselAngleRef.current += e.deltaY * 0.0018
    }
    canvas.addEventListener("wheel", onWheel, { passive: false, capture: true })

    // Turns the carousel the short way until this member faces the camera
    const rotateCarouselTo = (index) => {
      const turn = Math.PI * 2
      const angle = camera.alpha - Math.PI / 2 - (index / crewRef.current.length) * turn
      const current = targetCarouselAngleRef.current
      targetCarouselAngleRef.current = angle + Math.round((current - angle) / turn) * turn
    }
    let previousMode = layoutModeRef.current

    // A click on a statue focuses it. There is no drag & drop in this cockpit.
    scene.onPointerObservable.add((pi) => {
      if (pi.type !== PointerEventTypes.POINTERDOWN) return
      const cid = pi.pickInfo?.pickedMesh?.metadata?.crewId
      if (!cid) return
      if (onStatueClickRef.current) onStatueClickRef.current(cid)
    })

    // Render loop
    engine.runRenderLoop(() => {
      const zoom = Math.round((CAMERA.radius / camera.radius) * 100)
      if (zoom !== shownZoom) {
        shownZoom = zoom
        onZoomChangeRef.current?.(zoom)
      }
      if (layoutModeRef.current === "carousel") {
        if (Math.abs(targetCarouselAngleRef.current - carouselAngleRef.current) > 0.0005) {
          const progress = 1 - Math.exp(-engine.getDeltaTime() * 0.0063) // same speed at any frame rate
          carouselAngleRef.current += (targetCarouselAngleRef.current - carouselAngleRef.current) * progress
        }
      }
      layoutCrew()
      // Project focused statue to screen coords for HUD placement — only when focusedId changes
      // so the HUD stays fixed while the statue wobbles behind it
      const focusedIdNow = focusedIdRef.current
      if (layoutModeRef.current !== previousMode) {
        previousMode = layoutModeRef.current
        if (previousMode === "carousel") lastFocusedIdRef.current = null // bring the open card's statue to the front
      }
      if (focusedIdNow !== lastFocusedIdRef.current) {
        lastFocusedIdRef.current = focusedIdNow
        if (focusedIdNow && onFocusedScreenPosRef.current) {
          const isDraft = draftRef.current?.member_id === focusedIdNow
          const focused = isDraft ? draftRef.current : crewRef.current.find((m) => m.member_id === focusedIdNow)
          if (focused) {
            const obj = statuesRef.current.get(focused.member_id)
            if (obj) {
              const worldPos = obj.root.position.clone()
              if (isDraft) {
                worldPos.set(...PODIUM)
              } else if (layoutModeRef.current === "carousel") {
                // The statue is about to turn to the front: place the card there
                rotateCarouselTo(crewRef.current.indexOf(focused))
                const radius = carouselRadiusFor(crewRef.current.length)
                worldPos.set(Math.cos(camera.alpha) * radius, HOVER_HEIGHT, Math.sin(camera.alpha) * radius)
              }
              worldPos.y += 2.6
              const rw = engine.getRenderWidth()
              const rh = engine.getRenderHeight()
              const vp = camera.viewport.toGlobal(rw, rh)
              const proj = Vector3.Project(worldPos, Matrix.Identity(), camera.getViewMatrix().multiply(camera.getProjectionMatrix()), vp)
              if (proj.z >= 0 && proj.z <= 1) {
                onFocusedScreenPos({
                  x: (proj.x / rw) * window.innerWidth + (isDraft ? 80 : 0), // keep the podium visible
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
      canvas.removeEventListener("wheel", onWheel, { capture: true })
      window.removeEventListener("resize", handleResize)
      engine.dispose()
    }
  }, [createStatue])

  return <canvas ref={canvasRef} className="render-canvas" />
}
