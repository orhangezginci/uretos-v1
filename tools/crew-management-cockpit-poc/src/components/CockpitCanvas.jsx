import { useEffect, useRef } from "react"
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
} from "@babylonjs/core"

const ZONES = {
  available: { key: "available", label: "Available", color: "#2F80ED", cx: -8.2, cz: 2.2, w: 9.2, d: 9.2 },
  station:   { key: "station",   label: "On Station", color: "#22C55E", cx: 0.4,  cz: -4.2, w: 12.2, d: 7.4 },
  training:  { key: "training",  label: "Training",   color: "#E59A2B", cx: 8.4,  cz: 2.2, w: 8.8, d: 9.2 },
}

export default function CockpitCanvas({ crew }) {
  const canvasRef = useRef(null)
  const statuesRef = useRef(new Map())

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
      baseTop.material = plinthMat

      // Status ring
      const ring = MeshBuilder.CreateTorus(
        `pr_${member.member_id}`,
        { diameter: 1.46, thickness: 0.06, tessellation: 36 },
        scene
      )
      ring.position.y = 0.21
      ring.parent = root
      const ringMat = new StandardMaterial(`prm_${member.member_id}`, scene)
      ringMat.emissiveColor = zoneCol
      ring.material = ringMat

      // Statue body (simplified humanoid)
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
      leftLeg.material = statueMat

      const rightLeg = MeshBuilder.CreateCylinder(
        `rl_${member.member_id}`,
        { diameterTop: 0.16, diameterBottom: 0.12, height: 0.62, tessellation: 12 },
        scene
      )
      rightLeg.position.set(0.12, 0.72, 0)
      rightLeg.parent = root
      rightLeg.material = statueMat

      const pelvis = MeshBuilder.CreateBox(
        `pv_${member.member_id}`,
        { width: 0.38, height: 0.16, depth: 0.22 },
        scene
      )
      pelvis.position.set(0, 1.06, 0)
      pelvis.parent = root
      pelvis.material = statueMat

      const torso = MeshBuilder.CreateCylinder(
        `tr_${member.member_id}`,
        { diameterTop: 0.56, diameterBottom: 0.36, height: 0.54, tessellation: 14 },
        scene
      )
      torso.scaling.z = 0.58
      torso.position.set(0, 1.38, 0)
      torso.parent = root
      torso.material = statueMat

      const head = MeshBuilder.CreateSphere(
        `hd_${member.member_id}`,
        { diameterX: 0.26, diameterY: 0.32, diameterZ: 0.28, segments: 14 },
        scene
      )
      head.position.set(0, 1.94, 0)
      head.parent = root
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

    // Layout crew in zones
    function layoutCrew() {
      const counts = { available: 0, station: 0, training: 0 }

      crew.forEach((m) => {
        counts[m.zone || "available"] += 1
        let obj = statuesRef.current.get(m.member_id)
        if (!obj) {
          obj = createStatue(m)
          statuesRef.current.set(m.member_id, obj)
        }

        const z = ZONES[m.zone || "available"]
        const cols = m.zone === "station" ? 5 : 3
        const sx = 2.25
        const sz = 2.35
        const idx = counts[m.zone || "available"] - 1
        const r = Math.floor(idx / cols)
        const c = idx % cols
        const rowsEst = Math.max(1, Math.ceil(crew.filter((x) => x.zone === m.zone).length / cols))
        const ox = -((cols - 1) * sx) / 2
        const oz = -((rowsEst - 1) * sz) / 2

        obj.root.position.set(
          z.cx + ox + c * sx,
          0,
          z.cz + oz + r * sz
        )
      })
    }

    layoutCrew()

    engine.runRenderLoop(() => scene.render())
    const handleResize = () => engine.resize()
    window.addEventListener("resize", handleResize)

    return () => {
      window.removeEventListener("resize", handleResize)
      engine.dispose()
    }
  }, [crew])

  return <canvas ref={canvasRef} className="render-canvas" />
}
