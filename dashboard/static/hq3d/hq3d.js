// TITAN CAPITAL AI — 3D virtual headquarters (Three.js r187, vendored; no CDN, no paid service).
//
// Honesty rules enforced here:
//  * A human figure is placed in an office ONLY for an agent that the API reports as running now or as having
//    logged a task in the last `recent_window_min` minutes (task_log). No other people are drawn.
//  * Office lights/status come from the unit's measured state; market-bound offices follow the official
//    calendar + feed health returned by /api/hq (open / closed / data_outage / not_configured).
//  * The review hall seats five reviewers ONLY when a review_board decision is recorded, and shows that
//    decision's own votes and notes. Otherwise the hall is empty and says so.
//  * Architecture and furniture are illustrative.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import * as SkeletonUtils from 'three/addons/utils/SkeletonUtils.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';

const V = '2';                                   // asset version (cache busting)
const MODELS = '/static/hq3d/models/';
// Microsoft Rocketbox avatars (MIT). g = which animation set the skeleton uses.
const AVATARS = [
  { file: 'business_male_01.glb', g: 'm' }, { file: 'business_female_01.glb', g: 'f' },
  { file: 'business_male_02.glb', g: 'm' }, { file: 'business_female_02.glb', g: 'f' },
  { file: 'business_male_04.glb', g: 'm' }, { file: 'business_female_03.glb', g: 'f' },
];

// --------------------------------------------------------------------------------------------- layout (meters)
const W = 40, D = 24, X0 = -W / 2, ZF = -12, ZB = 12;          // footprint; ZF = front facade
const GH = 5.0, FH = 3.6;                                        // ground-floor and office-floor heights
const floorY = n => (n === 0 ? 0 : GH + (n - 1) * FH);           // n = 0 (lobby) .. 4
const ROOF_Y = floorY(4) + FH;
const OFF_W = 8, OFF_Z0 = ZF + 0.3, OFF_Z1 = -2.2;               // office band along the facade
const officeX = i => X0 + OFF_W * i + OFF_W / 2;                  // i = 0..4
const CORE = { x0: -3.2, x1: 3.2, z0: 1.2, z1: 7.5 };            // lifts + stairs

const COLORS = { running: 0x4f8cff, idle: 0x2fbf71, blocked: 0xe7b43a, error: 0xef4d5a, never_activated: 0x6b7690,
  open: 0x2fbf71, closed: 0x6b7690, data_outage: 0xe7b43a, not_configured: 0x8a6bd6 };

// --------------------------------------------------------------------------------------------- tiny helpers
const canvas = (w, h) => { const c = document.createElement('canvas'); c.width = w; c.height = h; return c; };
function noiseTex(base, spots, n, size = 256, repeat = 1) {
  const c = canvas(size, size), g = c.getContext('2d');
  g.fillStyle = base; g.fillRect(0, 0, size, size);
  for (let i = 0; i < n; i++) { g.fillStyle = spots[i % spots.length]; g.globalAlpha = Math.random() * 0.35;
    const r = Math.random() * 2.2 + 0.4; g.fillRect(Math.random() * size, Math.random() * size, r, r); }
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.repeat.set(repeat, repeat);
  t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4; return t;
}
function woodTex(base = '#7a4e2f', line = '#5a3620', size = 512) {
  const c = canvas(size, size), g = c.getContext('2d');
  g.fillStyle = base; g.fillRect(0, 0, size, size);
  for (let y = 0; y < size; y += 2) { g.globalAlpha = 0.08 + 0.12 * Math.abs(Math.sin(y * 0.07 + Math.sin(y * 0.013) * 3));
    g.fillStyle = line; g.fillRect(0, y, size, 1 + (Math.random() < 0.1 ? 1 : 0)); }
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 4; return t;
}
function tilesTex(base, grout, n = 8, size = 512) {
  const c = canvas(size, size), g = c.getContext('2d'); g.fillStyle = base; g.fillRect(0, 0, size, size);
  for (let i = 0; i < 3000; i++) { g.globalAlpha = Math.random() * 0.06; g.fillStyle = i % 2 ? '#fff' : '#000';
    g.fillRect(Math.random() * size, Math.random() * size, 3, 3); }
  g.globalAlpha = 1; g.strokeStyle = grout; g.lineWidth = 2; const s = size / n;
  for (let i = 0; i <= n; i++) { g.beginPath(); g.moveTo(i * s, 0); g.lineTo(i * s, size); g.stroke();
    g.beginPath(); g.moveTo(0, i * s); g.lineTo(size, i * s); g.stroke(); }
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 8; return t;
}
const FONT = '"Segoe UI","Noto Sans Arabic","Noto Naskh Arabic",Tahoma,"DejaVu Sans",sans-serif';
// Text panel as a texture. lines = [{t, size, color, bold}], rtl handled by the browser's shaping.
function textCanvas(lines, w, h, { bg = 'rgba(12,18,30,.92)', border = null, rtl = true, align = 'center', pad = 18 } = {}) {
  const c = canvas(w, h), g = c.getContext('2d');
  if (bg) { g.fillStyle = bg; g.fillRect(0, 0, w, h); }
  if (border) { g.strokeStyle = border; g.lineWidth = 6; g.strokeRect(3, 3, w - 6, h - 6); }
  g.direction = rtl ? 'rtl' : 'ltr'; g.textAlign = align; g.textBaseline = 'middle';
  const total = lines.reduce((s, l) => s + l.size * 1.3, 0); let y = (h - total) / 2;
  for (const l of lines) { g.font = `${l.bold ? 700 : 400} ${l.size}px ${FONT}`; g.fillStyle = l.color || '#e6ebf5';
    const x = align === 'center' ? w / 2 : (rtl ? w - pad : pad);
    y += l.size * 0.65; g.fillText(String(l.t ?? ''), x, y, w - pad * 2); y += l.size * 0.65; }
  return c;
}
function canvasTex(c) { const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.anisotropy = 4; return t; }

// Static geometry is merged per material per group to keep draw calls low.
class Batch {
  constructor() { this.parts = new Map(); }
  add(geo, mat, m) { const g = geo.clone().applyMatrix4(m); if (!this.parts.has(mat)) this.parts.set(mat, []);
    this.parts.get(mat).push(g.index ? g.toNonIndexed() : g); }
  box(mat, w, h, d, x, y, z, ry = 0) {
    this.add(BOX, mat, new THREE.Matrix4().compose(new THREE.Vector3(x, y, z), new THREE.Quaternion().setFromEuler(new THREE.Euler(0, ry, 0)), new THREE.Vector3(w, h, d))); }
  cyl(mat, r, h, x, y, z, sx = 1, sz = 1) {
    this.add(CYL, mat, new THREE.Matrix4().compose(new THREE.Vector3(x, y, z), new THREE.Quaternion(), new THREE.Vector3(r * sx, h, r * sz))); }
  flush(parent, { cast = false, receive = true } = {}) {
    for (const [mat, gs] of this.parts) { const m = new THREE.Mesh(mergeGeometries(gs, false), mat);
      m.castShadow = cast; m.receiveShadow = receive; m.matrixAutoUpdate = false; m.updateMatrix(); parent.add(m);
      gs.forEach(g => g.dispose()); }
    this.parts.clear();
  }
}
const BOX = new THREE.BoxGeometry(1, 1, 1);
const CYL = new THREE.CylinderGeometry(1, 1, 1, 28);
const LEAF = new THREE.IcosahedronGeometry(1, 1);

// --------------------------------------------------------------------------------------------- the scene
export function createHQ(host, opts) {
  const S = { lang: opts.lang || 'ar', t: opts.t, data: null, onUnit: opts.onUnit || (() => {}),
    reduced: !!opts.reducedMotion, view: 'exterior', focusFloor: null, figures: new Map(), hall: [],
    disposed: false, needsRender: true, assets: { status: 'idle', loaded: 0, total: 0 } };

  // ---- renderer / camera
  const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));
  renderer.outputColorSpace = THREE.SRGBColorSpace; renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.0; renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFShadowMap;
  renderer.domElement.setAttribute('aria-hidden', 'true');
  renderer.domElement.className = 'hq3d-canvas';
  host.appendChild(renderer.domElement);
  const scene = new THREE.Scene();
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  { const c = canvas(4, 256), g = c.getContext('2d'), gr = g.createLinearGradient(0, 0, 0, 256);
    gr.addColorStop(0, '#5d86b8'); gr.addColorStop(0.55, '#a9c3dc'); gr.addColorStop(1, '#e8e2d6');
    g.fillStyle = gr; g.fillRect(0, 0, 4, 256); const t = canvasTex(c); scene.background = t; }
  scene.fog = new THREE.Fog(0xc9d6e2, 90, 260);
  const camera = new THREE.PerspectiveCamera(42, 1, 0.1, 600);
  camera.position.set(-30, 13, -56);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.target.set(0, 10, 0); controls.enableDamping = !S.reduced; controls.dampingFactor = 0.08;
  controls.maxPolarAngle = Math.PI * 0.495; controls.minDistance = 4; controls.maxDistance = 140;
  controls.keyPanSpeed = 20; controls.listenToKeyEvents(host);
  controls.addEventListener('change', () => { S.needsRender = true; });

  // ---- lights
  scene.add(new THREE.HemisphereLight(0xdfe9ff, 0x8a7a66, 0.55));
  const sun = new THREE.DirectionalLight(0xfff1dc, 2.4); sun.position.set(-40, 60, -45); sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048); Object.assign(sun.shadow.camera, { left: -40, right: 40, top: 40, bottom: -40, near: 10, far: 160 });
  sun.shadow.bias = -0.0004; sun.shadow.normalBias = 0.03; scene.add(sun);

  // ---- materials
  const M = {
    stone: new THREE.MeshStandardMaterial({ map: noiseTex('#d6cdbb', ['#b9ae98', '#efe8da', '#a39882'], 9000, 256, 1), roughness: 0.72 }),
    stoneDark: new THREE.MeshStandardMaterial({ color: 0x3b3a39, roughness: 0.55, metalness: 0.1 }),
    paving: new THREE.MeshStandardMaterial({ map: (() => { const t = tilesTex('#cfc6b4', '#a99f8b', 6); t.repeat.set(14, 10); return t; })(), roughness: 0.8 }),
    lawn: new THREE.MeshStandardMaterial({ color: 0x5f7f45, roughness: 0.95 }),
    road: new THREE.MeshStandardMaterial({ color: 0x3c3f44, roughness: 0.9 }),
    lobbyFloor: new THREE.MeshStandardMaterial({ map: (() => { const t = tilesTex('#e9e3d6', '#cfc6b4', 4); t.repeat.set(10, 6); return t; })(), roughness: 0.25, metalness: 0.05 }),
    officeFloor: new THREE.MeshStandardMaterial({ map: (() => { const t = woodTex('#a77a52', '#7d5533'); t.repeat.set(8, 8); return t; })(), roughness: 0.5 }),
    carpet: new THREE.MeshStandardMaterial({ map: noiseTex('#4a515c', ['#3d434c', '#59616d'], 6000, 256, 6), roughness: 1 }),
    slab: new THREE.MeshStandardMaterial({ color: 0xe9e6df, roughness: 0.85 }),
    ceiling: new THREE.MeshStandardMaterial({ color: 0xf2f0ea, roughness: 0.95 }),
    wood: new THREE.MeshStandardMaterial({ map: woodTex(), roughness: 0.45 }),
    woodLight: new THREE.MeshStandardMaterial({ map: woodTex('#b8875a', '#8d633d'), roughness: 0.5 }),
    metal: new THREE.MeshStandardMaterial({ color: 0x2f2b28, metalness: 0.85, roughness: 0.32 }),
    bronze: new THREE.MeshStandardMaterial({ color: 0xa08a6a, metalness: 0.85, roughness: 0.3 }),
    chrome: new THREE.MeshStandardMaterial({ color: 0xc8ccd2, metalness: 1, roughness: 0.18 }),
    fabric: new THREE.MeshStandardMaterial({ color: 0x23272f, roughness: 0.92 }),
    leather: new THREE.MeshStandardMaterial({ color: 0x5b3a26, roughness: 0.6 }),
    sofa: new THREE.MeshStandardMaterial({ color: 0x8d8475, roughness: 0.95 }),
    plastic: new THREE.MeshStandardMaterial({ color: 0x15181d, roughness: 0.4, metalness: 0.2 }),
    plant: new THREE.MeshStandardMaterial({ color: 0x3f6b35, roughness: 0.85 }),
    leaf: new THREE.MeshStandardMaterial({ color: 0x4b7a3c, roughness: 0.8, flatShading: true }),
    pot: new THREE.MeshStandardMaterial({ color: 0x2b2c2e, roughness: 0.6 }),
    glass: new THREE.MeshPhysicalMaterial({ color: 0x9fc0d4, metalness: 0, roughness: 0.04, transparent: true, opacity: 0.22,
      envMapIntensity: 1.4, side: THREE.DoubleSide, depthWrite: false }),
    glassInt: new THREE.MeshPhysicalMaterial({ color: 0xeaf2f6, roughness: 0.1, transparent: true, opacity: 0.12,
      side: THREE.DoubleSide, depthWrite: false }),
    frosted: new THREE.MeshStandardMaterial({ color: 0xf3f6f8, roughness: 0.9, transparent: true, opacity: 0.55, depthWrite: false }),
    screenOff: new THREE.MeshStandardMaterial({ color: 0x0a0c10, roughness: 0.2, metalness: 0.3 }),
    lift: new THREE.MeshStandardMaterial({ color: 0xa9adb3, metalness: 0.9, roughness: 0.25 }),
  };

  const root = new THREE.Group(); scene.add(root);
  const floors = [];                     // floors[n] = Group (0 = lobby)
  const hits = [];                       // pick targets {mesh, kind, key}
  const offices = {};                    // unit key -> {panels, strip, screenTex, wallTex, signTex, floor, i, seats}
  let hallUI = null;

  // ---- site
  { const b = new Batch();
    b.box(M.lawn, 220, 0.2, 200, 0, -0.15, 20); b.box(M.road, 220, 0.05, 14, 0, -0.02, -40);
    b.box(M.paving, 66, 0.1, 44, 0, 0.0, 0);
    // planters with hedges along the plaza
    for (const x of [-26, -14, 14, 26]) { b.box(M.stone, 7, 0.7, 2.2, x, 0.35, -20); b.box(M.plant, 6.4, 0.6, 1.6, x, 0.95, -20); }
    // street lamps
    for (const x of [-30, -10, 10, 30]) { b.cyl(M.metal, 0.08, 6, x, 3, -31); b.box(M.metal, 1.2, 0.12, 0.25, x + 0.5, 6, -31); }
    b.flush(root, { receive: true });
    for (const [x, z] of [[-30, -17], [30, -17], [-31, 8], [31, 8], [-22, 15], [22, 15]]) tree(x, z);
  }
  function tree(x, z) {
    const g = new THREE.Group(); g.position.set(x, 0, z);
    const trunk = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.26, 3.2, 10), M.wood); trunk.position.y = 1.6; trunk.castShadow = true; g.add(trunk);
    const leaf = new THREE.MeshStandardMaterial({ color: 0x4e7a3a, roughness: 0.9, flatShading: true });
    for (let i = 0; i < 7; i++) { const s = new THREE.Mesh(new THREE.IcosahedronGeometry(1.1 + Math.random() * 0.6, 1), leaf);
      s.position.set((Math.random() - 0.5) * 2.2, 3.6 + Math.random() * 1.6, (Math.random() - 0.5) * 2.2); s.castShadow = true; g.add(s); }
    root.add(g);
  }

  // ---- building shell, per floor
  for (let n = 0; n <= 4; n++) {
    const fg = new THREE.Group(); fg.name = 'floor' + n; fg.userData.floor = n; floors.push(fg); root.add(fg);
    const y = floorY(n), h = n === 0 ? GH : FH, b = new Batch(), bs = new Batch(), bc = new Batch(), bf = new Batch();
    // slab + ceiling
    bs.box(M.slab, W + 0.6, 0.35, D + 0.6, 0, y - 0.175 + (n === 0 ? 0.35 : 0), 0);
    b.box(n === 0 ? M.lobbyFloor : M.officeFloor, W - 0.2, 0.02, D - 0.2, 0, y + 0.01 + (n === 0 ? 0.35 : 0), 0);
    bc.box(M.ceiling, W - 0.2, 0.05, D - 0.2, 0, y + h - 0.32, 0);
    // stone corner piers + slab edge band (facade rhythm)
    for (const cx of [X0, -X0]) for (const cz of [ZF, ZB]) bs.box(n === 0 ? M.stone : M.stoneDark, 1.2, h, 1.2, cx, y + h / 2, cz);
    bf.box(M.stoneDark, W + 1, 0.5, 0.6, 0, y + h - 0.1, ZF - 0.05); bs.box(M.stoneDark, W + 1, 0.5, 0.6, 0, y + h - 0.1, ZB + 0.05);
    bs.box(M.stoneDark, 0.6, 0.5, D + 1, X0 - 0.05, y + h - 0.1, 0); bs.box(M.stoneDark, 0.6, 0.5, D + 1, -X0 + 0.05, y + h - 0.1, 0);
    // curtain wall: glass + bronze vertical fins
    const gl = new THREE.Group(); gl.name = 'glass';
    const pane = (w, x, z, ry) => { const m = new THREE.Mesh(new THREE.PlaneGeometry(w, h - 0.4), M.glass); m.position.set(x, y + h / 2 - 0.1, z); m.rotation.y = ry; m.renderOrder = 2; gl.add(m); };
    pane(W - 1.2, 0, ZF, 0); pane(W - 1.2, 0, ZB, Math.PI); pane(D - 1.2, X0, 0, Math.PI / 2); pane(D - 1.2, -X0, 0, -Math.PI / 2);
    fg.add(gl);
    for (let x = X0 + 2; x < -X0 - 0.5; x += 2) { bf.box(M.bronze, 0.07, h - 0.4, 0.3, x, y + h / 2 - 0.1, ZF - 0.18); b.box(M.bronze, 0.07, h - 0.4, 0.3, x, y + h / 2 - 0.1, ZB + 0.18); }
    for (let z = ZF + 2; z < ZB - 0.5; z += 2) { b.box(M.bronze, 0.3, h - 0.4, 0.07, X0 - 0.18, y + h / 2 - 0.1, z); b.box(M.bronze, 0.3, h - 0.4, 0.07, -X0 + 0.18, y + h / 2 - 0.1, z); }
    // core (lifts) — stone clad, lift doors on the front face
    b.box(M.stone, CORE.x1 - CORE.x0, h - 0.35, CORE.z1 - CORE.z0, 0, y + (h - 0.35) / 2 + (n === 0 ? 0.35 : 0), (CORE.z0 + CORE.z1) / 2);
    for (const lx of [-1.6, 1.6]) b.box(M.lift, 1.3, 2.3, 0.05, lx, y + 1.15 + (n === 0 ? 0.35 : 0), CORE.z0 - 0.03);
    b.flush(fg); bs.flush(fg, { cast: true });
    const ceil = new THREE.Group(); ceil.name = 'ceiling'; bc.flush(ceil); fg.add(ceil);
    const fins = new THREE.Group(); fins.name = 'frontfins'; bf.flush(fins); gl.add(fins);   // hidden with the front glass
  }
  // roof + rooftop sign
  { const y = ROOF_Y, b = new Batch();
    b.box(M.slab, W + 0.6, 0.4, D + 0.6, 0, y, 0); b.box(M.stoneDark, W + 1, 1.0, 0.4, 0, y + 0.7, ZF); b.box(M.stoneDark, W + 1, 1.0, 0.4, 0, y + 0.7, ZB);
    b.box(M.stoneDark, 0.4, 1.0, D + 1, X0, y + 0.7, 0); b.box(M.stoneDark, 0.4, 1.0, D + 1, -X0, y + 0.7, 0);
    b.box(M.metal, 10, 2.2, 5, 8, y + 1.3, 7.5); b.box(M.metal, 4, 1.4, 3, -10, y + 0.9, 8);
    const roof = new THREE.Group(); roof.name = 'roof'; b.flush(roof, { cast: true }); root.add(roof); floors.push(roof);
    const sign = new THREE.Mesh(new THREE.PlaneGeometry(22, 3.3), new THREE.MeshBasicMaterial({ transparent: true, toneMapped: false }));
    sign.position.set(0, y + 3.0, ZF + 0.6); sign.rotation.y = Math.PI; roof.add(sign); S.roofSign = sign;
    const fr = new THREE.Mesh(new THREE.BoxGeometry(22.4, 3.6, 0.2), M.stoneDark); fr.position.set(0, y + 3.0, ZF + 0.75); fr.castShadow = true; roof.add(fr);
  }
  // ground podium, entrance canopy and doors
  { const b = new Batch();
    b.box(M.stone, W + 3, 0.35, D + 3, 0, 0.175, 0);
    for (let s = 0; s < 3; s++) b.box(M.stone, 12 - s * 0.6, 0.12, 1.2, 0, 0.06 + s * 0.12 - 0.12, ZF - 2.2 + s * 0.4);
    const cb = new Batch();
    cb.box(M.woodLight, 14, 0.25, 5.5, 0, GH - 0.2, ZF - 2.6); cb.box(M.bronze, 14.2, 0.35, 0.15, 0, GH - 0.2, ZF - 5.35);
    for (const x of [-6.5, 6.5]) cb.cyl(M.bronze, 0.14, GH - 0.35, x, (GH - 0.35) / 2 + 0.35, ZF - 5);

    cb.box(M.bronze, 6.4, 0.18, 0.18, 0, 3.4, ZF - 0.12);
    for (const x of [-3.1, 0, 3.1]) cb.box(M.bronze, 0.1, 3.05, 0.14, x, 1.9, ZF - 0.12);
    b.flush(floors[0], { cast: true }); cb.flush(floors[0].getObjectByName('glass'), { cast: true });
  }

  // ---- lobby (floor 0): reception, logo wall, seating, directory, review hall
  { const y = 0.35, b = new Batch(), f = floors[0];
    // reception desk: stone front, wood top
    b.box(M.stone, 6, 1.1, 0.9, 0, y + 0.55, -4.5); b.box(M.wood, 6.3, 0.06, 1.1, 0, y + 1.13, -4.45);
    b.box(M.stone, 0.9, 1.1, 2.0, -3.45, y + 0.55, -3.6); b.box(M.stone, 0.9, 1.1, 2.0, 3.45, y + 0.55, -3.6);
    // logo wall (wood slats) on the core front
    for (let x = -3.1; x <= 3.1; x += 0.22) b.box(M.wood, 0.12, 3.6, 0.12, x, y + 2.4, CORE.z0 - 0.3);
    // waiting lounge (left)
    for (const [x, z, r] of [[-13, -7, 0], [-13, -3.6, Math.PI], [-16.2, -5.3, Math.PI / 2]]) sofa(b, x, y, z, r);
    b.box(M.wood, 2.2, 0.38, 1.1, -13, y + 0.19, -5.3); b.box(M.stoneDark, 5.5, 0.02, 4.8, -13.6, y + 0.02, -5.3);
    for (const [x, z] of [[-18.6, -10.6], [-8.6, -10.6], [-18.6, 10.6], [18.6, 10.6], [5.2, -10.6]]) plant(b, x, y, z, 1.3);
    b.flush(f, { cast: false });
    // logo plaque + directory
    const logo = new THREE.Mesh(new THREE.PlaneGeometry(5.6, 1.6), new THREE.MeshBasicMaterial({ transparent: true, toneMapped: false }));
    logo.position.set(0, y + 2.55, CORE.z0 - 0.42); logo.rotation.y = Math.PI; f.add(logo); S.logo = logo;
    const dir = new THREE.Mesh(new THREE.PlaneGeometry(2.0, 2.6), new THREE.MeshBasicMaterial({ toneMapped: false }));
    dir.position.set(-5.2, y + 1.6, CORE.z0 - 0.06); dir.rotation.y = Math.PI; f.add(dir); S.directory = dir;
    const dstand = new THREE.Mesh(new THREE.BoxGeometry(2.2, 2.9, 0.08), M.metal); dstand.position.set(-5.2, y + 1.6, CORE.z0 - 0.01); f.add(dstand);
    // broker board (right of the logo wall): status from /api/hq brokers (titan.adapters.registry)
    const bb = new THREE.Mesh(new THREE.PlaneGeometry(2.6, 2.6), new THREE.MeshBasicMaterial({ toneMapped: false }));
    bb.position.set(5.4, y + 1.6, CORE.z0 - 0.06); bb.rotation.y = Math.PI; f.add(bb); S.brokerBoard = bb;
    const bstand = new THREE.Mesh(new THREE.BoxGeometry(2.8, 2.9, 0.08), M.metal); bstand.position.set(5.4, y + 1.6, CORE.z0 - 0.01); f.add(bstand);
    // review hall (right, front)
    const hx0 = 6.5, hx1 = 19.4, hz0 = ZF + 0.4, hz1 = -1.6, hcx = (hx0 + hx1) / 2, hcz = (hz0 + hz1) / 2;
    const hb = new Batch();
    hb.box(M.carpet, hx1 - hx0, 0.02, hz1 - hz0, hcx, y + 0.03, hcz);
    hb.cyl(M.wood, 1.0, 0.07, hcx, y + 0.76, hcz + 0.2, 3.0, 1.55); hb.cyl(M.metal, 0.25, 0.72, hcx - 1.6, y + 0.36, hcz + 0.2); hb.cyl(M.metal, 0.25, 0.72, hcx + 1.6, y + 0.36, hcz + 0.2);
    hb.box(M.wood, hx1 - hx0, 3.4, 0.12, hcx, y + 1.7, hz1);              // back wall (wood)
    hb.flush(f);
    const gw = new THREE.Mesh(new THREE.PlaneGeometry(hz1 - hz0, GH - 0.8), M.glassInt); gw.position.set(hx0, y + (GH - 0.8) / 2, hcz); gw.rotation.y = Math.PI / 2; f.add(gw);
    const hallScreen = new THREE.Mesh(new THREE.PlaneGeometry(4.6, 2.3), new THREE.MeshBasicMaterial({ toneMapped: false }));
    hallScreen.position.set(hcx, y + 2.0, hz1 - 0.08); hallScreen.rotation.y = Math.PI; f.add(hallScreen);
    const hallSign = new THREE.Mesh(new THREE.PlaneGeometry(6.4, 0.7), new THREE.MeshBasicMaterial({ transparent: true, toneMapped: false }));
    hallSign.position.set(hcx, y + 3.95, hz1 - 0.08); hallSign.rotation.y = Math.PI; f.add(hallSign);
    // five seats around the table (A..E), each with a vote lamp
    const seats = [];
    for (let k = 0; k < 5; k++) {
      const a = Math.PI * (0.15 + 0.7 * k / 4) + Math.PI;            // arc on the camera side of the table
      const sx = hcx + Math.cos(a) * 3.85, sz = hcz + 0.2 + Math.sin(a) * 2.25;
      const face = Math.atan2(hcx - sx, hcz + 0.2 - sz);         // direction a seated reviewer faces (the table)
      const chairG = new THREE.Group(); chairG.position.set(sx, y, sz); chairG.rotation.y = face + Math.PI; f.add(chairG);
      const cb = new Batch(); chair(cb, 0, 0, 0, 0, M.leather); cb.flush(chairG);
      const lamp = new THREE.Mesh(new THREE.SphereGeometry(0.09, 16, 12), new THREE.MeshBasicMaterial({ color: 0x555b66, toneMapped: false }));
      lamp.position.set(0, 0.79, -0.75); chairG.add(lamp);
      const tag = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, depthTest: false, toneMapped: false }));
      tag.scale.set(1.3, 0.42, 1); tag.position.set(0, 2.15, 0); tag.renderOrder = 10; chairG.add(tag);
      seats.push({ g: chairG, lamp, tag, x: sx, z: sz, face });
    }
    const hit = new THREE.Mesh(new THREE.BoxGeometry(hx1 - hx0, 3.5, hz1 - hz0), new THREE.MeshBasicMaterial({ visible: false }));
    hit.position.set(hcx, y + 1.75, hcz); f.add(hit); hits.push({ mesh: hit, kind: 'hall' });
    hallUI = { screen: hallScreen, sign: hallSign, seats, cx: hcx, cz: hcz, y };
  }
  function sofa(b, x, y, z, r) {
    const g = new THREE.Matrix4().compose(new THREE.Vector3(x, y, z), new THREE.Quaternion().setFromEuler(new THREE.Euler(0, r, 0)), new THREE.Vector3(1, 1, 1));
    const part = (w, h, d, px, py, pz, mat) => b.add(BOX, mat, g.clone().multiply(new THREE.Matrix4().compose(new THREE.Vector3(px, py, pz), new THREE.Quaternion(), new THREE.Vector3(w, h, d))));
    part(2.4, 0.42, 0.9, 0, 0.21, 0, M.sofa); part(2.4, 0.5, 0.22, 0, 0.62, 0.34, M.sofa); part(0.2, 0.32, 0.9, -1.2, 0.55, 0, M.sofa); part(0.2, 0.32, 0.9, 1.2, 0.55, 0, M.sofa);
  }
  function plant(b, x, y, z, s = 1) {
    b.cyl(M.pot, 0.3 * s, 0.55 * s, x, y + 0.275 * s, z);
    let k = Math.abs(Math.sin(x * 12.9 + z * 78.2)) * 1000;
    const rnd = () => { k = (k * 9301 + 49297) % 233280; return k / 233280; };
    for (let i = 0; i < 6; i++) { const r = (0.22 + rnd() * 0.16) * s;
      b.add(LEAF, M.leaf, new THREE.Matrix4().compose(new THREE.Vector3(x + (rnd() - 0.5) * 0.5 * s, y + (0.75 + rnd() * 0.75) * s, z + (rnd() - 0.5) * 0.5 * s),
        new THREE.Quaternion(), new THREE.Vector3(r, r * 1.15, r))); }
  }
  function chair(b, x, y, z, ry, seatMat = M.fabric) {
    const g = new THREE.Matrix4().compose(new THREE.Vector3(x, y, z), new THREE.Quaternion().setFromEuler(new THREE.Euler(0, ry, 0)), new THREE.Vector3(1, 1, 1));
    const part = (geo, w, h, d, px, py, pz, mat) => b.add(geo, mat, g.clone().multiply(new THREE.Matrix4().compose(new THREE.Vector3(px, py, pz), new THREE.Quaternion(), new THREE.Vector3(w, h, d))));
    part(BOX, 0.52, 0.08, 0.5, 0, 0.47, 0, seatMat); part(BOX, 0.5, 0.62, 0.07, 0, 0.84, 0.25, seatMat);
    part(CYL, 0.03, 0.4, 0.03, 0, 0.25, 0, M.chrome);
    for (let k = 0; k < 5; k++) { const a = k * Math.PI * 2 / 5; part(BOX, 0.05, 0.04, 0.3, Math.sin(a) * 0.15, 0.04, Math.cos(a) * 0.15, M.chrome); }
  }
  function desk(b, x, y, z, ry) {   // ry: facing direction of the person seated at it
    const g = new THREE.Matrix4().compose(new THREE.Vector3(x, y, z), new THREE.Quaternion().setFromEuler(new THREE.Euler(0, ry, 0)), new THREE.Vector3(1, 1, 1));
    const part = (w, h, d, px, py, pz, mat) => b.add(BOX, mat, g.clone().multiply(new THREE.Matrix4().compose(new THREE.Vector3(px, py, pz), new THREE.Quaternion(), new THREE.Vector3(w, h, d))));
    part(1.6, 0.04, 0.8, 0, 0.74, 0, M.woodLight); part(0.04, 0.72, 0.72, -0.76, 0.36, 0, M.metal); part(0.04, 0.72, 0.72, 0.76, 0.36, 0, M.metal);
    part(1.5, 0.35, 0.03, 0, 0.5, -0.36, M.woodLight);
    // two monitors on arms (screens face the seated person)
    for (const mx of [-0.33, 0.33]) { part(0.6, 0.36, 0.03, mx, 1.08, -0.22, M.plastic); part(0.04, 0.28, 0.04, mx, 0.89, -0.25, M.metal); }
    part(0.45, 0.02, 0.15, 0, 0.765, 0.08, M.plastic);     // keyboard
  }

  // ---- office floors 1..4
  function buildOffices(floorDefs) {
    for (const fd of floorDefs) {
      const n = fd.floor, f = floors[n], y = floorY(n), b = new Batch();
      // corridor carpet + partitions between offices (frosted glass with wood frame)
      b.box(M.carpet, W - 1, 0.02, 3.2, 0, y + 0.03, (OFF_Z1 + CORE.z0) / 2 - 0.05);
      for (let i = 1; i < 5; i++) { const x = X0 + OFF_W * i; b.box(M.wood, 0.12, FH - 0.4, 0.12, x, y + (FH - 0.4) / 2, OFF_Z1); }
      // back zone: meeting room (left) and lounge (right) furniture, unoccupied
      b.box(M.wood, 4.2, 0.06, 1.6, -12, y + 0.75, 6); b.cyl(M.metal, 0.12, 0.72, -12, y + 0.36, 6);
      for (const dx of [-1.4, 0, 1.4]) { chair(b, -12 + dx, y, 7.3, Math.PI, M.leather); chair(b, -12 + dx, y, 4.7, 0, M.leather); }
      sofa(b, 12, y, 7.5, Math.PI); b.box(M.wood, 1.8, 0.36, 0.8, 12, y + 0.18, 5.8); plant(b, 17.8, y, 9.5, 1.0); plant(b, -17.8, y, 9.5, 1.0);
      fd.units.forEach((key, i) => {
        const cx = officeX(i);
        // floor rug, desks (2 x 2), chairs, shelving
        b.box(M.carpet, OFF_W - 1.2, 0.015, 6.6, cx, y + 0.03, (OFF_Z0 + OFF_Z1) / 2 + 0.4);
        const seats = [];
        for (const dx of [-1.85, 1.85]) for (const dz of [-8.9, -5.6]) {
          const px = cx + dx, pz = dz;
          desk(b, px, y, pz, 0); chair(b, px, y, pz + 0.72, 0);
          seats.push({ x: px, z: pz + 0.72, y, ry: Math.PI });
        }
        b.box(M.wood, 0.4, 1.9, 2.2, cx - OFF_W / 2 + 0.45, y + 0.95, -4.0); // shelf
        b.box(M.wood, 2.9, 0.8, 0.12, cx, y + 0.4, OFF_Z1);                  // wainscot under the wall display
        b.box(M.wood, 2.9, 0.45, 0.12, cx, y + FH - 0.6, OFF_Z1);
        // glass partition to the corridor + door frame
        const gp = new THREE.Mesh(new THREE.PlaneGeometry(OFF_W - 0.2, FH - 0.4), M.glassInt); gp.position.set(cx, y + (FH - 0.4) / 2, OFF_Z1 + 0.02); f.add(gp);
        const pw = new THREE.Mesh(new THREE.PlaneGeometry(0.2, 0.2), M.frosted); pw.visible = false; f.add(pw);
        // ceiling light panels (emissive; intensity follows status)
        const panelMat = new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: 0xfff3dc, emissiveIntensity: 0.3, roughness: 0.6 });
        const panels = [];
        for (const dz of [-8.4, -5.0]) for (const dx of [-1.85, 1.85]) { const p = new THREE.Mesh(new THREE.BoxGeometry(1.4, 0.04, 0.7), panelMat); p.position.set(cx + dx, y + FH - 0.36, dz); f.getObjectByName('ceiling').add(p); panels.push(p); }
        // status strip above the wall display
        const strip = new THREE.Mesh(new THREE.BoxGeometry(2.9, 0.06, 0.05), new THREE.MeshBasicMaterial({ color: 0x6b7690, toneMapped: false }));
        strip.position.set(cx, y + 2.55, OFF_Z1 - 0.07); f.add(strip);
        // wall display (real data only) + sign
        const wall = canvasTex(canvas(512, 256));
        const wd = new THREE.Mesh(new THREE.PlaneGeometry(2.6, 1.3), new THREE.MeshBasicMaterial({ map: wall, toneMapped: false }));
        wd.position.set(cx, y + 1.65, OFF_Z1 - 0.08); wd.rotation.y = Math.PI; f.add(wd);
        const sign = canvasTex(canvas(1024, 160));
        const sg = new THREE.Mesh(new THREE.PlaneGeometry(3.4, 0.53), new THREE.MeshBasicMaterial({ map: sign, transparent: true, toneMapped: false }));
        sg.position.set(cx, y + FH - 0.75, OFF_Z1 - 0.1); sg.rotation.y = Math.PI; f.add(sg);
        // pick volume
        const hit = new THREE.Mesh(new THREE.BoxGeometry(OFF_W - 0.4, FH - 0.5, OFF_Z1 - OFF_Z0), new THREE.MeshBasicMaterial({ visible: false }));
        hit.position.set(cx, y + (FH - 0.5) / 2, (OFF_Z0 + OFF_Z1) / 2); f.add(hit); hits.push({ mesh: hit, kind: 'unit', key });
        // floating label (shown when the floor is focused)
        const lbl = new THREE.Sprite(new THREE.SpriteMaterial({ transparent: true, depthTest: false, toneMapped: false }));
        lbl.scale.set(4.2, 0.7, 1); lbl.position.set(cx, y + FH + 0.2, (OFF_Z0 + OFF_Z1) / 2); lbl.renderOrder = 10; lbl.visible = false; f.add(lbl);
        offices[key] = { panels, panelMat, strip, wall, sign, lbl, floor: n, i, cx, y, seats };
      });
      b.flush(f);
    }
  }

  // --------------------------------------------------------------------------------------------- data binding
  const tr = k => S.t(k);
  const nm = u => (S.lang === 'ar' ? u.ar : u.en);
  const ago = ts => { if (!ts) return tr('unavailable'); const m = Math.max(0, Math.round((Date.now() - Date.parse(ts)) / 60000));
    return S.lang === 'ar' ? `قبل ${m} د` : `${m} min ago`; };
  function officeLook(u, mk) {
    // returns {state, color, light (0..1), screenOn}
    if (mk) { const st = mk.state; return { state: st, color: COLORS[st], light: st === 'open' ? 1 : st === 'data_outage' ? 0.7 : 0.18, screenOn: st !== 'not_configured' }; }
    const st = u.state; return { state: st, color: COLORS[st] ?? 0x6b7690, light: st === 'running' ? 1 : st === 'idle' ? 0.75 : st === 'never_activated' ? 0.15 : 0.6, screenOn: st !== 'never_activated' };
  }
  function drawWall(o, u, mk, look) {
    const rtl = S.lang === 'ar', lines = [{ t: `#${u.num} ${nm(u)}`, size: 34, bold: true, color: '#ffffff' }];
    if (mk) {
      lines.push({ t: `${tr('hq3_session')}: ${tr('hq3_s_' + mk.session)}`, size: 26, color: '#cfe0ff' });
      lines.push({ t: `${tr('hq3_feed')}: ${tr('hq3_f_' + mk.feed)}`, size: 26, color: mk.feed === 'ok' || mk.feed === 'delayed_eod' ? '#9be7b8' : '#ffd27a' });
    } else {
      lines.push({ t: `${tr('state')}: ${tr('st_' + u.state)}`, size: 26, color: '#cfe0ff' });
    }
    lines.push({ t: `${tr('tasks')}: ${u.tasks} · ${tr('errors')}: ${u.errors}`, size: 24, color: '#aab6cf' });
    lines.push({ t: `${tr('lastact')}: ${u.last_ts ? ago(u.last_ts) : tr('unavailable')}`, size: 22, color: '#8a96b0' });
    const c = textCanvas(lines, 512, 256, { bg: look.screenOn ? '#0b1524' : '#06080c', border: '#' + look.color.toString(16).padStart(6, '0'), rtl });
    o.wall.image = c; o.wall.needsUpdate = true;
  }
  function drawSign(o, u) {
    const c = textCanvas([{ t: `#${u.num}  ${nm(u)}`, size: 64, bold: true, color: '#f4ead8' }], 1024, 160, { bg: '#3b2a1c', border: '#a08a6a', rtl: S.lang === 'ar' });
    o.sign.image = c; o.sign.needsUpdate = true;
    const lc = textCanvas([{ t: `#${u.num} ${nm(u)}`, size: 40, bold: true }, { t: tr('st_' + u.state), size: 28, color: '#cfd8ea' }], 768, 128,
      { bg: 'rgba(13,19,32,.86)', border: '#' + (COLORS[u.state] ?? 0x6b7690).toString(16).padStart(6, '0'), rtl: S.lang === 'ar' });
    o.lbl.material.map?.dispose(); o.lbl.material.map = canvasTex(lc); o.lbl.material.needsUpdate = true;
  }
  function drawStatic() {
    const rtl = S.lang === 'ar';
    const rs = textCanvas([{ t: 'TITAN CAPITAL AI', size: 150, bold: true, color: '#f6e7c4' }, { t: 'تيتان كابيتال للذكاء الاصطناعي', size: 96, bold: true, color: '#ffffff' }], 2048, 320, { bg: null, rtl: false });
    S.roofSign.material.map?.dispose(); S.roofSign.material.map = canvasTex(rs); S.roofSign.material.needsUpdate = true;
    const lg = textCanvas([{ t: 'TITAN CAPITAL AI', size: 120, bold: true, color: '#3a2a16' }, { t: 'تيتان كابيتال', size: 88, bold: true, color: '#3a2a16' }], 1400, 400, { bg: null, rtl: false });
    S.logo.material.map?.dispose(); S.logo.material.map = canvasTex(lg); S.logo.material.needsUpdate = true;
    if (S.data) {
      const lines = [{ t: tr('hq3_directory'), size: 46, bold: true, color: '#f4ead8' }];
      for (const f of [...S.data.floors].reverse()) lines.push({ t: `${tr('hq3_floor')} ${f.floor} — ${rtl ? f.ar : f.en}`, size: 30, color: '#e6ebf5' });
      lines.push({ t: `${tr('hq3_floor_g')} — ${tr('hq3_lobby')} · ${tr('hq3_hall')}`, size: 30, color: '#e6ebf5' });
      const dc = textCanvas(lines, 600, 780, { bg: '#151a22', rtl, align: rtl ? 'right' : 'left', pad: 34 });
      S.directory.material.map?.dispose(); S.directory.material.map = canvasTex(dc); S.directory.material.needsUpdate = true;
    }
    const hs = textCanvas([{ t: tr('hq3_hall'), size: 64, bold: true, color: '#f4ead8' }], 1400, 150, { bg: null, rtl });
    hallUI.sign.material.map?.dispose(); hallUI.sign.material.map = canvasTex(hs); hallUI.sign.material.needsUpdate = true;
  }
  const BROKER_COL = { connected: '#2fbf71', testnet: '#2fbf71', paper_only: '#4f9bff', data_only: '#e7b43a',
    not_configured: '#a58bf0', unavailable: '#8a96b0' };
  function drawBrokers() {
    const list = S.data?.brokers, rtl = S.lang === 'ar';
    if (!S.brokerBoard || !list) return;
    const lines = [{ t: tr('brokers'), size: 46, bold: true, color: '#f4ead8' }, { t: 'PAPER', size: 26, color: '#d8b45a' }];
    for (const b of list) lines.push({ t: `● ${rtl ? b.ar : b.en} — ${tr('bk_' + b.status)}`, size: 30, color: BROKER_COL[b.status] || '#cfd8ea' });
    const c = textCanvas(lines, 760, 760, { bg: '#0b1524', border: '#d8b45a', rtl, align: rtl ? 'right' : 'left', pad: 34 });
    S.brokerBoard.material.map?.dispose(); S.brokerBoard.material.map = canvasTex(c); S.brokerBoard.material.needsUpdate = true;
    S.brokerBoard.userData.keys = list.map(b => b.key + ':' + b.status);
  }
  function drawHall() {
    const rv = S.data?.review, rtl = S.lang === 'ar';
    let lines;
    if (!rv) lines = [{ t: tr('hq3_no_review'), size: 40, bold: true }, { t: tr('hq3_no_review_s'), size: 26, color: '#aab6cf' }];
    else {
      const ok = rv.approved === true;
      lines = [{ t: `${tr('hq3_last_review')}: ${rv.subject}`, size: 40, bold: true },
        { t: ok ? tr('hq3_approved') : tr('hq3_rejected'), size: 48, bold: true, color: ok ? '#4fd88d' : '#ff6b76' },
        { t: `${tr('hq3_yes')} ${rv.yes ?? '—'} · ${tr('hq3_no')} ${rv.no ?? '—'}${rv.vetoes?.length ? ' · veto: ' + rv.vetoes.join(', ') : ''}`, size: 28, color: '#cfd8ea' },
        { t: new Date(rv.ts).toLocaleString(rtl ? 'ar-SA' : 'en-GB', { hour12: false }), size: 24, color: '#8a96b0' }];
    }
    const c = textCanvas(lines, 1024, 512, { bg: '#0b1524', border: '#d8b45a', rtl });
    hallUI.screen.material.map?.dispose(); hallUI.screen.material.map = canvasTex(c); hallUI.screen.material.needsUpdate = true;
    hallUI.seats.forEach((s, i) => {
      const seat = rv?.seats?.[i];
      s.lamp.material.color.setHex(!seat ? 0x555b66 : seat.approve ? 0x2fbf71 : 0xef4d5a);
      const tc = textCanvas([{ t: seat ? `${seat.slot} · ${seat.lens}` : String.fromCharCode(65 + i), size: 34, bold: true },
        { t: seat ? (seat.approve ? tr('hq3_vote_yes') : tr('hq3_vote_no')) : tr('hq3_empty_seat'), size: 26, color: !seat ? '#aab6cf' : seat.approve ? '#7ff0b0' : '#ff9aa2' }],
      400, 130, { bg: 'rgba(13,19,32,.86)', border: !seat ? '#555b66' : seat.approve ? '#2fbf71' : '#ef4d5a', rtl });
      s.tag.material.map?.dispose(); s.tag.material.map = canvasTex(tc); s.tag.material.needsUpdate = true;
      s.tag.visible = S.view === 'hall' || S.view === 'lobby';
    });
  }

  function applyData() {
    const d = S.data; if (!d) return;
    if (!Object.keys(offices).length) buildOffices(d.floors);
    for (const [key, o] of Object.entries(offices)) {
      const u = d.units[key]; if (!u) continue;
      const mk = u.market ? d.markets[u.market] : null, look = officeLook(u, mk);
      o.look = look; o.unit = u; o.market = mk;
      o.panelMat.emissiveIntensity = 0.12 + 1.5 * look.light;
      o.strip.material.color.setHex(look.color);
      drawWall(o, u, mk, look); drawSign(o, u);
    }
    drawStatic(); drawHall(); drawBrokers(); syncFigures(); syncHall(); applyView(false, false);
    S.needsRender = true;
  }

  // --------------------------------------------------------------------------------------------- characters
  const loader = new GLTFLoader();
  const avatarCache = new Map();     // file -> Promise<gltf>
  const clipCache = {};              // 'm'|'f' -> Promise<{name: clip}>
  const mixers = new Set();
  function loadAvatar(i) {
    const a = AVATARS[i % AVATARS.length];
    if (!avatarCache.has(a.file)) avatarCache.set(a.file, track(loader.loadAsync(MODELS + a.file + '?v=' + V)).then(g => {
      g.scene.traverse(o => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = false; o.frustumCulled = false;
        for (const m of [].concat(o.material)) { m.envMapIntensity = 0.7; if (m.map) m.map.anisotropy = 4; } } });
      return g; }));
    return avatarCache.get(a.file).then(g => ({ g, gender: a.g }));
  }
  function loadClips(g) {
    if (!clipCache[g]) clipCache[g] = track(loader.loadAsync(MODELS + `anims_${g}.glb?v=` + V)).then(x => Object.fromEntries(x.animations.map(c => [c.name, c])));
    return clipCache[g];
  }
  function track(p) { S.assets.total++; S.assets.status = 'loading'; report();
    return p.then(v => { S.assets.loaded++; if (S.assets.loaded === S.assets.total) S.assets.status = 'ready'; report(); return v; },
      e => { S.assets.status = 'error'; S.assets.error = String(e && e.message || e); report(); throw e; }); }
  function report() { opts.onAssets && opts.onAssets({ ...S.assets }); }
  const hash = s => { let h = 0; for (const ch of String(s)) h = (h * 31 + ch.charCodeAt(0)) | 0; return Math.abs(h); };

  async function makePerson(seed, clipName, x, y, z, ry, meta) {
    const { g, gender } = await loadAvatar(hash(seed));
    const clips = await loadClips(gender);
    if (S.disposed) return null;
    const p = SkeletonUtils.clone(g.scene); p.scale.setScalar(0.01);
    const holder = new THREE.Group(); holder.add(p); holder.position.set(x, y, z); holder.rotation.y = ry; holder.userData = meta;
    const mixer = new THREE.AnimationMixer(p); mixers.add(mixer);
    holder.userData.mixer = mixer; holder.userData.clips = clips; holder.userData.gender = gender;
    playClip(holder, clipName, 0);
    if (S.reduced) { mixer.update(0.6); }
    const hit = new THREE.Mesh(new THREE.CylinderGeometry(0.35, 0.35, 1.8, 8), new THREE.MeshBasicMaterial({ visible: false }));
    hit.position.y = 0.9; holder.add(hit); hits.push({ mesh: hit, kind: meta.kind || 'agent', meta, holder });
    if (meta.kind === 'agent') {
      const running = !!meta.a?.running, col = running ? '#4f8cff' : '#2fbf71';
      const c = textCanvas([{ t: meta.code, size: 30, bold: true }, { t: running ? tr('hq3_running') : tr('hq3_recent'), size: 22, color: col }], 300, 96,
        { bg: 'rgba(13,19,32,.82)', border: col, rtl: S.lang === 'ar' });
      const b = new THREE.Sprite(new THREE.SpriteMaterial({ map: canvasTex(c), transparent: true, toneMapped: false }));
      b.scale.set(0.75, 0.24, 1); b.position.y = 1.62; b.name = 'badge'; holder.add(b);
    }
    return holder;
  }
  function playClip(holder, name, fade = 0.4) {
    const { mixer, clips } = holder.userData; const clip = clips[name] || clips.idle_neutral_01; if (!clip) return;
    const a = mixer.clipAction(clip); if (holder.userData.action === a) return;
    a.reset().setEffectiveWeight(1).play(); a.time = (hash(holder.userData.code || name) % 100) / 100 * clip.duration;
    if (holder.userData.action) holder.userData.action.crossFadeTo(a, S.reduced ? 0 : fade, false);
    holder.userData.action = a;
  }
  function removeHolder(h) {
    h.parent && h.parent.remove(h); mixers.delete(h.userData.mixer);
    const i = hits.findIndex(x => x.holder === h); if (i >= 0) hits.splice(i, 1);
  }

  const firstSync = { done: false };
  async function syncFigures() {
    const d = S.data; if (!d) return;
    const want = new Map();
    for (const [key, u] of Object.entries(d.units)) (u.recent_agents || []).forEach((a, k) => { if (k < 4) want.set(a.code, { ...a, unit: key, seat: k }); });
    // leaving agents walk to the lifts and disappear
    for (const [code, h] of S.figures) if (!want.has(code)) { S.figures.delete(code); leave(h); }
    for (const [code, a] of want) {
      const o = offices[a.unit]; if (!o) continue;
      const seat = o.seats[a.seat % o.seats.length];
      const clip = a.running ? 'sit_table_gestic_thoughtful' : 'sit_table_idle_neutral_01';
      const meta = { kind: 'agent', code, unit: a.unit, a };
      if (S.figures.has(code)) { const h = S.figures.get(code); if (!h) continue;   /* still loading */ h.userData.meta = meta; Object.assign(h.userData, { code, a }); if (!h.userData.walking) playClip(h, clip); continue; }
      S.figures.set(code, null);
      const arrive = firstSync.done && !S.reduced;
      const start = arrive ? { x: o.cx > 0 ? 1.6 : -1.6, z: CORE.z0 - 0.6 } : seat;
      makePerson(code, arrive ? 'walk' : clip, start.x, seat.y + 0.02, start.z, seat.ry, meta).then(h => {
        if (!h) return; if (!S.figures.has(code)) return; // left meanwhile
        h.userData.code = code; h.userData.a = a; S.figures.set(code, h); floors[o.floor].add(h);
        if (arrive) walkTo(h, [{ x: seat.x, z: (OFF_Z1 + CORE.z0) / 2 }, { x: seat.x, z: OFF_Z1 + 0.5 }, { x: seat.x, z: seat.z }], () => { h.rotation.y = seat.ry; playClip(h, clip); });
        S.needsRender = true;
      }).catch(() => S.figures.delete(code));
    }
    firstSync.done = true;
  }
  const leaving = new Set();          // figures whose agent left the activity window, walking to the lifts
  function walkTo(h, path, done) { h.userData.walking = { path: path.slice(), speed: 1.25, done }; playClip(h, 'walk', 0.2); }
  function leave(h) {
    if (!h) return;
    if (S.reduced) return removeHolder(h);
    leaving.add(h);
    walkTo(h, [{ x: h.position.x, z: OFF_Z1 + 0.6 }, { x: h.position.x, z: (OFF_Z1 + CORE.z0) / 2 }, { x: h.position.x > 0 ? 1.6 : -1.6, z: CORE.z0 - 0.4 }], () => { leaving.delete(h); removeHolder(h); });
  }
  function stepWalkers(dt) {
    for (const h of [...S.figures.values(), ...leaving]) { const w = h?.userData.walking; if (!w) continue;
      const tgt = w.path[0]; const dx = tgt.x - h.position.x, dz = tgt.z - h.position.z, dist = Math.hypot(dx, dz);
      if (dist < 0.05) { w.path.shift(); if (!w.path.length) { h.userData.walking = null; w.done && w.done(); } continue; }
      const s = Math.min(dist, w.speed * dt); h.position.x += dx / dist * s; h.position.z += dz / dist * s;
      h.rotation.y = Math.atan2(dx, dz); }
  }

  // review hall: five seated reviewers only when a decision is recorded
  async function syncHall() {
    const rv = S.data?.review; const key = rv ? String(rv.id) : null;
    if (S.hallKey === key) { S.hall.forEach((h, i) => { const seat = rv?.seats?.[i]; if (h && seat) playClip(h, seat.approve ? 'sit_table_idle_relaxed_01' : 'sit_table_gestic_shrug_01'); }); return; }
    S.hallKey = key; S.hall.forEach(h => h && removeHolder(h)); S.hall = [];
    if (!rv || !rv.seats?.length) { S.needsRender = true; return; }
    const ps = hallUI.seats.map(async (s, i) => {
      const seat = rv.seats[i]; if (!seat) return null;
      const meta = { kind: 'reviewer', seat, review: rv };
      const h = await makePerson('reviewer-' + seat.slot + rv.id, seat.approve ? 'sit_table_idle_relaxed_01' : 'sit_table_gestic_shrug_01', 0, 0, 0, 0, meta);
      if (!h || S.hallKey !== key) return null;
      h.position.set(s.x, hallUI.y + 0.02, s.z); h.rotation.y = s.face; floors[0].add(h); return h;
    });
    S.hall = await Promise.all(ps); S.needsRender = true;
  }

  // --------------------------------------------------------------------------------------------- views & camera
  const VIEWS = {
    exterior: () => ({ pos: [-30, 13, -56], tgt: [0, 10, 0], cut: null }),
    lobby: () => ({ pos: [-7, 4.2, -19], tgt: [-1, 1.4, -2], cut: 0 }),
    hall: () => ({ pos: [hallUI.cx - 2.5, 4.0, -17.5], tgt: [hallUI.cx, 0.9, hallUI.cz + 0.6], cut: 0 }),
  };
  for (let n = 1; n <= 4; n++) VIEWS['floor' + n] = () => ({ pos: [-6, floorY(n) + 10, -36], tgt: [0, floorY(n) + 1, -5], cut: n });
  function officeView(key) { const o = offices[key]; return { pos: [o.cx - 2.5, o.y + 4.2, -19.5], tgt: [o.cx, o.y + 0.9, -6.5], cut: o.floor }; }
  function applyView(animate = true, move = true) {
    const v = S.view.startsWith('unit:') ? officeView(S.view.slice(5)) : (VIEWS[S.view] || VIEWS.exterior)();
    const cut = v.cut;
    floors.forEach((f, idx) => {
      const n = f.name === 'roof' ? 5 : f.userData.floor;
      f.visible = cut == null || n <= cut;
      const g = f.getObjectByName('glass'); if (g) g.visible = !(cut != null && n === cut);
      const c = f.getObjectByName('ceiling'); if (c) c.visible = !(cut != null && n === cut);
    });
    for (const o of Object.values(offices)) o.lbl.visible = cut != null && o.floor === cut && !S.view.startsWith('unit:');
    hallUI.seats.forEach(s => { s.tag.visible = cut === 0; });
    if (move) { moveCamera(v.pos, v.tgt, animate && !S.reduced); opts.onView && opts.onView(S.view); }
    S.needsRender = true;
  }
  let tween = null;
  function moveCamera(pos, tgt, animate) {
    const p1 = new THREE.Vector3(...pos), t1 = new THREE.Vector3(...tgt);
    if (!animate) { camera.position.copy(p1); controls.target.copy(t1); controls.update(); tween = null; return; }
    tween = { p0: camera.position.clone(), t0: controls.target.clone(), p1, t1, t: 0, dur: 1.1 };
  }

  // --------------------------------------------------------------------------------------------- picking
  const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
  let downAt = null;
  renderer.domElement.addEventListener('pointerdown', e => { downAt = [e.clientX, e.clientY]; });
  renderer.domElement.addEventListener('pointerup', e => {
    if (!downAt || Math.hypot(e.clientX - downAt[0], e.clientY - downAt[1]) > 6) return;
    const r = renderer.domElement.getBoundingClientRect();
    ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ndc, camera);
    const vis = hits.filter(h => { let o = h.mesh; while (o) { if (!o.visible && o !== h.mesh) return false; o = o.parent; } return true; });
    const res = ray.intersectObjects(vis.map(h => h.mesh), false);
    if (!res.length) return;
    // prefer people over rooms when both are hit
    const ordered = res.map(r => vis.find(h => h.mesh === r.object)).sort((a, b) => (a.kind === 'unit') - (b.kind === 'unit'));
    const h = ordered[0];
    if (h.kind === 'unit') { if (S.view !== 'unit:' + h.key) { S.view = 'unit:' + h.key; applyView(); } S.onUnit(h.key); }
    else if (h.kind === 'agent') opts.onAgent && opts.onAgent(h.holder.userData.meta);
    else if (h.kind === 'reviewer') opts.onReview && opts.onReview(S.data?.review, h.meta?.seat);
    else if (h.kind === 'hall') { if (S.view !== 'hall') { S.view = 'hall'; applyView(); } opts.onReview && opts.onReview(S.data?.review, null); }
  });

  // --------------------------------------------------------------------------------------------- loop
  const clock = new THREE.Timer(); let running = false, raf = null;
  function resize() {
    const w = host.clientWidth || 800, h = host.clientHeight || 500;
    renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix(); S.needsRender = true;
  }
  const ro = new ResizeObserver(resize); ro.observe(host); resize();
  function frame() {
    if (!running) return;
    raf = requestAnimationFrame(frame);
    clock.update(); const dt = Math.min(clock.getDelta(), 0.1);
    if (tween) { tween.t += dt / tween.dur; const k = tween.t >= 1 ? 1 : 1 - Math.pow(1 - tween.t, 3);
      camera.position.lerpVectors(tween.p0, tween.p1, k); controls.target.lerpVectors(tween.t0, tween.t1, k); if (tween.t >= 1) tween = null; S.needsRender = true; }
    controls.update();
    if (!S.reduced && mixers.size) { mixers.forEach(m => m.update(dt)); stepWalkers(dt); S.needsRender = true; }
    else if (S.reduced && leaving.size) { leaving.forEach(h => removeHolder(h)); leaving.clear(); }
    if (S.needsRender) { renderer.render(scene, camera); S.needsRender = false; }
  }
  function start() { if (running || S.disposed) return; running = true; clock.update(); frame(); }
  function stop() { running = false; if (raf) cancelAnimationFrame(raf); raf = null; }
  document.addEventListener('visibilitychange', () => { document.hidden ? stop() : (host.isConnected && start()); });

  // --------------------------------------------------------------------------------------------- public API
  return {
    update(data) { S.data = data; applyData(); },
    setLang(lang) { S.lang = lang; if (S.data) applyData(); },
    setView(v) { S.view = v; applyView(); },
    getView() { return S.view; },
    lookAt(pos, tgt) { moveCamera(pos, tgt, false); S.needsRender = true; },
    seatOf(code) { const h = S.figures.get(code); return h ? [h.position.x, h.position.y, h.position.z, h.parent?.userData.floor] : null; },
    setReducedMotion(on) { S.reduced = !!on; controls.enableDamping = !on; S.needsRender = true; },
    start, stop,
    stats() { return { figures: [...S.figures.values()].filter(Boolean).length, hall: S.hall.filter(Boolean).length,
      offices: Object.keys(offices).length, calls: renderer.info.render.calls, triangles: renderer.info.render.triangles,
      assets: { ...S.assets }, view: S.view,
      people: [...S.figures.entries()].filter(([, h]) => h).map(([code, h]) => ({ code, unit: h.userData.meta?.unit, running: !!h.userData.a?.running })) }; },
    // test aid: render now and count distinct colours (works without preserveDrawingBuffer)
    pixelVariety() { renderer.render(scene, camera); const t = document.createElement('canvas'); t.width = 64; t.height = 40;
      const g = t.getContext('2d'); g.drawImage(renderer.domElement, 0, 0, 64, 40); const d = g.getImageData(0, 0, 64, 40).data, set = new Set();
      for (let i = 0; i < d.length; i += 4) set.add((d[i] >> 4) + ',' + (d[i + 1] >> 4) + ',' + (d[i + 2] >> 4)); return set.size; },
    brokerBoard() { return S.brokerBoard?.userData.keys || null; },
    officeStates() { return Object.fromEntries(Object.entries(offices).map(([k, o]) => [k, o.look && { state: o.look.state, light: o.look.light, floor: o.floor }])); },
    dispose() { S.disposed = true; stop(); ro.disconnect(); renderer.dispose(); renderer.domElement.remove(); },
  };
}

export function webglAvailable() {
  try { const c = document.createElement('canvas'); return !!(window.WebGLRenderingContext && (c.getContext('webgl2') || c.getContext('webgl'))); }
  catch (e) { return false; }
}
