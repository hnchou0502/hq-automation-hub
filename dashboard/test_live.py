# -*- coding: utf-8 -*-
"""HQ 群島（v5）後端測試。跑法：python dashboard/test_live.py（也相容 pytest）。

live.py（規格 §3.1／§3.2）：
  隱私：.key／.credentials.json 一個位元組都不讀（哨兵字串＋開檔紀錄雙重證明）；prompt／thinking／工具輸出／
        檔案內容／命令全文一律不出現在輸出；description 裡夾的秘密要遮蔽；每個文字欄位 ≤60 字、無換行。
  存活：pid 不在＝丟（一定不存在的 pid 與本行程 os.getpid()）；procStart 對不上＝pid 被重用＝丟；
        subagent finished／15 分鐘沒寫入／上層死了＝丟；巢狀 subagent 找得到上層。
  歸島：tag → keyword（整字、優先序）→ parent → cwd → default。壞 JSON 行跳過；最外層出錯回 available=false。
scan.py 新功能（同屬 v5 後端，放這裡；test_scan.py 只在保持全綠時才動）：
  增量 scan_ai_activity 與舊版（非增量）實作逐位一致——冷／熱／追加／刪檔／壞快取／跨日；resolve_workspace 預設；
  scan_islands 燈號規則與 flow／workers；main() 產 hq-office.html 且群島模板不在時 hq.html 退回舊版。
serve.py：/api/live（3 秒快取、no-store）、/ 轉址、REFRESH_SEC=300、HQ_NO_BROWSER。
"""
import builtins
import http.client
import json
import os
import pathlib
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import live  # noqa: E402
import scan  # noqa: E402

DEAD_PID = 999999999            # 一定不存在的 pid（Windows pid 是 4 的倍數，這個連形狀都不對；posix 也遠超 pid_max）
SECRETS = {
    "key": "KEYFILE-SENTINEL-7f3a",
    "cred": "CREDENTIALS-SENTINEL-91bd",
    "prompt": "PROMPT-SENTINEL-c0de",
    "think": "THINKING-SENTINEL-55aa",
    "cmd": "COMMAND-SENTINEL-e1e1",
    "out": "TOOL-OUTPUT-SENTINEL-0b0b",
    "file": "FILE-CONTENT-SENTINEL-f00d",
    "text": "REPLY-TEXT-SENTINEL-7777",
    "agent_prompt": "AGENT-PROMPT-SENTINEL-abcd",
    "url_q": "URL-QUERY-SENTINEL-9999",
}


def _ts(dt: datetime) -> str:
    return dt.astimezone().isoformat()


def _w(path: Path, lines: list):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        for ln in lines:
            fh.write((ln if isinstance(ln, str) else json.dumps(ln, ensure_ascii=False)) + "\n")


def _asst(blocks, at: datetime, stop=None, **extra):
    rec = {"type": "assistant", "timestamp": _ts(at), "message": {"role": "assistant", "content": blocks,
                                                                   "stop_reason": stop}}
    rec.update(extra)
    return rec


def _tool(name, inp, tid="toolu_x"):
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def _user(content, at: datetime, **extra):
    rec = {"type": "user", "timestamp": _ts(at), "message": {"role": "user", "content": content}}
    rec.update(extra)
    return rec


def _reg(path: Path, **kw):
    doc = {"pid": os.getpid(), "sessionId": "", "cwd": "", "kind": "interactive", "status": "busy",
           "name": "測試", "startedAt": int(time.time() * 1000) - 60000, "updatedAt": int(time.time() * 1000),
           "entrypoint": "claude-desktop"}
    doc.update(kw)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


class _OpenRecorder:
    """記下所有被開的檔（builtins.open 與 Path.open；Path.read_text 也走 Path.open）。"""

    def __init__(self):
        self.paths = []

    def __enter__(self):
        self._bo, self._po = builtins.open, pathlib.Path.open
        rec = self

        def b_open(file, *a, **kw):
            rec.paths.append(str(file))
            return rec._bo(file, *a, **kw)

        def p_open(self_, *a, **kw):
            rec.paths.append(str(self_))
            return rec._po(self_, *a, **kw)

        builtins.open, pathlib.Path.open = b_open, p_open
        return self

    def __exit__(self, *exc):
        builtins.open, pathlib.Path.open = self._bo, self._po


# ════════════════════════════ live.py ════════════════════════════

def _build_main_fixture(tmp_path: Path):
    """造一個假的 ~/.claude 與 workspace：一個活的 session（帶秘密滿滿的 transcript）＋一個死 pid＋壞 registry。"""
    claude, ws = tmp_path / "claude", tmp_path / "ws"
    (ws / "hq").mkdir(parents=True)
    sid = "11111111-aaaa-bbbb-cccc-000000000001"
    now = datetime.now()
    sess = claude / "sessions"
    _reg(sess / f"{os.getpid()}.json", sessionId=sid, cwd=str(ws / "hq" / "dashboard"), name="群島 [院:驗證] 施工")
    (sess / f"{os.getpid()}.deadbeef.key").write_text(SECRETS["key"], encoding="utf-8")
    (claude / ".credentials.json").write_text(json.dumps({"token": SECRETS["cred"]}), encoding="utf-8")
    _reg(sess / f"{DEAD_PID}.json", pid=DEAD_PID, sessionId="22222222-dead-dead-dead-000000000002", cwd=str(ws))
    (sess / "broken.json").write_text("{not json", encoding="utf-8")
    t = lambda m: now - timedelta(minutes=m)                       # noqa: E731
    lines = [
        {"type": "queue-operation", "operation": "enqueue", "timestamp": _ts(t(30)),
         "content": f"[院:驗證] 請檢查 {SECRETS['prompt']}"},
        _user(f"[院:驗證] 請檢查 {SECRETS['prompt']}", t(30)),
        _asst([{"type": "thinking", "thinking": SECRETS["think"]}], t(29)),
        _asst([_tool("Bash", {"command": f"export API_KEY=sk-abcdefghijklmnopqrstuv && git push {SECRETS['cmd']}",
                              "description": "Run the\ntests"})], t(28)),
        _user([{"type": "tool_result", "tool_use_id": "toolu_x", "content": SECRETS["out"]}], t(28)),
        "{this line is broken json",
        _asst([_tool("Read", {"file_path": "C:\\secret\\dir\\notes.md"})], t(27)),
        _asst([_tool("Bash", {"command": f"FOO=bar git status {SECRETS['cmd']}"})], t(26)),
        _asst([_tool("WebFetch", {"url": f"https://user:pw@example.com:8443/p?q={SECRETS['url_q']}",
                                  "prompt": SECRETS["prompt"]})], t(25)),
        _asst([_tool("mcp__1a59c906-04da__do_thing", {"x": SECRETS["prompt"]})], t(24)),
        _asst([_tool("Write", {"file_path": "/a/b/out.py", "content": SECRETS["file"]})], t(23)),
        _asst([_tool("Agent", {"description": "Verify things", "prompt": SECRETS["agent_prompt"]})], t(22)),
        _asst([_tool("Bash", {"command": "ls", "description": "use key sk-abcdefghijklmnopqrstuvwxyz123 " + "長" * 80})], t(21)),
        _asst([{"type": "text", "text": SECRETS["text"]}], t(20), stop="end_turn"),
    ]
    _w(claude / "projects" / "C--ws-hq" / f"{sid}.jsonl", lines)
    return claude, ws, sid


def test_live_privacy_and_summary(tmp_path):
    claude, ws, sid = _build_main_fixture(tmp_path)
    with _OpenRecorder() as rec:
        out = live.scan_live(claude_dir=claude, workspace=ws)
    blob = json.dumps(out, ensure_ascii=False)
    # 隱私紅線：.key／.credentials.json 連開都沒開，內容也沒出現
    opened = [p for p in rec.paths if p.endswith(".key") or ".credentials" in p or "token" in Path(p).name.lower()]
    assert not opened, f"不准開 key／credentials／token 檔：{opened}"
    for k, v in SECRETS.items():
        assert v not in blob, f"輸出外洩了 {k}：{v}"
    assert "API_KEY" not in blob and "sk-abc" not in blob and "git push" not in blob, "命令全文／秘密不得外洩"
    assert out["available"] is True, out
    ids = [a["id"] for a in out["agents"]]
    assert ids == ["s:11111111"], f"死 pid 與壞 registry 都要丟掉：{ids}"
    a = out["agents"][0]
    assert a["island"] == "verify" and a["island_reason"] == "tag", a        # 第一則訊息的 [院:驗證]
    assert a["source"] == "app" and a["status"] == "working", a
    assert a["project"] == "hq", a
    assert a["name"] == "群島 施工", f"名稱要拿掉島標籤：{a['name']}"
    assert out["counts"] == {"hq": 0, "plan": 0, "exec": 0, "verify": 1, "health": 0, "analysis": 0}, out["counts"]
    texts = [(r["tool"], r["icon"], r["text"]) for r in a["recent"]]
    assert len(a["recent"]) == live.RECENT_MAX, texts
    assert texts == [
        ("Read", "file", "notes.md"),
        ("Bash", "terminal", "git"),                                     # 沒 description＝命令第一個字（跳過 FOO=bar）
        ("WebFetch", "web", "example.com"),                              # 只留網域：無帳密、埠、路徑、query
        ("mcp__1a59c906-04da__do_thing", "mcp", "do_thing"),
        ("Write", "edit", "out.py"),
        ("Agent", "agent", "Verify things"),
        ("Bash", "terminal", texts[6][2]),
        ("reply", "think", "思考／回覆中"),
    ], texts
    masked = texts[6][2]
    assert masked.startswith("use key ［已遮蔽］") and len(masked) == live.TEXT_MAX, masked
    assert a["action"] == a["recent"][-1], "action＝最新一個動作"
    for r in a["recent"]:
        for f in ("tool", "text"):
            assert "\n" not in r[f] and "\r" not in r[f] and len(r[f]) <= live.TEXT_MAX, r
        assert r["icon"] in live.ICONS, r
        assert r["at"] and r["at"][19:] not in ("",), r                   # 帶時區
    assert a["started_at"] and a["last_active"], a


def test_live_subagents(tmp_path):
    claude, ws = tmp_path / "claude", tmp_path / "ws"
    (ws / "stock-bot").mkdir(parents=True)
    sid = "33333333-aaaa-bbbb-cccc-000000000003"
    dead_sid = "44444444-aaaa-bbbb-cccc-000000000004"
    _reg(claude / "sessions" / "a.json", sessionId=sid, cwd=str(ws / "stock-bot" / "src"), status="waiting_for_permission")
    _reg(claude / "sessions" / "b.json", pid=DEAD_PID, sessionId=dead_sid, cwd=str(ws))
    now = datetime.now()
    proj = claude / "projects" / "C--ws-stock-bot"
    _w(proj / f"{sid}.jsonl", [_user("hello", now - timedelta(minutes=5))])
    sub = proj / sid / "subagents"

    def agent(rel, aid, meta, lines, age_min=1.0):
        d = sub / rel if rel else sub
        d.mkdir(parents=True, exist_ok=True)
        (d / f"agent-{aid}.meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        _w(d / f"agent-{aid}.jsonl", lines)
        ts = time.time() - age_min * 60
        os.utime(d / f"agent-{aid}.jsonl", (ts, ts))

    first = lambda txt: _user(f"{txt} {SECRETS['agent_prompt']}", now - timedelta(minutes=3))     # noqa: E731
    agent("", "aaaa1111", {"description": "Review the diff", "agentType": "general-purpose"},
          [first("go"), _asst([_tool("Agent", {"description": "helper", "prompt": "x"}, tid="toolu_NEST")], now)])
    agent("", "bbbb2222", {"description": "Done one", "finished": True}, [first("go")])
    agent("", "cccc3333", {"description": "Stale one"}, [first("go")], age_min=20)
    agent("workflows/wf_x", "dddd4444", {"description": "[院:健檢] 巡檢", "agentType": "workflow-subagent"},
          [first("go"), _asst([{"type": "text", "text": SECRETS["text"]}], now, stop="end_turn")], age_min=5)
    agent("", "eeee5555", {"description": "Generate report"}, [first("go")])          # report 不得命中 port（執行院）
    agent("", "ffff6666", {"description": "helper thing", "toolUseId": "toolu_NEST"},
          [first("[island:analysis] go"), _asst([_tool("Bash", {"command": "pytest -q"})], now)])
    agent("", "gggg7777", {"description": "plain"}, [first("[院:規劃] 開卡")])
    # 死掉的 session 底下就算有新鮮的 subagent 也不准出現
    d2 = claude / "projects" / "C--ws" / dead_sid / "subagents"
    d2.mkdir(parents=True)
    (d2 / "agent-zzzz9999.meta.json").write_text(json.dumps({"description": "orphan"}), encoding="utf-8")
    _w(d2 / "agent-zzzz9999.jsonl", [first("go")])

    out = live.scan_live(claude_dir=claude, workspace=ws)
    by = {a["id"]: a for a in out["agents"]}
    assert set(by) == {"s:33333333", "a:aaaa1111", "a:dddd4444", "a:eeee5555", "a:ffff6666", "a:gggg7777"}, sorted(by)
    s = by["s:33333333"]
    assert (s["island"], s["island_reason"], s["project"], s["status"]) == ("exec", "cwd", "stock-bot", "waiting"), s
    assert (by["a:aaaa1111"]["island"], by["a:aaaa1111"]["island_reason"]) == ("verify", "keyword")
    assert (by["a:dddd4444"]["island"], by["a:dddd4444"]["island_reason"]) == ("health", "tag"), "workflows/ 底下也要找到"
    assert by["a:dddd4444"]["name"] == "巡檢", by["a:dddd4444"]["name"]
    assert (by["a:eeee5555"]["island"], by["a:eeee5555"]["island_reason"]) == ("exec", "parent"), by["a:eeee5555"]
    nest = by["a:ffff6666"]
    assert nest["parent"] == "a:aaaa1111", f"巢狀 subagent 要掛在呼叫它的 agent 底下：{nest['parent']}"
    assert (nest["island"], nest["island_reason"]) == ("analysis", "tag"), "第一則訊息的 [island:analysis]"
    assert (by["a:gggg7777"]["island"], by["a:gggg7777"]["island_reason"]) == ("plan", "tag")
    assert by["a:aaaa1111"]["parent"] == "s:33333333" and by["a:aaaa1111"]["project"] == "stock-bot"
    # 狀態：上層在等你＋它卡在工具呼叫＝waiting；回合結束且 5 分鐘沒動＝idle；其他＝working
    assert by["a:ffff6666"]["status"] == "waiting", by["a:ffff6666"]["status"]
    assert by["a:dddd4444"]["status"] == "idle", by["a:dddd4444"]["status"]
    assert by["a:eeee5555"]["status"] == "working", by["a:eeee5555"]["status"]
    assert by["a:aaaa1111"]["agent_type"] == "general-purpose" and by["a:aaaa1111"]["kind"] == "subagent"
    blob = json.dumps(out, ensure_ascii=False)
    assert SECRETS["agent_prompt"] not in blob and SECRETS["text"] not in blob and "pytest -q" not in blob
    assert out["counts"]["exec"] == 2 and sum(out["counts"].values()) == 6, out["counts"]


def test_live_workflow_agents_finished(tmp_path):
    """workflow 子 agent 的 meta 沒有 finished 欄位（2026-12-01 實測）：
    run 被停／跑完（<sid>/workflows/<run>.json 已寫）或 journal 記了它交件 ⇒ 不再是小人。
    起因：2026-12-01 工作流被中止後，三個施工 agent 在島上「工作中」又掛了 15 分鐘。"""
    claude, ws = tmp_path / "claude", tmp_path / "ws"
    (ws / "hq").mkdir(parents=True)
    sid = "55555555-aaaa-bbbb-cccc-000000000005"
    _reg(claude / "sessions" / "w.json", sessionId=sid, cwd=str(ws / "hq"))
    now = datetime.now()
    proj = claude / "projects" / "C--ws-hq"
    _w(proj / f"{sid}.jsonl", [_user("hi", now - timedelta(minutes=5))])
    first = _user("go", now - timedelta(minutes=2))
    wf = proj / sid / "subagents" / "workflows"

    def agent(run, aid, label):
        d = wf / run
        d.mkdir(parents=True, exist_ok=True)
        (d / f"agent-{aid}.meta.json").write_text(json.dumps({"description": label, "agentType": "workflow-subagent",
                                                              "inWorkflowRun": True}, ensure_ascii=False), encoding="utf-8")
        _w(d / f"agent-{aid}.jsonl", [first, _asst([_tool("Bash", {"command": "ls"})], now)])

    # run A：被中止＝狀態檔已寫 status=killed ⇒ 兩個都消失
    agent("wf_a", "a0000001", "[院:執行] 前端")
    agent("wf_a", "a0000002", "[院:執行] 後端")
    _w(wf / "wf_a" / "journal.jsonl", [{"type": "launched"}, {"type": "started", "agentId": "a0000001"},
                                       {"type": "started", "agentId": "a0000002"}])
    (proj / sid / "workflows").mkdir(parents=True)
    (proj / sid / "workflows" / "wf_a.json").write_text(json.dumps({"status": "killed", "durationMs": 1}), encoding="utf-8")
    # run B：還在跑（沒狀態檔）；b1 已交件（journal 有 started 以外的紀錄）、b2 還在做
    agent("wf_b", "b0000001", "[院:驗證] 審查")
    agent("wf_b", "b0000002", "[院:驗證] 審查二")
    _w(wf / "wf_b" / "journal.jsonl", [{"type": "launched"}, {"type": "started", "agentId": "b0000001"},
                                       {"type": "started", "agentId": "b0000002"},
                                       {"type": "result", "agentId": "b0000001"}, "{broken"])
    out = live.scan_live(claude_dir=claude, workspace=ws)
    ids = sorted(a["id"] for a in out["agents"])
    assert ids == ["a:b0000002", "s:55555555"], ids
    assert out["counts"]["verify"] == 1 and out["counts"]["exec"] == 0, out["counts"]


def test_live_app_titles(tmp_path):
    """桌面 App 的 session 標題：只取 title，其他欄位（對話摘要等）不得外洩；custom-title 仍優先。"""
    claude, ws, app = tmp_path / "claude", tmp_path / "ws", tmp_path / "app"
    (ws / "hq").mkdir(parents=True)
    sid1, sid2 = "66666666-aaaa-bbbb-cccc-000000000006", "77777777-aaaa-bbbb-cccc-000000000007"
    _reg(claude / "sessions" / "x.json", sessionId=sid1, cwd=str(ws / "hq"), name="projects-44")
    _reg(claude / "sessions" / "y.json", sessionId=sid2, cwd=str(ws / "hq"), name="projects-45")
    now = datetime.now()
    for sid in (sid1, sid2):
        _w(claude / "projects" / "C--ws-hq" / f"{sid}.jsonl", [_user("hi", now)])
    (claude / "projects" / "C--ws-hq" / sid2).mkdir()
    (claude / "projects" / "C--ws-hq" / sid2 / "custom-title.json").write_text(json.dumps({"customTitle": "我改的名"}), encoding="utf-8")
    rec = app / "claude_x" / "claude-code-sessions" / "acct" / "org"
    rec.mkdir(parents=True)
    for i, sid in enumerate((sid1, sid2)):
        (rec / f"local_{i}.json").write_text(json.dumps({"cliSessionId": sid, "title": f"App 標題{i}",
                                                         "postTurnSummary": SECRETS["text"], "promptAppendSnapshot": SECRETS["prompt"]},
                                                        ensure_ascii=False), encoding="utf-8")
    (rec / "local_bad.json").write_text("{nope", encoding="utf-8")
    # 剛寫入 2 秒內的 App 檔先不讀（App 用 rename 原子寫入，我們握著 handle 會讓它 EPERM）⇒ 第一輪拿不到標題
    live._APP_TITLE_CACHE.clear()
    fresh = live.scan_live(claude_dir=claude, workspace=ws, app_dir=app)
    assert {a["id"]: a["name"] for a in fresh["agents"]}["s:66666666"] == "projects-44", "剛寫入的 App 檔不該被讀"
    past = time.time() - 30
    for f in rec.glob("local_*.json"):
        os.utime(f, (past, past))
    out = live.scan_live(claude_dir=claude, workspace=ws, app_dir=app)
    by = {a["id"]: a["name"] for a in out["agents"]}
    assert by == {"s:66666666": "App 標題0", "s:77777777": "我改的名"}, by
    blob = json.dumps(out, ensure_ascii=False)
    assert SECRETS["text"] not in blob and SECRETS["prompt"] not in blob
    # 注入 claude_dir 而沒給 app_dir＝不讀本機真的 App 資料
    out2 = live.scan_live(claude_dir=claude, workspace=ws)
    assert {a["id"]: a["name"] for a in out2["agents"]}["s:66666666"] == "projects-44"


def test_review_fixes_1201(tmp_path):
    """2026-12-01 獨立審查後的修正：Host 白名單、Windows 埠獨占、健檢書保留健檢長段、尾巴超大行、遮罩補格式。"""
    import serve
    tmp_path.mkdir(parents=True, exist_ok=True)
    # Host 白名單（防 DNS rebinding）
    assert serve.host_ok("127.0.0.1:8123") and serve.host_ok("localhost") and serve.host_ok("[::1]:8123")
    assert serve.host_ok("myhost.example-tailnet.ts.net") and serve.host_ok(None)
    assert not serve.host_ok("evil.example.com") and not serve.host_ok("attacker.test:8123")
    # Windows：第二份綁同一個埠要拿到 10048（不是默默綁上去常駐）
    if sys.platform == "win32":
        a = serve.HQServer(("127.0.0.1", 0), serve.Handler)
        port = a.server_address[1]
        try:
            try:
                b = serve.HQServer(("127.0.0.1", port), serve.Handler)
                b.server_close()
                raise AssertionError("第二份 HQServer 綁上同一個埠了（SO_EXCLUSIVEADDRUSE 沒生效）")
            except OSError as e:
                assert e.errno in (48, 98, 10048) or getattr(e, "winerror", None) in (10048, 10013), e
        finally:
            a.server_close()
    # 健檢書：補跑的每日健檢不吃掉健檢長段
    book = tmp_path / "健檢-2026-12-02.md"
    book.write_text("# 健檢書（舊）\n\n## 異常清單\n\n- 舊\n\n## 健檢長巡檢（hq-health-lead，09:50）\n\n- ⚠️ stock-bot：沒推\n", encoding="utf-8")
    scan.write_health_book(book, "# 健檢書（新）\n\n## 異常清單\n\n- 新\n")
    got = book.read_text(encoding="utf-8")
    assert "（新）" in got and "- 新" in got and "（舊）" not in got, got
    assert got.count("## 健檢長巡檢") == 1 and "stock-bot：沒推" in got, got
    scan.write_health_book(tmp_path / "none.md", "# x\n")
    assert (tmp_path / "none.md").read_text(encoding="utf-8") == "# x\n"
    # 尾巴最後一行 >256KB：視窗要放大，人物卡不能變空
    big = tmp_path / "big.jsonl"
    now = datetime.now()
    _w(big, [_asst([_tool("Bash", {"command": "ls", "description": "Run the suite"})], now)] * 3
       + [_user([{"type": "text", "text": "x" * (600 * 1024)}], now)])
    acts, _h, _ = live.parse_tail(live._read_tail_lines(big))
    assert acts and acts[-1]["text"] == "Run the suite", acts
    # 遮罩補的格式
    for sec in ("eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "hf_" + "a" * 34, "glpat-" + "c" * 20,
                "aws_secret_access_key=" + "Z" * 40):
        assert sec not in live._clean("x " + sec), sec


def test_scan_grants(tmp_path):
    """授權單（harness R19）給總部島卡：只列開著且沒過期的單；log 只給事件種類，不外洩指令摘要。"""
    cd = tmp_path / "claude"
    gd = cd / "grants"
    gd.mkdir(parents=True)
    now = datetime.now()
    def grant(gid, hours, closed=None):
        (gd / f"{gid}.json").write_text(json.dumps({
            "id": gid, "goal": "修 slam-car 建圖", "paths": ["c:/users/user/projects/slam-car"], "categories": ["delete"],
            "created_at": now.astimezone().isoformat(), "expires_at": (now + timedelta(hours=hours)).astimezone().isoformat(),
            "closed_at": closed}, ensure_ascii=False), encoding="utf-8")
    grant("G-20261201-100000-aaaa", 2)
    grant("G-20261201-090000-bbbb", -1)                    # 過期
    grant("G-20261201-080000-cccc", 2, closed="x")         # 已關
    (gd / "G-20261201-070000-dddd.json").write_text("[]", encoding="utf-8")          # 合法 JSON 但不是物件
    (gd / "G-20261201-050000-ffff.json").write_text(json.dumps({"id": "G-y", "paths": ["c:/a/b/c"],      # astimezone OverflowError
                                                                "expires_at": "9999-12-31T23:59:59-14:00"}), encoding="utf-8")
    (gd / "G-20261201-040000-gggg.json").write_text("[" * 100000 + "]" * 100000, encoding="utf-8")       # RecursionError
    (gd / "G-20261201-060000-eeee.json").write_text(json.dumps({"id": "G-x", "paths": 5, "expires_at":
                                                                (now + timedelta(hours=1)).isoformat()}), encoding="utf-8")
    (gd / "log.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in [
        {"event": "open", "grant": "G-20261201-100000-aaaa", "at": now.isoformat()},
        {"event": "allow", "grant": "G-20261201-100000-aaaa", "tool": "Bash", "category": "delete",
         "summary": f"rm -rf build {SECRETS['cmd']}", "at": now.isoformat()},
        {"event": "push", "repo": "hq", "branch": "main", "ok": True, "reviewer": "[院:驗證] 審查", "at": now.isoformat()},
        "{broken",
    ]) + "\n", encoding="utf-8")
    out = scan.scan_grants(cd, now=now)
    assert out["available"] and not out["mode_on"], out
    assert [g["id"] for g in out["active"]] == ["G-20261201-100000-aaaa"], out["active"]
    assert out["pushes"] and out["pushes"][0]["repo"] == "hq" and out["pushes"][0]["ok"] is True, out["pushes"]
    assert [e["event"] for e in out["recent"]] == ["open", "allow"], out["recent"]
    assert SECRETS["cmd"] not in json.dumps(out, ensure_ascii=False), "log 的指令摘要不得外洩到儀表板"
    (cd / "grant-mode.on").write_text("on", encoding="utf-8")
    assert scan.scan_grants(cd, now=now)["mode_on"] is True
    assert scan.scan_grants(tmp_path / "nothing", now=now) == {"available": False, "mode_on": False, "active": [],
                                                              "recent": [], "pushes": []}


def test_live_rules_units(tmp_path):
    ws, home = tmp_path / "ws", tmp_path / "home"
    ci = lambda p: live.cwd_island(str(p), ws, home)                    # noqa: E731
    assert ci(ws / "hq") == ("hq", "hq") and ci(ws / "hq" / "dashboard") == ("hq", "hq")
    assert ci(ws / "claude-harness" / "tools") == ("hq", "claude-harness")
    assert ci(ws) == ("hq", None) and ci(home) == ("hq", None)
    assert ci(str(ws / "Stock-Bot" / "x").replace("/", "\\")) == ("exec", "Stock-Bot"), "保留原大小寫、吃反斜線"
    assert ci(ws / "hqx") == ("exec", "hqx"), "前綴不能誤判（hqx 不是 hq）"
    assert ci(tmp_path / "elsewhere") == (None, None) and ci("") == (None, None)
    assert live.find_tag("x [院:總部] y") == "hq" and live.find_tag("[院：分析]") == "analysis"
    assert live.find_tag("[Island:EXEC] go") == "exec" and live.find_tag("[院:亂寫]") is None
    isl = live.load_islands()
    assert live.keyword_island("Review and fix the bug", isl) == "verify", "優先序 verify 先於 exec"
    assert live.keyword_island("Generate report", isl) is None, "整字比對：report 不是 port"
    assert live.keyword_island("修 bug", isl) == "exec" and live.keyword_island("週檢差距", isl) == "analysis"
    assert live.keyword_island("", isl) is None and live.keyword_island(None, isl) is None
    assert [live._map_status(x) for x in ("busy", "idle", "waiting_for_permission", "needs-permission", "weird", None)] \
        == ["working", "idle", "waiting", "waiting", "idle", "idle"]
    assert live._source({"kind": "interactive", "entrypoint": "claude-desktop"}, "health") == "app"
    assert live._source({"kind": "background"}, "health") == "scheduled"
    assert live._source({"kind": "scheduled-task", "entrypoint": "claude-desktop"}, None) == "scheduled"
    assert live._source({"kind": "interactive", "entrypoint": "cli"}, None) == "cli"
    # 摘要規則（其餘工具）
    s = live.summarize_tool
    assert s("Grep", {"pattern": SECRETS["prompt"]})["text"] == "搜尋程式碼"
    assert s("WebSearch", {"query": SECRETS["prompt"]})["text"] == "搜尋網路"
    assert s("Skill", {"skill": "artifact-design", "args": SECRETS["prompt"]})["text"] == "artifact-design"
    assert s("TodoWrite", {"todos": [SECRETS["prompt"]]}) == {"tool": "TodoWrite", "icon": "todo", "text": "更新待辦"}
    assert s("Workflow", {"script": SECRETS["prompt"]})["text"] == "跑工作流"
    assert s("NotebookEdit", {"notebook_path": "/x/y/z.ipynb", "new_source": SECRETS["file"]})["text"] == "z.ipynb"
    assert s("ToolSearch", {"query": SECRETS["prompt"]}) == {"tool": "ToolSearch", "icon": "other", "text": "ToolSearch"}
    assert s("PowerShell", {"command": "& 'C:\\Program Files\\x\\git.exe' log"})["text"] == "命令"
    assert s("Bash", {"command": "/usr/bin/python3 -I x.py"})["text"] == "python3"
    assert s("Bash", {})["text"] == "命令" and s(None, None)["tool"] == "?"
    # 讀頭尾：被切開的行丟掉
    f = tmp_path / "t.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b'{"a":1}\n{"b":2}\n{"c":3}\n')
    # 12-01 起：完整行少於 4 行就把視窗加倍（超大行不再讓人物卡變空）⇒ 小檔會一路讀到整檔
    assert live._read_tail_lines(f, 10) == ['{"a":1}', '{"b":2}', '{"c":3}'], live._read_tail_lines(f, 10)
    # 被切開的第一行仍要丟掉：行數夠多時不放大，視窗切到 {"a":1} 中間
    g = tmp_path / "t2.jsonl"
    g.write_bytes(b'{"a":1}\n' + b''.join(b'{"n":%d}\n' % i for i in range(5)))
    assert live._read_tail_lines(g, 44) == ['{"n":0}', '{"n":1}', '{"n":2}', '{"n":3}', '{"n":4}'], live._read_tail_lines(g, 44)
    assert live._read_head_lines(f, 10) == ['{"a":1}'], live._read_head_lines(f, 10)
    assert live._read_head_lines(f) == ['{"a":1}', '{"b":2}', '{"c":3}']


def test_live_pid_alive():
    assert live.pid_alive(os.getpid()) is True
    assert live.pid_alive(DEAD_PID) is False
    assert live.pid_alive(0) is False and live.pid_alive(-5) is False
    assert live.pid_alive("123") is False and live.pid_alive(True) is False and live.pid_alive(None) is False
    if os.name == "nt":
        # procStart 對不上＝同一個 pid 換了行程（pid 重用）＝不算活著
        assert live.pid_alive(os.getpid(), "1") is False
        assert live.pid_alive(os.getpid(), "not-a-number") is True, "壞的 procStart 不比對（不因此誤殺）"


def test_live_failsoft(tmp_path):
    out = live.scan_live(claude_dir=tmp_path / "nope", workspace=tmp_path)
    assert out["available"] is False and out["agents"] == [] and set(out["counts"]) == set(live.ISLAND_IDS), out
    claude = tmp_path / "c"
    _reg(claude / "sessions" / "x.json", sessionId="55555555-aaaa-bbbb-cccc-000000000005", cwd=str(tmp_path))
    orig = live.load_islands
    live.load_islands = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        out = live.scan_live(claude_dir=claude, workspace=tmp_path)
    finally:
        live.load_islands = orig
    assert out["available"] is False and out["agents"] == [] and out.get("error") == "RuntimeError", out
    # registry 合法 JSON 但不是物件／pid 型別錯／sessionId 帶路徑字元 → 跳過，不炸
    (claude / "sessions" / "y.json").write_text("[1,2]", encoding="utf-8")
    _reg(claude / "sessions" / "z.json", pid="12", sessionId="66666666-aaaa-bbbb-cccc-000000000006")
    _reg(claude / "sessions" / "w.json", sessionId="../../etc/*", cwd=str(tmp_path))
    out = live.scan_live(claude_dir=claude, workspace=tmp_path)
    assert out["available"] is True and [a["id"] for a in out["agents"]] == ["s:55555555"], out["agents"]
    a = out["agents"][0]
    assert a["recent"] == [] and a["action"] is None and a["island_reason"] == "cwd", a   # 沒有 transcript 也照列（cwd＝workspace 根）


def test_secret_patterns_in_sync():
    assert live.SECRET_RE.pattern == scan.INBOX_SECRET_RE.pattern, "live.SECRET_RE 與 scan.INBOX_SECRET_RE 要同步"


def test_live_real_machine_smoke():
    """真機冒煙：這台此刻就有活的 session（跑這支測試的就是）。只驗形狀與欄位上限，不驗人數。
    沒有 ~/.claude/sessions（沒裝 Claude Code 的機器）＝跳過。"""
    if not (Path.home() / ".claude" / "sessions").is_dir():
        return
    out = live.scan_live()
    assert out["available"] is True, out
    for a in out["agents"]:
        assert set(a) >= {"id", "kind", "session_id", "parent", "island", "island_reason", "name", "project",
                          "agent_type", "source", "status", "started_at", "last_active", "action", "recent"}, a
        assert a["island"] in live.ISLAND_IDS and a["status"] in ("working", "waiting", "idle"), a
        assert a["source"] in ("app", "scheduled", "cli"), a
        assert len(a["recent"]) <= live.RECENT_MAX and len(a["name"]) <= live.TEXT_MAX, a
        for r in a["recent"]:
            assert set(r) == {"tool", "icon", "text", "at"} and r["icon"] in live.ICONS, r
            assert len(r["text"]) <= live.TEXT_MAX and "\n" not in r["text"], r


# ════════════════════════════ scan.py：增量 AI 活動 ════════════════════════════

def _reference_activity(repo_index, root: Path, now: datetime) -> dict:
    """舊版（非增量）scan_ai_activity 的逐字複本（2026-12-01 改版前），只把 TRANSCRIPT_ROOT 與 now 參數化。
    增量版必須跟它逐位一致——這是「結果與非增量版一致」的證明基準，改這裡等於改判準，不要動。"""
    cutoffs = {w: (now - timedelta(days=w)).strftime("%Y-%m-%d") for w in scan.ACTIVITY_WINDOWS}
    oldest = min(cutoffs.values())
    per: dict = {}
    unattributed = {w: {"msgs": 0, "sessions": set()} for w in scan.ACTIVITY_WINDOWS}
    files_scanned = 0

    def bucket(store, node_id, window):
        if node_id is None:
            return unattributed[window]
        return store.setdefault(node_id, {w: {"msgs": 0, "sessions": set()} for w in scan.ACTIVITY_WINDOWS})[window]

    if root.is_dir():
        mtime_floor = (now - timedelta(days=max(scan.ACTIVITY_WINDOWS))).timestamp()
        for f in sorted(root.glob("*/*.jsonl")):
            try:
                if f.stat().st_mtime < mtime_floor:
                    continue
            except OSError:
                continue
            files_scanned += 1
            try:
                with f.open(encoding="utf-8", errors="replace") as fh:
                    for line in fh:
                        if '"cwd"' not in line:
                            continue
                        m = scan._CWD_RE.search(line)
                        tm = scan._TS_RE.search(line)
                        if not m or not tm:
                            continue
                        day = scan._valid_past_day(tm.group(1), now)
                        if day is None or day < oldest:
                            continue
                        node_id = scan._attribute(m.group(1).replace("\\\\", "\\"), repo_index)
                        for w, cut in cutoffs.items():
                            if day >= cut:
                                b = bucket(per, node_id, w)
                                b["msgs"] += 1
                                b["sessions"].add(f.stem)
            except OSError:
                continue

    def freeze(d):
        return {str(w): {"msgs": v["msgs"], "sessions": len(v["sessions"])} for w, v in d.items()}

    return {"proxy": True, "windows": list(scan.ACTIVITY_WINDOWS), "files_scanned": files_scanned,
            "by_node": {k: freeze(v) for k, v in per.items()}, "unattributed": freeze(unattributed)}


def _cmp_activity(got: dict, ref: dict, label: str):
    for k in ("files_scanned", "by_node", "unattributed", "windows"):
        assert got[k] == ref[k], f"{label}：{k} 與非增量版不一致\n  增量 {got[k]}\n  舊版 {ref[k]}"


def test_activity_incremental_matches_reference(tmp_path):
    root, cache, ws = tmp_path / "projects", tmp_path / "cache" / "hq-activity-cache.json", tmp_path / "ws"
    idx = [(scan._norm_path(str(ws / "hq")), "hq"), (scan._norm_path(str(ws / "stock-bot")), "stock-bot"),
           (scan._norm_path(str(ws / "stock-bot" / "sub")), "sub")]
    now = datetime.now().replace(microsecond=0)
    day = lambda n: (now - timedelta(days=n)).strftime("%Y-%m-%dT10:00:00.000Z")   # noqa: E731
    rec = lambda cwd, d, **kw: dict({"type": "user", "cwd": str(cwd), "timestamp": d,    # noqa: E731
                                     "message": {"content": SECRETS["prompt"]}}, **kw)
    files = {
        "A/s1.jsonl": [rec(ws / "hq" / "dashboard", day(0)), rec(ws / "hq", day(3)), rec(ws / "stock-bot", day(10)),
                       rec(ws / "stock-bot" / "sub" / "x", day(1)), rec(tmp_path / "home", day(2)),
                       rec(ws / "hq", day(-2)),                                   # 未來 2 天＝排除（跨日後才算）
                       rec(ws / "hq", "2026-13-01T00:00:00Z"), rec(ws / "hq", day(45)),
                       {"type": "summary", "timestamp": day(0)}, "{broken", rec(ws / "hq", day(6))],
        "A/s2.jsonl": [rec(ws / "stock-bot", day(29)), rec(ws / "stock-bot", day(31))],
        "B/s1.jsonl": [rec(ws / "hq", day(0))],                                   # 不同目錄、同 stem
        "B/old.jsonl": [rec(ws / "hq", day(1))],                                  # mtime 40 天前＝整份跳過
        "C/win.jsonl": [rec(str(ws / "hq").replace("/", "\\"), day(2))],
    }
    for rel, lines in files.items():
        _w(root / rel, lines)
    old = (now - timedelta(days=40)).timestamp()
    os.utime(root / "B" / "old.jsonl", (old, old))

    ref = _reference_activity(idx, root, now)
    assert ref["by_node"] and ref["unattributed"]["7"]["msgs"] > 0, ref        # 夾具真的有料
    _cmp_activity(scan.scan_ai_activity(idx, root=root, cache_path=False, now=now), ref, "不用快取")
    cold = scan.scan_ai_activity(idx, root=root, cache_path=cache, now=now)
    _cmp_activity(cold, ref, "冷（無快取）")
    assert cold["files_reread"] == 4 and cache.is_file(), cold
    warm = scan.scan_ai_activity(idx, root=root, cache_path=cache, now=now)
    _cmp_activity(warm, ref, "熱（全走快取）")
    assert warm["files_reread"] == 0, warm
    craw = cache.read_text(encoding="utf-8")
    assert SECRETS["prompt"] not in craw, "快取只能有 cwd／日／則數，不得有訊息內容"

    with open(root / "A" / "s2.jsonl", "a", encoding="utf-8") as fh:           # 追加：只重讀這一份
        fh.write(json.dumps(rec(ws / "hq", day(0))) + "\n")
    _cmp_activity(scan.scan_ai_activity(idx, root=root, cache_path=cache, now=now),
                  _reference_activity(idx, root, now), "追加後")
    assert scan.scan_ai_activity(idx, root=root, cache_path=cache, now=now)["files_reread"] == 0
    (root / "C" / "win.jsonl").unlink()                                       # 刪檔：快取裡那筆要清掉
    _cmp_activity(scan.scan_ai_activity(idx, root=root, cache_path=cache, now=now),
                  _reference_activity(idx, root, now), "刪檔後")
    assert not any("win.jsonl" in k for k in json.loads(cache.read_text(encoding="utf-8"))["files"])
    tomorrow = now + timedelta(days=1)                                       # 跨日：同一份快取、時間窗移動
    _cmp_activity(scan.scan_ai_activity(idx, root=root, cache_path=cache, now=tomorrow),
                  _reference_activity(idx, root, tomorrow), "跨日")
    for junk in ("{壞掉", "[]", json.dumps({"version": 999, "files": {}}),
                 json.dumps({"version": scan.ACTIVITY_CACHE_VERSION,
                             "files": {str(root / "A" / "s1.jsonl"): {"size": "x", "mtime_ns": 1, "cwds": {}}}}),
                 json.dumps({"version": scan.ACTIVITY_CACHE_VERSION,
                             "files": {str(root / "A" / "s1.jsonl"): {
                                 "size": (root / "A" / "s1.jsonl").stat().st_size,
                                 "mtime_ns": (root / "A" / "s1.jsonl").stat().st_mtime_ns,
                                 "cwds": {"x": {"2026-01-01": "9"}}}}})):
        cache.write_text(junk, encoding="utf-8")                              # 壞快取／型別不對＝重建，數字不受污染
        _cmp_activity(scan.scan_ai_activity(idx, root=root, cache_path=cache, now=now),
                      _reference_activity(idx, root, now), f"壞快取 {junk[:20]}")
        assert json.loads(cache.read_text(encoding="utf-8"))["version"] == scan.ACTIVITY_CACHE_VERSION
    assert not list(cache.parent.glob("*.tmp")), "原子寫入不得留下 .tmp"
    empty = scan.scan_ai_activity(idx, root=tmp_path / "no-such", cache_path=False, now=now)
    _cmp_activity(empty, _reference_activity(idx, tmp_path / "no-such", now), "根目錄不存在")


def test_resolve_workspace_default(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    orig = pathlib.Path.home
    pathlib.Path.home = classmethod(lambda cls: home)
    try:
        assert scan.resolve_workspace() == scan.HQ_ROOT.parent, "沒有 machine.env＝hq 的上一層"
        assert scan.HERE.parent.parent == scan.HQ_ROOT.parent
        (home / ".claude" / "machine.env").write_text(f"X=1\nWORKSPACE = {tmp_path}\n", encoding="utf-8")
        assert scan.resolve_workspace() == tmp_path, "machine.env 優先"
        (home / ".claude" / "machine.env").write_text(f"WORKSPACE={tmp_path / 'gone'}\n", encoding="utf-8")
        assert scan.resolve_workspace() == scan.HQ_ROOT.parent, "指到不存在的資料夾＝退回預設"
    finally:
        pathlib.Path.home = orig
    src = (scan.HERE / "scan.py").read_text(encoding="utf-8")
    assert 'Path("C:/Users/alice' not in src and 'Path("/Users/bob' not in src, "不得再寫死各機路徑"


# ════════════════════════════ scan.py：scan_islands ════════════════════════════

class _R:
    def __init__(self, rc, out=b""):
        self.returncode, self.stdout = rc, out


def _fake_schtasks(cmd, **kw):
    name = cmd[3]
    if name == "HQ-dashboard":
        return _R(0, b'<?xml version="1.0" encoding="UTF-16"?>\r\n<Task><Settings><Enabled>true</Enabled></Settings></Task>')
    if name == "HQ-daily-healthcheck":   # 觸發器啟用、但整個工作停用（Settings 層）＝off；真的 UTF-16（帶 BOM）
        return _R(0, '<Task><Triggers><X><Enabled>true</Enabled></X></Triggers><Settings><Enabled>false</Enabled>'
                     '</Settings></Task>'.encode("utf-16"))
    return _R(1)


def _island_env(tmp_path: Path):
    q, b, home, runs = tmp_path / "queue", tmp_path / "books", tmp_path / "claude-home", tmp_path / "runs"
    for d in ("backlog", "running", "review", "done", "cancelled"):
        (q / d).mkdir(parents=True)
    for d in ("健檢", "分析", "驗證審察", "執行檢討"):
        (b / d).mkdir(parents=True)
    home.mkdir()
    runs.mkdir()
    return q, b, home, runs


def _with_dirs(q, b, home, fn):
    oq, ob, oc = scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME
    scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME = q, b, home
    try:
        return fn()
    finally:
        scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME = oq, ob, oc


def test_scan_islands_lights_flow_workers(tmp_path):
    q, b, home, runs = _island_env(tmp_path)
    now = datetime.now().replace(microsecond=0)
    d = lambda n: (now - timedelta(days=n)).strftime("%Y-%m-%d")              # noqa: E731
    (b / "健檢" / f"健檢-{d(0)}.md").write_text("# x\n\n## 異常清單\n\n- a\n- b\n\n## 建議動作\n\n- c\n", encoding="utf-8")
    (b / "健檢" / f"A11-56-{d(9)}.md").write_text("# 健檢長報告\n\n- 不同格式\n", encoding="utf-8")
    (b / "分析" / f"週檢-{d(3)}.md").write_text("x", encoding="utf-8")
    (b / "分析" / f"分析-{d(30)}.md").write_text("x", encoding="utf-8")
    for i, age in enumerate((1, 20)):                                         # done：一張近期、一張很舊（tmp 不在 git→退回 mtime）
        f = q / "done" / f"D-{i}.md"
        f.write_text("x", encoding="utf-8")
        ts = (now - timedelta(days=age)).timestamp()
        os.utime(f, (ts, ts))
    card = lambda fid, **kw: dict({"file": f"{fid}.md", "title": f"{fid} 標題", "type": "build",     # noqa: E731
                                   "machine": "windows", "mtime": d(0)}, **kw)
    data = {
        "inbox": {"items": [{"sev": "stop", "title": "執行器停住", "how": "h", "source": "~/.claude/.queue-runner-stop"},
                            {"sev": "decide", "title": "要你決定", "how": "", "source": "hq/inbox.md"}],
                  "counts": {"stop": 1, "decide": 1, "info": 0}, "total": 2},
        "nodes": [{"id": "a", "portfolio": {"light": "🔴"}}, {"id": "b", "portfolio": {"light": "🟢 照走"}}, {"id": "c"}],
        "queue": {"available": True, "halt": False,
                  "counts": {"backlog": 1, "ready": 2, "running": 0, "review": 1, "done": 2, "cancelled": 0},
                  "states": {"backlog": [card("B-1")], "ready": {"windows": [card("R-1")], "mac": [card("R-2")]},
                             "running": [], "review": [card("V-1", mtime=d(10))], "done": [], "cancelled": []}},
        "targets": {"available": True, "approved": 9, "total": 10, "authority": True,
                    "files": {"x": {"state": "approved"}, "y": {"state": "pending"}}},
        "books": {"available": True, "kinds": {"驗證審察": {"count": 1, "recent": [{"file": "v.md", "mtime": d(1)}]}}},
        "governance": {"total_reviews": 4, "approve_rate": 0.5, "guard": {"available": False}},
    }
    (runs / "hq-planner.json").write_text(json.dumps({"id": "hq-planner", "last_end": (now - timedelta(hours=2)).isoformat()}), encoding="utf-8")
    (runs / "hq-verifier.json").write_text(json.dumps({"id": "hq-verifier", "last_end": (now - timedelta(days=3)).isoformat(), "rc": 0}), encoding="utf-8")
    (runs / "hq-analyst.json").write_text(json.dumps({"last_start": (now - timedelta(days=5)).timestamp(), "rc": 0}), encoding="utf-8")
    (runs / "HQ-weekly-check.json").write_text("{壞掉", encoding="utf-8")

    isl = _with_dirs(q, b, home, lambda: scan.scan_islands(data, now=now, runs_dir=runs, run=_fake_schtasks))
    st = isl["status"]
    assert isl["defs"] == json.loads(scan.ISLANDS_FILE.read_text(encoding="utf-8")), "defs＝islands.json 原樣"
    assert isl["order"] == ["plan", "exec", "verify", "health", "analysis"] and set(st) == set(live.ISLAND_IDS)
    assert {k: v["light"] for k, v in st.items()} == {"hq": "red", "plan": "yellow", "exec": "red", "verify": "red",
                                                      "health": "red", "analysis": "green"}, {k: v["light"] for k, v in st.items()}
    assert st["hq"]["headline"] == "🔔 2 件要你處理" and ["專案", "2"] in st["hq"]["stats"], st["hq"]
    assert any(i["title"] == "目標書 y 未核可" for i in st["plan"]["items"]), st["plan"]["items"]
    assert any(i["title"] == "B-1 標題" for i in st["plan"]["items"])
    assert st["exec"]["headline"].startswith("⛔ 執行器停擺"), st["exec"]
    assert ["Windows 執行器", "未上線（A7-001）"] in st["exec"]["stats"], "這台沒裝 runner＝誠實寫未上線（A7-001）"
    assert "超過 7 天" in st["verify"]["headline"] and ["輪次 APPROVE 率", "50%"] in st["verify"]["stats"], st["verify"]
    assert "2 條異常" in st["health"]["headline"] and "未處置 2 本" in st["health"]["headline"], st["health"]
    assert st["health"]["items"][1]["sub"] == "格式不同，異常數未知", "沒有異常清單節＝不知道，不猜 0"
    assert st["analysis"]["headline"] == f"最近週報 {d(3)}（3 天前）", st["analysis"]
    assert isl["flow"] == {"plan>exec": 2, "exec>verify": 1, "verify>health": 1, "health>analysis": 2,
                           "analysis>plan": 1}, isl["flow"]
    for v in st.values():
        assert set(v) == {"light", "headline", "stats", "items"} and v["light"] in ("green", "yellow", "red", "grey"), v
        assert all(isinstance(s, list) and len(s) == 2 and all(isinstance(x, str) for x in s) for s in v["stats"]), v
        assert all(set(i) == {"title", "sub"} for i in v["items"]) and len(v["items"]) <= scan.ISLAND_ITEMS_MAX, v
    w = {x["id"]: x for x in isl["workers"]}
    assert len(isl["workers"]) == len(isl["defs"]["workers"])
    assert w["queue-runner-windows"]["state"] == "planned"
    assert w["hq-planner"]["state"] == "on" and w["hq-planner"]["last_run"]["rc"] is None
    assert w["hq-verifier"]["state"] == "off", "每日的工作者 3 天沒跑＝off"
    assert w["hq-analyst"]["state"] == "on", "每週的工作者 5 天前跑過＝on（epoch 秒也吃）"
    assert w["hq-health-lead"]["state"] == "unknown" and w["hq-health-lead"]["last_run"] is None, "沒紀錄＝unknown，不編造"
    assert w["HQ-weekly-check"]["last_run"] is None, "壞檔＝null"
    if sys.platform == "win32":
        assert (w["HQ-dashboard"]["state"], w["HQ-daily-healthcheck"]["state"], w["HQ-weekly-check"]["state"]) \
            == ("on", "off", "off"), w
    else:
        assert w["HQ-dashboard"]["state"] == "unknown"


def test_scan_islands_grey_and_health(tmp_path):
    q, b, home, runs = _island_env(tmp_path)
    now = datetime.now().replace(microsecond=0)
    isl = _with_dirs(q, b, home, lambda: scan.scan_islands({}, now=now, runs_dir=runs, run=_fake_schtasks))
    assert {k: v["light"] for k, v in isl["status"].items()} == {i: "grey" for i in live.ISLAND_IDS}, \
        "沒有資料＝全部 grey，不得編造"
    assert set(isl["flow"].values()) == {0}, isl["flow"]
    books = {"available": True, "kinds": {}}
    q_empty = {"available": True, "halt": False, "counts": {}, "states": {}}
    hc = lambda: scan.scan_islands({"books": books, "queue": q_empty}, now=now, runs_dir=runs, run=_fake_schtasks)  # noqa: E731
    st = _with_dirs(q, b, home, hc)["status"]
    assert st["health"]["light"] == "grey", "沒有書也沒有執行紀錄＝看不到有沒有跑＝grey"
    assert st["analysis"]["light"] == "grey", "還沒有分析書＝grey"
    assert st["verify"]["light"] == "green" and st["exec"]["light"] == "yellow", (st["verify"], st["exec"])
    (runs / "HQ-daily-healthcheck.json").write_text(
        json.dumps({"id": "HQ-daily-healthcheck", "last_start": (now - timedelta(hours=3)).isoformat(),
                    "last_end": (now - timedelta(hours=3)).isoformat(), "rc": 0}), encoding="utf-8")
    assert _with_dirs(q, b, home, hc)["status"]["health"]["light"] == "green", "26 小時內跑過且沒書＝green"
    (runs / "HQ-daily-healthcheck.json").write_text(json.dumps({"last_end": now.isoformat(), "rc": 1}), encoding="utf-8")
    assert _with_dirs(q, b, home, hc)["status"]["health"]["light"] == "red", "健檢自己跑壞了＝red"
    old = b / "健檢" / "健檢-2026-01-01.md"
    old.write_text("## 異常清單\n\n- x\n", encoding="utf-8")
    (runs / "HQ-daily-healthcheck.json").unlink()
    assert _with_dirs(q, b, home, hc)["status"]["health"]["light"] == "yellow", "舊的書沒處置＝yellow"
    (q.parent / "queue" / "HALT").write_text("", encoding="utf-8")
    q_halt = dict(q_empty, halt=True)
    st = _with_dirs(q, b, home, lambda: scan.scan_islands({"queue": q_halt}, now=now, runs_dir=runs))["status"]
    assert st["exec"]["light"] == "red" and "HALT" in st["exec"]["headline"], st["exec"]


def _copy_dashboard(dst: Path, with_islands: bool):
    dst.mkdir(parents=True)
    for n in ("graph.json", "template.html", "template_graph.html", "islands.json"):
        shutil.copy(scan.HERE / n, dst / n)
    if with_islands:
        (dst / "template_islands.html").write_text(
            "<html><script>const EMBED = /*__DATA__*/null; /*ISLANDS-TEMPLATE-MARK*/</script></html>", encoding="utf-8")


def test_main_templates(tmp_path):
    """hq.html＝群島模板（不在就退回 template.html）；hq-office.html＝舊版；四個產物都原子發佈、都嵌好資料。"""
    oh = scan.HERE
    for with_islands in (False, True):
        here = tmp_path / ("with" if with_islands else "without")
        _copy_dashboard(here, with_islands)
        calls = []
        real_replace = scan.os.replace
        scan.HERE = here
        scan.os.replace = lambda a, b: (calls.append(str(b)), real_replace(a, b))[1]
        try:
            assert scan.main() == 0
        finally:
            scan.HERE, scan.os.replace = oh, real_replace
        for art in ("data.json", "hq.html", "hq-office.html", "hq-graph.html"):
            assert any(c.endswith(art) for c in calls), f"{art} 沒走 publish()"
            assert "/*__DATA__*/null" not in (here / art).read_text(encoding="utf-8"), f"{art} 沒嵌資料"
        main_html = (here / "hq.html").read_text(encoding="utf-8")
        office = (here / "hq-office.html").read_text(encoding="utf-8")
        if with_islands:
            assert "ISLANDS-TEMPLATE-MARK" in main_html and main_html != office
        else:
            assert main_html == office, "群島模板不在＝hq.html 退回舊版（fail-soft）"
        data = json.loads((here / "data.json").read_text(encoding="utf-8"))
        assert data["islands"]["status"] and data["islands"]["workers"], data["islands"]
        assert '"islands"' in main_html


# ════════════════════════════ serve.py ════════════════════════════

def test_serve_live_endpoint_and_redirect():
    import serve
    assert serve.REFRESH_SEC == 300
    calls = []

    def fake_live():
        calls.append(1)
        return {"available": True, "agents": [], "n": len(calls)}

    orig = serve.live.scan_live
    serve.live.scan_live = fake_live
    serve._live_cache.update(at=0.0, body=None)
    srv = serve.http.server.ThreadingHTTPServer(("127.0.0.1", 0), serve.Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    port = srv.server_address[1]

    def get(path):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", path)
        r = c.getresponse()
        body = r.read()
        c.close()
        return r, body

    try:
        r1, b1 = get("/api/live")
        r2, b2 = get("/api/live")
        assert r1.status == 200 and r1.getheader("Content-Type").startswith("application/json"), r1.status
        assert r1.getheader("Cache-Control") == "no-store", r1.getheader("Cache-Control")
        assert json.loads(b1)["n"] == 1 and json.loads(b2)["n"] == 1 and len(calls) == 1, "3 秒內要重用快取"
        serve._live_cache["at"] -= serve.LIVE_CACHE_SEC + 1
        assert json.loads(get("/api/live")[1])["n"] == 2, "過了 3 秒要重掃"
        r, _ = get("/")
        assert r.status == 302 and r.getheader("Location") == "/hq.html", (r.status, r.getheader("Location"))
        r, _ = get("/?k=abc")
        assert r.getheader("Location") == "/hq.html?k=abc", "轉址要帶著通行碼"
        r, _ = get("/api/allow")
        assert r.status in (403, 503), "既有 /api/allow 行為不變（沒通行碼不給看）"
        serve.live.scan_live = lambda: (_ for _ in ()).throw(RuntimeError("x"))
        serve._live_cache["at"] -= serve.LIVE_CACHE_SEC + 1
        r, b = get("/api/live")
        assert r.status == 200 and json.loads(b)["available"] is False, "scan_live 炸了也回 200＋available=false"
    finally:
        srv.shutdown()
        srv.server_close()
        serve.live.scan_live = orig
        serve._live_cache.update(at=0.0, body=None)
    old_env, old_argv = os.environ.pop("HQ_NO_BROWSER", None), sys.argv[:]
    try:
        sys.argv = ["serve.py"]
        assert serve.no_browser() is False
        os.environ["HQ_NO_BROWSER"] = "1"
        assert serve.no_browser() is True
        os.environ["HQ_NO_BROWSER"] = "0"
        assert serve.no_browser() is False
        sys.argv = ["serve.py", "--no-browser"]
        assert serve.no_browser() is True
    finally:
        sys.argv = old_argv
        os.environ.pop("HQ_NO_BROWSER", None)
        if old_env is not None:
            os.environ["HQ_NO_BROWSER"] = old_env


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    with tempfile.TemporaryDirectory() as td:
        t = Path(td)
        test_live_privacy_and_summary(t / "priv")
        test_live_subagents(t / "sub")
        test_live_workflow_agents_finished(t / "wf")
        test_live_app_titles(t / "titles")
        test_review_fixes_1201(t / "rv")
        test_scan_grants(t / "grants")
        test_live_rules_units(t / "rules")
        test_live_pid_alive()
        test_live_failsoft(t / "fs")
        test_secret_patterns_in_sync()
        test_live_real_machine_smoke()
        test_activity_incremental_matches_reference(t / "act")
        test_resolve_workspace_default(t / "ws")
        test_scan_islands_lights_flow_workers(t / "isl")
        test_scan_islands_grey_and_health(t / "isl2")
        test_main_templates(t / "main")
        test_serve_live_endpoint_and_redirect()
    print("[test_live] OK: live 隱私／存活／歸島／巢狀 subagent／fail-soft + 增量活動＝舊版 + resolve_workspace "
          "+ scan_islands 燈號／flow／workers + main 模板 + serve /api/live／轉址")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
