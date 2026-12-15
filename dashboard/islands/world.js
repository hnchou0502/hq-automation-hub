// HQ 群島：3D 世界（海、天、島、建築、橋、貨箱、雲、船、時段）。規格 §1。
// 全部用 three.js 原生幾何程序生成；材質共用（matOf 快取），陰影只開太陽。
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { R, APO, layout, bridges, pentagon, hash01, toXZ } from './geo.js';

const DEG = Math.PI / 180;
const GRASS_TOP = 0.95;        // 草地頂面高度（小人站在這裡）
export const GROUND_Y = GRASS_TOP;

// ── 材質快取 ──
const _mats = new Map();
export function matOf(color, opts = {}) {
  const key = color + JSON.stringify(opts);
  if (!_mats.has(key)) _mats.set(key, new THREE.MeshLambertMaterial({ color, flatShading: true, ...opts }));
  return _mats.get(key);
}
// 夜裡會亮的窗與燈：共用兩個材質，時段切換只改 emissiveIntensity
const glassMat = new THREE.MeshLambertMaterial({ color: '#A9D2EA', emissive: '#FFC96B', emissiveIntensity: 0, flatShading: true });
const lampMat = new THREE.MeshLambertMaterial({ color: '#FFF3CF', emissive: '#FFD27A', emissiveIntensity: 0.2, flatShading: true });

function box(w, h, d, color, x = 0, y = 0, z = 0, mat) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat || matOf(color));
  m.position.set(x, y, z); m.castShadow = true; m.receiveShadow = true;
  return m;
}
function cyl(rt, rb, h, color, seg = 8, x = 0, y = 0, z = 0, mat) {
  const m = new THREE.Mesh(new THREE.CylinderGeometry(rt, rb, h, seg), mat || matOf(color));
  m.position.set(x, y, z); m.castShadow = true; m.receiveShadow = true;
  return m;
}
// 三角柱屋頂（沿 x 軸延伸）
function gable(w, h, d, color, y) {
  const g = new THREE.CylinderGeometry(1, 1, w, 3, 1);
  g.rotateZ(Math.PI / 2);
  const m = new THREE.Mesh(g, matOf(color));
  m.scale.set(1, h / 1.5, d / 1.732);
  m.rotation.x = Math.PI;                     // 尖端朝上
  m.position.y = y + h / 3;
  m.castShadow = true;
  return m;
}

// 圓角正五邊形 Shape（2D 島座標，以島中心為原點）
function pentShape(r, vertexAngle, corner = 1.4) {
  const pts = pentagon(0, 0, r, vertexAngle);
  const s = new THREE.Shape();
  for (let k = 0; k < 5; k++) {
    const p = pts[k], prev = pts[(k + 4) % 5], next = pts[(k + 1) % 5];
    const towards = (a, b, d) => { const L = Math.hypot(b[0] - a[0], b[1] - a[1]); return [a[0] + (b[0] - a[0]) * d / L, a[1] + (b[1] - a[1]) * d / L]; };
    const a1 = towards(p, prev, corner), a2 = towards(p, next, corner);
    if (k === 0) s.moveTo(a1[0], a1[1]); else s.lineTo(a1[0], a1[1]);
    s.quadraticCurveTo(p[0], p[1], a2[0], a2[1]);
  }
  s.closePath();
  return s;
}
function slab(shape, depth, color, bevel = 0.35) {
  const g = new THREE.ExtrudeGeometry(shape, { depth, bevelEnabled: bevel > 0, bevelThickness: bevel, bevelSize: bevel, bevelSegments: 1, curveSegments: 3 });
  g.rotateX(-Math.PI / 2);
  const m = new THREE.Mesh(g, matOf(color));
  m.receiveShadow = true;
  return m;
}

// ── 建築（面向鏡頭 +z）──
const BUILDERS = {
  tower(color) {
    const g = new THREE.Group();
    g.add(box(5.2, 0.6, 5.2, '#EFE6D8', 0, 0.3));
    g.add(box(3.0, 7.2, 3.0, '#FFF8EE', 0, 4.2));
    for (let i = 0; i < 5; i++) g.add(box(3.06, 0.42, 3.06, null, 0, 1.6 + i * 1.3, 0, glassMat));
    g.add(box(3.6, 0.45, 3.6, color, 0, 8.0));
    g.add(box(2.2, 0.9, 2.2, '#FFF8EE', 0, 8.65));
    g.add(cyl(0.07, 0.07, 2.6, '#6B625A', 6, 0, 10.4));
    const beacon = new THREE.Mesh(new THREE.SphereGeometry(0.24, 10, 8), new THREE.MeshBasicMaterial({ color: '#FF5A4E' }));
    beacon.position.y = 11.75; g.add(beacon);
    g.userData.beacon = beacon;
    // 信箱＋小旗（小旗高度＝收件匣有沒有東西）
    const mb = new THREE.Group();
    mb.add(cyl(0.08, 0.08, 1.1, '#6B625A', 6, 0, 0.55));
    mb.add(box(0.75, 0.5, 0.5, '#E0525E', 0, 1.3));
    const flag = box(0.06, 0.45, 0.32, '#FFD25E', 0.42, 1.55, 0.05);
    mb.add(flag);
    mb.position.set(2.6, 0.6, 2.9);
    g.add(mb);
    g.userData.mailFlag = flag;
    g.userData.height = 12;
    return g;
  },
  drafting(color) {
    const g = new THREE.Group();
    g.add(box(4.6, 2.7, 3.4, '#FFF6EA', -0.6, 1.35));
    g.add(gable(4.9, 1.6, 3.8, color, 2.7));
    g.add(box(0.9, 1.5, 0.1, '#8C6A4F', -0.6, 0.75, 1.72));
    for (const x of [-2.1, 0.9]) g.add(box(0.8, 0.7, 0.1, null, x, 1.6, 1.72, glassMat));
    // 看板＋便利貼（張數＝backlog）
    const board = new THREE.Group();
    board.add(cyl(0.08, 0.08, 2.6, '#7A5C45', 6, -1.5, 1.3), cyl(0.08, 0.08, 2.6, '#7A5C45', 6, 1.5, 1.3));
    board.add(box(3.3, 2.0, 0.12, '#FFFFFF', 0, 1.9));
    board.position.set(3.3, 0, 0.6); board.rotation.y = -0.35;
    g.add(board);
    const notes = new THREE.Group(); board.add(notes);
    g.userData.notes = notes;
    g.userData.height = 5;
    return g;
  },
  workshop(color) {
    const g = new THREE.Group();
    g.add(box(5.4, 2.8, 3.8, '#F3E6D3', 0, 1.4));
    for (let i = 0; i < 3; i++) {
      const t = gable(1.8, 1.1, 3.9, color, 2.8);
      t.position.x = -1.8 + i * 1.8; t.rotation.y = 0; g.add(t);
    }
    g.add(box(2.0, 1.9, 0.12, '#9A8574', -0.9, 0.95, 1.92));
    g.add(box(1.0, 0.7, 0.1, null, 1.6, 1.7, 1.92, glassMat));
    g.add(cyl(0.42, 0.5, 3.4, '#B7A79A', 8, 2.0, 4.0, -1.0));
    // 吊臂
    const crane = new THREE.Group();
    crane.add(box(0.35, 6.2, 0.35, '#F2C14E', 0, 3.1));
    crane.add(box(4.4, 0.3, 0.3, '#F2C14E', 1.4, 6.1));
    crane.add(cyl(0.03, 0.03, 1.6, '#555', 4, 3.2, 5.2));
    crane.add(box(0.5, 0.4, 0.5, '#7A6C60', 3.2, 4.3));
    crane.position.set(-3.6, 0, -1.4);
    g.add(crane);
    g.userData.crane = crane;
    g.userData.chimneyTop = new THREE.Vector3(2.0, 5.9, -1.0);
    g.userData.height = 7;
    return g;
  },
  court(color) {
    const g = new THREE.Group();
    g.add(box(5.2, 0.5, 4.0, '#EDE4D6', 0, 0.25));
    g.add(box(4.6, 0.3, 3.4, '#F6F0E6', 0, 0.65));
    g.add(box(4.0, 2.4, 2.4, '#FBF7F0', 0, 2.0, -0.5));
    for (let i = 0; i < 4; i++) g.add(cyl(0.22, 0.25, 2.4, '#FFFFFF', 8, -1.65 + i * 1.1, 2.0, 1.1));
    g.add(box(4.4, 0.45, 3.4, '#F1E9DC', 0, 3.4));
    g.add(gable(4.5, 1.2, 3.4, color, 3.6));
    // 打勾塔
    const t = new THREE.Group();
    t.add(box(1.0, 4.6, 1.0, '#FBF7F0', 0, 2.3));
    const ck = new THREE.Group();
    ck.add(box(0.28, 0.75, 0.2, color, -0.28, 0.0, 0).rotateZ(0.75));
    ck.add(box(0.28, 1.35, 0.2, color, 0.28, 0.22, 0).rotateZ(-0.6));
    ck.position.set(0, 5.4, 0);
    t.add(ck);
    t.position.set(3.2, 0, -1.2);
    g.add(t);
    g.userData.check = ck;
    g.userData.height = 6.5;
    return g;
  },
  clinic(color) {
    const g = new THREE.Group();
    g.add(box(4.6, 2.6, 3.6, '#FFFFFF', 0, 1.3));
    g.add(box(4.66, 0.4, 3.66, color, 0, 1.0));
    g.add(box(4.9, 0.3, 3.9, '#F1E9DC', 0, 2.75));
    g.add(box(1.0, 1.5, 0.1, '#BFD9E6', 0, 0.75, 1.82));
    for (const x of [-1.6, 1.6]) g.add(box(0.8, 0.6, 0.1, null, x, 1.9, 1.82, glassMat));
    const cross = new THREE.Group();
    const cm = new THREE.MeshLambertMaterial({ color: '#3FA56A', emissive: '#3FA56A', emissiveIntensity: 0.25, flatShading: true });
    cross.add(box(1.7, 0.55, 0.3, null, 0, 0, 0, cm), box(0.55, 1.7, 0.3, null, 0, 0, 0, cm));
    cross.add(cyl(0.06, 0.06, 1.0, '#888', 4, 0, -1.2));
    cross.position.set(0, 4.4, 0);
    g.add(cross);
    g.userData.crossMat = cm;
    g.userData.cross = cross;
    // 長椅
    g.add(box(1.6, 0.15, 0.5, '#B98B62', 2.9, 0.45, 1.6), box(1.6, 0.5, 0.1, '#B98B62', 2.9, 0.7, 1.35));
    g.userData.height = 6;
    return g;
  },
  observatory(color) {
    const g = new THREE.Group();
    g.add(cyl(2.1, 2.3, 2.6, '#F4EFF8', 12, 0, 1.3));
    const dome = new THREE.Mesh(new THREE.SphereGeometry(2.15, 12, 8, 0, Math.PI * 2, 0, Math.PI / 2), matOf('#CFC2F2'));
    dome.position.y = 2.6; dome.castShadow = true; g.add(dome);
    g.add(box(0.6, 1.6, 0.2, '#4A3F6B', 0, 3.6, 1.6).rotateX(-0.45));
    const scope = cyl(0.28, 0.36, 2.8, '#6C5BA8', 10, 0, 4.4, 0.9);
    scope.rotation.x = -0.9; g.add(scope);
    g.userData.scope = scope;
    for (let i = 0; i < 4; i++) g.add(box(0.5, 0.7 + i * 0.55, 0.5, i % 2 ? color : '#B8A6EE', 2.9 + i * 0.6, (0.7 + i * 0.55) / 2, 1.5));
    g.add(box(1.0, 0.7, 0.1, null, -1.2, 1.5, 1.95, glassMat));
    g.userData.height = 6.5;
    return g;
  },
};

function tree(seed) {
  const g = new THREE.Group();
  const kind = seed < 0.55 ? 'cone' : 'round';
  const s = 0.75 + seed * 0.5;
  g.add(cyl(0.13, 0.17, 0.9, '#8A6A4E', 5, 0, 0.45));
  if (kind === 'cone') {
    const greens = ['#5FA35A', '#6DB463', '#4E9A56'];
    const c = greens[Math.floor(seed * 30) % 3];
    const a = new THREE.Mesh(new THREE.ConeGeometry(0.95, 1.6, 6), matOf(c)); a.position.y = 1.5; a.castShadow = true;
    const b = new THREE.Mesh(new THREE.ConeGeometry(0.7, 1.2, 6), matOf(c)); b.position.y = 2.25; b.castShadow = true;
    g.add(a, b);
  } else {
    const c = ['#7CC06B', '#8DCB72', '#6BB565'][Math.floor(seed * 70) % 3];
    const a = new THREE.Mesh(new THREE.IcosahedronGeometry(0.95, 0), matOf(c)); a.position.y = 1.65; a.castShadow = true;
    g.add(a);
  }
  g.scale.setScalar(s);
  return g;
}
function lamp() {
  const g = new THREE.Group();
  g.add(cyl(0.06, 0.08, 2.0, '#5C534B', 6, 0, 1.0));
  const bulb = new THREE.Mesh(new THREE.SphereGeometry(0.2, 8, 6), lampMat);
  bulb.position.y = 2.1; g.add(bulb);
  return g;
}
function flagPole(color) {
  const g = new THREE.Group();
  g.add(cyl(0.05, 0.06, 3.4, '#E9E2D8', 6, 0, 1.7));
  const f = new THREE.Mesh(new THREE.PlaneGeometry(1.3, 0.8, 4, 1), new THREE.MeshLambertMaterial({ color, side: THREE.DoubleSide, flatShading: true }));
  f.position.set(0.66, 3.0, 0); g.add(f);
  g.userData.flag = f;
  return g;
}
function cloud(seed) {
  const g = new THREE.Group();
  const m = matOf('#FFFFFF');
  const n = 3 + Math.floor(seed * 3);
  for (let i = 0; i < n; i++) {
    const p = new THREE.Mesh(new THREE.IcosahedronGeometry(2 + hash01('c' + seed, i) * 2.2, 0), m);
    p.position.set((i - n / 2) * 2.6, hash01('cy' + seed, i) * 1.4, hash01('cz' + seed, i) * 2 - 1);
    p.scale.y = 0.6;
    g.add(p);
  }
  return g;
}
function boat(color) {
  const g = new THREE.Group();
  const hull = box(2.4, 0.5, 0.9, '#FFFFFF', 0, 0.2); g.add(hull);
  g.add(box(2.42, 0.18, 0.92, color, 0, 0.05));
  g.add(cyl(0.04, 0.04, 2.0, '#6B625A', 4, 0.1, 1.3));
  const sail = new THREE.Mesh(new THREE.ConeGeometry(0.8, 1.7, 3), matOf('#FFF9EF'));
  sail.scale.z = 0.12; sail.position.set(0.45, 1.3, 0); g.add(sail);
  return g;
}

// ── 時段 ──
export const TOD = {
  dawn: { top: '#F2B6A2', bottom: '#FCE6CC', fog: '#F3DCC8', sun: '#FFC995', sunI: 2.1, sunPos: [-55, 22, 25], hemiSky: '#FFE6D2', hemiGround: '#8FA07A', hemiI: 1.05, sea: '#69B9C1', glow: 0.35, lamp: 0.6 },
  day: { top: '#7FC6E6', bottom: '#E3F4F1', fog: '#D3ECEB', sun: '#FFF5E4', sunI: 2.7, sunPos: [32, 55, 30], hemiSky: '#E4F4FF', hemiGround: '#9DBB7E', hemiI: 1.15, sea: '#4DB6C1', glow: 0, lamp: 0.15 },
  dusk: { top: '#7262AE', bottom: '#F4A77E', fog: '#EAAE90', sun: '#FF9C5E', sunI: 1.9, sunPos: [55, 16, -8], hemiSky: '#FFCBAA', hemiGround: '#717C66', hemiI: 0.95, sea: '#5D90A9', glow: 0.75, lamp: 1.2 },
  night: { top: '#0F1B3C', bottom: '#2D3D6C', fog: '#24324F', sun: '#A8BBFF', sunI: 0.55, sunPos: [-25, 45, -30], hemiSky: '#5466A3', hemiGround: '#20283A', hemiI: 0.7, sea: '#1E4C68', glow: 1.25, lamp: 2.2 },
};
export function clockTod(d = new Date()) {
  const h = d.getHours() + d.getMinutes() / 60;
  if (h >= 5 && h < 8) return 'dawn';
  if (h >= 8 && h < 17) return 'day';
  if (h >= 17 && h < 19) return 'dusk';
  return 'night';
}

export function createWorld(container, defs) {
  const order = defs.order;
  const L = layout(order);
  const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  container.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  scene.fog = new THREE.Fog('#D3ECEB', 150, 380);
  const camera = new THREE.PerspectiveCamera(38, 1, 0.5, 1200);
  camera.position.set(0, 66, 78);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true; controls.dampingFactor = 0.08;
  controls.minDistance = 14; controls.maxDistance = 190;
  controls.maxPolarAngle = 1.38; controls.target.set(0, 0, 0);
  controls.screenSpacePanning = false;

  // 天空：漸層球
  const skyU = { top: { value: new THREE.Color('#7FC6E6') }, bottom: { value: new THREE.Color('#E3F4F1') } };
  const sky = new THREE.Mesh(new THREE.SphereGeometry(700, 24, 12), new THREE.ShaderMaterial({
    uniforms: skyU, side: THREE.BackSide, depthWrite: false, fog: false,
    vertexShader: 'varying float vY; void main(){ vY = normalize(position).y; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }',
    fragmentShader: 'uniform vec3 top; uniform vec3 bottom; varying float vY; void main(){ float t = smoothstep(-0.05, 0.6, vY); gl_FragColor = vec4(mix(bottom, top, t), 1.0); }',
  }));
  scene.add(sky);

  const hemi = new THREE.HemisphereLight('#E4F4FF', '#9DBB7E', 1.15);
  scene.add(hemi);
  const sun = new THREE.DirectionalLight('#FFF5E4', 2.7);
  sun.position.set(32, 55, 30);
  sun.castShadow = true;
  sun.shadow.mapSize.set(1024, 1024);
  Object.assign(sun.shadow.camera, { left: -48, right: 48, top: 48, bottom: -48, near: 1, far: 200 });
  sun.shadow.bias = -0.0008;
  scene.add(sun, sun.target);

  // 海：平面＋頂點起伏（shader 內算，不在 JS 每幀改頂點）
  const seaU = { uTime: { value: 0 } };
  const seaMat = new THREE.MeshLambertMaterial({ color: '#4DB6C1', flatShading: true });
  seaMat.onBeforeCompile = (sh) => {
    sh.uniforms.uTime = seaU.uTime;
    sh.vertexShader = 'uniform float uTime;\n' + sh.vertexShader.replace('#include <begin_vertex>',
      '#include <begin_vertex>\n float w = sin(position.x*0.16 + uTime*0.9)*0.13 + cos(position.y*0.19 + uTime*1.15)*0.11 + sin((position.x+position.y)*0.06 + uTime*0.55)*0.12;\n transformed.z += w;');
  };
  const seaGeo = new THREE.PlaneGeometry(900, 900, 160, 160);
  const sea = new THREE.Mesh(seaGeo, seaMat);
  sea.rotation.x = -Math.PI / 2; sea.position.y = 0; sea.receiveShadow = true;
  scene.add(sea);

  // ── 島 ──
  const islands = {};
  const pickables = [];
  const ids = ['hq', ...order];
  for (const id of ids) {
    const o = L[id];
    const d = (defs.islands && defs.islands[id]) || {};
    const color = d.color || '#E8743B';
    const g = new THREE.Group();
    const [x3, z3] = toXZ(o.cx, o.cy);
    g.position.set(x3, 0, z3);
    const rock = slab(pentShape(R + 1.7, o.vertexAngle, 2.2), 3.0, '#CDB58C', 0.6); rock.position.y = -3.2; g.add(rock);
    const beach = slab(pentShape(R + 1.0, o.vertexAngle, 1.9), 0.25, '#EEDDB0', 0.45); beach.position.y = -0.05; g.add(beach);
    const grass = slab(pentShape(R - 0.15, o.vertexAngle, 1.6), 0.3, id === 'hq' ? '#9CCB74' : '#8CC46B', 0.3); grass.position.y = 0.35; g.add(grass);
    // 廣場
    const plaza = new THREE.Mesh(new THREE.CylinderGeometry(3.4, 3.5, 0.12, 20), matOf(id === 'hq' ? '#F1E6D5' : '#EFE7DA'));
    plaza.position.y = GRASS_TOP + 0.02; plaza.receiveShadow = true; g.add(plaza);
    for (const m of [rock, beach, grass, plaza]) { m.userData.island = id; pickables.push(m); }
    // 建築
    const b = (BUILDERS[d.building] || BUILDERS.tower)(color);
    b.position.y = GRASS_TOP + 0.05;
    if (id !== 'hq') b.position.z = -0.6;
    g.add(b);
    b.traverse((m) => { if (m.isMesh) { m.userData.island = id; pickables.push(m); } });
    // 小徑：廣場 → 每座橋頭
    const paths = new THREE.Group(); g.add(paths);
    // 樹：沿五個角落（避開邊中點的橋頭）
    for (let k = 0; k < 5; k++) {
      const va = (o.vertexAngle + 72 * k) * DEG;
      for (let j = 0; j < 2; j++) {
        const s = hash01(id + 'tree', k * 7 + j);
        const off = (j === 0 ? -1 : 1) * (6 + s * 9) * DEG;
        const rr = R - 2.6 - s * 1.2;
        const tx = Math.cos(va + off) * rr, ty = Math.sin(va + off) * rr;
        const t = tree(s);
        const [tx3, tz3] = toXZ(tx, ty);
        t.position.set(tx3, GRASS_TOP, tz3); t.rotation.y = s * 6;
        g.add(t);
      }
    }
    // 路燈
    for (let k = 0; k < 3; k++) {
      const a = (o.vertexAngle + 36 + 144 * k) * DEG;
      const lp = lamp(); const [lx, lz] = toXZ(Math.cos(a) * 4.3, Math.sin(a) * 4.3);
      lp.position.set(lx, GRASS_TOP, lz); g.add(lp);
    }
    // 院旗（外圈島插在朝外的頂點）
    let flag = null;
    if (id !== 'hq') {
      flag = flagPole(color);
      const [fx, fz] = toXZ(Math.cos(o.vertexAngle * DEG) * (R - 2.2), Math.sin(o.vertexAngle * DEG) * (R - 2.2));
      flag.position.set(fx, GRASS_TOP, fz);
      g.add(flag);
    }
    scene.add(g);
    islands[id] = { id, group: g, layout: o, building: b, flag, color, center: new THREE.Vector3(x3, GRASS_TOP, z3), labelY: (b.userData.height || 6) + 2.4, paths };
  }

  // ── 橋（拱形木棧道）＋小徑 ──
  const bridgeList = bridges(L, order);
  const deckMat = matOf('#C9A47A'), railMat = matOf('#A7825C');
  const bridgeCurves = {};
  for (const br of bridgeList) {
    const [ax, az] = toXZ(br.from[0], br.from[1]);
    const [bx, bz] = toXZ(br.to[0], br.to[1]);
    // 兩端往島內多伸 1.2，接到草地上
    const dir = new THREE.Vector3(bx - ax, 0, bz - az).normalize();
    const A = new THREE.Vector3(ax, GRASS_TOP - 0.05, az).addScaledVector(dir, -1.4);
    const B = new THREE.Vector3(bx, GRASS_TOP - 0.05, bz).addScaledVector(dir, 1.4);
    const mid = A.clone().add(B).multiplyScalar(0.5); mid.y += br.kind === 'ring' ? 1.6 : 0.9;
    const curve = new THREE.QuadraticBezierCurve3(A, mid, B);
    bridgeCurves[br.key] = curve;
    const segs = 10, width = br.kind === 'ring' ? 1.7 : 2.2;
    for (let i = 0; i < segs; i++) {
      const p0 = curve.getPoint(i / segs), p1 = curve.getPoint((i + 1) / segs);
      const len = p0.distanceTo(p1);
      const seg = new THREE.Mesh(new THREE.BoxGeometry(width, 0.22, len + 0.05), deckMat);
      seg.position.copy(p0).add(p1).multiplyScalar(0.5);
      seg.lookAt(p1); seg.castShadow = true; seg.receiveShadow = true;
      scene.add(seg);
      for (const side of [-1, 1]) {
        if (i % 2 === 0) {
          const post = new THREE.Mesh(new THREE.BoxGeometry(0.14, 0.7, 0.14), railMat);
          post.position.copy(p0); post.position.y += 0.35;
          const off = new THREE.Vector3().subVectors(p1, p0).cross(new THREE.Vector3(0, 1, 0)).normalize().multiplyScalar(side * (width / 2 - 0.08));
          post.position.add(off); scene.add(post);
        }
      }
      // 兩側細欄杆
      for (const side of [-1, 1]) {
        const r2 = new THREE.Mesh(new THREE.BoxGeometry(0.08, 0.08, len + 0.05), railMat);
        r2.position.copy(seg.position); r2.quaternion.copy(seg.quaternion);
        r2.translateX(side * (width / 2 - 0.08)); r2.translateY(0.62);
        scene.add(r2);
      }
    }
    // 島內小徑：橋頭 → 廣場
    for (const [islandId, end] of [[br.a, A], [br.b, B]]) {
      const isl = islands[islandId]; if (!isl) continue;
      const c = isl.center;
      const v = new THREE.Vector3(end.x - c.x, 0, end.z - c.z);
      const full = v.length(); const len = Math.max(0.1, full - 3.2);
      const path = new THREE.Mesh(new THREE.BoxGeometry(1.5, 0.06, len), matOf('#E9DCC6'));
      const startPt = c.clone().addScaledVector(v.clone().normalize(), 3.2);
      path.position.set((startPt.x + end.x) / 2, GRASS_TOP + 0.03, (startPt.z + end.z) / 2);
      path.lookAt(end.x, GRASS_TOP + 0.03, end.z); path.receiveShadow = true;
      scene.add(path);
    }
  }

  // ── 協作線：環橋上的小貨箱 ──
  const crateGeo = new THREE.BoxGeometry(0.62, 0.62, 0.62);
  const crates = [];
  const flowGroup = new THREE.Group(); scene.add(flowGroup);
  function setFlow(flow) {
    while (crates.length) flowGroup.remove(crates.pop().mesh);
    for (const br of bridgeList) {
      if (br.kind !== 'ring') continue;
      const n = Math.max(0, Math.min(6, Number((flow || {})[br.key]) || 0));
      const color = (islands[br.a] && islands[br.a].color) || '#C9A47A';
      for (let i = 0; i < n; i++) {
        const m = new THREE.Mesh(crateGeo, matOf(color));
        m.castShadow = true; flowGroup.add(m);
        crates.push({ mesh: m, curve: bridgeCurves[br.key], t: i / n, speed: 0.06 + 0.01 * (i % 3) });
      }
    }
  }

  // 雲、船
  const clouds = [];
  for (let i = 0; i < 9; i++) {
    const c = cloud(i / 9);
    c.position.set(-160 + i * 38 + hash01('cx', i) * 20, 30 + hash01('cyy', i) * 12, -90 + hash01('cz', i) * 160);
    scene.add(c); clouds.push(c);
  }
  const boats = [boat('#E8743B'), boat('#4C8DF6'), boat('#43A86B')].map((b, i) => { scene.add(b); return { b, r: 44 + i * 7, w: (i % 2 ? -1 : 1) * (0.05 + i * 0.012), a: i * 2.1 }; });

  // 煙（執行院有人在工作時冒）
  const smoke = [];
  const smokeMat = new THREE.MeshLambertMaterial({ color: '#F2EEE9', transparent: true, opacity: 0.8, flatShading: true });
  const exec = islands.exec;
  let smokeOn = false;
  if (exec && exec.building.userData.chimneyTop) {
    for (let i = 0; i < 6; i++) {
      const s = new THREE.Mesh(new THREE.IcosahedronGeometry(0.45, 0), smokeMat);
      s.visible = false; scene.add(s); smoke.push({ m: s, t: i / 6 });
    }
  }

  // ── 時段（1.2 秒過渡）──
  let todCur = { ...TOD.day }, todFrom = null, todTo = null, todT = 1, todName = 'day';
  const cA = new THREE.Color(), cB = new THREE.Color();
  function applyTod(p) {
    skyU.top.value.set(p.top); skyU.bottom.value.set(p.bottom);
    scene.fog.color.set(p.fog); sun.color.set(p.sun); sun.intensity = p.sunI; sun.position.set(...p.sunPos);
    hemi.color.set(p.hemiSky); hemi.groundColor.set(p.hemiGround); hemi.intensity = p.hemiI;
    seaMat.color.set(p.sea); glassMat.emissiveIntensity = p.glow; lampMat.emissiveIntensity = p.lamp;
  }
  const lerpHex = (a, b, t) => '#' + cA.set(a).lerp(cB.set(b), t).getHexString();
  function lerpTod(a, b, t) {
    const o = {};
    for (const k of Object.keys(b)) {
      if (typeof b[k] === 'string') o[k] = lerpHex(a[k], b[k], t);
      else if (Array.isArray(b[k])) o[k] = b[k].map((v, i) => a[k][i] + (v - a[k][i]) * t);
      else o[k] = a[k] + (b[k] - a[k]) * t;
    }
    return o;
  }
  function setTimeOfDay(name, instant = false) {
    if (!TOD[name]) return;
    todName = name;
    if (instant) { todCur = { ...TOD[name] }; applyTod(todCur); todT = 1; return; }
    todFrom = { ...todCur }; todTo = TOD[name]; todT = 0;
  }
  applyTod(todCur);

  // ── 每座島的狀態（看板、信箱、十字、煙）──
  const noteColors = ['#FFD866', '#FF9EB1', '#9ED8FF', '#B9F0A6'];
  // 便利貼共用一個幾何，而且只有張數變了才重建（審查 2026-12-01：原本每 4 秒 new 一批 BoxGeometry、從不 dispose，常駐幾天會把分頁拖垮）
  const noteGeo = new THREE.BoxGeometry(0.5, 0.5, 0.05);
  let noteCount = -1;
  function setIslandStatus(data, liveCounts) {
    const isl = (data && data.islands) || {};
    const q = (data && data.queue && data.queue.counts) || {};
    const plan = islands.plan && islands.plan.building.userData.notes;
    const n = Math.min(12, Number(q.backlog) || 0);
    if (plan && n !== noteCount) {
      noteCount = n;
      while (plan.children.length) plan.remove(plan.children[0]);
      for (let i = 0; i < n; i++) {
        const m = new THREE.Mesh(noteGeo, matOf(noteColors[i % 4]));
        m.position.set(-1.25 + (i % 6) * 0.5, 2.55 - Math.floor(i / 6) * 0.62, 0.09);
        m.rotation.z = (hash01('note', i) - 0.5) * 0.3;
        plan.add(m);
      }
    }
    const hqB = islands.hq && islands.hq.building.userData;
    if (hqB && hqB.mailFlag) {
      const n = Number((data && data.inbox && data.inbox.total) || 0);
      hqB.mailFlag.position.y = n > 0 ? 1.85 : 1.35;
      hqB.mailFlag.rotation.z = n > 0 ? 0 : Math.PI / 2;
    }
    const h = islands.health && islands.health.building.userData;
    if (h && h.crossMat) {
      const light = isl.status && isl.status.health && isl.status.health.light;
      const c = light === 'red' ? '#E0525E' : light === 'yellow' ? '#E8A93B' : light === 'grey' ? '#B5ADA4' : '#3FA56A';
      h.crossMat.color.set(c); h.crossMat.emissive.set(c);
    }
    smokeOn = !!(liveCounts && liveCounts.exec > 0);
  }

  // 每幀不 new 物件：貨箱位置與煙囪世界座標都寫進共用向量（建築不會動，煙囪座標算一次就好）
  const crateTmp = new THREE.Vector3();
  let chimneyWorld = null;
  function update(dt, t, paused) {
    seaU.uTime.value = t;
    if (todT < 1) { todT = Math.min(1, todT + dt / 1.2); todCur = lerpTod(todFrom, todTo, todT); applyTod(todCur); }
    const hqB = islands.hq.building.userData;
    if (hqB.beacon) hqB.beacon.visible = Math.sin(t * 3) > -0.2;
    if (paused) return;
    for (const c of clouds) { c.position.x += dt * 1.2; if (c.position.x > 220) c.position.x = -220; }
    for (const bt of boats) {
      bt.a += bt.w * dt; const x = Math.cos(bt.a) * bt.r, z = Math.sin(bt.a) * bt.r;
      bt.b.position.set(x, 0.15 + Math.sin(t * 1.6 + bt.r) * 0.08, z);
      bt.b.rotation.y = -bt.a + (bt.w > 0 ? -Math.PI / 2 : Math.PI / 2);
      bt.b.rotation.z = Math.sin(t * 1.3 + bt.r) * 0.05;
    }
    for (const c of crates) {
      c.t = (c.t + dt * c.speed) % 1;
      const p = c.curve.getPoint(c.t, crateTmp);
      c.mesh.position.set(p.x, p.y + 0.42 + Math.abs(Math.sin(t * 6 + c.t * 20)) * 0.06, p.z);
      c.mesh.rotation.y = c.t * 3;
    }
    for (const id in islands) {
      const f = islands[id].flag;
      if (f) { const fl = f.userData.flag; fl.rotation.y = Math.sin(t * 2.2 + id.length) * 0.25; }
    }
    const crane = islands.exec && islands.exec.building.userData.crane;
    if (crane) crane.rotation.y = Math.sin(t * 0.35) * 0.6;
    const ck = islands.verify && islands.verify.building.userData.check;
    if (ck) ck.rotation.y = t * 0.8;
    const scope = islands.analysis && islands.analysis.building.userData.scope;
    if (scope) scope.rotation.z = Math.sin(t * 0.4) * 0.25;
    if (smoke.length) {
      if (!chimneyWorld) {
        islands.exec.building.updateWorldMatrix(true, false);
        chimneyWorld = islands.exec.building.localToWorld(islands.exec.building.userData.chimneyTop.clone());
      }
      const base = chimneyWorld;
      for (const s of smoke) {
        s.t = (s.t + dt * 0.18) % 1;
        s.m.visible = smokeOn;
        if (!smokeOn) continue;
        s.m.position.set(base.x + Math.sin(s.t * 7) * 0.4 + s.t * 1.4, base.y + s.t * 5, base.z - s.t * 0.6);
        s.m.scale.setScalar(0.5 + s.t * 1.4);
      }
    }
  }

  return {
    THREE, scene, camera, renderer, controls, islands, pickables, layout: L, bridgeCurves,
    setTimeOfDay, get tod() { return todName; }, setFlow, setIslandStatus, update,
    flowGroup,
  };
}
