// HQ 群島：幾何（純數學，不碰 three.js）。規格 §1。
// 2D 座標（x 右、y 上）→ 3D 用 (x, h, -y)：y 越大越遠離預設鏡頭。
//
// 中央 HQ＝正五邊形，擺成「一條邊朝正上方」：邊的法向角＝90°、18°、306°、234°、162°（順時針）。
// 五院各貼一條邊（中間隔 GAP 海峽），外島旋轉成「頂點朝外」。環順序（順時針、從正上方開始）＝islands.json order。

export const R = 10;                                   // 外接圓半徑（六座島同尺寸）
export const APO = R * Math.cos(Math.PI / 5);          // 邊心距 ≈ 8.09
export const GAP = 4.2;                                // 海峽寬
export const D = 2 * APO + GAP;                        // 中央到外島中心的距離
const DEG = Math.PI / 180;

// 外島 i 的方位角（度）：從正上方 90° 開始順時針每 72°
export const outerAngle = (i) => 90 - 72 * i;

// 正五邊形頂點；vertexAngle＝第 0 個頂點的方位角（度）
export function pentagon(cx, cy, r, vertexAngle) {
  const pts = [];
  for (let k = 0; k < 5; k++) {
    const a = (vertexAngle + 72 * k) * DEG;
    pts.push([cx + r * Math.cos(a), cy + r * Math.sin(a)]);
  }
  return pts;
}

// 中央：邊法向含 90° ⇒ 頂點在 90°+36°=126° 起算
export const CENTER_VERTEX_ANGLE = 126;

export function layout(order) {
  const isl = {};
  isl.hq = { id: 'hq', cx: 0, cy: 0, angle: 90, vertexAngle: CENTER_VERTEX_ANGLE };
  order.forEach((id, i) => {
    const a = outerAngle(i);
    isl[id] = { id, cx: D * Math.cos(a * DEG), cy: D * Math.sin(a * DEG), angle: a, vertexAngle: a, ring: i };
  });
  for (const k in isl) {
    const o = isl[k];
    o.poly = pentagon(o.cx, o.cy, R, o.vertexAngle);
    o.edges = o.poly.map((p, j) => {
      const q = o.poly[(j + 1) % 5];
      const mx = (p[0] + q[0]) / 2, my = (p[1] + q[1]) / 2;
      const n = Math.atan2(my - o.cy, mx - o.cx);
      return { a: p, b: q, mid: [mx, my], normal: n };
    });
  }
  return isl;
}

// 兩島之間的橋：各取「中點離對方中心最近」的那條邊，連兩個中點
export function bridgeBetween(A, B) {
  const near = (S, T) => S.edges.reduce((best, e) => {
    const d = Math.hypot(e.mid[0] - T.cx, e.mid[1] - T.cy);
    return !best || d < best.d ? { e, d } : best;
  }, null).e;
  const ea = near(A, B), eb = near(B, A);
  return { from: ea.mid, to: eb.mid, fromNormal: ea.normal, toNormal: eb.normal, len: Math.hypot(eb.mid[0] - ea.mid[0], eb.mid[1] - ea.mid[1]) };
}

export function bridges(isl, order) {
  const list = [];
  order.forEach((id) => list.push({ key: `hq>${id}`, kind: 'spoke', a: 'hq', b: id, ...bridgeBetween(isl.hq, isl[id]) }));
  order.forEach((id, i) => {
    const nx = order[(i + 1) % order.length];
    list.push({ key: `${id}>${nx}`, kind: 'ring', a: id, b: nx, ...bridgeBetween(isl[id], isl[nx]) });
  });
  return list;
}

// 點是否在多邊形內（射線法）
export function inPoly(x, y, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

// 小人可走的環帶：離島中心 rMin～rMax（rMax < 邊心距，保證不掉海）
export const WALK_MIN = 3.6;
export const WALK_MAX = APO - 1.5;

// 由字串算穩定的 0..1 亂數（同一個 id 每次都一樣 ⇒ 重新整理不會換位置）
export function hash01(str, salt = 0) {
  let h = 2166136261 ^ salt;
  for (let i = 0; i < str.length; i++) { h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
  h ^= h >>> 13; h = Math.imul(h, 0x5bd1e995); h ^= h >>> 15;
  return ((h >>> 0) % 100000) / 100000;
}

export function randomWalkPoint(o, rnd = Math.random) {
  const t = rnd() * Math.PI * 2;
  const r = WALK_MIN + (WALK_MAX - WALK_MIN) * Math.sqrt(rnd());
  return [o.cx + r * Math.cos(t), o.cy + r * Math.sin(t)];
}

// 2D → 3D（three.js 的 x, z）
export const toXZ = (x, y) => [x, -y];
