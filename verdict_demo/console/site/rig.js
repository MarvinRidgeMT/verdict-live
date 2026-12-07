/* Verdict Console — the hero scene.
 *
 * One low-poly desk-free shot: a monitor whose screen plays a single incident
 * through the six stages, and a tower whose status lights follow it. Scroll
 * scrubs the incident, the pointer tilts the camera, nothing loops on its own.
 *
 * Deliberate limits: procedural geometry only (no model files), one canvas,
 * renders only while something is moving, and every non-interactive case
 * (phones, reduced motion, no WebGL, ?static=1) shows img/rig.svg instead.
 * Text and numbers on this page are always HTML; the scene is the visual layer.
 */

const stage = document.querySelector("[data-rig]");
const canvas = document.getElementById("rig");

const STAGES = [
  ["Alert", "crash loop", "#B91C1C"],
  ["Evidence", "3 logs", "#6B7280"],
  ["Cause", "24Mi limit", "#111827"],
  ["Gate", "6 checks", "#111827"],
  ["Approval", "automatic", "#B45309"],
  ["Verify", "fixed", "#15803D"],
];

function clamp(v, lo, hi) {
  return v < lo ? lo : v > hi ? hi : v;
}

function showPoster() {
  if (!stage) return;
  stage.classList.add("is-static");
  if (canvas) canvas.remove();
}

const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
const narrow = window.matchMedia("(max-width: 560px)").matches;
const forced = new URLSearchParams(location.search).get("static") === "1";

if (!stage || !canvas || reduced || narrow || forced) {
  showPoster();
} else {
  // Loaded only when the scene will actually run: phones never download three.js.
  import("./vendor/three.module.min.js").then(run).catch(showPoster);
}

function run(THREE) {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: true,
      preserveDrawingBuffer: true,
    });
  } catch (err) {
    showPoster();
    return;
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog(0x0b0e14, 4.4, 9.6);
  const camera = new THREE.PerspectiveCamera(30, 16 / 10, 0.1, 40);

  /* ---------- screen texture: the incident, ticked off stage by stage ---------- */
  const sheet = document.createElement("canvas");
  sheet.width = 1024;
  sheet.height = 640;
  const pen = sheet.getContext("2d");
  const texture = new THREE.CanvasTexture(sheet);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());

  function drawScreen(p) {
    const shown = clamp(Math.floor(p * STAGES.length) + 1, 1, STAGES.length);
    const W = sheet.width;

    pen.fillStyle = "#FFFFFF";
    pen.fillRect(0, 0, W, sheet.height);

    pen.textBaseline = "alphabetic";
    pen.fillStyle = "#111827";
    pen.font = "600 40px system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif";
    pen.fillText("verdict", 52, 62);
    pen.fillStyle = "#9AA3B2";
    pen.font = "400 24px ui-monospace, SFMono-Regular, Menlo, monospace";
    pen.fillText("inc-3f9a1c0b", 52, 94);
    pen.textAlign = "right";
    pen.fillText("tier 0", W - 52, 62);
    pen.textAlign = "left";
    pen.strokeStyle = "#E5E7EB";
    pen.lineWidth = 3;
    pen.beginPath();
    pen.moveTo(52, 120);
    pen.lineTo(W - 52, 120);
    pen.stroke();

    let y = 184;
    STAGES.forEach(([name, value, color], i) => {
      const done = i < shown;
      const now = i === shown - 1;
      if (now) {
        pen.globalAlpha = 0.16;
        pen.fillStyle = color;
        pen.beginPath();
        pen.arc(68, y - 14, 24, 0, Math.PI * 2);
        pen.fill();
        pen.globalAlpha = 1;
      }
      pen.fillStyle = done ? color : "#E2E6EC";
      pen.beginPath();
      pen.arc(68, y - 14, 11, 0, Math.PI * 2);
      pen.fill();

      pen.fillStyle = done ? "#6B7280" : "#DCE1E8";
      pen.font = "400 32px system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif";
      pen.fillText(name, 100, y);

      pen.textAlign = "right";
      pen.fillStyle = done ? "#111827" : "#E2E6EC";
      pen.font = "400 30px ui-monospace, SFMono-Regular, Menlo, monospace";
      pen.fillText(value, W - 52, y);
      pen.textAlign = "left";

      y += 68;
    });

    texture.needsUpdate = true;
  }

  /* ---------- materials ---------- */
  const inkMat = new THREE.MeshStandardMaterial({ color: 0x2c3545, roughness: 0.62, metalness: 0.22 });
  const darkMat = new THREE.MeshStandardMaterial({ color: 0x232c3a, roughness: 0.68, metalness: 0.20 });
  const screenMat = new THREE.MeshBasicMaterial({ map: texture, color: 0xf2f4f8 });

  /* ---------- floor: a soft shadow and a grid, no desk slab ---------- */
  const shadowSheet = document.createElement("canvas");
  shadowSheet.width = 256;
  shadowSheet.height = 128;
  const sctx = shadowSheet.getContext("2d");
  const grad = sctx.createRadialGradient(128, 64, 4, 128, 64, 120);
  grad.addColorStop(0, "rgba(0, 0, 0, .55)");
  grad.addColorStop(0.55, "rgba(0, 0, 0, .22)");
  grad.addColorStop(1, "rgba(0, 0, 0, 0)");
  sctx.fillStyle = grad;
  sctx.fillRect(0, 0, 256, 128);
  const shadowTex = new THREE.CanvasTexture(shadowSheet);

  const shadow = new THREE.Mesh(
    new THREE.PlaneGeometry(3.4, 1.7),
    new THREE.MeshBasicMaterial({ map: shadowTex, transparent: true, depthWrite: false })
  );
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.set(-0.1, 0.002, 0.02);
  scene.add(shadow);

  const pool = new THREE.Mesh(
    new THREE.PlaneGeometry(6, 3.4),
    new THREE.MeshBasicMaterial({
      map: shadowTex,
      transparent: true,
      depthWrite: false,
      color: 0x8fa8cf,
      blending: THREE.AdditiveBlending,
      opacity: 0.16,
    })
  );
  pool.rotation.x = -Math.PI / 2;
  pool.position.set(-0.2, 0.001, 0);
  scene.add(pool);

  const grid = new THREE.GridHelper(14, 28, 0x6c7f9e, 0x334257);
  grid.position.set(-0.1, 0, 0);
  grid.material.transparent = true;
  grid.material.opacity = 0.3;
  scene.add(grid);

  // the screen's own light, thrown onto the backdrop behind the monitor
  const glow = new THREE.Mesh(
    new THREE.PlaneGeometry(2.9, 2.0),
    new THREE.MeshBasicMaterial({
      map: shadowTex,
      color: 0xbcd2f6,
      transparent: true,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      opacity: 0.3,
    })
  );
  glow.position.set(-0.36, 1.02, -0.55);
  scene.add(glow);

  /* ---------- monitor ---------- */
  const monitor = new THREE.Group();
  monitor.position.set(-0.36, 0, -0.25);

  const bezel = new THREE.Mesh(new THREE.BoxGeometry(1.94, 1.24, 0.08), inkMat);
  bezel.position.set(0, 1.02, 0);
  monitor.add(bezel);

  const screen = new THREE.Mesh(new THREE.PlaneGeometry(1.8, 1.1), screenMat);
  screen.position.set(0, 1.02, 0.042);
  monitor.add(screen);

  const neck = new THREE.Mesh(new THREE.BoxGeometry(0.15, 0.42, 0.14), darkMat);
  neck.position.set(0, 0.42, -0.03);
  monitor.add(neck);

  const foot = new THREE.Mesh(new THREE.BoxGeometry(0.8, 0.05, 0.42), darkMat);
  foot.position.set(0, 0.19, -0.03);
  monitor.add(foot);
  scene.add(monitor);

  /* ---------- tower + six status lights ---------- */
  const tower = new THREE.Mesh(new THREE.BoxGeometry(0.64, 1.2, 0.62), darkMat);
  tower.position.set(0.98, 0.6, -0.42);
  scene.add(tower);

  const stripe = new THREE.Mesh(
    new THREE.BoxGeometry(0.52, 0.02, 0.012),
    new THREE.MeshBasicMaterial({ color: 0x2a3340 })
  );
  stripe.position.set(0.98, 1.11, -0.108);
  scene.add(stripe);

  const offColor = new THREE.Color(0x28323f);
  const lights = STAGES.map(([, , color], i) => {
    const dot = new THREE.Mesh(
      new THREE.BoxGeometry(0.18, 0.055, 0.02),
      new THREE.MeshBasicMaterial({ color: offColor.clone() })
    );
    dot.position.set(0.76, 0.96 - i * 0.1, -0.105);
    dot.userData.color = new THREE.Color(color);
    scene.add(dot);
    return dot;
  });

  /* ---------- lights ---------- */
  scene.add(new THREE.HemisphereLight(0xdbe4f2, 0x0a0f1a, 2.0));
  const key = new THREE.DirectionalLight(0xffffff, 3.1);
  key.position.set(2.2, 3.6, 3.2);
  scene.add(key);
  const rim = new THREE.DirectionalLight(0x9a8cff, 1.5);
  rim.position.set(-3, 1.8, -2.2);
  scene.add(rim);
  const edge = new THREE.DirectionalLight(0xcfdcf2, 1.0);
  edge.position.set(-2.4, 1.3, 2.2);
  scene.add(edge);

  /* ---------- camera choreography ---------- */
  const LOOK = new THREE.Vector3(0.26, 0.86, -0.16);
  const START_X = 0.56;
  const END_X = 0.38;
  const START_Y = 1.54;
  const END_Y = 1.42;
  let baseDist = 3.6;

  // Keep the rig framed the same way at any panel shape: fit ~3.5 units of
  // width, never less than 1.92 units of height (the monitor is 1.64 tall).
  function fitCamera() {
    const half = Math.tan((camera.fov * Math.PI) / 360);
    const byWidth = 3.5 / (2 * half * camera.aspect);
    const byHeight = 2.18 / (2 * half);
    baseDist = Math.max(byWidth, byHeight);
  }

  /* ---------- state ---------- */
  const PLAY_SECONDS = 6.0; // one incident, start to finish, then it holds
  // ?t=0.7 holds a single frame (for screenshots and reviews); otherwise it plays once.
  const held = Number.parseFloat(new URLSearchParams(location.search).get("t"));
  const hold = Number.isFinite(held) ? clamp(held, 0, 1) : null;
  let t = hold === null ? 0 : hold; // 0..1 through the incident
  let playing = false;
  let shownStage = -1;
  let px = 0;
  let py = 0;
  let pointerX = 0;
  let pointerY = 0;
  let running = false;
  let needsResize = true;
  let lastFrame = 0;

  function applyFrame(value) {
    const startZ = baseDist * 1.05;
    const endZ = baseDist * 0.96;
    camera.position.set(
      START_X + (END_X - START_X) * value + px * 0.2,
      START_Y + (END_Y - START_Y) * value - py * 0.07,
      startZ + (endZ - startZ) * value
    );
    camera.lookAt(LOOK);

    const shown = Math.min(STAGES.length, Math.floor(value * STAGES.length) + 1);
    if (shown !== shownStage) {
      shownStage = shown;
      drawScreen(value);
      lights.forEach((dot, i) => {
        dot.material.color.copy(i < shown ? dot.userData.color : offColor);
      });
    }
    renderer.render(scene, camera);
  }

  function resize() {
    const r = stage.getBoundingClientRect();
    const w = Math.max(1, Math.round(r.width));
    const h = Math.max(1, Math.round(r.height));
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    fitCamera();
    shownStage = -1;
  }

  function tick(now) {
    if (needsResize) {
      needsResize = false;
      resize();
    }
    const dt = lastFrame ? Math.min((now - lastFrame) / 1000, 0.05) : 0;
    lastFrame = now;
    if (playing) {
      t = Math.min(1, t + dt / PLAY_SECONDS);
      if (t === 1) playing = false;
    }

    px += (pointerX - px) * 0.09;
    py += (pointerY - py) * 0.09;
    const still = Math.abs(pointerX - px) < 0.001 && Math.abs(pointerY - py) < 0.001;

    applyFrame(t);

    if (!playing && still && !needsResize) {
      running = false;
      lastFrame = 0;
      stage.classList.add("is-live");
    } else {
      requestAnimationFrame(tick);
    }
  }

  function kick() {
    if (!running) {
      running = true;
      requestAnimationFrame(tick);
    }
  }

  if (window.ResizeObserver) {
    new ResizeObserver(() => {
      needsResize = true;
      kick();
    }).observe(stage);
  } else {
    window.addEventListener("resize", () => {
      needsResize = true;
      kick();
    });
  }

  stage.addEventListener(
    "pointermove",
    (e) => {
      if (playing) return; // let the reveal finish before it answers the pointer
      const r = stage.getBoundingClientRect();
      pointerX = ((e.clientX - r.left) / r.width) * 2 - 1;
      pointerY = ((e.clientY - r.top) / r.height) * 2 - 1;
      kick();
    },
    { passive: true }
  );

  stage.addEventListener("pointerleave", () => {
    pointerX = 0;
    pointerY = 0;
    kick();
  });

  // Play the incident once, the first time the hero is on screen.
  let started = false;
  function start() {
    if (started || hold !== null) return;
    started = true;
    playing = true;
    kick();
  }

  if ("IntersectionObserver" in window) {
    new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            kick();
            setTimeout(start, 500);
          } else {
            running = false;
          }
        });
      },
      { threshold: 0.35 }
    ).observe(stage);
  } else {
    start();
  }

  resize();
  applyFrame(t);
  stage.classList.add("is-live");
  kick();
}
