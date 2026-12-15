# -*- coding: utf-8 -*-
"""HQ 群島：即時小人掃描器（唯讀、stdlib only）。規格＝docs/UI改版規格_HQ群島_2026-12-01.md §3.1／§3.2。

一個「小人」＝一個正在跑的 Claude session 或 subagent。serve.py 的 GET /api/live 呼叫 scan_live()；
也可以單獨 `python dashboard/live.py` 印 JSON（utf-8）。

══ 隱私紅線（寫在最前面）══════════════════════════════════════════════════════════════
  • 絕不讀 ~/.claude/sessions/*.key、~/.claude/.credentials.json、任何 token 檔——sessions/ 只 glob `*.json`，
    檔名含 key／credential／token 的一律跳過。
  • 絕不輸出 prompt、thinking、工具輸出、檔案內容、命令全文。每個動作只留「工具名＋安全摘要（≤60 字）」，
    摘要規則見 summarize_tool()；第一則使用者訊息**只拿來比對島標籤**，不輸出、不留存。
  • 每個輸出的文字欄位最後都過 _clean()：去換行與控制字元、遮蔽秘密形狀、截 60 字。

══ 資料來源 ══════════════════════════════════════════════════════════════════════════
  • 活著的 session：~/.claude/sessions/<pid>.json（pid sessionId cwd kind status name startedAt updatedAt entrypoint procStart）。
    pid 不在了＝丟掉（Windows：OpenProcess＋GetExitCodeProcess==259，另比對 procStart＝行程建立時間防 pid 重用；
    posix：os.kill(pid, 0)）。
  • transcript：~/.claude/projects/*/<sessionId>.jsonl（目錄名是啟動時 cwd 的編碼，所以用 glob 找）。
    只讀頭 32KB（第一則使用者訊息→島標籤、subagent 開始時間）與尾 256KB（最近動作；從尾巴往回解析，壞行跳過）。
  • 名稱：<sessionId>/custom-title.json 的 customTitle → registry name。
  • subagent：<sessionId>/subagents/**/agent-<id>.meta.json（description agentType finished）＋同名 .jsonl
    （workflow 的子 agent 在 subagents/workflows/<wf>/ 底下，所以遞迴找）。
    活著＝finished 不是 true 且 jsonl 15 分鐘內有寫入 且 上層 session 活著；巢狀 subagent 同理，
    上層＝哪個活著的 agent 的 Agent／Task 工具呼叫 id 等於它 meta 的 toolUseId（找不到就掛在 session 底下）。

══ 歸島（island_reason）══════════════════════════════════════════════════════════════
  1 tag：第一則使用者訊息（subagent＝description，其次第一則訊息）含 [院:總部|規劃|執行|驗證|健檢|分析] 或
         [island:hq|plan|exec|verify|health|analysis]（冒號全形半形都收）
  2 keyword（只用於 subagent）：description 命中 islands.json 的關鍵字（不分大小寫；順序＝keyword_priority，先中先贏；
         純英數關鍵字要整字命中，免得 report 命中 port、latest 命中 test；中文用子字串）
  3 parent（subagent）：跟上層同島
  4 cwd（session）：cwd 在 hq、claude-harness、workspace 根目錄或家目錄 → hq；在 workspace 其他專案資料夾 → exec
  5 default：hq

══ 狀態 ══════════════════════════════════════════════════════════════════════════════
  session：registry status busy→working、idle→idle、含 wait／permission→waiting、其他→idle（不猜成在做事）。
  subagent：上層 session 在 waiting 且它卡在工具呼叫上→waiting（多半是它在等你按允許）；最後一筆對話紀錄不是
  「回合結束」（工具在跑、模型在生成）或 jsonl 2 分鐘內有寫入→working；其他→idle。
  （活著與否另由 15 分鐘門檻決定，所以卡死的 subagent 最多顯示 15 分鐘 working。）
  recent＝最近 8 個動作，**舊→新**（時間軸）；action＝最後一個。

fail-soft：任何單檔錯誤跳過；最外層出錯回 {"available": false, "agents": [], ...}。
"""
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent          # .../hq/dashboard
HQ_ROOT = HERE.parent                            # .../hq
ISLANDS_FILE = HERE / "islands.json"

ISLAND_IDS = ("hq", "plan", "exec", "verify", "health", "analysis")
TAG_ZH = {"總部": "hq", "規劃": "plan", "執行": "exec", "驗證": "verify", "健檢": "health", "分析": "analysis"}
TAG_RE = re.compile(r"\[\s*(?:院\s*[:：]\s*(總部|規劃|執行|驗證|健檢|分析)"
                    r"|(?i:island)\s*[:：]\s*((?i:hq|plan|exec|verify|health|analysis)))\s*\]")
DEFAULT_KEYWORD_PRIORITY = ("verify", "health", "analysis", "plan", "exec")

HEAD_BYTES = 32 * 1024            # 頭：只找第一則使用者訊息的島標籤＋開始時間
TAIL_BYTES = 256 * 1024           # 尾：最近動作
SUBAGENT_ALIVE_SEC = 15 * 60      # subagent 的 jsonl 超過這麼久沒寫入＝不算活著
SUBAGENT_BUSY_SEC = 120           # subagent 的 jsonl 這麼久內有寫入＝working
RECENT_MAX = 8                    # 人物卡的時間軸長度
TEXT_MAX = 60                     # 任何輸出文字欄位的上限
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")     # sessionId／agentId 才拿去拼 glob（防 glob 字元與路徑穿越）

ICONS = ("terminal", "file", "edit", "search", "web", "agent", "skill", "mcp", "todo", "think", "other")
REPLY = {"tool": "reply", "icon": "think", "text": "思考／回覆中"}
NOTE = "只顯示工具名稱與簡短摘要；不含 prompt、思考、工具輸出、檔案內容"

# 秘密形狀遮蔽：與 scan.INBOX_SECRET_RE 同源（兩邊各一份，改一邊要同步；test_live 會核對兩邊一致）。
# 摘要本來就只取 description／檔名／網域，這是第二層：萬一 description 裡夾了金鑰也不外流。
SECRET_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|sk-[A-Za-z0-9_-]{20,}|[sr]k_live_[A-Za-z0-9]{16,}"
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|ya29\.[0-9A-Za-z_-]{20,}|1//[0-9A-Za-z_-]{30,}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"
    r"|xox[abposr]-[A-Za-z0-9-]{10,}"
    r"|[0-9]{8,10}:[A-Za-z0-9_-]{35}"
    r"|[A-Za-z0-9+/]{120,}={0,2}"
    r"|[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@"
    r"|eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}|hf_[A-Za-z0-9]{30,}|npm_[A-Za-z0-9]{36}|glpat-[\w-]{20,}"
    r"|(?i:bearer)\s+[\w.~+/=-]{16,}|(?:AC|SK)[0-9a-f]{32}"
    r"|(?i:[\w-]*(password|passwd|secret|api[_-]?key|token|access[_-]?key)[\w-]*)[\"']?\s*[:=\s]\s*[\"']?[^\s\"',]{8,}")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]+")    # 控制字元＋Unicode 行／段分隔符


def _display_name(text) -> str:
    """名稱顯示用：拿掉島標籤（[院:執行]／[island:exec] 是給歸島用的路由記號，不是名字的一部分），再過 _clean。"""
    return _clean(TAG_RE.sub("", str(text))) if text is not None else ""


def _clean(text, limit: int = TEXT_MAX) -> str:
    """所有輸出文字的最後一道：去換行／控制字元、壓空白、遮蔽秘密形狀（先遮蔽再截短）、截 limit 字。"""
    if text is None:
        return ""
    s = _CTRL_RE.sub(" ", str(text))
    s = re.sub(r"\s+", " ", s).strip()
    s = SECRET_RE.sub("［已遮蔽］", s)
    return s[:limit]


# ── 時間 ─────────────────────────────────────────────────────────────────────────────

def _epoch(now) -> float:
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        return now.timestamp()
    return float(now)


def _iso_from_epoch(ts):
    """epoch 秒 → 本機時區 ISO（帶 +08:00）；壞值回 None。"""
    try:
        return datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _iso_from_ms(ms):
    if isinstance(ms, bool) or not isinstance(ms, (int, float)):
        return None
    return _iso_from_epoch(ms / 1000.0)


def _iso_from_record(ts):
    """transcript 的 "2026-12-01T05:28:21.120Z" → 本機時區 ISO；壞值回 None。"""
    if not isinstance(ts, str) or len(ts) < 19:
        return None
    try:
        d = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.astimezone()
    return d.astimezone().isoformat(timespec="seconds")


# ── pid 存活 ─────────────────────────────────────────────────────────────────────────
_WIN = None


def _win_api():
    """延遲載入 kernel32（posix 上不碰 ctypes.windll）。"""
    global _WIN
    if _WIN is None:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.GetExitCodeProcess.restype = wintypes.BOOL
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        _WIN = (ctypes, wintypes, k32)
    return _WIN


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5
PROC_START_TOLERANCE = 2 * 10_000_000      # FILETIME 單位＝100ns；容許 2 秒誤差


def pid_alive(pid, proc_start=None) -> bool:
    """pid 還活著嗎。proc_start＝registry 記的行程建立時間（Windows FILETIME 字串），有給就比對，防 pid 被別的行程重用。"""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True                      # 行程在，只是不是我們的
        except (OSError, OverflowError, ValueError):
            return False
        return True
    try:
        ctypes, wintypes, k32 = _win_api()
    except (ImportError, OSError, AttributeError):
        return False
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        # 拒絕存取＝行程在、只是權限不夠查（例：提權行程）；其他錯誤（87 參數錯）＝不存在
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != STILL_ACTIVE:
            return False
        want = None
        try:
            want = int(str(proc_start)) if proc_start not in (None, "") else None
        except ValueError:
            want = None
        if want:
            c, e, kt, ut = (wintypes.FILETIME() for _ in range(4))
            if k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
                got = (c.dwHighDateTime << 32) | c.dwLowDateTime
                if abs(got - want) > PROC_START_TOLERANCE:
                    return False             # 同一個 pid 但建立時間不同＝原本的 session 已結束、pid 被重用
        return True
    finally:
        k32.CloseHandle(h)


# ── 讀頭尾 ───────────────────────────────────────────────────────────────────────────

def _read_head_lines(path: Path, nbytes: int = HEAD_BYTES) -> list:
    """頭 nbytes 位元組的完整行（最後一行若被切斷就丟掉）。"""
    with open(path, "rb") as fh:
        raw = fh.read(nbytes + 1)
    complete = len(raw) <= nbytes
    raw = raw[:nbytes]
    lines = raw.decode("utf-8", errors="replace").split("\n")
    if not complete and lines:
        lines = lines[:-1]
    return [l for l in lines if l.strip()]


TAIL_MAX_BYTES = 2 * 1024 * 1024   # 尾巴視窗最多放大到 2MB


def _read_tail_lines(path: Path, nbytes: int = TAIL_BYTES) -> list:
    """尾 nbytes 位元組的完整行（第一行若被從中間切開就丟掉）。
    最後幾行若是超大行（貼附件、讀大檔，實測最大 491KB），256KB 視窗裡一行完整的都沒有 ⇒ 人物卡變空；
    所以完整行少於 4 行時把視窗加倍再讀，最多 TAIL_MAX_BYTES（審查 2026-12-01）。"""
    size = path.stat().st_size
    win = nbytes
    while True:
        with open(path, "rb") as fh:
            if size > win:
                fh.seek(size - win)
            raw = fh.read(win)
        lines = raw.decode("utf-8", errors="replace").split("\n")
        if size > win and lines:
            lines = lines[1:]
        lines = [l for l in lines if l.strip()]
        if len(lines) >= 4 or size <= win or win >= TAIL_MAX_BYTES:
            return lines
        win = min(win * 2, TAIL_MAX_BYTES)


def _loads(line: str):
    try:
        r = json.loads(line)
    except ValueError:
        return None
    return r if isinstance(r, dict) else None


def _user_text(rec: dict) -> str:
    """一筆紀錄若是「使用者訊息」就回它的文字（只供比對標籤）；不是就回 ""。"""
    t = rec.get("type")
    if t == "queue-operation":
        c = rec.get("content")
        return c if isinstance(c, str) else ""
    if t != "user" or rec.get("isMeta"):
        return ""
    m = rec.get("message")
    c = m.get("content") if isinstance(m, dict) else None
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = [b.get("text") for b in c if isinstance(b, dict) and b.get("type") == "text"]
        return "\n".join(p for p in parts if isinstance(p, str))
    return ""


def find_tag(text):
    """文字裡的島標籤 → 島 id；沒有回 None。"""
    if not isinstance(text, str) or not text:
        return None
    m = TAG_RE.search(text)
    if not m:
        return None
    return TAG_ZH[m.group(1)] if m.group(1) else m.group(2).lower()


def _head_info(path: Path):
    """(第一則使用者訊息的島標籤或 None, 第一筆紀錄的時間 ISO 或 None)。
    讀到第一則**真正的**使用者訊息（type=user）就停；之前的 queue-operation（App 排程佇列）也算數。"""
    tag, first_ts = None, None
    for line in _read_head_lines(path):
        rec = _loads(line)
        if rec is None:
            continue
        if first_ts is None:
            first_ts = _iso_from_record(rec.get("timestamp"))
        text = _user_text(rec)
        if text:
            tag = tag or find_tag(text)
            if rec.get("type") == "user":
                break
    return tag, first_ts


# ── 動作摘要 ─────────────────────────────────────────────────────────────────────────

def _basename(p) -> str:
    if not isinstance(p, str) or not p.strip():
        return ""
    return re.split(r"[\\/]", p.strip().rstrip("\\/"))[-1]


def _domain(url) -> str:
    if not isinstance(url, str):
        return ""
    try:
        host = urlsplit(url.strip()).hostname or ""
    except ValueError:
        return ""
    return host


def _first_word(cmd) -> str:
    """命令的第一個字（如 git）；跳過 VAR=值 前綴、去路徑；不像指令名就回「命令」。絕不回命令全文。"""
    if not isinstance(cmd, str):
        return "命令"
    for tok in cmd.strip().split():
        if "=" in tok and not tok.startswith(("-", "/", ".")):
            continue                            # FOO=bar 前綴（值可能是秘密）
        w = _basename(tok.strip("\"'&|;()"))
        w = re.sub(r"\.(exe|cmd|bat|ps1)$", "", w, flags=re.I)
        return w if re.fullmatch(r"[A-Za-z0-9._+-]{1,30}", w or "") else "命令"
    return "命令"


def summarize_tool(name, inp) -> dict:
    """工具呼叫 → {"tool","icon","text"}。只取規格允許的欄位；其他一律只留工具名。"""
    name = name if isinstance(name, str) and name else "?"
    inp = inp if isinstance(inp, dict) else {}
    low = name.lower()
    if name in ("Bash", "PowerShell"):
        icon, text = "terminal", inp.get("description") or _first_word(inp.get("command"))
    elif name == "Read":
        icon, text = "file", _basename(inp.get("file_path"))
    elif name in ("Edit", "Write", "MultiEdit"):
        icon, text = "edit", _basename(inp.get("file_path"))
    elif name == "NotebookEdit":
        icon, text = "edit", _basename(inp.get("notebook_path") or inp.get("file_path"))
    elif name in ("Grep", "Glob"):
        icon, text = "search", "搜尋程式碼"
    elif name == "WebFetch" or low == "web_fetch":
        icon, text = "web", _domain(inp.get("url"))
    elif name == "WebSearch" or low == "web_search":
        icon, text = "web", "搜尋網路"
    elif name in ("Agent", "Task"):
        icon, text = "agent", inp.get("description")
    elif name == "Skill":
        icon, text = "skill", inp.get("skill")
    elif name.startswith("mcp__"):
        icon, text = "mcp", name.split("__")[-1]
    elif name == "TodoWrite":
        icon, text = "todo", "更新待辦"
    elif name == "Workflow":
        icon, text = "agent", "跑工作流"
    else:
        icon, text = "other", name
    if not isinstance(text, str) or not text.strip():
        text = name
    return {"tool": _clean(name), "icon": icon if icon in ICONS else "other", "text": _clean(text)}


TURN_END_REASONS = ("end_turn", "stop_sequence", "max_tokens", "refusal")


def parse_tail(lines: list, skip_sidechain: bool = True):
    """尾巴的行（舊→新）→ (最近動作 舊→新 ≤RECENT_MAX, 狀態提示 dict, 這段裡 Agent/Task 呼叫的 id 集合)。

    從尾巴往回解析，壞行跳過。只看 assistant 的 content block **型別**與工具名／input 的白名單欄位
    （summarize_tool）；text／thinking 的內容、tool_result 一律不碰。
      • text（助手純文字回覆）→ reply 動作（連續的合併成一筆）
      • thinking 只在它是**最新**一筆時算一個 reply（＝此刻在想）；夾在工具之間的不列，免得時間軸一半是「思考中」
    狀態提示：pending＝最後一筆對話紀錄是還沒拿到結果的工具呼叫；ended＝最後一筆是 assistant 且 stop_reason 是回合結束。"""
    actions, spawn_ids = [], set()
    hint = {"pending": False, "ended": False, "seen": False}
    for line in reversed(lines):
        if '"assistant"' not in line and '"user"' not in line:
            continue                           # 快篩：api-request-blob／attachment 等大行不必解
        rec = _loads(line)
        if rec is None:
            continue
        t = rec.get("type")
        if t not in ("assistant", "user"):
            continue
        if skip_sidechain and rec.get("isSidechain"):
            continue
        msg = rec.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not hint["seen"]:
            hint["seen"] = True
            if t == "assistant" and isinstance(content, list):
                hint["pending"] = any(isinstance(b, dict) and b.get("type") in ("tool_use", "server_tool_use")
                                      for b in content)
                hint["ended"] = (not hint["pending"]) and msg.get("stop_reason") in TURN_END_REASONS
        if t != "assistant" or not isinstance(content, list):
            continue
        at = _iso_from_record(rec.get("timestamp"))
        for b in reversed(content):
            if not isinstance(b, dict) or len(actions) >= RECENT_MAX:
                continue
            bt = b.get("type")
            if bt in ("tool_use", "server_tool_use"):
                if b.get("name") in ("Agent", "Task") and isinstance(b.get("id"), str):
                    spawn_ids.add(b["id"])
                a = summarize_tool(b.get("name"), b.get("input"))
                a["at"] = at
                actions.append(a)
            elif bt == "text" or (bt in ("thinking", "redacted_thinking") and not actions):
                if not (actions and actions[-1]["tool"] == "reply"):
                    a = dict(REPLY)                # 只說「在想／在回」，內容一個字都不帶
                    a["at"] = at
                    actions.append(a)
        # 動作湊滿 8 個也不停：巢狀 subagent 要靠整段尾巴裡的 Agent/Task 呼叫 id 找上層（上面的 block 迴圈只剩撿 id）
    actions.reverse()
    hint.pop("seen")
    return actions, hint, spawn_ids


# ── 歸島 ─────────────────────────────────────────────────────────────────────────────

def load_islands(path: Path = None) -> dict:
    try:
        d = json.loads((path or ISLANDS_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def keyword_island(desc, islands: dict):
    """subagent description 命中關鍵字 → 島 id（順序＝keyword_priority，先中先贏）；沒中回 None。"""
    if not isinstance(desc, str) or not desc.strip():
        return None
    low = desc.lower()
    defs = islands.get("islands") if isinstance(islands.get("islands"), dict) else {}
    prio = islands.get("keyword_priority")
    prio = prio if isinstance(prio, list) else list(DEFAULT_KEYWORD_PRIORITY)
    for iid in prio:
        kws = (defs.get(iid) or {}).get("keywords") if isinstance(defs.get(iid), dict) else None
        for kw in kws if isinstance(kws, list) else []:
            if not isinstance(kw, str) or not kw.strip():
                continue
            k = kw.lower()
            if k.isascii():
                if re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", low):
                    return iid
            elif k in low:
                return iid
    return None


def _norm(p) -> str:
    return str(p).replace("\\", "/").rstrip("/")


def cwd_island(cwd, workspace: Path, home: Path):
    """session 的 cwd → (島, 專案名)；判不出來回 (None, None)＝交給 default。"""
    if not isinstance(cwd, str) or not cwd.strip():
        return None, None
    c = _norm(cwd)
    cl = c.lower()
    ws = _norm(workspace)
    wl = ws.lower()
    for root, proj in ((_norm(HQ_ROOT).lower(), "hq"), (wl + "/hq", "hq"),
                       (wl + "/claude-harness", "claude-harness")):
        if cl == root or cl.startswith(root + "/"):
            return "hq", proj
    if cl == wl or cl == _norm(home).lower():
        return "hq", None
    if cl.startswith(wl + "/"):
        proj = c[len(ws) + 1:].split("/")[0]
        return "exec", _clean(proj) or None
    return None, None


def _map_status(raw) -> str:
    s = str(raw or "").lower()
    if s == "busy":
        return "working"
    if "wait" in s or "permission" in s:
        return "waiting"
    return "idle"


def _source(reg: dict, tag) -> str:
    kind = str(reg.get("kind") or "").lower()
    if (tag and kind != "interactive") or "schedul" in kind:
        return "scheduled"
    if reg.get("entrypoint") == "claude-desktop":
        return "app"
    return "cli"


# ── 主掃描 ───────────────────────────────────────────────────────────────────────────

def _default_workspace() -> Path:
    try:
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        import scan                                  # 同目錄；machine.env 優先、否則 hq 的上一層
        return scan.resolve_workspace()
    except Exception:                                # noqa: BLE001 — live 不能因為 scan 壞掉就整個掛
        return HQ_ROOT.parent


def _empty(now_ts: float, available: bool) -> dict:
    return {"generated_at": _iso_from_epoch(now_ts), "available": available, "agents": [],
            "counts": {i: 0 for i in ISLAND_IDS}, "note": NOTE}


def _find_one(projects: Path, pattern: str):
    try:
        hits = sorted(projects.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None
    return hits[0] if hits else None


# ── 桌面 App 的 session 標題（2026-12-01 加）──
# registry 的 name 常是自動代號（projects-44），用戶看不懂；桌面 App 自己存了一份人看得懂的標題：
#   %LOCALAPPDATA%/Claude-Data/<app>/claude-code-sessions/<acct>/<org>/local_<id>.json 的 title（＋cliSessionId 對回 transcript）
# 只取 title 一個欄位（其餘欄位含對話摘要、權限設定，一律不碰、不輸出）。依 mtime 快取，沒改的檔不重讀。
_APP_TITLE_CACHE = {}


def _default_app_dir():
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "Claude-Data" if base else Path.home() / "AppData" / "Local" / "Claude-Data"


def app_titles(app_dir) -> dict:
    """{cliSessionId: title}。任何錯誤＝跳過該檔；目錄不在＝{}。"""
    out = {}
    if app_dir is None:
        return out
    try:
        files = list(Path(app_dir).glob("*/claude-code-sessions/*/*/local_*.json"))
    except OSError:
        return out
    for f in files:
        try:
            mt = f.stat().st_mtime_ns
            hit = _APP_TITLE_CACHE.get(str(f))
            if (hit is None or hit[0] != mt) and time.time() - mt / 1e9 < 2.0:
                # 剛被 App 寫入：它用「寫暫存檔再 rename」，Windows 上我們握著 handle 會讓它的 rename 失敗（審查實測 EPERM）
                # ⇒ 這輪先用舊快取（沒有就跳過），下一輪（3 秒後）再讀
                if hit is None:
                    continue
                mt = hit[0]
            if hit is None or hit[0] != mt:
                doc = json.loads(f.read_text(encoding="utf-8"))
                ids, title = [], None
                if isinstance(doc, dict):
                    t = doc.get("title")
                    title = t if isinstance(t, str) and t.strip() else None
                    for k in ("cliSessionId", "lastAssistantCliSessionId"):
                        v = doc.get(k)
                        if isinstance(v, str) and SAFE_ID_RE.match(v):
                            ids.append(v)
                hit = (mt, ids, title)
                _APP_TITLE_CACHE[str(f)] = hit
            _, ids, title = hit
            if title:
                for i in ids:
                    out.setdefault(i, title)
        except (OSError, ValueError):
            continue
    return out


def _session_agent(reg: dict, projects: Path, workspace: Path, home: Path, now_ts: float, titles=None):
    sid = str(reg.get("sessionId") or "")
    if not SAFE_ID_RE.match(sid):
        return None
    transcript = _find_one(projects, f"*/{sid}.jsonl")
    tag, first_ts, actions = None, None, []
    mtime = None
    if transcript is not None:
        try:
            mtime = transcript.stat().st_mtime
            tag, first_ts = _head_info(transcript)
            actions, _hint, _ = parse_tail(_read_tail_lines(transcript))
        except OSError:
            pass
    name = None
    for d in projects.glob(f"*/{sid}/custom-title.json"):
        try:
            ct = json.loads(d.read_text(encoding="utf-8"))
            if isinstance(ct, dict) and isinstance(ct.get("customTitle"), str) and ct["customTitle"].strip():
                name = ct["customTitle"]
                break
        except (OSError, ValueError):
            continue
    if not name and titles:
        name = titles.get(sid)                     # 桌面 App 的標題（比 registry 的自動代號好讀）
    name = name or reg.get("name")
    cwd = reg.get("cwd") if isinstance(reg.get("cwd"), str) else ""
    island, reason = None, None
    c_island, project = cwd_island(cwd, workspace, home)
    if tag:
        island, reason = tag, "tag"
    elif c_island:
        island, reason = c_island, "cwd"
    else:
        island, reason = "hq", "default"
    upd = reg.get("updatedAt")
    last = max([x for x in ((upd / 1000.0) if isinstance(upd, (int, float)) and not isinstance(upd, bool) else None,
                            mtime) if x is not None], default=None)
    agent = {
        "id": "s:" + sid[:8], "kind": "session", "session_id": sid, "parent": None,
        "island": island, "island_reason": reason,
        "name": _display_name(name) or ("session " + sid[:8]),
        "project": project, "agent_type": None, "source": _source(reg, tag),
        "status": _map_status(reg.get("status")),
        "started_at": _iso_from_ms(reg.get("startedAt")) or first_ts,
        "last_active": _iso_from_epoch(last) if last is not None else None,
        "action": actions[-1] if actions else None,
        "recent": actions,
    }
    return agent


WORKFLOW_RUNNING = ("running", "pending", "queued", "started", "in_progress")
_JOURNAL_LIVE_TYPES = ("launched", "started", "progress", "queued")


def _workflow_finished(jf: Path, aid: str, cache: dict) -> bool:
    """workflow 子 agent 的 meta.json 沒有 finished 欄位（2026-12-01 實測），要另外判斷：
    ①run 狀態檔 <sid>/workflows/<runId>.json 已寫且 status 不是進行中（killed／completed／failed…）＝整批結束；
    ②run 的 journal.jsonl 裡這個 agentId 出現過 started 以外的紀錄＝它自己已交件。
    不是 workflow 底下的檔＝回 False（交給 meta.finished 判斷）。任何讀檔錯誤＝當作還沒結束（寧可多顯示）。"""
    run_dir = jf.parent
    if run_dir.parent.name != "workflows":
        return False
    key = str(run_dir)
    if key not in cache:
        run_done, done_ids = False, set()
        state_f = run_dir.parent.parent.parent / "workflows" / f"{run_dir.name}.json"
        try:
            st = json.loads(state_f.read_text(encoding="utf-8"))
            if isinstance(st, dict) and (str(st.get("status") or "").lower() not in WORKFLOW_RUNNING
                                         or st.get("durationMs") is not None):
                run_done = True
        except (OSError, ValueError):
            pass                                  # 狀態檔在 run 結束時才寫＝還在跑
        try:
            with open(run_dir / "journal.jsonl", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    rec = _loads(line)
                    if isinstance(rec, dict) and isinstance(rec.get("agentId"), str) \
                            and str(rec.get("type") or "") not in _JOURNAL_LIVE_TYPES:
                        done_ids.add(rec["agentId"])
        except OSError:
            pass
        cache[key] = (run_done, done_ids)
    run_done, done_ids = cache[key]
    return run_done or aid in done_ids


def _subagents(sess: dict, projects: Path, islands: dict, now_ts: float) -> list:
    """一個活著的 session 底下活著的 subagent（含巢狀、含 workflow 的子 agent）。"""
    sid = sess["session_id"]
    found = []
    wf_cache = {}
    for sub_root in projects.glob(f"*/{sid}/subagents"):
        try:
            files = list(sub_root.rglob("agent-*.jsonl"))
        except OSError:
            continue
        for jf in files:
            try:
                mtime = jf.stat().st_mtime
                if now_ts - mtime > SUBAGENT_ALIVE_SEC:
                    continue
                aid = jf.name[len("agent-"):-len(".jsonl")]
                if not SAFE_ID_RE.match(aid):
                    continue
                meta_f = jf.with_name(f"agent-{aid}.meta.json")
                meta = json.loads(meta_f.read_text(encoding="utf-8")) if meta_f.is_file() else {}
                if not isinstance(meta, dict) or meta.get("finished") is True:
                    continue
                if _workflow_finished(jf, aid, wf_cache):
                    continue
                tag, first_ts = _head_info(jf)
                actions, hint, spawn_ids = parse_tail(_read_tail_lines(jf), skip_sidechain=False)
                found.append({"aid": aid, "meta": meta, "mtime": mtime, "tag": tag, "first_ts": first_ts,
                              "actions": actions, "hint": hint, "spawn_ids": spawn_ids})
            except (OSError, ValueError):
                continue                          # 單檔壞掉＝跳過這個 subagent
    # 上層：誰的 Agent/Task 呼叫 id＝我的 toolUseId；找不到就掛 session
    by_spawn = {}
    for s in found:
        for tid in s["spawn_ids"]:
            by_spawn[tid] = s["aid"]
    for s in found:
        explicit = s["meta"].get("parentAgentId")
        tuid = s["meta"].get("toolUseId")
        parent_aid = None
        if isinstance(explicit, str) and explicit != s["aid"] and any(x["aid"] == explicit for x in found):
            parent_aid = explicit
        elif isinstance(tuid, str) and by_spawn.get(tuid) not in (None, s["aid"]):
            parent_aid = by_spawn[tuid]
        s["parent_aid"] = parent_aid
    # 依層次歸島（上層先決定），防環：最多走 len(found) 輪
    resolved = {}
    for _ in range(len(found) + 1):
        progressed = False
        for s in found:
            if s["aid"] in resolved:
                continue
            p = s["parent_aid"]
            if p is not None and p not in resolved:
                continue
            parent_island = resolved[p][0] if p is not None else sess["island"]
            desc = s["meta"].get("description")
            tag = find_tag(desc) or s["tag"]
            kw = keyword_island(desc, islands)
            if tag:
                resolved[s["aid"]] = (tag, "tag")
            elif kw:
                resolved[s["aid"]] = (kw, "keyword")
            else:
                resolved[s["aid"]] = (parent_island, "parent")
            progressed = True
        if not progressed:
            break
    out = []
    for s in found:
        island, reason = resolved.get(s["aid"]) or (sess["island"], "parent")
        hint = s["hint"]
        if sess["status"] == "waiting" and hint["pending"]:
            status = "waiting"                    # 上層在等你、而它卡在工具呼叫上＝多半是它在等你按允許
        elif hint["pending"] or not hint["ended"] or now_ts - s["mtime"] <= SUBAGENT_BUSY_SEC:
            status = "working"                    # 工具在跑／模型在生成（大檔 Write 串流時好幾分鐘不寫檔）
        else:
            status = "idle"                       # 最後一筆是回合結束，且一陣子沒動
        meta = s["meta"]
        out.append({
            "id": "a:" + s["aid"], "kind": "subagent", "session_id": sid,
            "parent": ("a:" + s["parent_aid"]) if s["parent_aid"] else sess["id"],
            "island": island, "island_reason": reason,
            "name": _display_name(meta.get("description")) or _clean(meta.get("agentType")) or ("agent " + s["aid"][:8]),
            "project": sess["project"], "agent_type": _clean(meta.get("agentType")) or None,
            "source": sess["source"], "status": status,
            "started_at": s["first_ts"], "last_active": _iso_from_epoch(s["mtime"]),
            "action": s["actions"][-1] if s["actions"] else None, "recent": s["actions"],
        })
    return out


def scan_live(claude_dir=None, workspace=None, now=None, app_dir=None) -> dict:
    """即時小人清單（規格 §3.1）。參數可注入：claude_dir（預設 ~/.claude）、workspace（預設 scan.resolve_workspace()）、now（epoch 秒或 datetime）、
    app_dir（桌面 App 資料夾，取 session 標題；預設：沒注入 claude_dir 時用本機的 Claude-Data，注入了＝不讀，測試才不會撈到真資料）。"""
    t0 = time.perf_counter()
    now_ts = _epoch(now)
    try:
        claude_dir = Path(claude_dir) if claude_dir else Path.home() / ".claude"
        workspace = Path(workspace) if workspace else _default_workspace()
        home = Path.home()
        sess_dir = claude_dir / "sessions"
        projects = claude_dir / "projects"
        if not sess_dir.is_dir():
            return _empty(now_ts, False)
        islands = load_islands()
        if app_dir is None and claude_dir == Path.home() / ".claude":
            app_dir = _default_app_dir()
        titles = app_titles(app_dir)
        sessions = []
        for f in sorted(sess_dir.glob("*.json")):
            low = f.name.lower()
            if ".key" in low or "credential" in low or "token" in low:
                continue                          # 隱私紅線：連看都不看
            try:
                reg = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(reg, dict):
                continue
            if not pid_alive(reg.get("pid"), reg.get("procStart")):
                continue
            try:
                agent = _session_agent(reg, projects, workspace, home, now_ts, titles)
            except Exception:                     # noqa: BLE001 — 單一 session 壞掉不拖垮整份
                continue
            if agent is not None:
                sessions.append(agent)
        sessions.sort(key=lambda a: a.get("started_at") or "")
        agents = []
        for s in sessions:
            agents.append(s)
            try:
                agents.extend(_subagents(s, projects, islands, now_ts))
            except Exception:                     # noqa: BLE001
                continue
        counts = {i: 0 for i in ISLAND_IDS}
        for a in agents:
            if a["island"] not in counts:
                a["island"], a["island_reason"] = "hq", "default"
            counts[a["island"]] += 1
        return {"generated_at": _iso_from_epoch(now_ts), "available": True, "agents": agents,
                "counts": counts, "note": NOTE, "scan_ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception as e:                        # noqa: BLE001 — 最外層：回空結構，不丟例外
        out = _empty(now_ts, False)
        out["error"] = type(e).__name__
        return out


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # Windows cp950 主控台防呆
    except Exception:
        pass
    print(json.dumps(scan_live(), ensure_ascii=False, indent=1))
