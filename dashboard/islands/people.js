// HQ 群島：小人＝/api/live 的 agents（規格 §1）。
// 用 agent.id 穩定對應：同一個人每 4 秒更新只改狀態，不重生（不閃）。新人「蹦」出來、走的人縮掉。
import * as THREE from 'three';
import { GROUND_Y, matOf } from './world.js';
import { hash01, randomWalkPoint, toXZ, WALK_MIN, WALK_MAX } from './geo.js';
import { ICON_EMOJI } from './data.js';

export const MAX_PER_ISLAND = 12;
const SKIN = ['#F6D3B3', '#EDC29E', '#E2B08A', '#F9DEC6', '#D9A47C'];
const HAIR = ['#2E2622', '#4A3328', '#6B4A33', '#1F1B1A', '#8C5A3C', '#3B3F4A'];

// ── 頭上泡泡（canvas 貼圖，依 key 快取）──
const _tex = new Map();
function bubbleTex(key, glyph, bg, fg) {
  if (_tex.has(key)) return _tex.get(key);
  const c = document.createElement('canvas'); c.width = 128; c.height = 128;
  const g = c.getContext('2d');
  g.fillStyle = 'rgba(60,40,20,.18)';
  g.beginPath(); g.roundRect(12, 14, 104, 86, 30); g.fill();
  g.fillStyle = bg;
  g.beginPath(); g.roundRect(10, 8, 104, 86, 30); g.fill();
  g.beginPath(); g.moveTo(52, 92); g.lineTo(64, 116); g.lineTo(76, 92); g.closePath(); g.fill();
  g.font = '56px "Segoe UI Emoji","Apple Color Emoji","Noto Color Emoji",sans-serif';
  g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillStyle = fg;
  g.fillText(glyph, 62, 53);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace;
  _tex.set(key, t);
  return t;
}
function bubbleFor(agent) {
  if (agent.status === 'waiting') return bubbleTex('wait', '?', '#E8743B', '#FFFFFF');
  if (agent.status === 'idle') return bubbleTex('idle', '💤', '#EFEAE4', '#000');
  const icon = (agent.action && agent.action.icon) || 'think';
  return bubbleTex('i:' + icon, ICON_EMOJI[icon] || '⚙️', '#FFFFFF', '#000');
}

const geo = {
  leg: new THREE.CapsuleGeometry(0.16, 0.38, 2, 6),
  body: new THREE.CapsuleGeometry(0.42, 0.5, 3, 8),
  arm: new THREE.CapsuleGeometry(0.11, 0.42, 2, 5),
  head: new THREE.SphereGeometry(0.58, 14, 10),
  hair: new THREE.SphereGeometry(0.61, 14, 8, 0, Math.PI * 2, 0, Math.PI * 0.55),
  eye: new THREE.SphereGeometry(0.06, 6, 4),
  ring: new THREE.RingGeometry(0.75, 0.98, 28),
  hit: new THREE.BoxGeometry(1.4, 3.0, 1.4),
  ant: new THREE.CylinderGeometry(0.03, 0.03, 0.5, 4),
  antBall: new THREE.SphereGeometry(0.1, 6, 4),
};
const eyeMat = new THREE.MeshBasicMaterial({ color: '#2A2521' });
const hitMat = new THREE.MeshBasicMaterial({ visible: false });
const ringMat = new THREE.MeshBasicMaterial({ color: '#E8743B', transparent: true, opacity: 0.95, side: THREE.DoubleSide, depthWrite: false });
const pantsMat = matOf('#4B4E63');

function buildFigure(agent, color) {
  const g = new THREE.Group();
  const sub = agent.kind === 'subagent';
  const skin = SKIN[Math.floor(hash01(agent.id, 1) * SKIN.length)];
  const hair = HAIR[Math.floor(hash01(agent.id, 2) * HAIR.length)];
  const legL = new THREE.Mesh(geo.leg, pantsMat); legL.position.set(-0.2, 0.36, 0);
  const legR = new THREE.Mesh(geo.leg, pantsMat); legR.position.set(0.2, 0.36, 0);
  const body = new THREE.Mesh(geo.body, matOf(color)); body.position.y = 1.15;
  const armL = new THREE.Mesh(geo.arm, matOf(color)); armL.position.set(-0.52, 1.2, 0);
  const armR = new THREE.Mesh(geo.arm, matOf(color)); armR.position.set(0.52, 1.2, 0);
  const head = new THREE.Group(); head.position.y = 2.05;
  const skull = new THREE.Mesh(geo.head, matOf(skin));
  const cap = new THREE.Mesh(geo.hair, matOf(hair)); cap.position.y = 0.06; cap.rotation.x = -0.25;
  const e1 = new THREE.Mesh(geo.eye, eyeMat); e1.position.set(-0.2, -0.02, 0.53);
  const e2 = new THREE.Mesh(geo.eye, eyeMat); e2.position.set(0.2, -0.02, 0.53);
  head.add(skull, cap, e1, e2);
  if (sub) {                                       // subagent：頭上一根天線
    const a = new THREE.Mesh(geo.ant, matOf('#6B625A')); a.position.y = 0.78;
    const b = new THREE.Mesh(geo.antBall, matOf(color)); b.position.y = 1.06;
    head.add(a, b);
  }
  for (const m of [legL, legR, body, armL, armR, skull, cap]) m.castShadow = true;
  g.add(legL, legR, body, armL, armR, head);
  const bubble = new THREE.Sprite(new THREE.SpriteMaterial({ map: bubbleFor(agent), depthWrite: false, transparent: true }));
  bubble.scale.set(1.05, 1.05, 1); bubble.position.y = 3.25 + (sub ? 0.35 : 0);
  g.add(bubble);
  const ring = new THREE.Mesh(geo.ring, ringMat); ring.rotation.x = -Math.PI / 2; ring.position.y = 0.04; ring.visible = false;
  g.add(ring);
  const hit = new THREE.Mesh(geo.hit, hitMat); hit.position.y = 1.4; hit.userData.agentId = agent.id;
  g.add(hit);
  const k = sub ? 1.05 : 1.35;                       // 島寬 20：小人要大到遠景也看得到
  g.scale.setScalar(k);
  return { group: g, parts: { legL, legR, armL, armR, body, head, bubble, ring }, hit, baseScale: k };
}

export function createPeople(world, defs) {
  const people = new Map();          // id → person
  const scene = world.scene;
  const colorOf = (island) => (defs.islands[island] && defs.islands[island].color) || '#E8743B';
  const overflow = {};               // island → 沒畫出來的人數
  let selected = null;

  function entryPoint(island) {
    const o = world.layout[island];
    if (!o) return [0, 0];
    if (island === 'hq') return randomWalkPoint(o);
    // 從靠 HQ 那座橋的橋頭走進來
    const len = Math.hypot(o.cx, o.cy) || 1;
    const r = WALK_MAX + 0.4;
    return [o.cx - (o.cx / len) * r, o.cy - (o.cy / len) * r];
  }

  function place(p, x, y) {
    const [x3, z3] = toXZ(x, y);
    p.group.position.set(x3, GROUND_Y, z3);
  }

  function sync(agents) {
    const keep = new Set();
    const byIsland = {};
    for (const a of agents || []) {
      if (!a || !a.id || !world.layout[a.island]) continue;
      (byIsland[a.island] = byIsland[a.island] || []).push(a);
    }
    const rank = (a) => (a.status === 'waiting' ? 0 : a.status === 'working' ? 1 : 2) + (a.kind === 'session' ? 0 : 0.5);
    for (const isl of Object.keys(world.layout)) overflow[isl] = 0;
    for (const [isl, list] of Object.entries(byIsland)) {
      list.sort((x, y) => rank(x) - rank(y) || String(x.id).localeCompare(String(y.id)));
      overflow[isl] = Math.max(0, list.length - MAX_PER_ISLAND);
      for (const a of list.slice(0, MAX_PER_ISLAND)) keep.add(a.id);
    }
    for (const a of agents || []) {
      if (!keep.has(a.id)) continue;
      let p = people.get(a.id);
      if (p && p.agent.island !== a.island) { despawn(p); p = null; }      // 換島＝離開再進場
      if (!p) {
        const fig = buildFigure(a, colorOf(a.island));
        p = { id: a.id, agent: a, ...fig, state: 'spawn', life: 0, target: null, pause: 1 + hash01(a.id, 3) * 2, phase: hash01(a.id, 4) * 6, leaving: false };
        const [x, y] = entryPoint(a.island);
        place(p, x, y);
        p.group.scale.setScalar(0.001);
        scene.add(p.group);
        people.set(a.id, p);
      }
      const prevKey = bubbleKey(p.agent);
      p.agent = a;
      if (bubbleKey(a) !== prevKey) { p.parts.bubble.material.map = bubbleFor(a); p.parts.bubble.material.needsUpdate = true; p.pop = 0.35; }
    }
    for (const [id, p] of people) if (!keep.has(id) && !p.leaving) despawn(p);
  }
  const bubbleKey = (a) => `${a.status}:${(a.action && a.action.icon) || ''}`;

  function despawn(p) {
    p.leaving = true; p.life = 0;
    // 不在這裡清 selected：同一個 id 換島會先離場再重生，選取要留著；真的消失由 main 判斷後 select(null)（審查 2026-12-01）
    // 先從 map 拿掉（同 id 可能馬上在別島重生），動畫完再從場景移除
    people.delete(p.id);
    dying.push(p);
  }
  const dying = [];

  function pickTarget(p) {
    const o = world.layout[p.agent.island];
    const rnd = () => Math.random();
    const [x, y] = randomWalkPoint(o, rnd);
    const [x3, z3] = toXZ(x, y);
    p.target = new THREE.Vector3(x3, GROUND_Y, z3);
  }

  const tmp = new THREE.Vector3();
  function update(dt, t, paused) {
    for (let i = dying.length - 1; i >= 0; i--) {
      const p = dying[i]; p.life += dt;
      const s = Math.max(0, 1 - p.life / 0.45) * p.baseScale;
      p.group.scale.setScalar(Math.max(0.001, s));
      p.group.position.y = GROUND_Y + p.life * 1.2;
      if (p.life > 0.45) { scene.remove(p.group); p.parts.bubble.material.dispose(); dying.splice(i, 1); }   // 幾何與貼圖共用、不釋放；泡泡材質是每人一份
    }
    for (const p of people.values()) {
      const P = p.parts, a = p.agent;
      if (p.state === 'spawn') {
        p.life += dt;
        const k = Math.min(1, p.life / 0.5);
        const bounce = 1 + Math.sin(k * Math.PI) * 0.25;
        p.group.scale.setScalar(Math.max(0.001, k * bounce * p.baseScale));
        if (k >= 1) { p.state = 'live'; p.group.scale.setScalar(p.baseScale); }
      }
      if (p.pop > 0) { p.pop -= dt; const s = 1.05 + Math.sin((0.35 - p.pop) / 0.35 * Math.PI) * 0.35; P.bubble.scale.set(s, s, 1); }
      P.ring.visible = selected === p.id;
      if (P.ring.visible) P.ring.rotation.z += dt * 1.5;
      if (paused) continue;
      const ph = t * 6 + p.phase;
      if (a.status === 'waiting') {                   // 原地跳、轉向鏡頭
        p.group.position.y = GROUND_Y + Math.abs(Math.sin(t * 5 + p.phase)) * 0.45;
        P.armL.rotation.z = 2.6; P.armR.rotation.z = -0.3;
        P.legL.rotation.x = P.legR.rotation.x = 0;
        p.group.rotation.y += (0 - p.group.rotation.y) * Math.min(1, dt * 4);
        continue;
      }
      p.group.position.y = GROUND_Y;
      if (a.status === 'idle') {                      // 站著發呆、慢慢呼吸
        const br = 1 + Math.sin(t * 1.4 + p.phase) * 0.015;
        P.body.scale.set(1, br, 1);
        P.legL.rotation.x = P.legR.rotation.x = 0; P.armL.rotation.z = 0.15; P.armR.rotation.z = -0.15;
        P.head.rotation.x = 0.25;
        continue;
      }
      P.head.rotation.x = 0;
      P.armL.rotation.z = 0.15; P.armR.rotation.z = -0.15;   // 從「等你」舉手的姿勢回來時放下手
      // working：走到一點 → 停下來做事（敲打）→ 再走
      if (!p.target) pickTarget(p);
      tmp.subVectors(p.target, p.group.position); tmp.y = 0;
      const dist = tmp.length();
      if (p.pause > 0) {
        p.pause -= dt;
        P.legL.rotation.x = P.legR.rotation.x = 0;
        P.armR.rotation.x = -1.2 + Math.sin(t * 11 + p.phase) * 0.5;   // 敲鍵盤／敲槌子
        P.armL.rotation.x = -0.9 + Math.cos(t * 11 + p.phase) * 0.35;
        P.body.rotation.x = 0.08;
        if (p.pause <= 0) pickTarget(p);
      } else if (dist < 0.3) {
        p.pause = 1.5 + Math.random() * 3.5;
        // 停下來時轉身面向建築
        const c = world.islands[a.island].center;
        p.group.rotation.y = Math.atan2(c.x - p.group.position.x, c.z - p.group.position.z);
      } else {
        const speed = 1.6;
        tmp.normalize();
        p.group.position.addScaledVector(tmp, Math.min(dist, speed * dt));
        const yaw = Math.atan2(tmp.x, tmp.z);
        let dy = yaw - p.group.rotation.y; dy = Math.atan2(Math.sin(dy), Math.cos(dy));
        p.group.rotation.y += dy * Math.min(1, dt * 8);
        P.legL.rotation.x = Math.sin(ph) * 0.6; P.legR.rotation.x = -Math.sin(ph) * 0.6;
        P.armL.rotation.x = -Math.sin(ph) * 0.5; P.armR.rotation.x = Math.sin(ph) * 0.5;
        P.body.rotation.x = 0;
        p.group.position.y = GROUND_Y + Math.abs(Math.sin(ph)) * 0.08;
      }
    }
  }

  return {
    sync, update, people, overflow,
    hitboxes: () => [...people.values()].map((p) => p.hit),
    get: (id) => people.get(id),
    select(id) { selected = id; },
    get selected() { return selected; },
    headPos(p, out) { out.copy(p.group.position); out.y += 3.05 * p.baseScale * (p.agent.status === 'waiting' ? 1 : 1) + 0.9; return out; },
  };
}
