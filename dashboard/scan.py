# -*- coding: utf-8 -*-
"""hq 儀表板掃描器（唯讀）。

讀取：
  1. dashboard/graph.json      — 手工維護的分群/連線/期限
  2. hq/PORTFOLIO.md           — 燈號/現況/下一步（單一真相源，不在本檔重複維護）
  3. 本機 workspace 下各 repo  — git 狀態、CLAUDE.md 日期、關鍵文件（皆唯讀，不 fetch 不寫入）

輸出：
  dashboard/data.json       — 掃描結果（前端每 60 秒來抓；含 v5 的 data["islands"]）
  dashboard/hq.html         — 主視圖 HQ 群島（template_islands.html + 內嵌資料；模板不在就退回 template.html）
  dashboard/hq-office.html  — 舊版 v4 辦公室（template.html + 內嵌資料）
  dashboard/hq-graph.html   — 關係圖（template_graph.html + 內嵌資料）

跨平台：Windows 與 Mac 皆可跑，只用標準庫。
workspace 解析順序：~/.claude/machine.env 的 WORKSPACE > hq repo 的上一層（不寫死任何一台的路徑）。
"""
import json
import os
import re
import subprocess
import sys
import time
import tempfile
from datetime import datetime, timezone, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent          # .../hq/dashboard
HQ_ROOT = HERE.parent                            # .../hq
KEY_DOC_LIMIT = 6                                # 每專案最多列幾份關鍵文件
STALE_DAYS = 30                                  # 文件超過幾天沒動算「發霉」

def resolve_workspace() -> Path:
    """workspace＝所有專案 repo 的父資料夾。優先讀 ~/.claude/machine.env 的 WORKSPACE；
    沒有（或指到不存在的資料夾）＝hq repo 的上一層（HERE.parent.parent）。
    2026-12-01 起不再寫死各機路徑（舊版寫死 alice／bob，搬到 24/7 主機的 user 帳號就整片「本機不存在」）；
    Mac 上 hq 也放在 workspace 底下，所以同一條規則適用。"""
    env_file = Path.home() / ".claude" / "machine.env"
    if env_file.is_file():
        try:
            text = env_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for line in text.splitlines():
            m = re.match(r"^\s*WORKSPACE\s*=\s*(.+?)\s*$", line)
            if m:
                p = Path(m.group(1).strip().strip('"').strip("'"))
                if p.is_dir():
                    return p
    return HQ_ROOT.parent

# 24/7 主機上儀表板由 Task Scheduler 在背景跑（可能是 pythonw／隱藏視窗）：子行程（git、schtasks）不帶這旗標
# 會每 5 分鐘閃一下黑色主控台視窗。非 Windows＝空 dict。
NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def run_git(repo: Path, *args: str):
    """唯讀 git 查詢。失敗（不存在／被攔）回 None，不丟例外。"""
    try:
        r = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, **NO_WINDOW,
        )
        if r.returncode != 0:
            return None
        return r.stdout.strip()
    except Exception:
        return None

def scan_repo(repo: Path) -> dict:
    """一個 repo 的 git 事實：HEAD、乾淨與否、對 remote 的領先/落後（以上次 fetch 為準）。"""
    info: dict = {"exists": repo.is_dir(), "git_ok": False}
    if not info["exists"]:
        return info
    head = run_git(repo, "log", "-1", "--format=%h%x09%cs%x09%s")
    if head is None:
        info["git_error"] = "git 查詢失敗（repo 損壞或被 xmutex 攔）"
        return info
    info["git_ok"] = True
    sha, cdate, msg = (head.split("\t", 2) + ["", ""])[:3]
    info["head"] = {"sha": sha, "date": cdate, "msg": msg}
    porcelain = run_git(repo, "status", "--porcelain")
    if porcelain is None:
        # 查不到工作樹狀態就不准宣稱乾淨（同複盤儀式的降級規範：標「無法讀取」）
        info["status_error"] = True
    else:
        info["dirty"] = len([l for l in porcelain.splitlines() if l.strip()])
    branch = run_git(repo, "status", "--porcelain=v2", "--branch") or ""
    info["has_upstream"] = bool(re.search(r"^# branch\.upstream ", branch, re.M))
    ab = re.search(r"^# branch\.ab \+(\d+) -(\d+)", branch, re.M)
    if ab:
        info["ahead"], info["behind"] = int(ab.group(1)), int(ab.group(2))
    return info

def claude_md_date(repo: Path):
    """抓 CLAUDE.md 開頭的「最後更新：YYYY-MM-DD」。"""
    f = repo / "CLAUDE.md"
    if not f.is_file():
        return None
    head = f.read_text(encoding="utf-8", errors="replace")[:2000]
    m = re.search(r"最後更新[：:]\s*(\d{4}-\d{2}-\d{2})", head)
    return m.group(1) if m else None

def key_docs(repo: Path) -> list:
    """關鍵文件＝根目錄與 docs/ 下的 .md，按修改時間新→舊取前 N 份（CLAUDE.md 必列）。"""
    cands = []
    for pattern in ("*.md", "docs/*.md"):
        for f in repo.glob(pattern):
            if f.name in ("AGENTS.md",):     # Codex 指標檔，噪音
                continue
            try:
                mtime = f.stat().st_mtime
            except OSError:
                continue
            cands.append((mtime, f))
    cands.sort(key=lambda t: t[0], reverse=True)
    picked, seen = [], set()
    claude = repo / "CLAUDE.md"
    ordered = ([ (claude.stat().st_mtime, claude) ] if claude.is_file() else []) + cands
    for mtime, f in ordered:
        rel = f.relative_to(repo).as_posix()
        if rel in seen:
            continue
        seen.add(rel)
        picked.append({
            "path": rel,
            "mtime": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d"),
            "abs": str(f),
        })
        if len(picked) >= KEY_DOC_LIMIT:
            break
    return picked

FILE_CHANGED_CAP = 15                            # 專案面板：未 commit 變更檔最多列幾筆
FILE_TREE_CAP = 30                               # 專案面板：頂層檔案樹最多列幾筆
FILE_TREE_IGNORE = {".git", "node_modules", "__pycache__", ".pytest_cache",
                    "venv", ".venv", "dist", "build"}


def scan_repo_files(repo: Path) -> dict:
    """專案面板（手繪規格 ⑤）用：未 commit 變更檔＋頂兩層檔案樹（皆唯讀、capped）。

    「正在編輯」v1 的判定來源＝git 未 commit 變更（誠實近似：代表「有未收尾的修改」，
    不等於此刻正在打字；掛鉤上線後升級成即時）。讀不到＝空清單，不拋例外。"""
    out = {"changed": [], "tree": [], "truncated": False}
    porcelain = run_git(repo, "status", "--porcelain") or ""
    for line in porcelain.splitlines():
        if not line.strip():
            continue
        if len(out["changed"]) >= FILE_CHANGED_CAP:
            out["truncated"] = True
            break
        out["changed"].append({"s": line[:2].strip() or "?",
                               "p": line[3:].strip().strip('"')[:120]})
    entries = []
    try:
        top = sorted(repo.iterdir(), key=lambda f: (f.is_file(), f.name.lower()))
    except OSError:
        top = []
    for f in top:
        if f.name in FILE_TREE_IGNORE or f.name.startswith("."):
            continue
        if len(entries) >= FILE_TREE_CAP:
            out["truncated"] = True
            break
        if f.is_dir():
            kids = []
            try:
                for k in sorted(f.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
                    if k.name in FILE_TREE_IGNORE or k.name.startswith("."):
                        continue
                    kids.append(k.name + ("/" if k.is_dir() else ""))
                    if len(kids) >= 8:
                        break
            except OSError:
                pass
            entries.append({"n": f.name + "/", "k": kids})
        else:
            entries.append({"n": f.name})
    out["tree"] = entries
    return out


# ── G1：AI 活動歸戶（proxy 估計，不是計費數字）───────────────────────────────
# 資料源＝session transcript 逐訊息的 cwd 欄位（Claude Code 寫在每則訊息上）。
#
# ⚠ 與嫁接卡字面步驟的偏離（2026-08-11，實測後決定）：
#   卡上寫「`~/.claude/projects/<各專案編碼>/` 的 session transcript 檔數與大小」，
#   但該層目錄名＝session 啟動時的 cwd 編碼，本機實測只有 5 個目錄、且 70 檔 229MB
#   幾乎全部落在 `C--Users-alice`（多數 session 從 home 開）。照字面做的結果是
#   「所有活動都歸到 home」，達不到卡自己的完成定義「十專案都有數字」。
#   故改用**逐訊息 cwd** 歸戶：同一場 session 內 cd 進不同專案的訊息會分別歸戶。
#   實測成本 235 MB / 78 檔 = 1.3 秒（每行都先用 substring 快篩），可接受。
#
# ⚠ 這是**活動量 proxy，不是 token 帳單**——Claude Code 不提供 per-project 計費數字。
#   歸不到任何 repo 的訊息（例：從 home 開的 session）一律進 `unattributed` 桶，
#   不分攤、不猜測。
ACTIVITY_WINDOWS = (7, 30)                       # 天；對應「AI 活動（週）」與月視野
TRANSCRIPT_ROOT = Path.home() / ".claude" / "projects"
_CWD_RE = re.compile(r'"cwd"\s*:\s*"([^"]*(?:\\.[^"]*)*)"')
_TS_RE = re.compile(r'"timestamp"\s*:\s*"(\d{4}-\d{2}-\d{2})')


def _norm_path(s: str) -> str:
    """路徑正規化：統一斜線、去尾斜線、小寫（Windows 不分大小寫）。"""
    return s.replace("\\", "/").rstrip("/").lower()


def _build_repo_index(workspace: Path, nodes: list) -> list:
    """[(正規化 repo 路徑, node_id)]，供最長前綴歸戶。"""
    idx = []
    for meta in nodes:
        if meta.get("repo"):
            idx.append((_norm_path(str(workspace / meta["repo"])), meta["id"]))
    return idx


def _attribute(cwd: str, repo_index: list):
    """把一個 cwd 歸給某個 repo；取最長前綴命中（子目錄算該 repo），歸不到回 None。"""
    c = _norm_path(cwd)
    best = None
    for path, node_id in repo_index:
        if c == path or c.startswith(path + "/"):
            if best is None or len(path) > len(best[0]):
                best = (path, node_id)
    return best[1] if best else None


# 增量快取（2026-12-01，CLAUDE.md 資料地雷「serve.py 每 90 秒全量重掃」的解法）：
# 每份 transcript 依 (path, size, mtime_ns) 快取「cwd → 日 → 則數」的原始計數，只重讀有變的檔。
# 快取的是**與 now、repo_index 都無關**的原始計數；時間窗、未來日期、歸戶全在彙總時用當下的值算——
# 所以 graph.json 改了、或跨日了，都不必作廢快取，結果與非增量版逐位一致（test_live.py 拿舊版實作逐案比對）。
# 原子寫入（mkstemp＋os.replace）；檔壞／版本不符／型別不對＝整份重建，絕不讓壞快取污染數字。
ACTIVITY_CACHE = Path.home() / ".claude" / "hq-activity-cache.json"
ACTIVITY_CACHE_VERSION = 1


def _activity_count_file(f: Path) -> dict:
    """一份 transcript → {cwd 原字串: {日（正則形狀的 YYYY-MM-DD）: 則數}}。**這裡不驗日期**——
    真實日曆日／非未來全交給彙總時的 `_valid_past_day(日, 當下 now)`（與 gate／guard 同一個入口，R6-F1），
    快取才不會綁死在寫入那天。讀不到丟 OSError 給呼叫端。"""
    out: dict = {}
    with f.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if '"cwd"' not in line:          # 快篩：多數大行直接跳過
                continue
            m = _CWD_RE.search(line)
            tm = _TS_RE.search(line)
            if not m or not tm:
                continue
            per_day = out.setdefault(m.group(1).replace("\\\\", "\\"), {})
            per_day[tm.group(1)] = per_day.get(tm.group(1), 0) + 1
    return out


def _activity_cache_load(path: Path) -> dict:
    """讀快取；任何不對勁（不存在、壞 JSON、版本不符、型別不對）＝回空 dict（整份重建）。逐筆再驗型別，壞的那筆當沒快取。"""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict) or doc.get("version") != ACTIVITY_CACHE_VERSION or not isinstance(doc.get("files"), dict):
        return {}
    good = {}
    for k, v in doc["files"].items():
        if (isinstance(v, dict) and isinstance(v.get("size"), int) and isinstance(v.get("mtime_ns"), int)
                and isinstance(v.get("cwds"), dict)
                and all(isinstance(c, str) and isinstance(d, dict)
                        and all(isinstance(day, str) and isinstance(n, int) and not isinstance(n, bool)
                                for day, n in d.items())
                        for c, d in v["cwds"].items())):
            good[k] = v
    return good


def scan_ai_activity(repo_index: list, root: Path = None, cache_path=None, now: datetime = None) -> dict:
    """掃 transcript 算每個 repo 的近 7/30 天活動量。全程唯讀（除了自己的快取檔）、fail-soft。
    root＝transcript 根（預設 ~/.claude/projects）；cache_path＝快取檔（預設 ACTIVITY_CACHE；傳 False＝不用快取、全量讀）；
    now＝基準時間（測試用）。"""
    now = now or datetime.now()
    root = TRANSCRIPT_ROOT if root is None else root
    if cache_path is None:
        cache_path = ACTIVITY_CACHE
    cutoffs = {w: (now - timedelta(days=w)).strftime("%Y-%m-%d") for w in ACTIVITY_WINDOWS}
    oldest = min(cutoffs.values())
    per: dict = {}
    unattributed = {w: {"msgs": 0, "sessions": set()} for w in ACTIVITY_WINDOWS}
    files_scanned = 0
    cache = _activity_cache_load(cache_path) if cache_path else {}
    fresh: dict = {}
    dirty = False
    reread = 0

    def bucket(store: dict, node_id, window):
        if node_id is None:
            return unattributed[window]
        return store.setdefault(node_id, {w: {"msgs": 0, "sessions": set()}
                                          for w in ACTIVITY_WINDOWS})[window]

    if root.is_dir():
        mtime_floor = (now - timedelta(days=max(ACTIVITY_WINDOWS))).timestamp()
        for f in sorted(root.glob("*/*.jsonl")):
            try:
                st = f.stat()                 # 先 stat 再讀：讀的途中被追加＝下輪 size/mtime 不同就會重讀，不會漏
            except OSError:
                continue
            if st.st_mtime < mtime_floor:
                continue                      # 30 天沒動的檔不可能含窗內訊息
            files_scanned += 1
            key = str(f)
            hit = cache.get(key)
            if hit is not None and hit["size"] == st.st_size and hit["mtime_ns"] == st.st_mtime_ns:
                cwds = hit["cwds"]
            else:
                try:
                    cwds = _activity_count_file(f)
                except OSError:
                    continue                  # 檔案被鎖/損壞＝跳過，不讓儀表板整個掛掉
                reread += 1
                dirty = True
            fresh[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "cwds": cwds}
            for cwd, days in cwds.items():
                node_id = _attribute(cwd, repo_index)
                for raw_day, n in days.items():
                    # 與 gate／guard 同一套時間戳紀律（R6-F1 自查時補上的第三處）：正則只保證形狀，
                    # 仍要擋非真實日曆日與未來日期——用**彙總當下**的 now 判（快取裡存的是原始形狀）
                    day = _valid_past_day(raw_day, now)
                    if day is None or day < oldest:
                        continue
                    for w, cut in cutoffs.items():
                        if day >= cut:
                            b = bucket(per, node_id, w)
                            b["msgs"] += n
                            b["sessions"].add(f.stem)
    if cache_path and (dirty or set(fresh) != set(cache)):
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            publish(cache_path, json.dumps({"version": ACTIVITY_CACHE_VERSION, "files": fresh},
                                           ensure_ascii=False, separators=(",", ":")))
        except OSError:
            pass                              # 快取寫不進去＝下次再全量讀，數字不受影響

    def freeze(d):
        return {str(w): {"msgs": v["msgs"], "sessions": len(v["sessions"])}
                for w, v in d.items()}

    return {
        "proxy": True,
        "note": "活動量 proxy（transcript 逐訊息 cwd 歸戶），非計費數字；"
                "Claude Code 不提供 per-project token 帳單",
        "windows": list(ACTIVITY_WINDOWS),
        "files_scanned": files_scanned,
        "files_reread": reread,
        "by_node": {k: freeze(v) for k, v in per.items()},
        "unattributed": freeze(unattributed),
    }


# ── G1②／G2／G3：Codex 審查軌跡與 guard 攔截統計（皆唯讀，缺資料就顯示無資料）──────
GUARD_LOG = Path.home() / ".claude" / "guard-log-v2.jsonl"
GATE_RECENT_LIMIT = 5          # 治理區塊每 repo 顯示幾筆最近 verdict


def _valid_past_day(ts, now: datetime):
    """時間戳共用驗證：回 'YYYY-MM-DD'，不合格回 None。

    三道檢查（gate 紀錄與 guard log 共用，避免修一邊漏一邊——R6-F1 的教訓）：
      ①必須是字串（數字型時戳不接受，避免 20260811 這種被當字串比大小）
      ②前 10 碼必須是**真實存在的日曆日**（擋 2026-13-01／2026-02-30／9999-99-99）
      ③不得晚於今天——未來日期在字串比較下大於任何 cutoff，會落進**每一個**時間窗，
        而「近 N 天」的語義是過去，一筆時鐘偏差或壞資料就能灌爆統計。
    """
    if not isinstance(ts, str):
        return None
    try:
        d = datetime.strptime(ts[:10], "%Y-%m-%d")
    except ValueError:
        return None
    if d.date() > now.date():
        return None
    return ts[:10]


def scan_gate_records(repo: Path) -> dict:
    """掃 <repo>/.codex-packets/records/*.json，取 Codex 審查軌跡。

    每份 JSON 結構＝{"record": {...}, "output": {...}}；只讀 record 的元資料，
    **不重算 verdict**（嫁接卡 G3 邊界）。目錄不存在或檔案損壞＝跳過，不拋例外。
    """
    out = {"total": 0, "recent": [], "by_verdict": {}, "windows": {}, "available": False}
    d = repo / ".codex-packets" / "records"
    if not d.is_dir():
        return out
    out["available"] = True
    now = datetime.now()
    cutoffs = {w: (now - timedelta(days=w)).strftime("%Y-%m-%d") for w in ACTIVITY_WINDOWS}
    rows = []
    for f in d.glob("*.json"):
        if f.name.endswith(".events.json"):
            continue
        try:
            doc = json.loads(f.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue                      # 讀不到或不是合法 JSON＝跳過，不讓儀表板掛掉
        # ⚠ 合法 JSON 不保證是物件：`[1,2]`／`"str"`／`5` 都會讓 .get() 拋 AttributeError。
        # 2026-08-11 流程 B F1 實證此路徑會炸，故先驗型別再取值（fail-soft 名實相符）。
        if not isinstance(doc, dict):
            continue
        rec = doc.get("record")
        if not isinstance(rec, dict):
            continue
        # 必要欄位驗證（2026-08-11 流程 B R3-F1）：不完整的 record 不得被當成一筆有效審查
        # 計進治理統計（實證：`{"record": {}}` 原本會變成一筆 verdict=UNKNOWN 的紀錄）。
        # **只擋統計真正依賴的兩個欄位**：
        #   TIMESTAMP → 決定排序與 7/30 天窗；VERDICT → 決定 by_verdict 與 APPROVE 率。
        # 其餘（REVIEW_ID/FLOW/RISK_TIER/FINDINGS_COUNT）純顯示用，缺了退化成 None/檔名即可；
        # 若一併強制會誤殺合法紀錄——例如 0 findings 的 record 省略 FINDINGS_COUNT。
        ts_raw, verdict_raw = rec.get("TIMESTAMP"), rec.get("VERDICT")
        # 時間戳三道檢查（型別／真實日曆日／非未來）＝與 guard log 共用同一支
        ts_day = _valid_past_day(ts_raw, now)
        if ts_day is None:
            continue
        if not (isinstance(verdict_raw, str) and verdict_raw.strip()):
            continue
        # ⚠ 這些值最後會進 innerHTML。顯示層有 esc()，但資料層也要限型別＝縱深防禦
        #   （2026-08-11 流程 B R2-F1：FINDINGS_COUNT 若是字串會原樣插進 HTML）。
        fc = rec.get("FINDINGS_COUNT")
        rows.append({
            "id": str(rec.get("REVIEW_ID") or f.stem)[:8],
            "ts": ts_raw[:19],
            "flow": str(rec.get("FLOW") or "")[:8] or None,
            "risk": str(rec.get("RISK_TIER") or "")[:16] or None,
            "verdict": verdict_raw.strip()[:32],
            "findings": fc if isinstance(fc, int) and not isinstance(fc, bool) else None,
        })
    rows.sort(key=lambda r: r["ts"], reverse=True)
    out["total"] = len(rows)
    out["recent"] = rows[:GATE_RECENT_LIMIT]
    for r in rows:
        out["by_verdict"][r["verdict"]] = out["by_verdict"].get(r["verdict"], 0) + 1
    for w, cut in cutoffs.items():
        out["windows"][str(w)] = sum(1 for r in rows if r["ts"][:10] >= cut)
    return out


def scan_guard_log() -> dict:
    """guard 攔截統計（近 30 天，依 decision 與 rule 分類）。缺檔＝標明無資料。"""
    out = {"available": False, "days": max(ACTIVITY_WINDOWS),
           "by_decision": {}, "by_rule": {}, "total": 0}
    if not GUARD_LOG.is_file():
        return out
    out["available"] = True
    now = datetime.now()
    cut = (now - timedelta(days=max(ACTIVITY_WINDOWS))).strftime("%Y-%m-%d")
    try:
        lines = GUARD_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        out["available"] = False
        return out
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):       # 同上：合法 JSON 但非物件，先擋掉再取值
            continue
        # 與 scan_gate_records 同一套時間戳紀律（R6-F1：先前只修了 gate 側、漏了這裡）：
        # ①必須是字串 ②必須是真實日曆日 ③未來日期一律排除（否則落進每一個窗）
        day = _valid_past_day(e.get("ts"), now)
        if day is None or day < cut:
            continue
        out["total"] += 1
        dec = str(e.get("decision") or "?")
        rule = str(e.get("rule") or "?").strip() or "?"
        out["by_decision"][dec] = out["by_decision"].get(dec, 0) + 1
        out["by_rule"][rule] = out["by_rule"].get(rule, 0) + 1
    return out


QUEUE_STATE_DIRS = ("backlog", "running", "review", "done", "cancelled")
QUEUE_MACHINES = ("mac", "windows", "cloud", "any")
BOOK_KINDS = ("執行檢討", "驗證審察", "健檢", "分析")
QUEUE_DIR = HQ_ROOT / "queue"
TARGETS_DIR = HQ_ROOT / "targets"
BOOKS_DIR = HQ_ROOT / "books"


def _safe_mtime_day(path: Path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    except OSError:
        return None


def _md_files(d: Path) -> list:
    """列目錄下的卡/書檔。**副檔名不分大小寫**——queue_gate._is_card_file 接受 .md/.MD，
    Mac（大小寫敏感）用 glob("*.md") 會漏掃 .MD，讓 active 超限被低估（流程 B R3-F2）。"""
    try:
        return [f for f in d.iterdir() if f.is_file() and f.suffix.lower() == ".md"]
    except OSError:
        return []


def _safe_mtime_num(path: Path) -> float:
    """排序鍵用：檔案在 glob 與 stat 之間被刪（TOCTOU）＝回 0，不讓整個掃描炸掉。"""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _parse_card_display(path: Path):
    """任務卡的**顯示用**輕量解析——不是可消費判定。判定唯一權威＝queue/queue_gate.py
    （README「A3 不准自己重新實作判定」同理適用於儀表板：這裡只讀欄位來畫畫面，
    絕不據此宣稱「可消費」）。讀不到＝回 None，缺欄位＝顯示 None，不拋例外。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    title = lines[0].lstrip("#").strip() if lines else path.stem
    approval = None
    if len(lines) >= 3:
        m = re.match(r"<!--\s*APPROVAL:\s*(.+?)\s*-->", lines[2].strip())
        if m:
            approval = m.group(1)[:60]
    meta, in_fence = {}, False
    for ln in lines:
        s = ln.strip()
        if not in_fence:
            if s == "```card-meta":
                in_fence = True
            continue
        if s.startswith("```"):
            break
        m = re.match(r"([A-Za-z_]+)\s*:\s*(.*)$", s)
        if m:
            meta.setdefault(m.group(1), m.group(2).strip()[:80])
    return {
        "file": path.name, "title": title[:120], "approval": approval,
        "machine": meta.get("machine"), "autonomy": meta.get("autonomy"),
        "budget": meta.get("budget"), "claim": meta.get("claim"),
        "type": meta.get("type"), "mtime": _safe_mtime_day(path),
    }


def _cards_in(d: Path, cap: int = 0) -> list:
    if not d.is_dir():
        return []
    files = sorted(_md_files(d), key=_safe_mtime_num, reverse=True)
    rows = [c for c in (_parse_card_display(f) for f in files) if c]
    return rows[:cap] if cap else rows


def scan_queue() -> dict:
    """掃 hq/queue/ 狀態機（唯讀）。halt 用 lexists（懸空 symlink 也算，與 queue_gate 同準）。"""
    out = {"available": False, "halt": False, "states": {}, "counts": {},
           "note": "顯示用解析；可消費與否以 queue_gate.py 判定為準"}
    if not QUEUE_DIR.is_dir():
        return out
    out["available"] = True
    import os as _os
    out["halt"] = _os.path.lexists(str(QUEUE_DIR / "HALT"))
    states = {
        "backlog": _cards_in(QUEUE_DIR / "backlog"),
        "ready": {m: _cards_in(QUEUE_DIR / "ready" / m) for m in QUEUE_MACHINES},
        "running": _cards_in(QUEUE_DIR / "running"),
        "review": _cards_in(QUEUE_DIR / "review"),
        "done": _cards_in(QUEUE_DIR / "done", cap=10),
        # cancelled＝撤案（從未核可、從未執行），與 done 分開數。合併會讓儀表板把
        # 「一步都沒跑」顯示成完成品——2026-08-30 的三張 W-*-light 就是這樣被誤讀的。
        "cancelled": _cards_in(QUEUE_DIR / "cancelled", cap=10),
    }
    out["states"] = states
    done_dir = QUEUE_DIR / "done"
    canc_dir = QUEUE_DIR / "cancelled"
    out["counts"] = {
        "backlog": len(states["backlog"]),
        "ready": sum(len(v) for v in states["ready"].values()),
        "running": len(states["running"]),
        "review": len(states["review"]),
        "done": len(_md_files(done_dir)) if done_dir.is_dir() else 0,
        "cancelled": len(_md_files(canc_dir)) if canc_dir.is_dir() else 0,
    }
    return out


def _load_check_approval():
    """載入權威判定器 targets/check_approval.py（importlib，不進 sys.path）。失敗回 None。"""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "hq_check_approval", str(TARGETS_DIR / "check_approval.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod if callable(getattr(mod, "classify", None)) else None
    except Exception:
        return None


def scan_targets() -> dict:
    """掃 hq/targets/ 各專案目標書的核可狀態。分類**委派權威判定器** check_approval.py
    （流程 B R3-F1：自己寫弱解析會把權威拒絕的 future/duplicate/malformed 顯示成已核可）。
    判定器載入失敗＝全部標 unknown＋authority=False，不退化成土法判定。"""
    out = {"available": False, "files": {}, "approved": 0, "total": 0, "authority": False,
           "note": "分類＝targets/check_approval.py 權威判定器（非另寫解析）"}
    if not TARGETS_DIR.is_dir():
        return out
    out["available"] = True
    ca = _load_check_approval()
    out["authority"] = ca is not None
    if ca is None:
        out["note"] = "⚠️ check_approval.py 載入失敗——核可狀態未知（不土法判定）"
    for f in sorted(_md_files(TARGETS_DIR)):
        if f.name.lower() == "readme.md":
            continue
        out["total"] += 1
        if ca is None:
            out["files"][f.stem] = {"stamp": None, "state": "unknown"}
            continue
        try:
            state, detail = ca.classify(f.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            state, detail = "unknown", "判定器丟例外"
        out["files"][f.stem] = {"stamp": str(detail)[:80], "state": state}
        out["approved"] += (state == "approved")
    return out


def scan_books() -> dict:
    """掃 hq/books/ 四種書＋迭代紀錄（唯讀；目錄缺＝標無資料）。"""
    out = {"available": False, "kinds": {}, "iteration_log": None}
    if not BOOKS_DIR.is_dir():
        return out
    out["available"] = True
    for kind in BOOK_KINDS:
        d = BOOKS_DIR / kind
        files = (sorted(_md_files(d), key=_safe_mtime_num, reverse=True)
                 if d.is_dir() else [])
        out["kinds"][kind] = {
            "count": len(files),
            "recent": [{"file": f.name, "mtime": _safe_mtime_day(f)} for f in files[:5]],
        }
    it = BOOKS_DIR / "迭代紀錄.md"
    if it.is_file():
        try:
            entries = [l.strip() for l in it.read_text(encoding="utf-8", errors="replace")
                       .splitlines() if l.strip().startswith("- ")]
            out["iteration_log"] = {"entries": len(entries),
                                    "last": entries[-1][:200] if entries else None}
        except OSError:
            pass
    return out


# ── v1.5：session 即時動態（UI 規格「hook 寫事件檔 → HQ 面板 session feed＋正在編輯即時閃黃」）──
# 來源＝event_hook.py 寫的 ~/.claude/hq-events.jsonl（只有形狀：時間／事件名／session／cwd／工具名；
# 沒有任何 tool_input、prompt、對話內容）。PreToolUse 由 allow_hook.py 順手記，所以「哪個專案有
# session 在動」不需要改 settings.json；「等你按允許」要 Notification 掛鉤（🔴，用戶親手貼）。
EVENTS_FILE = Path.home() / ".claude" / "hq-events.jsonl"
SESSION_LIVE_MIN = 10        # 最近 N 分鐘內有事件＝活動中（閃黃）
SESSION_SHOW_MIN = 120       # 超過 N 分鐘沒事件＝視為已結束，不列
SESSION_TAIL_LINES = 20000   # 只讀檔尾這麼多行（事件檔 2MB 輪替，實務上遠低於此）
_WAIT_NTYPES = {"permission_prompt": "等你按允許", "idle_prompt": "等你回話", "elicitation": "等你回答"}


def _hhmm(ts: float) -> str:
    try:
        return datetime.fromtimestamp(ts).strftime("%H:%M")
    except (OverflowError, OSError, ValueError):
        return "?"


def scan_sessions(repo_index: list, now: float = None, path: Path = None) -> dict:
    """讀事件檔 → 每個 session 的狀態（waiting／live／idle）＋按專案彙總。唯讀、fail-soft。"""
    path = path or EVENTS_FILE
    now = time.time() if now is None else now
    out = {"available": False, "live_min": SESSION_LIVE_MIN, "show_min": SESSION_SHOW_MIN,
           "sessions": [], "by_node": {}, "counts": {"live": 0, "waiting": 0, "idle": 0},
           "hooks_seen": {"PreToolUse": False, "Notification": False, "Stop": False},
           "note": "來源＝event_hook.py 事件檔（只記形狀，無內容）。PreToolUse 由 allow_hook 順手記；"
                   "Notification／Stop 要掛在 settings.json 才看得到「等你」狀態。"}
    if not path.is_file():
        return out
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-SESSION_TAIL_LINES:]
    except OSError:
        return out
    out["available"] = True
    cutoff = now - SESSION_SHOW_MIN * 60
    sess = {}
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        ts, sid, ev = e.get("ts"), e.get("sid"), e.get("ev")
        if not isinstance(ts, (int, float)) or not sid or not isinstance(ev, str):
            continue
        if ev in out["hooks_seen"]:
            out["hooks_seen"][ev] = True          # 「有沒有掛」以觀測到事件為準，不是猜
        if ts < cutoff or ts > now + 300:          # 未來 5 分鐘以上的時戳＝壞資料，略過
            continue
        s = sess.setdefault(sid, {"sid": str(sid), "first": ts, "last": ts, "n": 0, "cwd": "",
                                  "last_ev": "", "tool": "", "ntype": "", "msg": ""})
        s["n"] += 1
        s["first"] = min(s["first"], ts)
        if ts >= s["last"]:
            s["last"], s["last_ev"] = ts, ev
            s["cwd"] = str(e.get("cwd") or s["cwd"])
            if ev in ("PreToolUse", "PostToolUse"):
                s["tool"] = str(e.get("tool") or "")[:40]
            if ev == "Notification":
                s["ntype"], s["msg"] = str(e.get("ntype") or ""), str(e.get("msg") or "")[:160]
    rows = []
    for s in sess.values():
        ago = int((now - s["last"]) / 60)
        if s["last_ev"] == "Notification" and s["ntype"] in _WAIT_NTYPES:
            state, why = "waiting", _WAIT_NTYPES[s["ntype"]]
        elif s["last_ev"] in ("Stop", "SessionEnd"):
            state, why = "idle", "回合結束"
        elif ago < SESSION_LIVE_MIN:
            state, why = "live", ("正在用 " + s["tool"]) if s["tool"] else "活動中"
        else:
            state, why = "idle", "%d 分鐘沒動" % ago
        parts = [x for x in _norm_path(s["cwd"]).split("/") if x]
        rows.append({"sid": s["sid"][:8], "project": _attribute(s["cwd"], repo_index),
                     "where": "/".join(parts[-2:]) if parts else "?", "state": state, "why": why,
                     "ago_min": ago, "last": _hhmm(s["last"]), "since": _hhmm(s["first"]),
                     "tool": s["tool"], "events": s["n"], "msg": s["msg"] if state == "waiting" else ""})
    order = {"waiting": 0, "live": 1, "idle": 2}
    rows.sort(key=lambda r: (order[r["state"]], r["ago_min"]))
    for r in rows:
        out["counts"][r["state"]] += 1
        if r["project"]:
            b = out["by_node"].setdefault(r["project"], {"live": 0, "waiting": 0, "idle": 0, "ago_min": None})
            b[r["state"]] += 1
            b["ago_min"] = r["ago_min"] if b["ago_min"] is None else min(b["ago_min"], r["ago_min"])
    out["sessions"] = rows[:40]
    return out


def scan_permissions() -> dict:
    """~/.claude/settings.json 的 permissions 唯讀摘要（HQ 面板草圖需求：顯示 allow 權限設置）。
    只列規則字串前段，不讀任何秘密檔內容。讀不到＝標無資料。"""
    out = {"available": False, "allow": [], "deny": [], "allow_total": 0, "deny_total": 0}
    f = Path.home() / ".claude" / "settings.json"
    if not f.is_file():
        return out
    try:
        doc = json.loads(f.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return out
    perms = doc.get("permissions") if isinstance(doc, dict) else None
    if not isinstance(perms, dict):
        return out
    out["available"] = True
    for key in ("allow", "deny"):
        rules = perms.get(key)
        if isinstance(rules, list):
            strs = [str(r)[:60] for r in rules if isinstance(r, str)]
            out[key + "_total"] = len(strs)
            out[key] = strs[:12]
    return out


# ───────────── 🔔 收件匣：所有要用戶本人處理或裁決的事（2026-10-03 用戶指示）─────────────
# 用戶原話：「在hq的UI 所有需要我處理裁決的事情都放到那裡」。起因＝舊缺口①：09-18 stock-bot 改到凍結清單上的檔，
# runner 默默拒跑 5 天，警告只寫在 RUNNER-ALERT.md／alerts.jsonl，沒有人會去看。
# 兩種來源：①**自動偵測**（下面各 _inbox_* 函式；機器查得出來的不靠人記）②**手寫**（hq/inbox.md 的「## 待處理」節：
# AI session 遇到要用戶裁決的事就寫一條，處理完移到「## 已處理」）。全部唯讀、fail-soft——任何一段壞掉只少那一段，不讓整頁掛掉。
INBOX_FILE = HQ_ROOT / "inbox.md"
CLAUDE_HOME = Path.home() / ".claude"


def _runner_flags():
    """(路徑, 標題, 怎麼處理)；存在＝runner 停著或機械核可停著，要人處理。呼叫時才組（測試可換 CLAUDE_HOME／QUEUE_DIR）。"""
    return (
    (CLAUDE_HOME / ".queue-runner-stop.trust-pending", "執行器停住：「信任根檢查未完成」標記還在",
     "上一輪跑到一半被中斷。請你確認 ①工作組已停 ②hq/queue 的 ready 與 .approvals 沒被動過，再刪掉這個標記（AI 不得自刪）"),
    (CLAUDE_HOME / ".queue-runner-stop", "執行器停住：停止旗標存在",
     "看 hq/queue/.audit/RUNNER-ALERT.md 最後一則的原因，處理完刪掉旗標"),
    (QUEUE_DIR / "RUNNER-STOP", "執行器停住：佇列裡的 RUNNER-STOP 旗標存在",
     "看 hq/queue/.audit/RUNNER-ALERT.md 最後一則的原因，處理完刪掉旗標"),
    (CLAUDE_HOME / ".queue-runner-auto-suspended", "機械核可已熔斷暫停",
     "近 7 天有 2 張以上自動核可的卡失敗。看完失敗原因後照 hq/queue/README.md「機械核可」節的兩步恢復"),
    )
RUNNER_STALE_HOURS = 26          # 排程一天三輪；超過這麼久沒有成功的一輪＝停擺
INBOX_ALERT_DAYS = 3             # 最近幾天的一級告警才列
# 收件匣**不在資料層截斷**（Codex 流程 B r5-F3：review／backlog 各截 8 張又沒說還有多少，第 9 張就消失了；backlog 還是在
# 排除已自動核可之前就截）。要用戶處理的事一件都不能少；畫面上的總院面板只預覽前 5 件、附「還有 N 件」連到完整清單。
INBOX_WEEKLY_MAX_AGE_DAYS = 8
INBOX_CARD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")   # ＝ queue_gate.CARD_ID_RE（兩邊各一份，改一邊要同步）
INBOX_HEARTBEAT_STALE_HOURS = 26    # 週檢超過這麼舊就不搬它的「需你決定」（多半已過時），只提醒週報沒回來
INBOX_WEEKLY_ATTENTION_STATUSES = ("ok-attention", "no-change-attention")   # ＋blocked／refused＝publish.STATUSES_NEEDING_HUMAN
INBOX_ALERT_MAX_BYTES = 8 * 1024 * 1024   # 告警檔／機械核可紀錄只讀最後這麼多位元組（防巨檔）；被截到時會明列一條，不靜默


# 收件匣會進 data.json／hq.html（區網伺服器給手機看）⇒ 每個欄位寫入前遮蔽一次：網址裡的帳密、秘密形狀（Codex 2026-10-04 F3：
# 心跳、告警、手寫條目都可能夾帶；寫入端各自遮蔽之外，這裡是顯示端的第二層）。樣式與 weekly/publish.py 的 SECRET_PATTERN 同源（兩邊各一份）。
INBOX_SECRET_RE = re.compile(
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
INBOX_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@")


def _inbox_scrub(text) -> str:
    return INBOX_SECRET_RE.sub("［已遮蔽］", INBOX_URL_USERINFO_RE.sub(r"\1***@", str(text)))


def _inbox_clip(text, limit) -> str:
    """**先遮蔽完整字串、再截短**（Codex 流程 B r4-F1：先截短的話，截點落在密碼中間就認不出來）。收件匣的截短一律走這裡。"""
    return _inbox_scrub(text)[:limit]


INBOX_TITLE_MAX, INBOX_HOW_MAX, INBOX_SOURCE_MAX = 200, 600, 200


def _read_tail_lines(path: Path, max_bytes: int):
    """讀檔案的最後 max_bytes 位元組、切成行；回 (行, 是否被截)。**收件匣讀狀態檔一律走這裡**——只在檔案大到不合理時才截，
    而且一定把「被截」回報給呼叫端明列，不准在資料層先切固定行數再過濾（Fable 代審 r7-F3：alerts 先取最後 200 行，3 天內的罕見告警被擠掉）。"""
    size = path.stat().st_size
    with open(path, "rb") as fh:
        clipped = size > max_bytes
        if clipped:
            fh.seek(size - max_bytes)
        raw = fh.read()
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if clipped and lines:
        lines = lines[1:]                              # 第一行多半被從中間切開
    return lines, clipped


def _inbox_item(sev, title, how, source):
    """呼叫端傳**完整**字串（不要自己先切）；這裡統一先遮蔽再截短。"""
    return {"sev": sev, "title": _inbox_clip(title, INBOX_TITLE_MAX), "how": _inbox_clip(how, INBOX_HOW_MAX),
            "source": _inbox_clip(source, INBOX_SOURCE_MAX)}


def _inbox_manual(path: Path = None) -> list:
    """hq/inbox.md 的「## 待處理」節：每個 `- ` 開頭的條目一件。節不存在／檔不存在＝空。"""
    path = path or INBOX_FILE
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    m = re.search(r"(?ms)^##\s*待處理\s*$(.*?)(?=^##\s|\Z)", text)
    if not m:
        return []
    out = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("- "):
            continue
        body = line[2:].strip()
        if not body or body.startswith("（"):
            continue
        title, _, how = body.partition("——")
        out.append(_inbox_item("decide", title.strip(), how.strip(), "hq/inbox.md"))
    return out


def _runner_installed_here() -> bool:
    """這台有沒有裝 runner：有心跳或有信任根基準才算。沒有＝凍結清單對這台沒有意義（紅隊預審 2026-10-04：Windows 的工作樹是 CRLF，
    雜湊必不符，沒裝 runner 卻每天報「執行器會拒跑」＝假紅燈）。"""
    return (CLAUDE_HOME / ".queue-runner-last").is_file() or (CLAUDE_HOME / ".queue-runner-trust.json").is_file()


def _inbox_frozen(run=None) -> list:
    """凍結清單轉紅＝runner 每一輪都會拒跑（舊缺口①的原病）。跑 frozen.py verify（唯讀：只算雜湊）；只在裝了 runner 的機器跑。
    `-I`（隔離模式）：不把腳本所在目錄放進 import 路徑，queue/ 底下被放了同名模組也載不進來（同 runner 的 r4-F2 教訓）。"""
    script = QUEUE_DIR / "frozen.py"
    if not script.is_file() or not _runner_installed_here():
        return []
    try:
        r = (run or subprocess.run)([sys.executable, "-I", str(script), "verify"], cwd=str(HQ_ROOT),
                                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                                    env=dict(os.environ, PYTHONIOENCODING="utf-8"), timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        # 這台裝了 runner 卻判定不了＝不知道執行器會不會拒跑 ⇒ 算異常（Codex 2026-10-04 F5：原本是 info，健檢會把逾時當正常）
        return [_inbox_item("stop", f"凍結清單檢查跑不起來（{type(e).__name__}）⇒ 判定不了執行器會不會拒跑",
                            "手動跑 python3 queue/frozen.py verify 看原因", "hq/queue/frozen.py")]
    if r.returncode == 0:
        return []
    bad = []
    for ln in (r.stdout or "").splitlines():
        m = re.match(r"\s*🚨\s*(\S+)\s+(.*)$", ln)
        if m:
            reason = re.split(r"[：:]", m.group(2).strip(), maxsplit=1)[0]     # 只留原因，不帶長路徑
            bad.append(f"{_inbox_clip(m.group(1), 60)}（{_inbox_clip(reason, 30)}）")
    shown = "、".join(bad[:5]) + (f" 等 {len(bad)} 條" if len(bad) > 5 else "")
    return [_inbox_item(
        "stop", "凍結清單轉紅 ⇒ 執行器每一輪都會拒跑",
        "有專案改到凍結清單上的檔。處置＝人審 diff → python3 queue/build_manifest.py → commit → "
        "python3 ../claude-harness/tools/queue_runner.py pin --replace。紅的條目：" + (shown or "（看 python3 queue/frozen.py verify 的輸出）"),
        "hq/queue/frozen-manifest.tsv")]


def _sha256(path: Path):
    import hashlib
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _inbox_runner(now: datetime = None) -> list:
    """runner 這台機器才有的狀態：心跳、停止旗標、信任根基準、最近的一級告警。沒有心跳檔＝這台沒裝 runner ⇒ 只看旗標。"""
    now = now or datetime.now()
    out = []
    for path, title, how in _runner_flags():
        if os.path.lexists(str(path)):
            out.append(_inbox_item("stop", title, how, str(path).replace(str(Path.home()), "~")))
    hb = None
    hb_path = CLAUDE_HOME / ".queue-runner-last"
    if os.path.lexists(str(hb_path)):                  # 檔不存在＝這台沒裝 runner；存在卻讀不懂＝判定不了（Codex F5），不當成沒資料
        try:
            hb = json.loads(hb_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            hb = None
        if not isinstance(hb, dict):
            out.append(_inbox_item("stop", "執行器心跳檔讀不懂 ⇒ 判定不了它有沒有在跑",
                                   "跑 python3 ../claude-harness/tools/queue_runner.py status 看原因；心跳檔壞了通常是上一輪寫到一半被中斷",
                                   "~/.claude/.queue-runner-last"))
            hb = None
    last_ok = None
    if isinstance(hb, dict):
        try:
            last_ok = datetime.fromisoformat(str(hb.get("last_success_at") or "")).replace(tzinfo=None)
        except ValueError:
            last_ok = None
        if last_ok is None or (now - last_ok).total_seconds() > RUNNER_STALE_HOURS * 3600:
            ago = f"{int((now - last_ok).total_seconds() // 3600)} 小時" if last_ok else "從來沒有"
            out.append(_inbox_item("stop", f"執行器 {ago} 沒有成功跑完一輪（最近一次結果：{hb.get('outcome')}）",
                                   "看 hq/queue/.audit/RUNNER-ALERT.md 最後幾則，或跑 python3 ../claude-harness/tools/queue_runner.py status",
                                   "~/.claude/.queue-runner-last"))
    roots = None
    pin_path = CLAUDE_HOME / ".queue-runner-trust.json"
    if os.path.lexists(str(pin_path)):
        try:
            pin = json.loads(pin_path.read_text(encoding="utf-8"))
            roots = pin.get("roots") if isinstance(pin, dict) else None
        except (OSError, ValueError):
            roots = None
        if not isinstance(roots, dict) or not roots or not all(isinstance(v, str) for v in roots.values()):
            out.append(_inbox_item("stop", "信任根基準檔讀不懂 ⇒ 執行器會拒跑",
                                   "基準檔壞了或格式不對。你核對過 hq 信任根的內容後，在自己的終端機跑："
                                   "python3 ../claude-harness/tools/queue_runner.py pin --replace（舊基準會自動備份）",
                                   "~/.claude/.queue-runner-trust.json"))
            roots = None
    if isinstance(roots, dict) and roots:
        drift = sorted(rel for rel, want in roots.items() if _sha256(HQ_ROOT / rel) != want)
        if drift:
            out.append(_inbox_item("stop", "信任根與釘選基準不符 ⇒ 執行器會拒跑",
                                   "重凍之後的正常現象。你核對過這些檔的內容後，在自己的終端機跑："
                                   "python3 ../claude-harness/tools/queue_runner.py pin --replace。不符的檔：" + "、".join(drift[:6]),
                                   "~/.claude/.queue-runner-trust.json"))
    # 一級告警：**先按日期過濾、再依 kind 合併**，不在過濾前切固定行數（Fable 代審 r7-F3：原本先取最後 200 行，3 天內的罕見告警
    # 會被同一個吵的 kind 擠出視窗，而且沒有任何提示）。只在檔案大到不合理時讀最後一段，被截到就明列一條。
    try:
        lines, clipped = _read_tail_lines(QUEUE_DIR / ".audit" / "alerts.jsonl", INBOX_ALERT_MAX_BYTES)
    except OSError:
        lines, clipped = [], False
    if clipped:
        out.append(_inbox_item("info", f"告警檔超過 {INBOX_ALERT_MAX_BYTES // (1024 * 1024)} MB，收件匣只看了最後這一段",
                               "更早的告警可能沒列到；看 hq/queue/.audit/alerts.jsonl 全檔，處理完可以歸檔舊的告警",
                               "hq/queue/.audit/alerts.jsonl"))
    latest, counts = {}, {}
    for raw in lines:
        try:
            a = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(a, dict):
            continue                                   # 合法 JSON 但不是物件（紅隊預審 2026-10-04）：跳過這行，不吞整段
        try:
            at = datetime.fromisoformat(str(a.get("at"))).replace(tzinfo=None)
        except (ValueError, TypeError):
            continue
        if (now - at).days >= INBOX_ALERT_DAYS:
            continue
        kind = str(a.get("kind") or "?")
        counts[kind] = counts.get(kind, 0) + 1
        if kind not in latest or at >= latest[kind][0]:
            latest[kind] = (at, a)
    for kind, (at, a) in sorted(latest.items(), key=lambda kv: kv[1][0], reverse=True):
        # 之後已經有成功的一輪：系統恢復運作，但告警的事不一定處理完了（例：protected-path-written、budget 超標都發生在
        # 最後仍以 ok 收尾的那一輪——紅隊預審 2026-10-04 實測原版會把它們全濾掉）⇒ 降成「要你看一下」，不丟掉。
        recovered = bool(last_ok and at <= last_ok)
        times = f"，{INBOX_ALERT_DAYS} 天內 {counts[kind]} 次" if counts[kind] > 1 else ""
        out.append(_inbox_item("decide" if recovered else "stop",
                               f"執行器一級告警：{kind}（{at.strftime('%m-%d %H:%M')}{times}）" + ("——之後已恢復運作，請看一下" if recovered else ""),
                               str(a.get("message") or ""), "hq/queue/.audit/RUNNER-ALERT.md"))
    return out


def _latest_auto_approve_reasons() -> dict:
    """runner audit 裡每張卡最近一次機械核可的判定（留 pending 的原因）。讀不到＝空。
    不再只讀最後 3000 行（同 r7-F3 根因：固定行數視窗在過濾之前）；只在檔案大到不合理時讀最後一段，並在回傳裡標記 `__clipped__`。"""
    out = {}
    try:
        lines, clipped = _read_tail_lines(QUEUE_DIR / ".audit" / "runner.jsonl", INBOX_ALERT_MAX_BYTES)
    except OSError:
        return out
    if clipped:
        out["__clipped__"] = True
    for raw in lines:
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(e, dict):                   # 合法 JSON 但不是物件：跳過這行（Codex 2026-10-04 F7：原本整段佇列都消失）
            continue
        cid = e.get("card_id")
        if e.get("event") == "auto-approve" and isinstance(cid, str) and cid and cid != "__clipped__":
            out[cid] = e
    return out


def _inbox_queue(q: dict) -> list:
    """review/＝產出等你驗收合併；backlog 裡機械核可沒過、要你人工核可的卡（原因取最近一次機械核可判定）。"""
    out = []
    if not q.get("available"):
        return out
    for c in (q.get("states") or {}).get("review", []):
        cid = (c.get("file") or "?").replace(".md", "")
        out.append(_inbox_item("decide", f"卡 {cid} 跑完了，產出等你驗收合併",
                               f"看 runner/{cid} 分支的內容（只動了哪些檔），沒問題就合併並把卡移到 done/（可以叫 AI 代辦）",
                               f"hq/queue/review/{c.get('file')}"))
    try:
        reasons = _latest_auto_approve_reasons()
    except Exception as ex:                             # noqa: BLE001 — 理由讀不到也要照列 review／backlog 卡（Codex F7）
        reasons = {}
        out.append(_inbox_item("info", f"機械核可紀錄讀不到（{type(ex).__name__}）",
                               "下面 backlog 卡的「沒過的理由」會缺；看 hq/queue/.audit/runner.jsonl", "hq/queue/.audit/runner.jsonl"))
    if reasons.pop("__clipped__", False):
        out.append(_inbox_item("info", f"機械核可紀錄檔超過 {INBOX_ALERT_MAX_BYTES // (1024 * 1024)} MB，只看了最後這一段",
                               "較早的卡可能顯示「還沒有機械核可紀錄」；看 hq/queue/.audit/runner.jsonl 全檔", "hq/queue/.audit/runner.jsonl"))
    for c in (q.get("states") or {}).get("backlog", []):
        cid = (c.get("file") or "?").replace(".md", "")
        e = reasons.get(cid) or {}
        if e.get("status") == "auto":
            continue
        rs = e.get("reasons")
        why = "；".join(str(r) for r in (rs if isinstance(rs, list) else [])) or "還沒有機械核可紀錄"
        machine = c.get("machine") or "?"
        if not INBOX_CARD_ID_RE.match(cid):                    # 檔名不像卡號（例：含 $(…)）⇒ 不拼可直接貼上執行的指令
            out.append(_inbox_item("decide", "backlog 裡有一個檔名不像卡號的檔", "請人工檢查（不提供指令）",
                                   "hq/queue/backlog/"))
            continue
        if c.get("type") == "build" and c.get("autonomy") == "draft-only":
            how = (f"這是要人在場施工的建設卡：在 {machine} 那台開 session 說「接 {cid}」；"
                   f"或在那台終端機跑 python3 queue/queue_gate.py approve {cid} 交給執行器；不做就叫 AI 撤案。")
        else:
            how = f"要做就在 {machine} 那台的終端機跑 python3 queue/queue_gate.py approve {cid}；不做就叫 AI 撤案。"
        out.append(_inbox_item("decide", f"卡 {cid} 等你決定要不要做（機械核可沒過）",
                               how + f"機械核可沒過的理由：{why}", f"hq/queue/backlog/{c.get('file')}"))
    return out


def _inbox_sync(workspace: Path) -> list:
    """要你說「推」才能推的：claude-harness 的非 memory commit（red-lines #6：只有 memory/ 自動推）；memory 同步卡住。"""
    out = []
    harness = workspace / "claude-harness"
    ahead = run_git(harness, "rev-list", "--count", "@{u}..HEAD") if (harness / ".git").exists() else None
    if ahead and ahead.isdigit() and int(ahead) > 0:
        files = run_git(harness, "diff", "--name-only", "@{u}..HEAD")
        non_mem = [f for f in files.splitlines() if f and not f.startswith("memory/")] if files is not None else ["?"]
        if non_mem:
            out.append(_inbox_item("decide", f"claude-harness 有 {ahead} 筆 commit 沒推（含非 memory 的改動）",
                                   "push 要你說一聲（red-lines #6）。沒推之前 memory 每日同步也會被擋",
                                   "claude-harness"))
    try:
        hb = (CLAUDE_HOME / ".memory-sync-last").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        hb = ""
    if hb and " blocked" in hb.split("\n")[0]:
        out.append(_inbox_item("info", "memory 跨機同步卡住（沒推出去）", hb.split("\n")[0], "~/.claude/.memory-sync-last"))
    elif hb:
        try:
            age_h = (datetime.now() - datetime.fromisoformat(hb.split()[0]).replace(tzinfo=None)).total_seconds() / 3600
        except (ValueError, IndexError):
            age_h = None
        if age_h is None or age_h > INBOX_HEARTBEAT_STALE_HOURS:
            out.append(_inbox_item("info", f"memory 跨機同步超過 {INBOX_HEARTBEAT_STALE_HOURS} 小時沒有新的心跳",
                                   "秘密命中、暫存區異常或 push 失敗時腳本不寫心跳；手動跑 python3 claude-harness/tools/memory_sync.py 看原因",
                                   "~/.claude/.memory-sync-last"))
    try:
        wp = (CLAUDE_HOME / ".weekly-publish-last").read_text(encoding="utf-8", errors="replace").strip().split("\n")[0]
    except OSError:
        wp = ""
    # 心跳格式＝「<時間> <狀態> <原因>」；狀態取第二欄**精確比對**（不用子字串）。要人處理的狀態＝weekly/publish.py 的
    # STATUSES_NEEDING_HUMAN（test_scan 會核對兩邊一致）。*-attention＝推出去了、但這台的本機收尾停下了（Fable 代審 r7-F1：
    # 原本只認 blocked／refused，收尾停下時心跳寫 ok，收件匣看不到、要等有人 pull 被 git 擋下才知道）。
    wp_status = (wp.split() + ["", ""])[1] if wp else ""
    if wp_status in ("blocked", "refused"):
        out.append(_inbox_item("decide", "週報自動推送卡住（這台的週報沒推出去）", wp, "~/.claude/.weekly-publish-last"))
    elif wp_status in INBOX_WEEKLY_ATTENTION_STATUSES:
        out.append(_inbox_item("decide", "週報推出去了，但這台的本機收尾停下了，要人處理（之後 pull 會被擋）", wp,
                               "~/.claude/.weekly-publish-last"))
    return out


def _inbox_books() -> list:
    """健檢書（健檢-YYYY-MM-DD.md，未歸檔＝還沒處置）＋最新一本週檢的「需你決定」節。"""
    out = []
    hd = BOOKS_DIR / "健檢"
    for f in sorted(hd.glob("健檢-*.md")) if hd.is_dir() else []:
        out.append(_inbox_item("info", f"健檢書 {f.stem} 還沒處置", "逐條處置後移入 books/archive/（README 規則 4）",
                               f"hq/books/健檢/{f.name}"))
    ad = BOOKS_DIR / "分析"
    weeklies = sorted(ad.glob("週檢-*.md")) if ad.is_dir() else []
    age = None
    if weeklies:
        try:
            age = (datetime.now().date() - datetime.strptime(weeklies[-1].stem.replace("週檢-", ""), "%Y-%m-%d").date()).days
        except ValueError:
            age = None
    if weeklies and (age is None or age > INBOX_WEEKLY_MAX_AGE_DAYS):
        out.append(_inbox_item("info", f"這台看得到的最新週檢是 {weeklies[-1].stem}（{age if age is not None else '?'} 天前）",
                               "週檢在 24/7 主機每週日跑；週報自動推送上線前，這台看不到新的週報（舊缺口②）。它的「需你決定」已過時，不搬進來",
                               f"hq/books/分析/{weeklies[-1].name}"))
        weeklies = []
    if weeklies:
        try:
            text = weeklies[-1].read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        m = re.search(r"(?ms)^##\s*[^\n]*需你決定[^\n]*$(.*?)(?=^##\s|\Z)", text)
        for line in (m.group(1).splitlines() if m else []):
            line = line.strip()
            # 舊週報的「需你決定」固定附兩行說明文字（不是決定）；12-01 起 weekly.py 不再寫，舊報告在這裡濾掉
            if "見上方清單" in line or line.startswith("- 沒有「要你核可的卡」") or line in ("- 無", "- 無。"):
                continue
            if line.startswith("- ") and len(line) > 3:
                out.append(_inbox_item("decide", line[2:].strip(), "出自最新一本週檢",
                                       f"hq/books/分析/{weeklies[-1].name}"))
    return out


INBOX_SEV_ORDER = {"stop": 0, "decide": 1, "info": 2}


def scan_inbox(workspace: Path, queue: dict, sessions: dict, now: datetime = None) -> dict:
    """彙整收件匣。每一段各自 fail-soft（例外只記一條「這段讀不到」，不讓整份消失）。"""
    items, broken = [], []
    for name, fn in (("手寫", _inbox_manual), ("凍結清單", _inbox_frozen), ("執行器", lambda: _inbox_runner(now)),
                     ("佇列", lambda: _inbox_queue(queue)), ("推送與同步", lambda: _inbox_sync(workspace)),
                     ("書", _inbox_books)):
        try:
            items += fn()
        except Exception as e:                  # noqa: BLE001 — 收件匣是報告性質，一段壞掉不能讓整頁掛
            broken.append(f"{name}：{type(e).__name__}")
    waiting = ((sessions or {}).get("counts") or {}).get("waiting", 0)
    if waiting:
        items.append(_inbox_item("decide", f"{waiting} 個 session 在等你（按允許或回話）", "看下面「Session 動態」是哪幾個", "hq-events"))
    if broken:
        items.append(_inbox_item("info", "收件匣有幾段讀不到：" + "、".join(broken), "跑 python3 dashboard/scan.py 看錯誤", "dashboard/scan.py"))
    items.sort(key=lambda x: INBOX_SEV_ORDER.get(x["sev"], 9))
    counts = {k: sum(1 for i in items if i["sev"] == k) for k in INBOX_SEV_ORDER}
    # 2026-12-01 用戶：「我只有要看做不出決定的那些」⇒ 收件匣（🔔）只放 stop＋decide；
    # info（未處置的書、心跳舊了、某段讀不到…）是各院自己的事，改放 routed，不算進 total、不擺在用戶面前。
    mine = [i for i in items if i["sev"] in ("stop", "decide")]
    routed = [i for i in items if i["sev"] not in ("stop", "decide")]
    return {"items": mine, "routed": routed, "counts": counts, "total": len(mine)}


def governance_summary(nodes: list, guard: dict) -> dict:
    """G3 治理彙總：跨 repo 的 verdict 分布，以及『雙 APPROVE vs 知情收案』比例。

    ⚠ 誠實標註：APPROVE 率算的是 **gate 呼叫層級**（每次 review record 一票），
    不是「任務層級的雙 APPROVE」——一個任務常跨多輪，末輪 APPROVE 才算過。
    故本欄只回答「送審的輪次裡有多少比例當場過」，不等於專案品質分數。
    """
    agg: dict = {}
    for n in nodes:
        for v, c in (n.get("gate") or {}).get("by_verdict", {}).items():
            agg[v] = agg.get(v, 0) + c
    total = sum(agg.values())
    approve = agg.get("APPROVE", 0)
    return {
        "by_verdict": agg,
        "total_reviews": total,
        "approve_rounds": approve,
        "approve_rate": round(approve / total, 3) if total else None,
        "note": "比例＝gate 輪次層級（每筆 record 一票），非任務層級的雙 APPROVE；"
                "一個任務常跨多輪，末輪過才算收案",
        "guard": guard,
    }


# ───────────── v5 HQ 群島：data["islands"]（規格 docs/UI改版規格_HQ群島_2026-12-01.md §3.3）─────────────
# 六座島的燈號／標題／數字／清單、環橋上的貨箱數（flow）、排程工作者。全部解析自既有掃描結果與來源檔，
# 不另立真相源；**資料缺＝grey，不得編造**。即時小人不在這裡（那是 live.py／GET /api/live）。
ISLANDS_FILE = HERE / "islands.json"
HQ_RUNS_DIR = Path.home() / ".hq" / "runs"           # 維運組的工作者包裝腳本寫 <worker-id>.json：{"id","last_start","last_end","rc"}
ISLAND_ITEMS_MAX = 12                                 # 每座島的清單上限（規劃院看板便利貼上限 12）
FLOW_DONE_DAYS = 7                                    # verify>health＝近 N 天 done
FLOW_ANALYSIS_DAYS = 14                               # analysis>plan＝近 N 天分析書
HEALTH_BOOK_FRESH_DAYS = 2                            # 健檢書 N 天內＝新鮮異常（紅）；更舊還沒處置＝黃
WORKER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DATE_IN_NAME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
_LIGHT_EMOJI = ("🔴", "🟡", "🟢", "⏸️", "⚪")


def _load_island_defs(path: Path = None) -> dict:
    try:
        d = json.loads((path or ISLANDS_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _book_day(f: Path):
    """書的日期：檔名裡的 YYYY-MM-DD（真實日曆日）優先，否則檔案修改日。回 date 或 None。"""
    m = _DATE_IN_NAME_RE.search(f.stem)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d").date()
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(f.stat().st_mtime).date()
    except OSError:
        return None


def _health_book_issues(f: Path):
    """健檢書「## 異常清單」節的條目數；沒有這節（例：健檢長的報告格式不同）回 None＝不知道，不猜 0。"""
    try:
        text = f.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r"(?ms)^##\s*異常清單\s*$(.*?)(?=^##\s|\Z)", text)
    if not m:
        return None
    return sum(1 for ln in m.group(1).splitlines() if ln.strip().startswith("- "))


def _read_run(worker_id: str, runs_dir: Path):
    """~/.hq/runs/<worker-id>.json → {"last_start","last_end","rc"}；缺檔／壞檔＝None。只收規定的欄位與型別。"""
    if not WORKER_ID_RE.match(worker_id or ""):
        return None
    try:
        doc = json.loads((runs_dir / f"{worker_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict):
        return None
    rc = doc.get("rc")
    return {"last_start": str(doc["last_start"])[:40] if isinstance(doc.get("last_start"), (str, int, float)) else None,
            "last_end": str(doc["last_end"])[:40] if isinstance(doc.get("last_end"), (str, int, float)) else None,
            "rc": rc if isinstance(rc, int) and not isinstance(rc, bool) else None}


def _parse_when(v):
    """run 檔的時間：ISO 字串或 epoch 秒 → naive 本機 datetime；看不懂回 None。"""
    if v is None:
        return None
    try:
        return datetime.fromtimestamp(float(v))
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    try:
        d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.astimezone().replace(tzinfo=None) if d.tzinfo else d


def _schtasks_state(task: str, run=None):
    """Windows Task Scheduler 的真狀態：'on'（存在且啟用）／'off'（停用或沒裝）；查不了回 None。
    用 /XML 讀 <Settings> 的 <Enabled>（不吃系統語系；CSV 的「Ready／就緒」會隨語系變）。"""
    if sys.platform != "win32" or not WORKER_ID_RE.match(task or ""):
        return None
    try:
        r = (run or subprocess.run)(["schtasks", "/Query", "/TN", task, "/XML"],
                                    capture_output=True, timeout=10, **NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return "off"                                   # 沒裝這個排程＝這台不會跑它
    raw = r.stdout or b""
    text = raw.decode("utf-16", errors="replace") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") \
        else raw.decode("utf-8", errors="replace")
    settings = re.search(r"(?s)<Settings>(.*?)</Settings>", text)
    if settings and re.search(r"<Enabled>\s*false\s*</Enabled>", settings.group(1), re.I):
        return "off"
    return "on"


def _worker_period_hours(schedule: str):
    s = str(schedule or "")
    if "每日" in s or "每天" in s:
        return 26
    if "週" in s or "每周" in s:
        return 8 * 24
    return None


def scan_workers(defs: dict, now: datetime = None, runs_dir: Path = None, run=None, tasks_dir: Path = None) -> list:
    """islands.json 的 workers ＋ state ＋ last_run。

    state 判定（有證據才說 on／off，沒證據就說 unknown——不得編造）：
      planned       islands.json 標 kind=planned（例：Windows 執行器 A7-001 未上線）
      on            task-scheduler：schtasks 查得到且啟用；claude-app：最近一次執行在它的週期內（每日 26h／每週 8 天）
      off           task-scheduler：停用或這台沒裝；claude-app：有執行紀錄但已超過週期
      unknown       查不到任何證據（非 Windows 看不到 Task Scheduler；claude-app 從沒寫過 ~/.hq/runs）
      scheduled     claude-app：~/.claude/scheduled-tasks/<id>/SKILL.md 在、但還沒有執行紀錄
    last_run＝~/.hq/runs/<worker-id>.json（{"last_start","last_end","rc"}），缺檔＝null。"""
    now = now or datetime.now()
    runs_dir = runs_dir or HQ_RUNS_DIR
    out = []
    for w in defs.get("workers") or []:
        if not isinstance(w, dict):
            continue
        wid = str(w.get("id") or "")
        row = dict(w)
        last = _read_run(wid, runs_dir)
        row["last_run"] = last
        kind = w.get("kind")
        if kind == "planned":
            row["state"], row["state_why"] = "planned", "尚未上線"
        elif kind == "task-scheduler":
            st = _schtasks_state(wid, run)
            if st is None:
                row["state"], row["state_why"] = "unknown", "這台查不了 Task Scheduler"
            else:
                row["state"] = st
                row["state_why"] = "Task Scheduler 已啟用" if st == "on" else "Task Scheduler 停用或這台沒裝"
        else:
            when = _parse_when((last or {}).get("last_end") or (last or {}).get("last_start"))
            period = _worker_period_hours(w.get("schedule"))
            # Claude App 排程的正本在 ~/.claude/scheduled-tasks/<id>/SKILL.md：檔在＝已排程（只在正式跑時看本機；
            # 測試注入 runs_dir 而沒給 tasks_dir＝不看，結果才不會隨機器而變）
            tdir = tasks_dir if tasks_dir is not None else (Path.home() / ".claude" / "scheduled-tasks" if runs_dir is None else None)
            registered = bool(tdir is not None and (Path(tdir) / wid / "SKILL.md").is_file())
            if when is None and registered:
                row["state"], row["state_why"] = "scheduled", "已在 Claude App 排程，還沒跑過"
            elif when is None:
                row["state"], row["state_why"] = "unknown", "沒有執行紀錄（~/.hq/runs）"
            elif period is None or (now - when).total_seconds() <= period * 3600:
                row["state"], row["state_why"] = "on", "週期內有執行紀錄"
            else:
                row["state"], row["state_why"] = "off", f"超過 {period} 小時沒有執行紀錄"
        out.append(row)
    return out


def _card_items(cards, label: str, cap: int) -> list:
    rows = []
    for c in cards or []:
        if not isinstance(c, dict):
            continue
        sub = "｜".join(x for x in (label, c.get("file"), c.get("type"), c.get("machine")) if x)
        rows.append({"title": str(c.get("title") or c.get("file") or "?")[:120], "sub": sub[:120]})
        if len(rows) >= cap:
            break
    return rows


def _runner_heartbeat_text():
    """這台 runner 的心跳摘要；沒裝回 None。"""
    p = CLAUDE_HOME / ".queue-runner-last"
    if not os.path.lexists(str(p)):
        return None
    try:
        hb = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "心跳檔讀不懂"
    if not isinstance(hb, dict):
        return "心跳檔讀不懂"
    when = _parse_when(hb.get("last_success_at"))
    return (f"最近成功 {when.strftime('%m-%d %H:%M')}" if when else "從沒成功過") + f"（{str(hb.get('outcome'))[:20]}）"


def scan_grants(claude_dir: Path = None, now: datetime = None) -> dict:
    """授權單模式（claude-harness R19，2026-12-01）給總部島卡看：模式開關、開著的單、最近放行／推送。
    來源＝~/.claude/grant-mode.on、~/.claude/grants/G-*.json、~/.claude/grants/log.jsonl（只讀尾 64KB）。
    ⚠️ log 裡有指令摘要，這裡**不輸出**——只給事件種類、單號、工具名、類別、時間（跟 live.py 同一個隱私原則）。"""
    cd = Path(claude_dir) if claude_dir else CLAUDE_HOME
    gd = cd / "grants"
    now = now or datetime.now()
    out = {"available": gd.is_dir() or (cd / "grant-mode.on").is_file(), "mode_on": (cd / "grant-mode.on").is_file(),
           "active": [], "recent": [], "pushes": []}
    for f in sorted(gd.glob("G-*.json")) if gd.is_dir() else []:
        # 一張壞檔只跳過那一張（審查 12-01：合法 JSON 但不是物件、paths 是數字…原本會讓整個授權單區塊消失）
        try:
            g = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(g, dict) or g.get("closed_at"):
                continue
            exp = datetime.fromisoformat(str(g.get("expires_at")))
            exp_local = exp.astimezone().replace(tzinfo=None) if exp.tzinfo else exp
            if exp_local <= now:
                continue
            as_list = lambda v: [v] if isinstance(v, str) else (list(v) if isinstance(v, (list, tuple)) else [])  # noqa: E731
            paths = [str(p)[:120] for p in as_list(g.get("paths")) if isinstance(p, str) and p.strip()][:6]
            if not paths:
                continue                       # 沒有有效範圍的單＝壞單，不列（列成「範圍空白」會誤導）
            out["active"].append({"id": str(g.get("id") or "")[:40], "goal": _inbox_clip(g.get("goal") or "", 120),
                                  "paths": paths,
                                  "categories": [str(c)[:20] for c in as_list(g.get("categories"))][:6],
                                  "expires_at": exp_local.strftime("%Y-%m-%d %H:%M")})
        except Exception:                       # noqa: BLE001 — 預設拒絕：任何例外都只跳過這一張（審查：OverflowError、RecursionError）
            continue
    try:
        with open(gd / "log.jsonl", "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            tail = fh.read().decode("utf-8", errors="replace").splitlines()[1 if size > 65536 else 0:]
    except OSError:
        tail = []
    for line in tail:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        row = {"at": str(e.get("at", ""))[:19], "event": str(e.get("event", ""))[:20],
               "grant": str(e.get("grant", ""))[:40], "tool": str(e.get("tool", ""))[:40],
               "category": str(e.get("category") or "")[:20]}
        if row["event"] == "push":
            row.update({"repo": str(e.get("repo", ""))[:60], "branch": str(e.get("branch", ""))[:60],
                        "ok": bool(e.get("ok")), "reviewer": _inbox_clip(e.get("reviewer", ""), 80)})
            out["pushes"].append(row)
        else:
            out["recent"].append(row)
    out["recent"] = out["recent"][-12:]
    out["pushes"] = out["pushes"][-6:]
    return out


def scan_islands(data: dict, now: datetime = None, runs_dir: Path = None, run=None) -> dict:
    """產 data["islands"]（規格 §3.3）：defs＝islands.json 原樣、六座島的 status、flow 五個數字、workers。

    燈號規則（資料缺＝grey，不得編造；每座島各自 fail-soft）：
      hq        收件匣讀不到＝grey；有「系統停擺」(stop)＝red；還有任何待處理＝yellow；收件匣空＝green
      plan      佇列與目標書都讀不到＝grey；目標書判定器載入失敗或有目標書沒核可＝yellow；其餘 green
                （backlog 有卡是常態，不因此變色——那是等你核可的提案，數字照列）
      exec      佇列讀不到＝grey；HALT 旗標或收件匣有執行器／凍結清單的 stop＝red；
                這台沒裝執行器（Windows 執行器未上線 A7-001）或 running 卡超過 1 天沒動＝yellow；其餘 green
      verify    佇列與書都讀不到＝grey；有 review 卡等超過 7 天＝red；有 review 卡＝yellow；沒有＝green
      health    書讀不到＝grey；未歸檔的健檢書 2 天內＝red、更舊＝yellow；每日健檢最近一次 rc 不是 0／2＝red；
                沒有未處置的書但也沒有「26 小時內跑過」的執行紀錄＝grey（正常＝零產出，看不到有沒有跑就不說綠）；
                其餘 green
      analysis  書讀不到或分析書一本都沒有＝grey；最近週檢在 8 天內＝green；更舊或沒有週檢＝yellow
    flow（環橋貨箱數，資料讀不到＝0）：plan>exec＝ready 數、exec>verify＝review 數、verify>health＝近 7 天 done 數、
      health>analysis＝未歸檔健檢書數、analysis>plan＝近 14 天分析書數。"""
    now = now or datetime.now()
    today = now.date()
    defs = _load_island_defs()
    q = data.get("queue") if isinstance(data.get("queue"), dict) else {}
    t = data.get("targets") if isinstance(data.get("targets"), dict) else {}
    b = data.get("books") if isinstance(data.get("books"), dict) else {}
    gov = data.get("governance") if isinstance(data.get("governance"), dict) else {}
    inbox = data.get("inbox") if isinstance(data.get("inbox"), dict) else None
    q_ok, t_ok, b_ok = bool(q.get("available")), bool(t.get("available")), bool(b.get("available"))
    qc = q.get("counts") or {}
    qs = q.get("states") or {}
    status, broken = {}, []

    def grey(headline):
        return {"light": "grey", "headline": headline, "stats": [], "items": []}

    def fail(iid, e):
        status[iid] = grey(f"讀取失敗（{type(e).__name__}）")
        broken.append(iid)

    # 書：未歸檔的健檢書（books/健檢/ 底下的 .md）與分析書（books/分析/）
    health_books = sorted((f for f in _md_files(BOOKS_DIR / "健檢") if f.name.lower() != "readme.md"),
                          key=lambda f: (_book_day(f) or datetime.min.date(), f.name), reverse=True) if b_ok else []
    analysis_books = sorted(_md_files(BOOKS_DIR / "分析"),
                            key=lambda f: (_book_day(f) or datetime.min.date(), f.name), reverse=True) if b_ok else []

    # ── hq ──
    try:
        if inbox is None:
            status["hq"] = grey("收件匣讀不到")
        else:
            ic = inbox.get("counts") or {}
            total = int(inbox.get("total") or 0)
            light = "red" if ic.get("stop") else "yellow" if total else "green"
            lights = {}
            nodes = [n for n in data.get("nodes") or [] if isinstance(n, dict) and n.get("portfolio")]
            for n in nodes:
                cell = str((n.get("portfolio") or {}).get("light") or "")
                hit = next((e for e in _LIGHT_EMOJI if e in cell), "?")
                lights[hit] = lights.get(hit, 0) + 1
            sev_label = {"stop": "⛔ 停擺", "decide": "🟡 要你決定", "info": "ℹ️ 提醒"}
            guard = gov.get("guard") or {}
            status["hq"] = {
                "light": light,
                "headline": f"🔔 {total} 件要你處理" if total else "收件匣是空的",
                "stats": [["收件匣", str(total)], ["系統停擺", str(ic.get("stop", 0))], ["要你決定", str(ic.get("decide", 0))],
                          ["專案", str(len(nodes))],
                          ["燈號", "／".join(f"{e} {lights[e]}" for e in _LIGHT_EMOJI + ("?",) if e in lights) or "—"],
                          ["guard 攔截（30 天）", str(guard.get("total", 0)) if guard.get("available") else "無 log"]],
                "items": [{"title": str(i.get("title") or "")[:120],
                           "sub": f"{sev_label.get(i.get('sev'), i.get('sev'))}｜{i.get('source') or ''}"[:120]}
                          for i in (inbox.get("items") or [])[:ISLAND_ITEMS_MAX] if isinstance(i, dict)],
            }
    except Exception as e:                              # noqa: BLE001 — 一座島壞掉不拖垮整片
        fail("hq", e)

    # ── plan ──
    try:
        if not q_ok and not t_ok:
            status["plan"] = grey("佇列與目標書都讀不到")
        else:
            approved, ttotal = int(t.get("approved") or 0), int(t.get("total") or 0)
            pending_t = [(k, v.get("state")) for k, v in (t.get("files") or {}).items()
                         if isinstance(v, dict) and v.get("state") != "approved"]
            light = "yellow" if (t_ok and (not t.get("authority") or pending_t)) else "green"
            backlog = qs.get("backlog") or []
            items = [{"title": f"目標書 {k} 未核可", "sub": f"狀態：{s}"} for k, s in pending_t][:ISLAND_ITEMS_MAX]
            items += _card_items(backlog, "backlog", ISLAND_ITEMS_MAX - len(items))
            status["plan"] = {
                "light": light,
                "headline": (f"目標書 {approved}/{ttotal} 已核可" if t_ok else "目標書讀不到")
                            + (f"｜backlog {qc.get('backlog', 0)} 張等你核可" if q_ok else ""),
                "stats": [["目標書核可", f"{approved}/{ttotal}" if t_ok else "—"],
                          ["backlog", str(qc.get("backlog", 0)) if q_ok else "—"],
                          ["撤案", str(qc.get("cancelled", 0)) if q_ok else "—"]],
                "items": items,
            }
    except Exception as e:                              # noqa: BLE001
        fail("plan", e)

    # ── exec ──
    try:
        if not q_ok:
            status["exec"] = grey("佇列讀不到")
        else:
            runner_here = _runner_installed_here()
            hb = _runner_heartbeat_text() if runner_here else None
            stops = [i for i in ((inbox or {}).get("items") or []) if isinstance(i, dict) and i.get("sev") == "stop"
                     and re.search(r"queue-runner|RUNNER|frozen", str(i.get("source") or ""))]
            stale = [c for c in qs.get("running") or [] if isinstance(c, dict) and c.get("mtime")
                     and (today - datetime.strptime(c["mtime"], "%Y-%m-%d").date()).days > HEALTH_STALE_RUNNING_DAYS]
            win_runner = "未上線（A7-001）"
            if sys.platform == "win32" and runner_here:
                win_runner = hb or "已安裝"
            mac_runner = (hb or "已安裝") if (sys.platform == "darwin" and runner_here) else \
                ("這台沒裝" if sys.platform == "darwin" else "這台看不到（心跳在 Mac）")
            if q.get("halt") or stops:
                light = "red"
            elif not runner_here or stale:
                light = "yellow"
            else:
                light = "green"
            ready_cards = [c for m in QUEUE_MACHINES for c in ((qs.get("ready") or {}).get(m) or [])]
            if q.get("halt"):
                head = "⛔ HALT：佇列已停"
            elif stops:
                head = f"⛔ 執行器停擺：{stops[0].get('title')}"[:80]
            elif sys.platform == "win32" and not runner_here:
                head = f"Windows 執行器未上線（A7-001）｜ready {qc.get('ready', 0)}、running {qc.get('running', 0)}"
            else:
                head = f"ready {qc.get('ready', 0)}、running {qc.get('running', 0)}"
            status["exec"] = {
                "light": light, "headline": head,
                "stats": [["ready", str(qc.get("ready", 0))], ["running", str(qc.get("running", 0))],
                          ["Windows 執行器", win_runner], ["Mac 執行器", mac_runner]],
                "items": _card_items(qs.get("running"), "running", ISLAND_ITEMS_MAX)
                         + _card_items(ready_cards, "ready", ISLAND_ITEMS_MAX),
            }
            status["exec"]["items"] = status["exec"]["items"][:ISLAND_ITEMS_MAX]
    except Exception as e:                              # noqa: BLE001
        fail("exec", e)

    # ── verify ──
    try:
        if not q_ok and not b_ok:
            status["verify"] = grey("佇列與書都讀不到")
        else:
            review = [c for c in qs.get("review") or [] if isinstance(c, dict)]
            old = [c for c in review if c.get("mtime")
                   and (today - datetime.strptime(c["mtime"], "%Y-%m-%d").date()).days > HEALTH_REVIEW_WAIT_DAYS]
            light = "red" if old else "yellow" if review else "green"
            vk = ((b.get("kinds") or {}).get("驗證審察") or {})
            rate = gov.get("approve_rate")
            items = _card_items(review, "待驗收", ISLAND_ITEMS_MAX)
            items += [{"title": f"審察書 {r.get('file')}", "sub": str(r.get("mtime") or "")}
                      for r in (vk.get("recent") or [])][:max(0, ISLAND_ITEMS_MAX - len(items))]
            status["verify"] = {
                "light": light,
                "headline": (f"待驗收 {len(review)} 張" + (f"（{len(old)} 張超過 {HEALTH_REVIEW_WAIT_DAYS} 天）" if old else ""))
                            if review else "沒有待驗收的卡",
                "stats": [["待驗收", str(len(review)) if q_ok else "—"], ["驗證審察書", str(vk.get("count", 0)) if b_ok else "—"],
                          ["gate 紀錄", str(gov.get("total_reviews", 0))],
                          ["輪次 APPROVE 率", f"{round(rate * 100)}%" if isinstance(rate, (int, float)) else "—"]],
                "items": items,
            }
    except Exception as e:                              # noqa: BLE001
        fail("verify", e)

    # ── health ──
    workers = []
    try:
        workers = scan_workers(defs, now, runs_dir, run)
    except Exception:                                   # noqa: BLE001
        broken.append("workers")
    try:
        if not b_ok:
            status["health"] = grey("books/ 讀不到")
        else:
            hc = next((w for w in workers if w.get("id") == "HQ-daily-healthcheck"), {})
            lr = hc.get("last_run") or {}
            lr_when = _parse_when(lr.get("last_end") or lr.get("last_start"))
            ran_recent = lr_when is not None and (now - lr_when).total_seconds() <= 26 * 3600
            lr_text = (f"{lr_when.strftime('%m-%d %H:%M')} rc={lr.get('rc')}" if lr_when else "沒有執行紀錄")
            newest = health_books[0] if health_books else None
            nday = _book_day(newest) if newest else None
            nissues = _health_book_issues(newest) if newest else None
            if lr.get("rc") not in (None, 0, 2):
                light, head = "red", f"每日健檢跑壞了（rc={lr.get('rc')}）"
            elif newest is not None:
                fresh = nday is not None and (today - nday).days <= HEALTH_BOOK_FRESH_DAYS
                light = "red" if fresh else "yellow"
                head = (f"最近健檢書 {nday or '?'}：" + (f"{nissues} 條異常" if nissues is not None else "異常數未知")
                        + f"（未處置 {len(health_books)} 本）")
            elif ran_recent:
                light, head = "green", f"沒有未處置的健檢書（最近一次健檢 {lr_text}）"
            else:
                light, head = "grey", "沒有未處置的健檢書；但看不到每日健檢有沒有跑（正常＝零產出）"
            status["health"] = {
                "light": light, "headline": head,
                "stats": [["未處置健檢書", str(len(health_books))], ["最近一本", str(nday) if nday else "—"],
                          ["最近異常數", str(nissues) if nissues is not None else "—"], ["每日健檢", lr_text],
                          ["排程", "、".join(f"{w.get('name')} {w.get('schedule')}" for w in workers
                                            if w.get("island") == "health") or "—"]],
                "items": [{"title": f.stem, "sub": f"{k} 條異常" if k is not None else "格式不同，異常數未知"}
                          for f, k in ((f, _health_book_issues(f)) for f in health_books[:ISLAND_ITEMS_MAX])],
            }
    except Exception as e:                              # noqa: BLE001
        fail("health", e)

    # ── analysis ──
    try:
        if not b_ok or not analysis_books:
            status["analysis"] = grey("books/分析 讀不到或還沒有分析書")
        else:
            weeklies = [f for f in analysis_books if f.stem.startswith("週檢-")]
            wday = _book_day(weeklies[0]) if weeklies else None
            age = (today - wday).days if wday else None
            light = "green" if age is not None and age <= INBOX_WEEKLY_MAX_AGE_DAYS else "yellow"
            n14 = sum(1 for f in analysis_books if (_book_day(f) or datetime.min.date()) >= today - timedelta(days=FLOW_ANALYSIS_DAYS))
            status["analysis"] = {
                "light": light,
                "headline": f"最近週報 {wday}（{age} 天前）" if wday else "還沒有週報",
                "stats": [["最近週報", str(wday) if wday else "—"], ["分析書", str(len(analysis_books))],
                          [f"近 {FLOW_ANALYSIS_DAYS} 天", str(n14)]],
                "items": [{"title": f.stem, "sub": str(_book_day(f) or "")} for f in analysis_books[:ISLAND_ITEMS_MAX]],
            }
    except Exception as e:                              # noqa: BLE001
        fail("analysis", e)

    # ── flow ──
    def done_recent():
        """近 7 天進 done/ 的卡。**用 git 的 commit 時間，不用檔案修改時間**：24/7 主機是 11-30 新 clone 的，
        14 張 done 卡的 mtime 全是 clone 那天，照 mtime 算會變成「近 7 天完成 14 張」（實測踩到）。
        再加上工作樹裡還沒 commit 的 done 卡；queue/ 不在 git 裡（或 git 壞了）才退回 mtime。"""
        d = QUEUE_DIR / "done"
        if not q_ok or not d.is_dir():
            return 0
        names = {f.name for f in _md_files(d)}
        since = (now - timedelta(days=FLOW_DONE_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        log = run_git(QUEUE_DIR, "log", f"--since={since}", "--diff-filter=AR", "--name-only", "--format=", "--", "done")
        if log is None:
            floor = (now - timedelta(days=FLOW_DONE_DAYS)).timestamp()
            return sum(1 for f in _md_files(d) if _safe_mtime_num(f) >= floor)
        recent = {re.split(r"[\\/]", ln.strip().strip('"'))[-1] for ln in log.splitlines() if ln.strip()}
        st = run_git(QUEUE_DIR, "status", "--porcelain", "--untracked-files=all", "--", "done") or ""
        for ln in st.splitlines():                     # 只算新進 done/ 的（未追蹤／新增／改名），只改內容的舊卡不算
            if len(ln) > 3 and (ln[:2] == "??" or ln[0] in "AR"):
                recent.add(re.split(r"[\\/]", ln[3:].split(" -> ")[-1].strip().strip('"'))[-1])
        return len(names & recent)

    try:
        flow = {
            "plan>exec": int(qc.get("ready", 0)) if q_ok else 0,
            "exec>verify": int(qc.get("review", 0)) if q_ok else 0,
            "verify>health": done_recent(),
            "health>analysis": len(health_books),
            "analysis>plan": sum(1 for f in analysis_books
                                 if (_book_day(f) or datetime.min.date()) >= today - timedelta(days=FLOW_ANALYSIS_DAYS)),
        }
    except Exception:                                   # noqa: BLE001
        flow = {k: 0 for k in ("plan>exec", "exec>verify", "verify>health", "health>analysis", "analysis>plan")}
        broken.append("flow")

    order = defs.get("order") if isinstance(defs.get("order"), list) else ["plan", "exec", "verify", "health", "analysis"]
    out = {"available": bool(defs), "order": order, "defs": defs, "status": status, "flow": flow, "workers": workers}
    if broken:
        out["broken"] = broken
    return out


def parse_portfolio(md: str) -> dict:
    """解析 PORTFOLIO.md：日期、當期唯一重點、總表各列。"""
    out: dict = {"date": None, "focus": [], "rows": {}}
    m = re.search(r"最後更新[：:]\s*(\d{4}-\d{2}-\d{2})", md[:500])
    if m:
        out["date"] = m.group(1)
    # 唯一重點＝「當期唯一重點」章節裡 🎯 開頭的行（去 markdown 粗體）
    sec = re.search(r"## 🎯 當期唯一重點.*?(?=\n## )", md, re.S)
    if sec:
        for line in sec.group(0).splitlines():
            line = line.strip()
            if line.startswith("🎯"):
                out["focus"].append(re.sub(r"\*\*|~~", "", line.lstrip("🎯").strip()))
    # 總表：| 專案 | 燈號 | 一句現況 | 下一步 | 役期定位 | 來源 commit |[ AI 週預算 ]
    # 第 7 欄（AI 週預算）＝G2 新增，**選填**；舊的 6 欄格式仍照常解析（向後相容，
    # 對機 PORTFOLIO 尚未加欄時不會壞）。
    table = re.search(r"## 總表\s*\n(.*?)(?=\n## )", md, re.S)
    if table:
        for line in table.group(1).splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) < 6 or cells[0] in ("專案", "") or set(cells[0]) <= {"-", ":"}:
                continue
            name = re.sub(r"\*\*|`", "", cells[0])
            clean = lambda s: re.sub(r"\*\*|~~", "", s)
            row = {
                "light": cells[1],
                "status": clean(cells[2]),
                "next": clean(cells[3]),
                "role": clean(cells[4]),
                "source": clean(cells[5]),
            }
            if len(cells) >= 7:
                row["budget_raw"] = clean(cells[6])
                row["budget"] = _parse_budget(row["budget_raw"])
            out["rows"][name] = row
    return out


def _parse_budget(text: str):
    """把「AI 週預算」欄的人話解析成整數（gate 次/週）。

    只認第一個出現的整數；`0`／`凍結`／`—` 皆為 0；空白或看不懂＝None（＝未設定，
    UI 顯示「未設」而不是誤當 0 判超標）。**只宣告不強制**——本欄不影響任何閘。
    """
    if text is None:
        return None
    t = text.strip()
    if not t or t in {"—", "-", "–", "未設", "未定"}:
        return None
    if "凍結" in t or "停" in t:
        return 0
    m = re.search(r"\d+", t)
    return int(m.group(0)) if m else None

def publish(path: Path, text: str) -> None:
    """原子發佈：寫同目錄「每次呼叫唯一」的暫存檔→os.replace 一步替換（Windows/Mac 皆原子）。
    ①併發讀（serve.py 重掃 vs HTTP 請求）：讀端只會拿到舊版或新版，不會拿到半份
    （Codex R1-F1：non-atomic-publication）。
    ②併發寫（兩個 scan/serve 實例同時發佈）：固定暫存檔名會被先完成者 replace 走、
    後者 os.replace 來源不存在而炸——故用 mkstemp 唯一檔名（Codex R2-F1）。"""
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def render_html(data: dict, template: str) -> str:
    """把資料內嵌進模板。JSON 只會在字串裡出現 <>&，一律轉 \\uXXXX——
    防 commit 訊息／PORTFOLIO 文字帶 </script> 或 HTML 逃出 script 區塊（Codex F1）。"""
    payload = (
        json.dumps(data, ensure_ascii=False)
        .replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
        .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    )
    return template.replace("/*__DATA__*/null", payload)

def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Windows cp950 主控台防呆
    except Exception:
        pass
    workspace = resolve_workspace()
    graph = json.loads((HERE / "graph.json").read_text(encoding="utf-8"))
    portfolio_file = HQ_ROOT / "PORTFOLIO.md"
    portfolio = parse_portfolio(portfolio_file.read_text(encoding="utf-8", errors="replace"))

    today = datetime.now()
    # G1：先算一次 AI 活動歸戶（掃 transcript），再分配到各節點
    repo_index = _build_repo_index(workspace, graph["nodes"])
    activity = scan_ai_activity(repo_index)

    sessions = scan_sessions(repo_index)             # v1.5：session 即時動態

    nodes = []
    for meta in graph["nodes"]:
        node = dict(meta)
        node["live"] = sessions["by_node"].get(meta["id"], {"live": 0, "waiting": 0, "idle": 0, "ago_min": None})
        row = portfolio["rows"].get(meta["id"])
        if row:
            node["portfolio"] = row
        if meta.get("repo"):
            repo = workspace / meta["repo"]
            node["git"] = scan_repo(repo)
            if node["git"]["exists"]:
                d = claude_md_date(repo)
                node["claude_md_date"] = d
                if d:
                    node["doc_age_days"] = (today - datetime.strptime(d, "%Y-%m-%d")).days
                node["docs"] = key_docs(repo)
                node["files"] = scan_repo_files(repo)   # 手繪規格 ⑤：專案檔案面板
            # G1：沒掃到活動＝明確的「無活動」（0），不是缺資料
            node["ai_activity"] = activity["by_node"].get(
                meta["id"],
                {str(w): {"msgs": 0, "sessions": 0} for w in ACTIVITY_WINDOWS})
            # G1②／G3：Codex 審查軌跡
            node["gate"] = scan_gate_records(repo)
            # G2：週預算對照（只宣告不強制；預算未設＝不判超標）
            budget = (node.get("portfolio") or {}).get("budget")
            burn = node["gate"]["windows"].get("7", 0)
            node["budget_check"] = {
                "budget": budget,
                "burn": burn,
                "over": (budget is not None and burn > budget),
                "unit": "gate 次/週",
            }
        nodes.append(node)

    data = {
        "generated_at": today.strftime("%Y-%m-%d %H:%M"),
        "machine": f"{'Windows' if sys.platform == 'win32' else 'Mac' if sys.platform == 'darwin' else sys.platform}",
        "workspace": str(workspace),
        "stale_days": STALE_DAYS,
        "portfolio_date": portfolio["date"],
        "focus": portfolio["focus"],
        "groups": graph["groups"],
        "nodes": nodes,
        "edges": graph["edges"],
        "deadlines": graph["deadlines"],
        "ai_activity_meta": {k: activity[k] for k in
                             ("proxy", "note", "windows", "files_scanned", "files_reread", "unattributed")},
        "governance": governance_summary(nodes, scan_guard_log()),
        "queue": scan_queue(),
        "targets": scan_targets(),
        "books": scan_books(),
        "permissions": scan_permissions(),
        "sessions": sessions,
    }
    data["inbox"] = scan_inbox(workspace, data["queue"], sessions)
    try:
        data["grants"] = scan_grants()
    except Exception:                       # noqa: BLE001 — 儀表板不因授權單讀壞而掛
        data["grants"] = {"available": False, "mode_on": False, "active": [], "recent": [], "pushes": []}
    try:
        data["islands"] = scan_islands(data)          # v5 群島：六島燈號／flow／排程工作者
    except Exception as e:                            # noqa: BLE001 — 群島資料壞掉不能讓整份掃描掛（舊版視圖照常）
        data["islands"] = {"available": False, "error": type(e).__name__}

    # 先把全部內容產好，再逐檔原子發佈（產一半就發佈＝併發讀者看到混版）
    payload_json = json.dumps(data, ensure_ascii=False, indent=1)
    office_t = (HERE / "template.html").read_text(encoding="utf-8")
    payload_office = render_html(data, office_t)      # v4 辦公室退為第二視圖 hq-office.html
    # 主視圖＝v5 群島（template_islands.html）；模板不在或讀不到＝退回 v4，儀表板不開天窗（fail-soft）
    try:
        islands_t = (HERE / "template_islands.html").read_text(encoding="utf-8")
    except OSError:
        islands_t = None
    payload_main = render_html(data, islands_t) if islands_t is not None else payload_office
    graph_t = HERE / "template_graph.html"   # 關係圖＝第三分頁，共用同一份掃描資料
    payload_graph = (render_html(data, graph_t.read_text(encoding="utf-8"))
                     if graph_t.is_file() else None)
    publish(HERE / "data.json", payload_json)
    publish(HERE / "hq.html", payload_main)
    publish(HERE / "hq-office.html", payload_office)
    if payload_graph is not None:
        publish(HERE / "hq-graph.html", payload_graph)

    ok = sum(1 for n in nodes if n.get("git", {}).get("git_ok"))
    missing = [n["id"] for n in nodes if n.get("repo") and not n.get("git", {}).get("exists")]
    act7 = sum(n.get("ai_activity", {}).get("7", {}).get("msgs", 0) for n in nodes)
    print(f"[hq] scan done: {len(nodes)} nodes, git ok {ok}, "
          f"local-missing {missing or 'none'} -> {HERE / 'hq.html'}")
    print(f"[hq] AI 活動 proxy：近 7 天已歸戶 {act7} 則、未歸戶 "
          f"{activity['unattributed']['7']['msgs']} 則（掃 {activity['files_scanned']} 份 transcript，"
          f"其中重讀 {activity['files_reread']} 份、其餘走快取）")
    gov = data["governance"]
    over = [n["id"] for n in nodes if (n.get("budget_check") or {}).get("over")]
    print(f"[hq] 治理：{gov['total_reviews']} 筆 gate 紀錄、輪次 APPROVE 率 "
          f"{gov['approve_rate'] if gov['approve_rate'] is not None else 'n/a'}；"
          f"guard 近 {gov['guard']['days']} 天 {gov['guard']['total']} 次攔截"
          f"{'（無 log）' if not gov['guard']['available'] else ''}")
    print(f"[hq] 週預算：超標 {over or '無'}")
    q = data["queue"]
    if q["available"]:
        c = q["counts"]
        print(f"[hq] 佇列：backlog {c['backlog']}、ready {c['ready']}、running {c['running']}、"
              f"review {c['review']}、done {c['done']}、撤案 {c.get('cancelled', 0)}"
              + ("　⛔ HALT 旗標存在" if q["halt"] else ""))
    t = data["targets"]
    if t["available"]:
        print(f"[hq] targets：{t['approved']}/{t['total']} 已核可")
    ib = data["inbox"]
    print(f"[hq] 🔔 要你處理：{ib['total']} 件（系統停擺 {ib['counts']['stop']}、要你決定 {ib['counts']['decide']}）；交給各院 {len(ib.get('routed') or [])} 件（不擺在用戶面前）")
    sc = sessions["counts"]
    print(f"[hq] session 動態：活動中 {sc['live']}、等你 {sc['waiting']}、閒置 {sc['idle']}"
          + ("" if sessions["available"] else "（尚無事件檔）"))
    isl = data["islands"]
    if isl.get("status"):
        print("[hq] 群島燈號：" + "、".join(f"{k} {v.get('light')}" for k, v in isl["status"].items())
              + f"；flow {isl.get('flow')}" + (f"；⚠️ 讀取失敗 {isl['broken']}" if isl.get("broken") else ""))
    else:
        print(f"[hq] 群島資料產不出來：{isl.get('error')}")
    print(f"[hq] 主視圖模板：{'template_islands.html' if islands_t is not None else 'template.html（群島模板不在，退回舊版）'}")
    return 0

HEALTH_STALE_RUNNING_DAYS = 1      # running 卡超過 N 天沒動＝stale（budget 都是分鐘級）
HEALTH_REVIEW_WAIT_DAYS = 7        # review（備妥交回）等用戶超過 N 天＝提醒
HEALTH_DEADLINE_DAYS = 7           # 期限倒數 N 天內＝提醒
HEALTH_ACTIVE_CAP = 6              # 全佇列 active（ready＋running）超過 N 張＝超限（一人公司 WIP 上限）


def _deadline_issues(deadlines, today):
    """期限檢查（獨立成純函式供測試）。**日曆日相減**——datetime 帶時刻直接相減會把
    「今天到期」算成 -1 天而誤判已過期（Codex 流程 B R1-F2，2026-08-28）。"""
    issues, notices = [], []
    for d in deadlines:
        try:
            left = (datetime.strptime(d["date"], "%Y-%m-%d").date() - today.date()).days
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= left <= HEALTH_DEADLINE_DAYS:
            issues.append(f"⚠️ 期限逼近：{d.get('label', '?')} 剩 {left} 天（{d['date']}）")
        elif left < 0:
            # R4-F1：已過期＝異常（進健檢書，天天提醒直到 graph.json 更新），不是附註——
            # 原本歸 notices 會讓「只剩過期期限」的日子回報「正常零產出」，訊號永久流失
            issues.append(f"⚠️ 期限已過：{d.get('label', '?')}（{d['date']}）——graph.json 該更新了")
    return issues, notices


def write_health_book(book: Path, text: str) -> None:
    """寫當日健檢書，但保留檔尾的「## 健檢長巡檢」段（Claude 排程 hq-health-lead 寫的）。
    本健檢若在健檢長之後補跑（StartWhenAvailable），整檔覆寫會把那段無聲吃掉（審查 2026-12-01）。"""
    keep = ""
    try:
        old = book.read_text(encoding="utf-8")
        i = old.find("\n## 健檢長巡檢")
        if i >= 0:
            keep = old[i:].strip("\n")
    except OSError:
        pass
    book.write_text(text + ("\n" + keep + "\n" if keep else ""), encoding="utf-8")


def run_healthcheck() -> int:
    """每日健檢（books/README.md 規則 6：A4 週檢上線前的本機過渡版）。
    唯讀掃描；有異常→寫 books/健檢/健檢-YYYY-MM-DD.md（同日重跑＝覆寫，冪等）；
    正常＝零產出（「叫的時候是真的有事」）。exit 0＝正常、2＝有異常。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8")   # Windows cp950 主控台防呆（與 main 同）
    except Exception:
        pass
    today = datetime.now()
    issues, notices = [], []
    q = scan_queue()
    if q["available"]:
        if q["halt"]:
            notices.append("⛔ HALT 旗標存在——佇列已停（確認是不是忘了解除）")
        for card in q["states"]["running"]:
            if card["mtime"] and (today.date() - datetime.strptime(card["mtime"], "%Y-%m-%d")
                                  .date()).days > HEALTH_STALE_RUNNING_DAYS:
                issues.append(f"🔴 stale：`{card['file']}` 在 running/ 超過 "
                              f"{HEALTH_STALE_RUNNING_DAYS} 天沒動（claim={card['claim']}）"
                              f"——執行者可能中斷，考慮 reopen")
        for card in q["states"]["review"]:
            if card["mtime"] and (today.date() - datetime.strptime(card["mtime"], "%Y-%m-%d")
                                  .date()).days > HEALTH_REVIEW_WAIT_DAYS:
                issues.append(f"⚠️ review 滯留：`{card['file']}` 備妥交回已超過 "
                              f"{HEALTH_REVIEW_WAIT_DAYS} 天，等你驗收/執行")
        # 全佇列 active 超限（機械可查的版本；「每專案上限」卡片無 project 欄位分不了組，
        # 那條是開卡紀律靠自覺——books/README.md 規則 1 已同步改寫，流程 B R2-F1）
        active = q["counts"].get("ready", 0) + q["counts"].get("running", 0)
        if active > HEALTH_ACTIVE_CAP:
            issues.append(f"⚠️ 佇列超限：active（ready＋running）共 {active} 張 > 上限 "
                          f"{HEALTH_ACTIVE_CAP}——先收斂再開新卡（books/README.md 規則 1）")
    # 舊缺口①（2026-10-03）：凍結清單轉紅／執行器停擺＝系統停了，進健檢書（收件匣同源；健檢在 24/7 主機每日跑）
    for label, fn in (("凍結清單", _inbox_frozen), ("執行器", lambda: _inbox_runner(today))):
        try:
            for it in fn():
                if it["sev"] == "stop":
                    issues.append(f"🔴 {it['title']}——{it['how']}")
        except Exception as e:                  # noqa: BLE001 — 不讓健檢整個崩；但跑不起來本身就是異常（不是附註）
            issues.append(f"⚠️ {label}檢查跑不起來（{type(e).__name__}）——手動跑 python3 dashboard/scan.py --healthcheck 看原因")
    try:
        graph = json.loads((HERE / "graph.json").read_text(encoding="utf-8"))
        # 合法 JSON 不保證是物件（R3-F3；同 scan_gate_records 的既有教訓）：
        # 陣列/字串會讓 .get 拋 AttributeError，排程健檢就崩了而非 fail-soft
        if not isinstance(graph, dict):
            raise ValueError("graph.json 不是 JSON 物件")
        dls = graph.get("deadlines", [])
        di, dn = _deadline_issues(dls if isinstance(dls, list) else [], today)
        issues += di
        notices += dn
    except (OSError, ValueError):
        notices.append("ℹ️ graph.json 讀不到或格式錯，期限檢查跳過")
    if not issues:
        print(f"[hq] 健檢 {today.strftime('%Y-%m-%d')}：正常，零產出"
              + (f"（附註 {len(notices)} 條）" if notices else ""))
        for n in notices:
            print("      " + n)
        return 0
    book_dir = BOOKS_DIR / "健檢"
    book_dir.mkdir(parents=True, exist_ok=True)
    book = book_dir / f"健檢-{today.strftime('%Y-%m-%d')}.md"
    lines = [f"# 健檢書：{today.strftime('%Y-%m-%d')}（產出者：scan.py --healthcheck）", "",
             "## 異常清單", ""]
    lines += [f"- {i}" for i in issues]
    if notices:
        lines += ["", "## 附註", ""] + [f"- {n}" for n in notices]
    lines += ["", "## 建議動作", "",
              "- 逐條處置後，教訓一行寫入 books/迭代紀錄.md，本書移入 books/archive/（README 規則 4）"]
    write_health_book(book, chr(10).join(lines) + chr(10))
    print(f"[hq] 健檢 {today.strftime('%Y-%m-%d')}：{len(issues)} 條異常 → {book}")
    for i in issues:
        print("      " + i)
    return 2


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if "--healthcheck" in sys.argv[1:]:
        raise SystemExit(run_healthcheck())
    raise SystemExit(main())
