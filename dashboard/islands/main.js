// HQ 群島：主程式——接起世界、小人、面板；點擊、鏡頭飛行／跟隨、名牌投影、日誌、輪詢。
import * as THREE from 'three';
import { createWorld, clockTod } from './world.js';
import { createPeople } from './people.js';
import { createUI } from './ui.js';
import { defsFrom, isDemo, startPolling, ICON_EMOJI } from './data.js';
import { pentagon, R } from './geo.js';

const EMBED = window.HQ_EMBED || null;
const demo = isDemo();
const state = { defs: defsFrom(EMBED), data: EMBED, live: { agents: [], counts: {} }, selIsland: null, selPerson: null };
const toggles = { names: true, flow: true, pause: false, bird: false, log: false };
let manualTod = null;

const ui = createUI({
  getState: () => state,
  onIsland: (id) => focusIsland(id),
  onPerson: (id) => focusPerson(id),
  onTod: (name) => { manualTod = name; world && world.setTimeOfDay(name); ui.setTod(name); },
  onTool: (tool, btn) => toggleTool(tool, btn),
  onCloseCard: () => goHome(),
  onInbox: () => { state.selPerson = null; people && people.select(null); },
});
if (demo) document.getElementById('demoBadge').classList.remove('hidden');

function webglOK() {
  try { const c = document.createElement('canvas'); return !!(c.getContext('webgl2') || c.getContext('webgl')); } catch { return false; }
}

const stage = document.getElementById('stage');
let world = null, people = null;
try {
  if (!webglOK()) throw new Error('no webgl');
  world = createWorld(stage, state.defs);
  people = createPeople(world, state.defs);
} catch (e) {
  world = null;
  const n = document.getElementById('nogl');
  n.textContent = '這台裝置畫不了 3D（WebGL 不可用）。右側清單與卡片照常可用。';
  n.classList.remove('hidden');
  console.error(e);
}
document.getElementById('loading').style.opacity = '0';
setTimeout(() => document.getElementById('loading').remove(), 700);

// ── 版面：右側面板吃掉 360px，讓群島置中在可見區 ──
function panelWidth() { return window.innerWidth > 760 ? 360 : 0; }
// 畫面「視覺中心」：沒開卡＝扣掉右側面板後的中間；開了左側卡（桌機）＝卡與面板之間的中間。
// 用 setViewOffset 把投影中心挪過去（shift＝畫布中心到視覺中心的距離），切換時 0.6 秒內滑過去。
let viewShift = null, viewShiftTo = 0;
function wantShift() {
  const w = window.innerWidth, p = panelWidth();
  if (!p) return 0;
  const left = ui.cardOpen ? 400 : 0;
  return w / 2 - (left + w - p) / 2;
}
function applyView(shift) {
  const w = window.innerWidth, h = window.innerHeight;
  const W = w + 2 * Math.abs(shift);
  world.camera.aspect = W / h;
  if (Math.abs(shift) < 0.5) world.camera.clearViewOffset();
  else world.camera.setViewOffset(W, h, shift > 0 ? 2 * shift : 0, 0, w, h);
  world.camera.updateProjectionMatrix();
}
function resize() {
  if (!world) return;
  world.renderer.setSize(window.innerWidth, window.innerHeight);
  viewShiftTo = wantShift(); viewShift = viewShiftTo;
  applyView(viewShift);
}
window.addEventListener('resize', () => { resize(); HOME.dist = fitDistance(HOME.polar); if (!state.selIsland && !state.selPerson && !toggles.bird) flyTo(HOME.target, HOME.dist, HOME.polar, 0); });
resize();

// ── 鏡頭：飛行（0.9 秒 easeInOut）與跟隨 ──
let fly = null;
const HOME = { target: new THREE.Vector3(0, 0, 2), dist: 90, polar: 0.86 };
function sph(target, dist, polar, az) {
  return new THREE.Vector3(target.x + dist * Math.sin(polar) * Math.sin(az), target.y + dist * Math.cos(polar), target.z + dist * Math.sin(polar) * Math.cos(az));
}
// 依視窗算「剛好放得下整個群島」的距離：二分搜尋，讓六座島的外緣＋HQ 塔頂都投影在可見區（扣掉右側面板與上下工具列）
function fitDistance(polar, az = 0) {
  if (!world) return 90;
  const pts = [new THREE.Vector3(0, 13, 0)];
  for (const id of ['hq', ...state.defs.order]) {
    const o = world.layout[id];
    for (const [x, y] of pentagon(o.cx, o.cy, R + 1.7, o.vertexAngle)) pts.push(new THREE.Vector3(x, 0, -y));
  }
  const w = window.innerWidth, h = window.innerHeight, p = panelWidth();
  const saved = viewShift; applyView(p ? p / 2 : 0);
  const cam = world.camera.clone();
  applyView(saved ?? 0);
  const box = w > 760 ? [28, w - p - 28, 96, h - 64] : [10, w - 10, 250, h - 120];   // 手機：上面是品牌＋兩排工具列、下面是抽屜把手
  const fits = (d) => {
    cam.position.copy(sph(HOME.target, d, polar, az)); cam.lookAt(HOME.target); cam.updateMatrixWorld();
    return pts.every((q) => {
      const v2 = q.clone().project(cam);
      const x = (v2.x + 1) / 2 * w, y = (1 - v2.y) / 2 * h;
      return v2.z < 1 && x >= box[0] && x <= box[1] && y >= box[2] && y <= box[3];
    });
  };
  let lo = 20, hi = 400;
  for (let i = 0; i < 24; i++) { const mid = (lo + hi) / 2; if (fits(mid)) hi = mid; else lo = mid; }
  return hi;
}
function flyTo(target, dist, polar, az) {
  if (!world) return;
  const c = world.controls;
  const azimuth = az ?? c.getAzimuthalAngle();
  fly = { t: 0, fromPos: world.camera.position.clone(), fromTgt: c.target.clone(), toTgt: target.clone(), toPos: sph(target, dist, polar, azimuth) };
}
const ease = (x) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
function goHome() {
  state.selIsland = null; state.selPerson = null; people && people.select(null);
  ui.hideCard(); ui.renderIndex();
  flyTo(HOME.target, toggles.bird ? 150 : HOME.dist, toggles.bird ? 0.02 : HOME.polar, toggles.bird ? 0 : 0);
}
function focusIsland(id) {
  if (!state.defs.islands[id] && id !== 'hq') return;
  state.selIsland = id; state.selPerson = null; people && people.select(null);
  ui.showIsland(id); ui.renderIndex();
  document.getElementById('index').classList.remove('open');
  if (world) { const c = world.islands[id].center; flyTo(new THREE.Vector3(c.x, 1, c.z), 40, toggles.bird ? 0.05 : 0.9); }
}
function focusPerson(id) {
  const a = (state.live.agents || []).find((x) => x.id === id);
  if (!a) return;
  state.selPerson = id; state.selIsland = a.island;
  people && people.select(id);
  ui.showPerson(a); ui.renderIndex();
  document.getElementById('index').classList.remove('open');
  const p = people && people.get(id);
  if (world && p) flyTo(p.group.position.clone().setY(1.5), 17, 1.0);
}

function toggleTool(tool, btn) {
  toggles[tool] = !toggles[tool];
  if (btn) btn.classList.toggle('on', toggles[tool]);
  if (tool === 'flow' && world) world.flowGroup.visible = toggles.flow;
  if (tool === 'log') document.getElementById('log').classList.toggle('hidden', !toggles.log);
  if (tool === 'bird' && world) {
    if (toggles.bird) flyTo(state.selIsland && !state.selPerson ? world.islands[state.selIsland].center.clone() : HOME.target, state.selIsland ? 60 : 150, 0.02, 0);
    else if (state.selIsland) focusIsland(state.selIsland); else flyTo(HOME.target, HOME.dist, HOME.polar);
  }
}

// ── 點擊（拖曳不算點）──
const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
let downAt = null;
if (world) {
  const cv = world.renderer.domElement;
  cv.addEventListener('pointerdown', (e) => { downAt = [e.clientX, e.clientY]; fly = null; });
  cv.addEventListener('pointerup', (e) => {
    if (!downAt || Math.hypot(e.clientX - downAt[0], e.clientY - downAt[1]) > 6) return;
    const r = cv.getBoundingClientRect();
    ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ndc, world.camera);
    const hp = ray.intersectObjects(people.hitboxes(), false)[0];
    if (hp) { focusPerson(hp.object.userData.agentId); return; }
    const hi = ray.intersectObjects(world.pickables, false)[0];
    if (hi && hi.object.userData.island) { focusIsland(hi.object.userData.island); return; }
    goHome();
  });
  cv.addEventListener('pointermove', (e) => {
    if (e.buttons) return;
    const r = cv.getBoundingClientRect();
    ndc.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ndc, world.camera);
    const hit = ray.intersectObjects(people.hitboxes(), false)[0] || ray.intersectObjects(world.pickables, false)[0];
    cv.style.cursor = hit ? 'pointer' : 'grab';
  });
}

// ── 資料 ──
function applyData(d) {
  state.data = d;
  const nd = defsFrom(d);
  if (nd !== state.defs && JSON.stringify(nd.order) === JSON.stringify(state.defs.order)) state.defs = nd;
  if (world) { world.setIslandStatus(d, state.live.counts); world.setFlow(d && d.islands && d.islands.flow); }
  ui.setDataTime(d && d.generated_at);
  refreshPanels();
}
function refreshPanels() {
  ui.renderIndex();
  if (!ui.cardOpen) return;
  if (ui.cardKind === 'inbox') ui.showInbox(true);
  else if (ui.cardKind === 'person' && state.selPerson) {
    const a = (state.live.agents || []).find((x) => x.id === state.selPerson);
    if (a) ui.showPerson(a, true);
  } else if (ui.cardKind === 'island' && state.selIsland) ui.showIsland(state.selIsland, true);
}
const isl = (id) => (state.defs.islands[id] && state.defs.islands[id].short) || id;
function diffLog(prev, next) {
  const out = [], now = new Date().toISOString();
  const pm = new Map((prev || []).map((a) => [a.id, a]));
  const nm = new Map((next || []).map((a) => [a.id, a]));
  for (const a of next || []) {
    const p = pm.get(a.id);
    if (!p) out.push({ at: now, text: `🟢 ${a.name} 到了${isl(a.island)}` });
    else {
      if (a.status === 'waiting' && p.status !== 'waiting') out.push({ at: now, text: `🙋 ${a.name} 在等你` });
      const pk = p.action ? p.action.at + p.action.text : '', nk = a.action ? a.action.at + a.action.text : '';
      if (a.action && pk !== nk) out.push({ at: a.action.at || now, text: `${ICON_EMOJI[a.action.icon] || '⚙️'} ${a.name}：${a.action.text}` });
    }
  }
  for (const p of prev || []) if (!nm.has(p.id)) out.push({ at: now, text: `👋 ${p.name} 收工了` });
  return out.slice(0, 12);
}
let firstLive = true;
function applyLive(l) {
  const agents = Array.isArray(l.agents) ? l.agents : [];
  const logs = diffLog(state.live.agents, agents);
  if (!firstLive && logs.length) ui.pushLog(logs);
  if (firstLive) ui.pushLog([{ at: new Date().toISOString(), text: `📡 連上了：${agents.length} 人在島上` }]);
  firstLive = false;
  state.live = { agents, counts: l.counts || {} };
  if (people) people.sync(agents);
  if (world) world.setIslandStatus(state.data, state.live.counts);
  if (state.selPerson && !agents.find((a) => a.id === state.selPerson)) {
    ui.pushLog([{ at: new Date().toISOString(), text: '（你在看的那位已經收工了）' }]);
    state.selPerson = null; people && people.select(null);
    if (state.selIsland && ui.cardKind === 'person') ui.showIsland(state.selIsland, true);
  } else if (state.selPerson && people) people.select(state.selPerson);   // 換島重生後把選取圈補回來
  refreshPanels();
}

if (EMBED) applyData(EMBED);
else { ui.renderIndex(); if (world) world.setFlow({ 'plan>exec': 2, 'exec>verify': 1, 'verify>health': 1, 'health>analysis': 1, 'analysis>plan': 1 }); }
startPolling({
  demo,
  onData: (d, ok) => { if (ok && d) applyData(d); },
  onLive: (l, ok) => {
    // available:false＝後端自己掃壞了：沿用舊資料、燈變灰（不要當成全員收工，審查 2026-12-01）
    if (ok && l && l.available !== false) { applyLive(l); ui.setLive(true, demo ? 'DEMO 假資料' : `即時 · ${state.live.agents.length} 人`); }
    else ui.setLive(false, ok ? '即時掃描暫時失敗（沿用舊資料）' : '連不上 api/live（沿用舊資料）');
  },
});

// ── 時段：照本機時鐘，手動切了就照手動 ──
function syncTod() { const t = manualTod || clockTod(); if (world && world.tod !== t) world.setTimeOfDay(t); ui.setTod(t); }
if (world) world.setTimeOfDay(manualTod || clockTod(), true);
syncTod();
setInterval(syncTod, 60000);

// ── 名牌投影 ──
const v = new THREE.Vector3();
function project(pos, el, dy = 0) {
  v.copy(pos).project(world.camera);
  const w = window.innerWidth, h = window.innerHeight;
  if (v.z > 1 || v.z < -1 || v.x < -1.2 || v.x > 1.2 || v.y < -1.2 || v.y > 1.2) { el.style.opacity = '0'; return; }
  const x = (v.x + 1) / 2 * w, y = (1 - v.y) / 2 * h + dy;
  el.style.opacity = '1';
  el.style.transform = `translate(-50%,-100%) translate(${x.toFixed(1)}px,${y.toFixed(1)}px)`;
}
const LIGHT_CSS = { green: 'var(--green)', yellow: 'var(--yellow)', red: 'var(--red)', grey: 'var(--grey)' };
const keepNames = new Set();
function placeLabels() {
  const st = (state.data && state.data.islands && state.data.islands.status) || {};
  for (const id of ['hq', ...state.defs.order]) {
    const t = ui.islandTag(id); const isl3 = world.islands[id];
    // 有變才寫 DOM（每幀無條件寫＝每秒幾百次 DOM 寫入，審查 2026-12-01）；超過 12 人畫不下的用「+N」
    const n = (state.live.counts && state.live.counts[id]) || 0;
    const ov = (people && people.overflow[id]) || 0;
    const cnt = ov ? `${n} 人 · 畫出 ${n - ov}` : `${n} 人`;
    if (t._cnt !== cnt) { t._cnt = cnt; t.cnt.textContent = cnt; }
    const dot = LIGHT_CSS[(st[id] || {}).light] || LIGHT_CSS.grey;
    if (t._dot !== dot) { t._dot = dot; t.dot.style.background = dot; }
    // 外圈院的名牌放在島的外側（離 HQ 遠的那邊），才不會跟 HQ 塔頂的名牌疊在一起
    if (id === 'hq') v.set(isl3.center.x, isl3.labelY, isl3.center.z);
    else {
      const len = Math.hypot(isl3.center.x, isl3.center.z) || 1;
      v.set(isl3.center.x + (isl3.center.x / len) * 5.5, 7.5, isl3.center.z + (isl3.center.z / len) * 5.5);
    }
    project(v, t.n);
  }
  const keep = keepNames; keep.clear();
  const near = world.camera.position.distanceTo(world.controls.target) < 62;
  if (toggles.names) {
    for (const p of people.people.values()) {
      // 遠景只留頭上泡泡（不然名牌疊成一團）；拉近、被選到、或在等你的人才掛名字
      if (!near && p.id !== state.selPerson && p.agent.status !== 'waiting') continue;
      keep.add(p.id);
      const tag = ui.nameTag(p.id);
      const label = p.agent.status === 'waiting' ? `🙋 ${p.agent.name}` : p.agent.name;
      if (tag.textContent !== label) tag.textContent = label;
      tag.classList.toggle('wait', p.agent.status === 'waiting');
      people.headPos(p, v);
      project(v, tag, -4);
    }
  }
  ui.pruneNames(keep);
}

// ── 主迴圈（分頁隱藏時不畫）──
let last = performance.now(), T = 0;
const followTmp = new THREE.Vector3(), followDelta = new THREE.Vector3();
function frame(now) {
  requestAnimationFrame(frame);
  if (!world || document.hidden) { last = now; return; }
  const dt = Math.min(0.05, (now - last) / 1000); last = now;
  if (!toggles.pause) T += dt;
  world.update(dt, T, toggles.pause);
  people.update(dt, T, toggles.pause);
  if (fly) {
    fly.t = Math.min(1, fly.t + dt / 0.9);
    const k = ease(fly.t);
    world.camera.position.lerpVectors(fly.fromPos, fly.toPos, k);
    world.controls.target.lerpVectors(fly.fromTgt, fly.toTgt, k);
    if (fly.t >= 1) fly = null;
  } else if (state.selPerson) {
    const p = people.get(state.selPerson);
    if (p) {
      followTmp.copy(p.group.position).setY(1.5);
      followDelta.subVectors(followTmp, world.controls.target).multiplyScalar(Math.min(1, dt * 3));
      world.controls.target.add(followDelta); world.camera.position.add(followDelta);
    }
  }
  viewShiftTo = wantShift();
  if (Math.abs(viewShiftTo - viewShift) > 0.5) { viewShift += (viewShiftTo - viewShift) * Math.min(1, dt * 6); applyView(viewShift); }
  world.controls.update();
  world.renderer.render(world.scene, world.camera);
  placeLabels();
}
if (world) {
  HOME.dist = fitDistance(HOME.polar);
  world.camera.position.copy(sph(HOME.target, HOME.dist * 1.35, 1.05, 0.35));
  world.controls.target.copy(HOME.target);
  flyTo(HOME.target, HOME.dist, HOME.polar, 0);
}
requestAnimationFrame(frame);

// 除錯／測試用（唯讀窺視；不影響行為）
window.__hq = { get world() { return world; }, get people() { return people; }, HOME, fitDistance, state, toggles };
