// The one physical idea: a bevelled stack of brushed titanium (base, board, glass, lid)
// with an amber seam, a small etched V and a thin orbital ring. One persistent scene;
// sections ask for a shot, the replay asks for a stage, and everything tweens then settles.

import { tweenLane, easeSettle } from "./tween.js";
import { prefs } from "./store.js";

const AMBER = 0xffae52, MINT = 0x81f3c8, IVORY = 0xfaf7ef, SILVER = 0xc0c4cc;

function webglOk() {
  try {
    const c = document.createElement("canvas");
    return !!(window.WebGLRenderingContext && (c.getContext("webgl2") || c.getContext("webgl")));
  } catch (e) { return false; }
}

/* Camera stays on the z axis; the object turns and slides, which keeps screen placement simple. */
const BASE = { camY: 5.8, camZ: 13.6, lookY: 0.5, rotY: -0.72, rotX: 0, px: 0.4, py: -0.02, scale: 0.9, open: 0, explode: 0, tile: 0, seam: 1, mint: 0, hold: 0, lightA: 0.12, lightI: 1, sphere: 0, twin: 0, lift: 0, l0: 0, l1: 0, l2: 0, l3: 0 };
const SHOTS = {
  home: {},
  diagnosis: { rotY: -0.5, open: 0, explode: 0.85, tile: 1, camZ: 13.5, camY: 5.0, lookY: 1.3, px: 0.42, py: 0.02, scale: 0.86 },
  safety: { rotY: -0.5, rotX: 0, open: 0, explode: 0.25, lift: 1, tile: 1, camZ: 9.5, camY: 5.2, lookY: 0.9, px: 0.34, py: 0.02, scale: 0.74 },
  verify: { rotY: -0.62, open: 0, tile: 0, camZ: 15.5, camY: 5.2, px: 0.4, py: -0.02 },
  evidence: { rotY: -0.9, open: 0, tile: 0.4, camZ: 17, px: 0.86, py: -0.82, scale: 0.42 },
  incidents: { rotY: -0.7, open: 0, tile: 0, camZ: 14, px: 0.6, py: -0.62, scale: 0.66 },
  how: { rotY: 0.62, rotX: 0.05, open: 0, explode: 1, tile: 0.6, camZ: 15, camY: 5.2, lookY: 1.4, px: -0.42, py: 0.0, scale: 0.8 },
  results: { rotY: -1.1, open: 0, explode: 0, tile: 0, camZ: 19, px: 0.02, py: -0.9, scale: 0.62 },
  setup: { rotY: -0.4, open: 0, explode: 0, tile: 0, camZ: 19, px: 0.64, py: -0.5, scale: 0.55 },
  ask: { sphere: 1, py: -3.4, open: 0, explode: 0, tile: 0, camZ: 12, camY: 2.0, lookY: 0.3, px: 0 }
};
const MOBILE = { px: 0, py: 0.78, scale: 0.72 };
const BASE_CAM = { camZ: 13.6, camY: 5.8 };
/* Phones keep the overview camera for every stage: the object lives in a small art slot, so a close-up would spill over the copy. */
const MOBILE_SHOT = {
  how: { px: 0, py: 0.9, scale: 0.62 },
  evidence: { px: 0, py: 1.1, scale: 0.5 },
  results: { px: 0, py: 1.2, scale: 0.42 },
  setup: { px: 0, py: 1.2, scale: 0.42 },
  ask: { px: 0, py: -3.4, scale: 0.72 },
  diagnosis: { camZ: BASE_CAM.camZ, camY: BASE_CAM.camY, lookY: 1.1 },
  safety: { camZ: BASE_CAM.camZ, camY: BASE_CAM.camY, lookY: 1.1, lift: 0, explode: 0.85, rotY: -0.5 }
};

export async function initScene(canvas) {
  if (!webglOk()) return null;
  let THREE;
  try { THREE = await import("../vendor/three.module.min.js"); } catch (e) { return null; }
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
  } catch (e) { return null; }
  renderer.setClearColor(0x000000, 0);
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.15;

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(26, 1, 0.1, 80);

  /* Environment: one cool key from the upper right, one warm reflection low on the left. */
  const pmrem = new THREE.PMREMGenerator(renderer);
  const env = new THREE.Scene();
  const panel = (w, h, color, intensity, pos, look) => {
    const m = new THREE.Mesh(new THREE.PlaneGeometry(w, h), new THREE.MeshBasicMaterial({ color, side: THREE.DoubleSide }));
    m.material.color.multiplyScalar(intensity);
    m.position.set(...pos);
    m.lookAt(...look);
    env.add(m);
  };
  panel(7, 5, 0x9fb4d8, 2.6, [5, 6, 3], [0, 0, 0]);
  panel(16, 16, 0x8e949c, 1.9, [0, 9, 1], [0, 0, 0]);
  panel(18, 10, 0x8c97aa, 1.6, [1, 7, 14], [0, 0, 0]);
  panel(10, 6, 0x5a6478, 1.4, [-7, 4, 6], [0, 0, 0]);
  panel(10, 2, 0x5c6a80, 1.2, [-2, 7, -4], [0, 0, 0]);
  panel(5, 1.6, AMBER, 1.7, [-5, -1.4, 2.5], [0, 0, 0]);
  panel(14, 14, 0x0a0b0e, 1, [0, -6, 0], [0, 0, 0]);
  scene.environment = pmrem.fromScene(env, 0.03).texture;
  pmrem.dispose();

  /* Brushed streaks for the metal. */
  const streaks = (() => {
    const c = document.createElement("canvas"); c.width = 512; c.height = 512;
    const g = c.getContext("2d");
    g.fillStyle = "#8c8c8c"; g.fillRect(0, 0, 512, 512);
    for (let i = 0; i < 2600; i++) {
      const y = Math.random() * 512, len = 40 + Math.random() * 300, v = 110 + Math.random() * 90;
      g.strokeStyle = "rgba(" + v + "," + v + "," + v + "," + (0.25 + Math.random() * 0.5) + ")";
      g.lineWidth = Math.random() < 0.85 ? 1 : 2;
      g.beginPath(); const x = Math.random() * 512; g.moveTo(x, y); g.lineTo(x + len, y + (Math.random() - 0.5)); g.stroke();
    }
    const t = new THREE.CanvasTexture(c);
    t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(1.2, 1.2);
    return t;
  })();
  const titanium = new THREE.MeshPhysicalMaterial({ color: 0x9c9ea4, metalness: 0.9, roughness: 0.46, roughnessMap: streaks, anisotropy: 0.6, clearcoat: 0.12, clearcoatRoughness: 0.5, envMapIntensity: 1.15 });
  const dark = new THREE.MeshPhysicalMaterial({ color: 0x2b2e36, metalness: 0.92, roughness: 0.6, roughnessMap: streaks, envMapIntensity: 0.9 });
  const glass = new THREE.MeshPhysicalMaterial({ color: 0xffc27a, emissive: 0xff8a1f, emissiveIntensity: 0.28, metalness: 0, roughness: 0.08, transparent: true, opacity: 0.58, clearcoat: 1, clearcoatRoughness: 0.1, envMapIntensity: 1.4, depthWrite: false });
  const seamMat = new THREE.MeshBasicMaterial({ color: AMBER, toneMapped: false });
  const tileMat = new THREE.MeshPhysicalMaterial({ color: 0xffb35a, emissive: 0xff8c1a, emissiveIntensity: 0, roughness: 0.12, metalness: 0, clearcoat: 1, clearcoatRoughness: 0.08, transparent: true, opacity: 0, envMapIntensity: 1.2 });
  const etch = new THREE.MeshPhysicalMaterial({ color: 0x3a3d44, metalness: 0.9, roughness: 0.75, envMapIntensity: 0.6 });

  /* Softly bevelled slab: a rounded rectangle extruded with a bevel, laid flat with its bottom at y=0. */
  function slab(w, d, h, r, mat) {
    const s = new THREE.Shape();
    const x = -w / 2, y = -d / 2;
    s.moveTo(x + r, y); s.lineTo(x + w - r, y); s.quadraticCurveTo(x + w, y, x + w, y + r);
    s.lineTo(x + w, y + d - r); s.quadraticCurveTo(x + w, y + d, x + w - r, y + d);
    s.lineTo(x + r, y + d); s.quadraticCurveTo(x, y + d, x, y + d - r);
    s.lineTo(x, y + r); s.quadraticCurveTo(x, y, x + r, y);
    const b = Math.min(h * 0.3, 0.06);
    const g = new THREE.ExtrudeGeometry(s, { depth: h - 2 * b, bevelEnabled: true, bevelThickness: b, bevelSize: b, bevelSegments: 5, curveSegments: 10 });
    g.rotateX(-Math.PI / 2);
    g.translate(0, b, 0);
    return new THREE.Mesh(g, mat);
  }

  const world = new THREE.Group();
  scene.add(world);
  const stack = new THREE.Group();
  world.add(stack);
  const lidMat = titanium.clone(), baseMat = titanium.clone();
  const base = slab(3.6, 2.5, 0.44, 0.3, baseMat);
  const seam = slab(3.4, 2.32, 0.035, 0.26, seamMat); seam.position.y = 0.435;
  const board = new THREE.Group(); board.position.y = 0.48;
  board.add(slab(3.3, 2.25, 0.12, 0.24, dark));
  const tile = slab(0.72, 0.72, 0.14, 0.08, tileMat); tile.position.set(0.5, 0.12, -0.2); board.add(tile);
  const tileLight = new THREE.PointLight(AMBER, 0, 4, 2); tileLight.position.set(0.5, 0.5, -0.2); board.add(tileLight);
  const glassLayer = new THREE.Group(); glassLayer.position.y = 0.62;
  const glassMesh = slab(3.4, 2.32, 0.16, 0.26, glass); glassMesh.renderOrder = 2; glassLayer.add(glassMesh);
  const glow = new THREE.PointLight(AMBER, 1.6, 4.5, 1.8); glow.position.set(0, 0.06, 0); glassLayer.add(glow);
  const lidPivot = new THREE.Group(); lidPivot.position.set(0, 0.82, -1.25);
  const lid = new THREE.Group(); lid.position.z = 1.25; lidPivot.add(lid);
  lid.add(slab(3.6, 2.5, 0.4, 0.3, lidMat));
  const vA = new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.014, 0.62), etch), vB = vA.clone();
  vA.position.set(-0.17, 0.403, 0.03); vA.rotation.y = 0.52; vB.position.set(0.17, 0.403, 0.03); vB.rotation.y = -0.52;
  lid.add(vA, vB);
  stack.add(base, seam, board, glassLayer, lidPivot);

  /* Contact shadow. */
  const shadowTex = (() => {
    const c = document.createElement("canvas"); c.width = 256; c.height = 256;
    const g = c.getContext("2d"); const r = g.createRadialGradient(128, 128, 10, 128, 128, 128);
    r.addColorStop(0, "rgba(0,0,0,0.75)"); r.addColorStop(1, "rgba(0,0,0,0)"); g.fillStyle = r; g.fillRect(0, 0, 256, 256);
    return new THREE.CanvasTexture(c);
  })();
  const shadow = new THREE.Mesh(new THREE.PlaneGeometry(6.2, 4.4), new THREE.MeshBasicMaterial({ map: shadowTex, transparent: true, depthWrite: false }));
  shadow.rotation.x = -Math.PI / 2; shadow.position.y = -0.03; shadow.renderOrder = -1;
  stack.add(shadow);

  /* The twin: a second, smaller stack for the two-fault incident. */
  const twin = new THREE.Group();
  twin.add(slab(3.6, 2.5, 0.44, 0.3, titanium));
  const twinSeam = slab(3.4, 2.32, 0.035, 0.26, seamMat); twinSeam.position.y = 0.435; twin.add(twinSeam);
  const twinLid = slab(3.6, 2.5, 0.4, 0.3, titanium); twinLid.position.y = 0.5; twin.add(twinLid);
  twin.scale.setScalar(0.85); twin.position.set(3.6, 0, -1.2); twin.rotation.y = 0.3; twin.visible = false;
  world.add(twin);

  /* Orbital ring: a hair-thin torus plus a dotted twin, tilted so it passes behind and in front. */
  const orbit = new THREE.Group();
  orbit.rotation.set(1.05, 0, 0.22);
  const ringGeom = new THREE.TorusGeometry(2.75, 0.006, 6, 240);
  orbit.add(new THREE.Mesh(ringGeom, new THREE.MeshBasicMaterial({ color: SILVER, transparent: true, opacity: 0.16 })));
  const dots = (() => {
    const n = 260, pos = new Float32Array(n * 3);
    for (let i = 0; i < n; i++) { const a = (i / n) * Math.PI * 2; pos[i * 3] = Math.cos(a) * 3.0; pos[i * 3 + 1] = Math.sin(a) * 3.0; pos[i * 3 + 2] = 0; }
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    return new THREE.Points(g, new THREE.PointsMaterial({ color: 0xe8c9a0, size: 0.03, transparent: true, opacity: 0.9, sizeAttenuation: true }));
  })();
  orbit.add(dots);
  const glowTex = (() => {
    const c = document.createElement("canvas"); c.width = 128; c.height = 128;
    const g = c.getContext("2d"); const r = g.createRadialGradient(64, 64, 2, 64, 64, 64);
    r.addColorStop(0, "rgba(255,214,160,1)"); r.addColorStop(0.25, "rgba(255,174,82,0.7)"); r.addColorStop(1, "rgba(255,174,82,0)");
    g.fillStyle = r; g.fillRect(0, 0, 128, 128);
    return new THREE.CanvasTexture(c);
  })();
  /* A soft floor under the object so the amber seam pools on the ground, as in the references. */
  const floorTex = (() => {
    const c = document.createElement("canvas"); c.width = 256; c.height = 256;
    const g = c.getContext("2d"); const r = g.createRadialGradient(128, 128, 0, 128, 128, 128);
    r.addColorStop(0, "#fff"); r.addColorStop(0.45, "#9a9a9a"); r.addColorStop(0.8, "#262626"); r.addColorStop(1, "#000");
    g.fillStyle = r; g.fillRect(0, 0, 256, 256);
    return new THREE.CanvasTexture(c);
  })();
  const floor = new THREE.Mesh(new THREE.CircleGeometry(7, 48), new THREE.MeshStandardMaterial({ color: 0x0d0e13, roughness: 0.5, metalness: 0.3, alphaMap: floorTex, transparent: true, depthWrite: false }));
  floor.rotation.x = -Math.PI / 2; floor.position.y = -0.24; world.add(floor);
  const spark = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending }));
  spark.scale.setScalar(0.22); spark.material.color.set(0xffd9a6);
  orbit.add(spark);
  const sparkLight = new THREE.PointLight(AMBER, 1.1, 9, 1.6);
  orbit.add(sparkLight);
  world.add(orbit);

  /* Filament sphere for Ask Verdict. */
  const sphere = new THREE.Group();
  (() => {
    const n = 1400, pos = new Float32Array(n * 3), col = new Float32Array(n * 3);
    const ivory = new THREE.Color(IVORY), amber = new THREE.Color(AMBER);
    for (let i = 0; i < n; i++) {
      const k = i + 0.5, phi = Math.acos(1 - 2 * k / n), th = Math.PI * (1 + Math.sqrt(5)) * k;
      const r = 1.35 + (Math.random() - 0.5) * 0.05;
      pos[i * 3] = r * Math.cos(th) * Math.sin(phi); pos[i * 3 + 1] = r * Math.cos(phi); pos[i * 3 + 2] = r * Math.sin(th) * Math.sin(phi);
      const c = ivory.clone().lerp(amber, Math.random() * 0.6);
      col[i * 3] = c.r; col[i * 3 + 1] = c.g; col[i * 3 + 2] = c.b;
    }
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.BufferAttribute(pos, 3)); g.setAttribute("color", new THREE.BufferAttribute(col, 3));
    sphere.add(new THREE.Points(g, new THREE.PointsMaterial({ size: 0.016, vertexColors: true, transparent: true, opacity: 0.6, blending: THREE.AdditiveBlending, depthWrite: false })));
    /* Filaments: thin great circles in ivory and amber, additive, so they read as light rather than wire. */
    for (let i = 0; i < 9; i++) {
      const warm = Math.random();
      const ring = new THREE.Mesh(new THREE.TorusGeometry(1.28 + Math.random() * 0.12, 0.008 + warm * 0.006, 4, 180), new THREE.MeshBasicMaterial({ color: ivory.clone().lerp(amber, warm), transparent: true, opacity: 0.35 + warm * 0.45, blending: THREE.AdditiveBlending, depthWrite: false }));
      ring.rotation.set(Math.random() * Math.PI, Math.random() * Math.PI, Math.random() * Math.PI);
      ring.scale.set(0.6 + Math.random() * 0.35, 1, 1);
      sphere.add(ring);
    }
    const core = new THREE.Sprite(new THREE.SpriteMaterial({ map: glowTex, color: AMBER, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, opacity: 0.5 }));
    core.scale.setScalar(2.0); core.position.set(0.35, -0.25, 0.4); sphere.add(core);
  })();
  sphere.position.set(0, 0.6, 0); sphere.visible = false;
  scene.add(sphere);

  /* Lights that do not come from the environment. */
  scene.add(new THREE.HemisphereLight(0x8fa3c4, 0x0a0b0e, 0.35));
  const key = new THREE.DirectionalLight(0xbfd0ee, 1.6); key.position.set(4, 7, 3); scene.add(key);
  const rim = new THREE.DirectionalLight(0x9fb4d8, 0.45); rim.position.set(-5, 2, -3); scene.add(rim);

  /* Pose parameters and the render loop (on demand). */
  const P = Object.assign({}, BASE);
  let anchorEl = null;
  const lanes = tweenLane();
  let needs = true, frames = 0, running = false, hidden = false;
  const seamColor = new THREE.Color(), amberC = new THREE.Color(AMBER), mintC = new THREE.Color(MINT), holdC = new THREE.Color(0x6d727c);
  const glassEmA = new THREE.Color(0xff8a1f), glassColA = new THREE.Color(0xffc27a), glassColM = new THREE.Color(0xbdf5de);

  function apply() {
    const w = canvas.clientWidth || 1, h = canvas.clientHeight || 1;
    const aspect = w / h;
    camera.position.set(0, P.camY, P.camZ);
    camera.lookAt(0, P.lookY, 0);
    const halfH = Math.tan((camera.fov * Math.PI) / 360) * P.camZ, halfW = halfH * aspect;
    if (anchorEl && prefs.narrow) {
      /* On phones the object sits inside the section's art slot, whatever the scroll position. */
      const r = anchorEl.getBoundingClientRect();
      const cx = ((r.left + r.width / 2) / w) * 2 - 1, cy = 1 - ((r.top + r.height / 2) / h) * 2;
      const s = Math.min((r.width / w) * halfW * 2 / 4.4, (r.height / h) * halfH * 2 / (3.0 + 2.4 * P.explode + 1.2 * P.lift));
      /* The camera looks at lookY, so screen centre is lookY, not 0; the stack grows upward from its base, so its middle sits above the origin. */
      world.position.set(cx * halfW, P.lookY + cy * halfH - s * (0.9 + 1.2 * P.explode + 0.6 * P.lift), 0);
      world.scale.setScalar(s);
    } else {
      world.position.set((P.px - 0.12 * P.twin) * halfW, P.py * halfH * 0.9, 0);
      world.scale.setScalar(P.scale);
    }
    stack.rotation.set(P.rotX, P.rotY, 0);
    twin.rotation.y = P.rotY + 0.3;
    seam.position.y = 0.435 + P.explode * 0.62;
    board.position.y = 0.48 + P.explode * 0.62;
    glassLayer.position.y = 0.62 + P.explode * 1.3 + P.open * 0.07 + P.lift * 3.2;
    lidPivot.position.y = 0.82 + P.explode * 2.0 + P.open * 0.26 + P.lift * 4.5;
    glass.opacity = 0.58 * (1 - 0.45 * P.explode) * (1 - P.lift);
    dots.material.opacity = 0.9 * (1 - P.lift);  /* the dotted ring leaves the safety close-up */
    lidPivot.rotation.x = -P.open * 0.62;
    lid.rotation.y = 0;
    tileMat.opacity = Math.min(1, P.tile);
    tileMat.emissiveIntensity = P.tile * 1.6;
    tileLight.intensity = P.tile * 4.5;
    seamColor.copy(amberC).lerp(mintC, P.mint).lerp(holdC, P.hold);
    seamMat.color.copy(seamColor).multiplyScalar(P.seam);
    glass.emissive.copy(glassEmA).lerp(mintC, P.mint).lerp(holdC, P.hold * 0.85);
    glass.color.copy(glassColA).lerp(glassColM, P.mint).lerp(holdC, P.hold * 0.7);
    glow.color.copy(amberC).lerp(mintC, P.mint);
    glow.intensity = 1.6 * (1 - P.hold * 0.7);
    const a = P.lightA * Math.PI * 2;
    spark.position.set(Math.cos(a) * 2.75, Math.sin(a) * 2.75, 0);
    sparkLight.position.copy(spark.position);
    sparkLight.intensity = 1.1 * P.lightI;
    spark.material.opacity = Math.min(1, P.lightI);
    sphere.visible = P.sphere > 0.01;
    sphere.rotation.y = P.lightA * 1.5;
    sphere.position.set(0, P.lookY + halfH * 0.42, 0);
    sphere.scale.setScalar((0.3 + 0.7 * P.sphere) * 0.66);
    sphere.children.forEach((m) => { if (m.material) m.material.opacity = (m.isSprite ? 0.8 : m.isPoints ? 0.85 : 0.35) * P.sphere; });
    twin.visible = P.twin > 0.01;
    twin.scale.setScalar(0.62 * P.twin);
    lidMat.emissive.copy(amberC).multiplyScalar(P.l0 * 0.28);
    const otherLayer = Math.max(P.l0, P.l2, P.l3);
    glass.emissiveIntensity = 0.28 * (1 - otherLayer * 0.75) + P.l1 * 1.1;
    dark.emissive.copy(amberC).multiplyScalar(P.l2 * 0.55);
    baseMat.emissive.copy(amberC).multiplyScalar(P.l3 * 0.3);
    shadow.material.opacity = 0.9 - P.explode * 0.3 - P.sphere * 0.9;
  }
  let drawn = false;
  function render() {
    apply();
    renderer.render(scene, camera);
    if (!drawn) { drawn = true; document.body.classList.add("scene-ready"); const still = document.getElementById("home-still"); if (still) still.setAttribute("aria-hidden", "true"); }
  }
  function loop() {
    if (!running) return;
    if (needs || frames > 0) { render(); needs = false; frames = Math.max(0, frames - 1); }
    if (!needs && frames === 0) { running = false; return; }
    requestAnimationFrame(loop);
  }
  function wake(n) { needs = true; frames = Math.max(frames, n || 2); if (!running && !hidden) { running = true; requestAnimationFrame(loop); } }
  function resize() {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h) return;
    const dpr = Math.min(window.devicePixelRatio || 1, prefs.narrow ? 1.5 : 2);
    renderer.setPixelRatio(dpr);
    renderer.setSize(w, h, false);
    camera.aspect = w / h; camera.updateProjectionMatrix();
    wake(2);
  }
  window.addEventListener("resize", resize, { passive: true });
  document.addEventListener("visibilitychange", () => { hidden = document.hidden; if (hidden) running = false; else wake(2); });
  resize();

  let current = "home", stageState = {};
  const NEUTRAL = new Set(["incidents", "how", "results", "setup", "ask"]);
  const CAMERA_MS = 850, STAGE_MS = 700;
  function goal() {
    const g = Object.assign({}, BASE, SHOTS[current] || {});
    if (prefs.narrow) Object.assign(g, MOBILE, MOBILE_SHOT[current] || {});
    Object.assign(g, stageState);
    if (NEUTRAL.has(current)) { g.mint = 0; g.hold = 0; g.seam = 1; }
    if (current !== "how") { g.l0 = 0; g.l1 = 0; g.l2 = 0; g.l3 = 0; }
    return g;
  }
  function move(ms, travel) {
    const g = goal();
    g.lightA = P.lightA + (travel || 0);
    lanes.run("pose", P, g, ms, { ease: easeSettle, onUpdate: () => wake(1), onDone: () => wake(2) });
    wake(3);
  }
  prefs.onNarrow(() => move(STAGE_MS, 0));
  window.addEventListener("scroll", () => { if (anchorEl && prefs.narrow) wake(1); }, { passive: true });

  if (new URLSearchParams(location.search).has("snap")) {
    /* Build-time hook: renders one pose with a transparent background for the static stills in img/. */
    /* The stills sit on the page's own background, so the floor pool stays out of them. */
    window.__verdictSnap = (pose) => { lanes.cancelAll(); Object.assign(P, BASE, pose); floor.visible = false; render(); floor.visible = true; return canvas.toDataURL("image/png"); };
  }

  return {
    /** Camera and composition for a section. */
    setShot(name) {
      if (!SHOTS[name]) name = "home";
      if (name === current) return;
      current = name;
      move(CAMERA_MS, 0.5);
    },
    /** Replay state: seam colour, lid, tile, twin. Values are 0..1 or booleans. */
    setStage(s) {
      const next = {};
      if ("mint" in s) next.mint = s.mint ? 1 : 0;
      if ("hold" in s) next.hold = s.hold ? 1 : 0;
      if ("seam" in s) next.seam = s.seam ? 1 : 0;
      if ("twin" in s) next.twin = s.twin ? 1 : 0;
      stageState = Object.assign({}, stageState, next);
      move(STAGE_MS, 0.25);
    },
    /** Which of the four layers is open in How it works, or -1. */
    setLayer(i) { stageState = Object.assign({}, stageState, { l0: i === 0 ? 1 : 0, l1: i === 1 ? 1 : 0, l2: i === 2 ? 1 : 0, l3: i === 3 ? 1 : 0 }); move(STAGE_MS, 0); },
    /** Element whose box the object fills on narrow screens, or null. */
    setAnchor(el) { anchorEl = el || null; wake(2); },
    reset() { stageState = {}; move(STAGE_MS, 0); },
    current: () => current
  };
}
