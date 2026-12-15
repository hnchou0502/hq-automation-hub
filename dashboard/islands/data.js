// HQ 群島：資料層——內建島設定、data.json／api/live 輪詢、demo 假資料。
// 規格 §3。輪詢失敗＝沿用舊資料（fail-soft），由 onLive(ok=false) 讓 UI 把 live 燈變灰。

// islands.json 的內建副本：EMBED 為 null（直接開檔）或資料缺 islands 時用。改 islands.json 時順手同步。
export const FALLBACK_DEFS = {
  center: 'hq',
  order: ['plan', 'exec', 'verify', 'health', 'analysis'],
  islands: {
    hq: { no: '00', name: 'HQ 總部', short: '總部', color: '#E8743B', building: 'tower', mission: '收件匣（要你處理的事）、十個專案的燈號、制度（guard／red-lines），以及你本人在 hq 的互動 session。' },
    plan: { no: '01', name: '規劃院', short: '規劃', color: '#4C8DF6', building: 'drafting', mission: '目標書（targets）與任務卡：由健檢書／分析書／檢討書催生新卡，只進 backlog；升 ready 永遠要你核可。' },
    exec: { no: '02', name: '執行院', short: '執行', color: '#F2A93B', building: 'workshop', mission: '消化已核可的卡（queue runner），以及各專案資料夾裡正在施工的 session。' },
    verify: { no: '03', name: '驗證院', short: '驗證', color: '#43A86B', building: 'court', mission: '照卡上寫死的「## 驗證」獨立驗收；審查（Codex／Claude gate）；寫「為何第一次沒發現」的審察書。' },
    health: { no: '04', name: '健檢院', short: '健檢', color: '#E2557A', building: 'clinic', mission: '每日健檢（stale 卡、review 滯留、期限、停擺）＋健檢長巡各專案漂移；查到的事交辦給規劃院（開卡）或分析院（判斷），只有要你拍板的才進收件匣。正常＝零產出。' },
    analysis: { no: '05', name: '分析院', short: '分析', color: '#8E6FE8', building: 'observatory', mission: '週檢差距分析（目標 vs 現況）與分析書：這專案的 logic 通嗎、哪裡有漏洞、方向建議。' },
  },
  flow_labels: { 'plan>exec': '核可的卡', 'exec>verify': '交驗', 'verify>health': '過驗上線', 'health>analysis': '異常→分析', 'analysis>plan': '建議→開卡' },
  workers: [],
};

export const ICON_EMOJI = { terminal: '💻', file: '📄', edit: '✏️', search: '🔎', web: '🌐', agent: '🤖', skill: '🧩', mcp: '🔌', todo: '✅', think: '💭', other: '⚙️' };
export const REASON_ZH = { tag: '標籤指派', keyword: '依工作描述', parent: '跟著上層', cwd: '依所在資料夾', default: '預設' };
export const STATUS_ZH = { working: '工作中', waiting: '等你', idle: '閒置' };
export const SOURCE_ZH = { app: '桌面 App', scheduled: '排程工作者', cli: '命令列' };

export function defsFrom(data) {
  const d = data && data.islands && data.islands.defs;
  if (d && d.islands && Array.isArray(d.order) && d.order.length === 5) return d;
  return FALLBACK_DEFS;
}

export function isDemo() {
  try { return new URLSearchParams(location.search).get('demo') === '1'; } catch { return false; }
}

async function getJSON(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error(`${url} → ${r.status}`);
  return r.json();
}

// 輪詢器：分頁隱藏時暫停；恢復時立刻抓一次
export function startPolling({ onData, onLive, demo }) {
  const timers = {};
  const runData = async () => {
    try { onData(await getJSON(`data.json?t=${Date.now()}`), true); } catch { onData(null, false); }
  };
  const runLive = async () => {
    if (demo) { onLive(demoLive(), true); return; }
    try { onLive(await getJSON('api/live'), true); } catch { onLive(null, false); }
  };
  const arm = () => {
    clearInterval(timers.d); clearInterval(timers.l);
    timers.d = setInterval(runData, 60000);
    timers.l = setInterval(runLive, demo ? 3500 : 4000);
  };
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { clearInterval(timers.d); clearInterval(timers.l); }
    else { runData(); runLive(); arm(); }
  });
  runLive(); arm();
  if (location.protocol !== 'file:') runData();
}

// ── demo：每島 2–4 個假小人，動作每幾秒輪換 ──
const DEMO_NAMES = {
  hq: ['HQ 群島施工', '收件匣整理', '週會複盤'],
  plan: ['規劃官：由健檢書開卡', '拆解 A7-001', '目標書比對', '路線圖更新'],
  exec: ['stock-bot 回測', 'japan-gradschool 文書', 'slam-car 建圖', '修 scan.py'],
  verify: ['驗證官：A11 驗收', '審查 live.py 隱私', '反駁：健檢誤報？'],
  health: ['健檢長巡檢', '每日健檢', '漂移掃描'],
  analysis: ['分析官：週檢', '研究：資料彙整', '複盤偵察'],
};
const DEMO_ACTS = [
  ['Bash', 'terminal', 'Run dashboard tests'], ['Read', 'file', 'scan.py'], ['Edit', 'edit', 'live.py'],
  ['Grep', 'search', '搜尋程式碼'], ['WebFetch', 'web', 'waseda.jp'], ['Agent', 'agent', 'Verify findings'],
  ['Skill', 'skill', 'docx'], ['search_threads', 'mcp', 'search_threads'], ['TodoWrite', 'todo', '更新待辦'],
  ['reply', 'think', '思考／回覆中'], ['Write', 'edit', 'healthcheck.md'], ['Bash', 'terminal', 'git status'],
];
let demoState = null;
function demoLive() {
  const now = Date.now();
  if (!demoState) {
    demoState = [];
    let n = 0;
    for (const isl of Object.keys(DEMO_NAMES)) {
      const k = 2 + (isl.length % 3);
      for (let i = 0; i < k; i++) {
        const sub = i > 0 && i % 2 === 0;
        demoState.push({
          id: `${sub ? 'a' : 's'}:demo${n++}`, kind: sub ? 'subagent' : 'session', island: isl,
          island_reason: sub ? 'keyword' : 'tag', name: DEMO_NAMES[isl][i % DEMO_NAMES[isl].length],
          project: isl === 'exec' ? 'stock-bot' : 'hq', agent_type: sub ? 'general-purpose' : null,
          source: isl === 'hq' ? 'app' : 'scheduled', status: 'working', started_at: new Date(now - (5 + n * 3) * 60000).toISOString(),
          recent: [], parent: null,
        });
      }
    }
    demoState.forEach((a) => { if (a.kind === 'subagent') a.parent = demoState.find((b) => b.island === a.island && b.kind === 'session')?.id || null; });
  }
  for (const a of demoState) {
    if (Math.random() < 0.45 || !a.recent.length) {
      const [tool, icon, text] = DEMO_ACTS[Math.floor(Math.random() * DEMO_ACTS.length)];
      a.recent = [...a.recent, { tool, icon, text, at: new Date().toISOString() }].slice(-8);
    }
    const r = Math.random();
    a.status = r < 0.08 ? 'waiting' : r < 0.16 ? 'idle' : 'working';
    a.action = a.recent[a.recent.length - 1];
    a.last_active = new Date().toISOString();
  }
  const counts = { hq: 0, plan: 0, exec: 0, verify: 0, health: 0, analysis: 0 };
  demoState.forEach((a) => { counts[a.island]++; });
  return { generated_at: new Date().toISOString(), available: true, agents: demoState.map((a) => ({ ...a, recent: [...a.recent] })), counts, note: 'DEMO' };
}

// 「3 分鐘前」
export function ago(iso, now = Date.now()) {
  const t = Date.parse(iso || '');
  if (!isFinite(t)) return '—';
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 45) return '剛剛';
  if (s < 3600) return `${Math.round(s / 60)} 分鐘前`;
  if (s < 86400) return `${Math.round(s / 3600)} 小時前`;
  return `${Math.round(s / 86400)} 天前`;
}

export function hhmm(iso) {
  const d = new Date(iso || '');
  return isNaN(d) ? '--:--' : `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}
