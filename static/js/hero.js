// Hero: a twisted vase being 3D printed layer by layer (Three.js).
// A clipping plane rises with the print head; the nozzle traces the current layer's outline.
import * as THREE from 'https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js';

const stage = document.getElementById('hero-stage');
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)').matches;
const pctEl = document.getElementById('print-pct'), barEl = document.getElementById('print-bar'),
      layerEl = document.getElementById('print-layer');

const LAYERS = 160, H = 2.6, SEG = 160;
const PRINT_SECONDS = 10, HOLD_SECONDS = 2.5;
const FILAMENTS = [0xf73803, 0x7a5cff, 0x19b39b, 0xd4a72c, 0xff7eb6];

// radius of the vase at height fraction v (0..1) and angle a
function radius(v, a) {
  const profile = 0.62 + 0.42 * Math.sin(Math.PI * (v * 0.85 + 0.08)) - 0.1 * v;
  const ribs = 1 + 0.075 * Math.cos(7 * a + v * 5.5);   // 7 twisted ribs
  return profile * ribs;
}

function vaseGeometry() {
  const pos = [], uv = [], idx = [];
  for (let j = 0; j <= LAYERS; j++) {
    const v = j / LAYERS;
    for (let i = 0; i <= SEG; i++) {
      const a = (i / SEG) * Math.PI * 2, r = radius(v, a);
      pos.push(Math.cos(a) * r, v * H, Math.sin(a) * r);
      uv.push(i / SEG, v);
    }
  }
  const row = SEG + 1;
  for (let j = 0; j < LAYERS; j++) {
    for (let i = 0; i < SEG; i++) {
      const a = j * row + i, b = a + row;
      idx.push(a, b, a + 1, b, b + 1, a + 1);
    }
  }
  // closed bottom
  const center = pos.length / 3;
  pos.push(0, 0, 0); uv.push(0.5, 0);
  for (let i = 0; i < SEG; i++) idx.push(center, i + 1, i);
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
  g.setIndex(idx);
  g.computeVertexNormals();
  return g;
}

// one stripe per layer: bump map for visible layer lines
function layerTexture() {
  const c = document.createElement('canvas');
  c.width = 4; c.height = 16;
  const ctx = c.getContext('2d');
  const grd = ctx.createLinearGradient(0, 0, 0, 16);
  grd.addColorStop(0, '#555'); grd.addColorStop(0.5, '#fff'); grd.addColorStop(1, '#555');
  ctx.fillStyle = grd; ctx.fillRect(0, 0, 4, 16);
  const t = new THREE.CanvasTexture(c);
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.repeat.set(1, LAYERS);
  return t;
}

function fallback() {
  const d = document.createElement('div');
  d.className = 'stage-fallback';
  stage.appendChild(d);
}

function start() {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: 'low-power' });
  } catch (e) {
    return fallback();
  }
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.localClippingEnabled = true;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  stage.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(32, 1, 0.1, 100);

  scene.add(new THREE.HemisphereLight(0xfff4ea, 0x8a7f99, 1.4));
  const key = new THREE.DirectionalLight(0xffffff, 2.4);
  key.position.set(4, 6, 5);
  scene.add(key);
  const rim = new THREE.DirectionalLight(0x9b86ff, 1.6);
  rim.position.set(-5, 3, -4);
  scene.add(rim);

  // build plate
  const plate = new THREE.Mesh(
    new THREE.CylinderGeometry(1.75, 1.75, 0.1, 64),
    new THREE.MeshStandardMaterial({ color: 0x2a2b31, roughness: 0.55, metalness: 0.35 }));
  plate.position.y = -0.05;
  scene.add(plate);
  const ring = new THREE.Mesh(new THREE.TorusGeometry(1.75, 0.025, 8, 96),
    new THREE.MeshStandardMaterial({ color: 0xf73803, emissive: 0xf73803, emissiveIntensity: 0.6 }));
  ring.rotation.x = Math.PI / 2;
  scene.add(ring);

  // the print
  const clip = new THREE.Plane(new THREE.Vector3(0, -1, 0), 0);  // keeps everything below `constant`
  const bump = layerTexture();
  const mat = new THREE.MeshStandardMaterial({
    color: FILAMENTS[0], roughness: 0.42, metalness: 0.08, side: THREE.DoubleSide,
    bumpMap: bump, bumpScale: 0.6, clippingPlanes: [clip],
  });
  const vase = new THREE.Mesh(vaseGeometry(), mat);
  scene.add(vase);

  // print head: carriage + nozzle + hot glowing tip
  const head = new THREE.Group();
  const body = new THREE.Mesh(new THREE.BoxGeometry(0.36, 0.26, 0.36),
    new THREE.MeshStandardMaterial({ color: 0xe9e6df, roughness: 0.35, metalness: 0.2 }));
  body.position.y = 0.38;
  const stripe = new THREE.Mesh(new THREE.BoxGeometry(0.365, 0.05, 0.365),
    new THREE.MeshStandardMaterial({ color: 0xf73803, roughness: 0.4 }));
  stripe.position.y = 0.3;
  const nozzle = new THREE.Mesh(new THREE.ConeGeometry(0.09, 0.2, 24),
    new THREE.MeshStandardMaterial({ color: 0xd9a441, roughness: 0.25, metalness: 0.9 }));
  nozzle.rotation.x = Math.PI;
  nozzle.position.y = 0.16;
  const tip = new THREE.Mesh(new THREE.SphereGeometry(0.035, 16, 16),
    new THREE.MeshBasicMaterial({ color: 0xffb36b }));
  tip.position.y = 0.05;
  const glow = new THREE.PointLight(0xff7a2a, 2.2, 1.6);
  glow.position.y = 0.02;
  head.add(body, stripe, nozzle, tip, glow);
  scene.add(head);

  function resize() {
    const w = stage.clientWidth, h = stage.clientHeight;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
  new ResizeObserver(resize).observe(stage);
  resize();

  let cycle = 0, t0 = performance.now(), visible = true, mx = 0, my = 0, cmx = 0, cmy = 0;
  stage.closest('.hero').addEventListener('pointermove', e => {
    mx = e.clientX / innerWidth - 0.5;
    my = e.clientY / innerHeight - 0.5;
  });
  new IntersectionObserver(([en]) => { visible = en.isIntersecting; if (visible) requestAnimationFrame(frame); })
    .observe(stage);

  function updateUi(p) {
    const pct = Math.round(p * 100);
    if (pctEl) pctEl.textContent = pct + '%';
    if (barEl) barEl.style.width = pct + '%';
    if (layerEl) layerEl.textContent = Math.round(p * LAYERS);
  }

  function frame(now) {
    if (!visible) return;
    const t = (now - t0) / 1000;
    let p;
    if (reduceMotion) {
      p = 1;
    } else if (t < PRINT_SECONDS) {
      p = t / PRINT_SECONDS;
    } else if (t < PRINT_SECONDS + HOLD_SECONDS) {
      p = 1;
    } else {  // next print, next filament colour
      t0 = now;
      cycle = (cycle + 1) % FILAMENTS.length;
      mat.color.setHex(FILAMENTS[cycle]);
      p = 0;
    }
    const height = p * H;
    clip.constant = height + 0.001;

    // nozzle traces the current layer, a few laps per layer
    const a = (now / 1000) * 9;
    const v = Math.min(p, 1);
    const r = radius(v, a);
    const printing = p < 1 && !reduceMotion;
    const tx = printing ? Math.cos(a) * r : 0, tz = printing ? Math.sin(a) * r : 0;
    const ty = printing ? height + 0.02 : H + 0.6;
    head.position.x += (tx - head.position.x) * 0.35;
    head.position.z += (tz - head.position.z) * 0.35;
    head.position.y += (ty - head.position.y) * 0.08;
    tip.visible = glow.visible = printing;

    // slow orbit + mouse parallax
    cmx += (mx - cmx) * 0.05; cmy += (my - cmy) * 0.05;
    const orbit = reduceMotion ? 0.6 : now / 9000 + cmx * 0.8;
    camera.position.set(Math.sin(orbit) * 7.4, 2.4 - cmy * 1.2, Math.cos(orbit) * 7.4);
    camera.lookAt(0, 1.15, 0);

    updateUi(p);
    renderer.render(scene, camera);
    if (!reduceMotion) requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
}

try { start(); } catch (e) { console.error(e); fallback(); }
