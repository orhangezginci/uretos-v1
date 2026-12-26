import { useEffect, useRef, useState } from "react"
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

export default function CockpitCanvas({ crew }) {
  const canvasRef = useRef(null)
  const statuesRef = useRef(new Map())
  const draggingIdRef = useRef(null)
  const hoverZoneKeyRef = useRef(null)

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

    // Zone plates
    Object.values(ZONES).forEach((z) => {
      const plate = MeshBuilder.CreateBox(`zone_${z.key}`, { width: z.w, height: 0.06, depth: z.d }, scene)
      plate.position.set(z.cx, 0.03, z.cz)
      const col = Color3.FromHexString(z.color)
      const mat = new StandardMaterial(`zmat_${z.key}`, scene)
      mat.diffuseColor = col.scale(0.22)
      mat.emissiveColor = col.scale(0.18)
      mat.alpha = 0.55
      plate.material = mat
      plate.isPickable = false
    })

    // Helper: create a simple humanoid statue
    function createStatue(member) {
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
    }

    // Detect which zone a ground point is in
    function detectZoneAt(pt) {
      for (const z of Object.values(ZONES)) {
        if (Math.abs(pt.x - z.cx) <= z.w / 2 && Math.abs(pt.z - z.cz) <= z.d / 2) {
          return z.key
        }
      }
      return null
    }

    // Layout crew in zones (called every frame)
    function layoutCrew() {
      const counts = { available: 0, station: 0, training: 0 }

      crew.forEach((m) => {
        const zoneKey = m.zone || "available"
        counts[zoneKey] += 1
        let obj = statuesRef.current.get(m.member_id)
        if (!obj) {
          obj = createStatue(m)
          statuesRef.current.set(m.member_id, obj)
        }

        const z = ZONES[zoneKey]
        const cols = zoneKey === "station" ? 5 : 3
        const sx = 2.25
        const sz = 2.35
        const idx = counts[zoneKey] - 1
        const r = Math.floor(idx / cols)
        const c = idx % cols
        const rowsEst = Math.max(1, Math.ceil(crew.filter((x) => x.zone === zoneKey).length / cols))
        const ox = -((cols - 1) * sx) / 2
        const oz = -((rowsEst - 1) * sz) / 2

        const targetX = z.cx + ox + c * sx
        const targetZ = z.cz + oz + r * sz

        if (m.member_id !== draggingIdRef.current) {
          obj.root.position.x += (targetX - obj.root.position.x) * 0.22
          obj.root.position.z += (targetZ - obj.root.position.z) * 0.22
        } else {
          obj.root.position.x = targetX
          obj.root.position.z = targetZ
        }
      })
    }

    // Update zone highlights on plates
    function updateZoneHighlights() {
      Object.values(ZONES).forEach((z) => {
        const plate = scene.getMeshByName(`zone_${z.key}`)
        if (!plate) return
        const isHover = draggingIdRef.current && hoverZoneKeyRef.current === z.key
        const col = Color3.FromHexString(z.color)
        plate.material.emissiveColor = isHover
          ? col.scale(0.55)
          : col.scale(0.18)
        plate.material.alpha = isHover ? 0.85 : 0.55
      })
    }

    // Handle zone change via API
    async function handleZoneChange(memberId, newZone) {
      const m = crew.find((x) => x.member_id === memberId)
      if (!m || m.zone === newZone) return

      try {
        await updateCrewMember(memberId, { zone: newZone })
        hoverZoneKeyRef.current = null
      } catch (err) {
        console.error("Zone change failed:", err)
      }
    }

    // Pointer events for drag & drop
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
          updateZoneHighlights()
          pi.skipOnPointerObservable = true
        }
      } else if (pi.type === PointerEventTypes.POINTERMOVE) {
        if (!draggingIdRef.current) return
        const pt = getGroundPoint()
        if (pt) {
          const obj = statuesRef.current.get(draggingIdRef.current)
          if (obj) obj.root.position.set(pt.x, 0.85, pt.z)
          const zone = detectZoneAt(pt)
          hoverZoneKeyRef.current = zone
          updateZoneHighlights()
        }
      } else if (pi.type === PointerEventTypes.POINTERUP) {
        if (draggingIdRef.current) {
          const m = crew.find((x) => x.member_id === draggingIdRef.current)
          if (m && hoverZoneKeyRef.current && hoverZoneKeyRef.current !== m.zone) {
            handleZoneChange(draggingIdRef.current, hoverZoneKeyRef.current)
          }
          draggingIdRef.current = null
          hoverZoneKeyRef.current = null
          camera.attachControl(canvas, true)
          updateZoneHighlights()
        }
      }
    })

    layoutCrew()
    updateZoneHighlights()

    engine.runRenderLoop(() => {
      layoutCrew()
      scene.render()
    })
    const handleResize = () => engine.resize()
    window.addEventListener("resize", handleResize)

    return () => {
      window.removeEventListener("resize", handleResize)
      engine.dispose()
    }
  }, [crew])

  return <canvas ref={canvasRef} className="render-canvas" />
}
