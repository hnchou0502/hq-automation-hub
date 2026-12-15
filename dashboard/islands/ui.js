// HQ 群島：DOM 面板（右側索引、左側島卡／人物卡、收件匣、日誌、頁尾）。
// ⚠️ 所有來自資料的字串一律 textContent（el() 的 text），不准進 innerHTML——資料含 commit 訊息、檔名、收件匣原文。
import { ICON_EMOJI, REASON_ZH, STATUS_ZH, SOURCE_ZH, ago, hhmm } from './data.js';

const $ = (s) => document.querySelector(s);
export function el(tag, opts = {}, kids = []) {
  const n = document.createElement(tag);
  if (opts.cls) n.className = opts.cls;
  if (opts.text != null) n.textContent = String(opts.text);
  if (opts.title) n.title = String(opts.title);
  if (opts.style) for (const [k, v] of Object.entries(opts.style)) n.style.setProperty(k, String(v));
  if (opts.on) for (const [k, v] of Object.entries(opts.on)) n.addEventListener(k, v);
  for (const k of [].concat(kids)) if (k) n.appendChild(k);
  return n;
}
const LIGHT = { green: 'var(--green)', yellow: 'var(--yellow)', red: 'var(--red)', grey: 'var(--grey)' };
const LIGHT_ZH = { green: '正常', yellow: '注意', red: '有事', grey: '沒資料' };
const BUILDING_ICON = { tower: '🏛️', drafting: '📐', workshop: '🛠️', court: '⚖️', clinic: '🩺', observatory: '🔭' };
// 收件匣原文是 markdown：拿掉 ** 與反引號再顯示（仍走 textContent）
const plain = (t) => String(t == null ? '' : t).replace(/\*\*/g, '').replace(/`/g, '');
const safeColor = (c) => (/^#[0-9a-fA-F]{3,8}$/.test(String(c || '')) ? c : '#E8743B');
const lightCss = (l) => LIGHT[l] || LIGHT.grey;
const SEV = { stop: ['🔴', '系統停擺'], decide: ['🟡', '要你決定'], info: ['🔵', '提醒'] };

export function createUI(h) {
  // h：{ defs, getState, onIsland, onPerson, onTool, onTod, onCloseCard, onTab }
  let tab = 'islands';
  const card = $('#card'), cardBody = $('#cardBody');
  $('#cardClose').addEventListener('click', () => h.onCloseCard());
  $('#inboxBtn').addEventListener('click', () => { showInbox(); h.onInbox && h.onInbox(); });
  for (const b of document.querySelectorAll('#todBar button')) b.addEventListener('click', () => h.onTod(b.dataset.tod));
  for (const b of document.querySelectorAll('#toolBar button')) b.addEventListener('click', () => h.onTool(b.dataset.tool, b));
  for (const b of document.querySelectorAll('.tabs button')) b.addEventListener('click', () => {
    tab = b.dataset.tab;
    document.querySelectorAll('.tabs button').forEach((x) => x.classList.toggle('on', x === b));
    renderIndex();
  });
  $('#logClose').addEventListener('click', () => h.onTool('log', document.querySelector('#toolBar [data-tool="log"]')));
  const idx = $('#index');
  $('#drawerHandle').addEventListener('click', () => idx.classList.toggle('open'));
  idx.querySelector('.head').addEventListener('click', (e) => { if (window.innerWidth <= 760 && e.target.closest('#inboxBtn') == null) idx.classList.toggle('open'); });

  const defs = () => h.getState().defs;
  const isl = (id) => (defs().islands && defs().islands[id]) || { name: id, color: '#E8743B' };
  const ids = () => ['hq', ...defs().order];
  const agentsOn = (id) => (h.getState().live.agents || []).filter((a) => a.island === id);

  function setTod(name) { document.querySelectorAll('#todBar button').forEach((b) => b.classList.toggle('on', b.dataset.tod === name)); }

  // ── 右側索引 ──
  // 只有內容真的變了才重畫（輪詢每 4 秒一次；整片重畫會讓滑鼠反白跳掉、點擊落空）
  let lastSig = '';
  function renderIndex() {
    const S = h.getState();
    const st = (S.data && S.data.islands && S.data.islands.status) || {};
    const agents = S.live.agents || [];
    const inbox = (S.data && S.data.inbox) || null;
    const sig = JSON.stringify([tab, S.selIsland, inbox && [inbox.total, inbox.counts], Object.entries(st).map(([k, v]) => [k, v.light, v.headline]),
      agents.map((a) => [a.id, a.name, a.island, a.status, a.action && a.action.text])]);
    if (sig === lastSig) return;
    lastSig = sig;
    const working = agents.filter((a) => a.status === 'working').length;
    const waiting = agents.filter((a) => a.status === 'waiting').length;
    $('#idxSub').textContent = `6 座島 · ${agents.length} 人在島上（${working} 工作中${waiting ? `、${waiting} 在等你` : ''}）`;
    $('#inboxTitle').textContent = inbox ? `🔔 ${inbox.total} 件要你處理` : '🔔 收件匣（資料載入中）';
    // 12-01 用戶：「我只有要看做不出決定的那些」⇒ 🔔 只算停擺＋要你決定；其他的交給各院（routed），只顯示件數
    const routedN = inbox && Array.isArray(inbox.routed) ? inbox.routed.length : 0;
    $('#inboxSub').textContent = inbox ? `系統停擺 ${inbox.counts.stop}・要你決定 ${inbox.counts.decide}${routedN ? `（另有 ${routedN} 件已交給各院）` : ''}` : '只有要你拍板的事';
    $('#pplCount').textContent = String(agents.length);
    const body = $('#indexBody');
    body.replaceChildren();
    if (tab === 'islands') {
      for (const id of ids()) {
        const d = isl(id), s = st[id] || {};
        const n = agentsOn(id).length;
        body.appendChild(el('div', { cls: 'row' + (S.selIsland === id ? ' sel' : ''), on: { click: () => h.onIsland(id) } }, [
          el('div', { cls: 'num', text: d.no || '', style: { color: safeColor(d.color) } }),
          el('div', { style: { 'min-width': '0' } }, [el('div', { cls: 'nm', text: d.name }), el('div', { cls: 'hl', text: s.headline || d.mission || '' })]),
          el('div', { cls: 'right' }, [
            el('span', { cls: 'ppl' + (n ? ' on' : ''), text: `${n} 人` }),
            el('span', { cls: 'light', title: LIGHT_ZH[s.light] || '沒資料', style: { background: lightCss(s.light) } }),
          ]),
        ]));
      }
    } else {
      if (!agents.length) body.appendChild(el('div', { cls: 'empty', text: '現在沒有人在工作。排程工作者醒來、或你在任何專案開 session 時，小人就會出現在對應的島上。' }));
      const sorted = [...agents].sort((a, b) => ids().indexOf(a.island) - ids().indexOf(b.island));
      for (const a of sorted) body.appendChild(personRow(a));
    }
  }
  function personRow(a) {
    const d = isl(a.island);
    const act = a.action ? `${ICON_EMOJI[a.action.icon] || '⚙️'} ${a.action.text}` : '—';
    return el('div', { cls: 'person', on: { click: () => h.onPerson(a.id) } }, [
      el('div', { cls: 'avatar' + (a.kind === 'subagent' ? ' sub' : ''), text: a.kind === 'subagent' ? '🤖' : '🙂', style: { background: safeColor(d.color) } }),
      el('div', { cls: 't' }, [el('b', { text: a.name || a.id }), el('span', { text: `${d.short || d.name}・${act}` })]),
      el('span', { cls: 'st ' + (a.status || 'idle'), text: STATUS_ZH[a.status] || a.status || '' }),
    ]);
  }

  // ── 卡片 ──
  // refresh＝資料輪詢造成的重畫：不重播動畫、保留捲動位置（不然每 4 秒跳回頂端）
  function openCard(refresh = false, top = 0) {
    card.classList.remove('hidden');
    if (refresh) { cardBody.scrollTop = top; return; }
    card.style.animation = 'none'; void card.offsetWidth; card.style.animation = ''; cardBody.scrollTop = 0;
  }
  let cardKind = null;   // 'island'｜'person'｜'inbox'｜null：輪詢重畫時照種類重畫（審查：收件匣卡 4 秒內被島卡蓋掉）
  function hideCard() { card.classList.add('hidden'); cardKind = null; }
  const sec = (t) => el('div', { cls: 'sec', text: t });

  function showIsland(id, refresh = false) {
    const top = cardBody.scrollTop;
    cardKind = 'island';
    const S = h.getState();
    const d = isl(id);
    const s = (S.data && S.data.islands && S.data.islands.status && S.data.islands.status[id]) || {};
    const color = safeColor(d.color);
    const kids = [];
    kids.push(el('div', { cls: 'ch' }, [
      el('div', { cls: 'icon', text: BUILDING_ICON[d.building] || '🏝️', style: { background: color + '22' } }),
      el('div', {}, [el('div', { cls: 'kicker', text: `ISLAND ${d.no || ''} · ${id.toUpperCase()}`, style: { color } }), el('h2', { text: d.name })]),
    ]));
    kids.push(el('p', { cls: 'lead', text: d.mission || '' }));
    if (s.headline) kids.push(el('div', { cls: 'quote', text: s.headline, style: { 'border-color': color } }));
    const people = agentsOn(id);
    kids.push(el('div', { cls: 'chips' }, [
      el('span', { cls: 'chip' }, [el('span', { cls: 'light', style: { background: lightCss(s.light) } }), el('span', { text: LIGHT_ZH[s.light] || '沒資料' })]),
      el('span', { cls: 'chip', text: `${people.length} 人在島上` }),
    ]));
    kids.push(sec('現在誰在做什麼'));
    if (!people.length) kids.push(el('div', { cls: 'empty', text: '島上現在沒人。下一班工作者見下方排程。' }));
    for (const a of people) kids.push(personRow(a));
    if (id === 'hq') kids.push(...hqExtra());
    if (Array.isArray(s.stats) && s.stats.length) {
      kids.push(sec('數字'));
      kids.push(el('div', { cls: 'stats' }, s.stats.map(([k, v]) => el('div', { cls: 'stat' }, [el('span', { text: k }), el('b', { text: v })]))));
    }
    if (Array.isArray(s.items) && s.items.length) {
      kids.push(sec(id === 'health' ? '健檢書' : id === 'analysis' ? '分析與週報' : id === 'plan' ? 'backlog 的卡' : '項目'));
      for (const it of s.items.slice(0, 10)) kids.push(el('div', { cls: 'item' }, [el('div', { cls: 'bullet', style: { background: color } }), el('div', {}, [el('b', { text: plain(it.title) }), it.sub ? el('span', { text: plain(it.sub) }) : null])]));
    }
    const workers = ((S.data && S.data.islands && S.data.islands.workers) || []).filter((w) => w.island === id);
    if (workers.length) {
      kids.push(sec('工作者與排程'));
      for (const w of workers) {
        const lr = w.last_run || {};
        const stateZh = { on: '✅ 已上線', off: '⛔ 沒在跑', planned: '🕓 未上線', scheduled: '🗓️ 已排程', unknown: '❔ 查不到' }[w.state] || w.state || '';
        const sub = [w.schedule, stateZh, lr.last_end ? `上次 ${ago(lr.last_end)}（rc=${lr.rc}）` : lr.last_start ? `上次開始 ${ago(lr.last_start)}` : null].filter(Boolean).join('・');
        kids.push(el('div', { cls: 'item' }, [el('div', { cls: 'bullet', style: { background: w.state === 'on' ? 'var(--green)' : 'var(--grey)' } }), el('div', {}, [el('b', { text: w.name }), el('span', { text: sub }), w.state_why ? el('span', { text: w.state_why }) : null])]));
      }
    }
    const flow = (S.data && S.data.islands && S.data.islands.flow) || null;
    const order = defs().order;
    if (flow && id !== 'hq') {
      const i = order.indexOf(id);
      const prev = order[(i + 4) % 5], next = order[(i + 1) % 5];
      const labels = defs().flow_labels || {};
      kids.push(sec('工作流'));
      kids.push(el('div', { cls: 'kv' }, [
        el('span', { text: `← 從${isl(prev).short || prev}` }), el('b', { text: `${labels[`${prev}>${id}`] || ''} ${flow[`${prev}>${id}`] ?? 0}` }),
        el('span', { text: `→ 到${isl(next).short || next}` }), el('b', { text: `${labels[`${id}>${next}`] || ''} ${flow[`${id}>${next}`] ?? 0}` }),
      ]));
    }
    cardBody.replaceChildren(...kids);
    openCard(refresh, top);
  }

  // 授權單（claude-harness R19）：模式開關、開著的單、最近的自動推送。只有事件種類與單號，不含指令內容。
  function grantsSection() {
    const G = h.getState().data && h.getState().data.grants;
    if (!G || !G.available) return [];
    const out = [sec(`🔑 自動推送（${G.mode_on ? '開' : '關'}）`)];
    out.push(el('div', { cls: 'empty', text: G.mode_on ? '驗證院審查通過的 commit 會自動推，不再問你；其他紅線照舊擋。' : '沒開：每次推送都會問你（要開：用戶本人跑 grant_gate.py enable）。' }));
    for (const g of G.active) {
      out.push(el('div', { cls: 'item' }, [el('div', { cls: 'bullet', style: { background: 'var(--green)' } }), el('div', {}, [
        el('b', { text: g.goal }),
        el('span', { text: `${g.id}・到 ${g.expires_at}・類別 ${(g.categories || []).join('、') || '一般指令'}` }),
        el('span', { text: `範圍：${(g.paths || []).join('、')}` }),
      ])]));
    }
    const allowed = (G.recent || []).filter((e) => e.event === 'allow').length;
    if (allowed) out.push(el('p', { cls: 'lead', text: `最近 ${allowed} 次放行都記在 ~/.claude/grants/log.jsonl。`, style: { 'font-size': '11.5px', color: 'var(--faint)' } }));
    for (const p of (G.pushes || []).slice().reverse()) {
      out.push(el('div', { cls: 'item' }, [el('div', { cls: 'bullet', style: { background: p.ok ? 'var(--green)' : 'var(--red)' } }), el('div', {}, [
        el('b', { text: `${p.ok ? '✅ 已推' : '⛔ 推送失敗'} ${p.repo} ${p.branch}` }),
        el('span', { text: `${p.at.replace('T', ' ')}・審查：${p.reviewer || '—'}` }),
      ])]));
    }
    return out;
  }

  function hqExtra() {
    const S = h.getState();
    const out = [...grantsSection()];
    const inbox = S.data && S.data.inbox;
    if (inbox && inbox.items && inbox.items.length) {
      out.push(sec(`🔔 收件匣（${inbox.total}）`));
      for (const it of inbox.items.slice(0, 6)) out.push(inboxItem(it));
      if (inbox.items.length > 6) out.push(el('div', { cls: 'link', text: `看全部 ${inbox.items.length} 件 ›`, on: { click: () => showInbox() } }));
    }
    const nodes = (S.data && S.data.nodes) || [];
    if (nodes.length) {
      out.push(sec('專案燈號'));
      for (const n of nodes) {
        const p = n.portfolio || {};
        out.push(el('div', { cls: 'item' }, [el('div', { cls: 'bullet', style: { background: 'transparent' } }), el('div', {}, [el('b', { text: `${p.light || '·'} ${n.label || n.id}` }), el('span', { text: p.status || '' })])]));
      }
    }
    return out;
  }
  function inboxItem(it) {
    const [ic, zh] = SEV[it.sev] || ['•', ''];
    return el('div', { cls: 'item' }, [el('div', { cls: 'bullet', style: { background: it.sev === 'stop' ? 'var(--red)' : it.sev === 'decide' ? 'var(--yellow)' : '#7BA7D9' } }),
      el('div', {}, [el('b', { text: plain(it.title) }), el('span', { text: `${ic} ${zh}${it.source ? `｜${it.source}` : ''}` }), it.how ? el('span', { text: plain(it.how).slice(0, 240) }) : null])]);
  }
  function showInbox(refresh = false) {
    const top = cardBody.scrollTop;
    cardKind = 'inbox';
    const S = h.getState();
    const inbox = S.data && S.data.inbox;
    const kids = [el('div', { cls: 'ch' }, [el('div', { cls: 'icon', text: '🔔', style: { background: 'var(--accent-soft)' } }), el('div', {}, [el('div', { cls: 'kicker', text: 'INBOX · HQ' }), el('h2', { text: '要你處理的事' })])])];
    if (!inbox) kids.push(el('div', { cls: 'empty', text: '資料還沒載入。' }));
    else {
      kids.push(el('p', { cls: 'lead', text: '只放 AI 自己決定不了、要你拍板的事。來源＝hq/inbox.md 的「待處理」＋系統自動偵測；處理完叫 AI 移到「已處理」。' }));
      if (!inbox.items.length) kids.push(el('div', { cls: 'empty', text: '現在沒有要你決定的事。' }));
      for (const sev of ['stop', 'decide']) {
        const list = inbox.items.filter((x) => x.sev === sev);
        if (!list.length) continue;
        kids.push(sec(`${SEV[sev][0]} ${SEV[sev][1]}（${list.length}）`));
        for (const it of list) kids.push(inboxItem(it));
      }
    }
    const routed = inbox && Array.isArray(inbox.routed) ? inbox.routed.length : 0;
    if (routed) kids.push(el('p', { cls: 'lead', text: `另有 ${routed} 件提醒（未處置的書、心跳舊了…）已交給各院自己處理，不用你管。`, style: { 'font-size': '11.5px', color: 'var(--faint)', 'margin-top': '14px' } }));
    cardBody.replaceChildren(...kids);
    openCard(refresh, top);
  }

  function showPerson(a, refresh = false) {
    const top = cardBody.scrollTop;
    cardKind = 'person';
    const S = h.getState();
    const d = isl(a.island), color = safeColor(d.color);
    const parent = a.parent ? (S.live.agents || []).find((x) => x.id === a.parent) : null;
    const kids = [];
    kids.push(el('div', { cls: 'ch' }, [
      el('div', { cls: 'icon', text: a.kind === 'subagent' ? '🤖' : '🙂', style: { background: color + '22' } }),
      el('div', { style: { 'min-width': '0' } }, [el('div', { cls: 'kicker', text: `${a.kind === 'subagent' ? 'SUBAGENT' : 'SESSION'} · ${d.name}`, style: { color } }), el('h2', { text: a.name || a.id })]),
    ]));
    const act = a.action;
    kids.push(el('div', { cls: 'now', style: { background: a.status === 'waiting' ? 'var(--accent)' : color } }, [
      el('div', { cls: 'lbl', text: a.status === 'waiting' ? '在等你（多半是要你按允許或回話）' : a.status === 'idle' ? '閒置中' : '現在正在' }),
      el('div', { cls: 'act', text: act ? `${ICON_EMOJI[act.icon] || '⚙️'} ${act.text}` : '—' }),
      el('div', { cls: 'ago', text: act ? `${act.tool}・${ago(act.at)}` : '' }),
    ]));
    kids.push(el('div', { cls: 'chips' }, [
      el('span', { cls: 'chip', text: `${STATUS_ZH[a.status] || a.status}` }),
      el('span', { cls: 'chip', text: `在${d.short || d.name}：${REASON_ZH[a.island_reason] || a.island_reason || ''}` }),
      el('span', { cls: 'chip', text: SOURCE_ZH[a.source] || a.source || '' }),
    ]));
    kids.push(sec('基本資料'));
    const kv = [['專案', a.project || '—'], ['類型', a.agent_type || (a.kind === 'session' ? '主 session' : '—')], ['開始', a.started_at ? `${hhmm(a.started_at)}（${ago(a.started_at)}）` : '—'], ['最後動作', ago(a.last_active)]];
    const kvEl = el('div', { cls: 'kv' });
    for (const [k, v] of kv) kvEl.append(el('span', { text: k }), el('b', { text: v }));
    if (a.parent) kvEl.append(el('span', { text: '上層' }), parent ? el('b', { cls: 'link', text: parent.name || parent.id, on: { click: () => h.onPerson(parent.id) } }) : el('b', { text: a.parent }));
    kids.push(kvEl);
    const kidsOf = (S.live.agents || []).filter((x) => x.parent === a.id);
    if (kidsOf.length) { kids.push(sec(`派出去的 subagent（${kidsOf.length}）`)); for (const k of kidsOf) kids.push(personRow(k)); }
    kids.push(sec('最近的動作'));
    const tl = el('div', { cls: 'tl' });
    const rec = [...(a.recent || [])].reverse();
    if (!rec.length) tl.appendChild(el('div', { cls: 'empty', text: '還沒有動作紀錄。' }));
    for (const r of rec) tl.appendChild(el('div', { cls: 'ev' }, [el('b', { text: `${ICON_EMOJI[r.icon] || '⚙️'} ${r.text}` }), el('span', { text: `${r.tool}・${hhmm(r.at)}` })]));
    kids.push(tl);
    kids.push(el('p', { cls: 'lead', text: '這裡只顯示工具名稱與簡短摘要；不含 prompt、思考內容、工具輸出或檔案內容。', style: { 'font-size': '11px', 'margin-top': '14px', color: 'var(--faint)' } }));
    cardBody.replaceChildren(...kids);
    openCard(refresh, top);
  }

  // ── 島名牌／人名牌（投影到 3D 位置；main 每幀呼叫 place）──
  const layer = $('#labels');
  const tags = {};
  function islandTag(id) {
    if (tags[id]) return tags[id];
    const d = isl(id);
    const cnt = el('span', { cls: 'cnt', text: '0 人' });
    const dot = el('span', { cls: 'dot', style: { background: 'var(--grey)' } });
    const n = el('div', { cls: 'tag' + (id === 'hq' ? ' hq' : ''), on: { click: () => h.onIsland(id) } }, [
      el('span', { cls: 'no', text: d.no || '', style: { background: safeColor(d.color) } }), el('span', { text: d.name }), cnt, dot]);
    layer.appendChild(n);
    tags[id] = { n, cnt, dot };
    return tags[id];
  }
  const names = new Map();
  function nameTag(id) {
    let t = names.get(id);
    if (!t) { t = el('div', { cls: 'name' }); layer.appendChild(t); names.set(id, t); }
    return t;
  }
  function pruneNames(keep) { for (const [id, t] of names) if (!keep.has(id)) { t.remove(); names.delete(id); } }

  // ── 日誌 ──
  const logs = [];
  function pushLog(list) {
    for (const x of list) logs.unshift(x);
    logs.length = Math.min(logs.length, 30);
    const b = $('#logBody');
    b.replaceChildren(...(logs.length ? logs.map((x) => el('div', { cls: 'le' }, [el('time', { text: hhmm(x.at) }), el('div', { text: x.text })])) : [el('div', { cls: 'empty', text: '還沒有動靜。' })]));
  }

  function setLive(ok, text) {
    $('#liveDot').classList.toggle('ok', !!ok);
    $('#liveText').textContent = text;
  }
  function setDataTime(t) { $('#dataTime').textContent = `資料 ${t || '—'}`; }

  return { renderIndex, showIsland, showPerson, showInbox, hideCard, islandTag, nameTag, pruneNames, pushLog, setLive, setDataTime, setTod, get cardOpen() { return !card.classList.contains('hidden'); }, get cardKind() { return cardKind; } };
}
