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
} from "@babylonjs/core"

export default function CockpitCanvas({ crew }) {
  const canvasRef = useRef(null)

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

    engine.runRenderLoop(() => scene.render())
    const handleResize = () => engine.resize()
    window.addEventListener("resize", handleResize)

    return () => {
      window.removeEventListener("resize", handleResize)
      engine.dispose()
    }
  }, [])

  return <canvas ref={canvasRef} className="render-canvas" />
}
