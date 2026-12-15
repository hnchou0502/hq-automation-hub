#!/usr/bin/env python3
"""hq/queue 佇列閘：卡片 schema／核可帳本／HALT／claim 的唯一權威判定器（fail-closed）。

出處＝`claude-harness/docs/harness-autonomy-plan-2026-08-15.md` **A1 卡**（§3 L3、§7）。
本檔**不含 runner**（那是 A3）；這裡只回答一個問題：

    「這張卡現在可不可以被消費？」——除非每一關都明確通過，一律回不可消費。

⚠️ 檔名叫 `queue_gate.py` 而不是 `queue.py`：後者會遮蔽 Python 標準庫的 `queue` 模組，
讓 A3 runner 一用到 threads／logging.handlers 就炸在完全無關的地方（紅隊 2026-08-21 實測）。

## 沿用既有機制（不另造一套）

核可**戳記語法**的判定完全委派給 `hq/targets/check_approval.py`（A5 期間做出來的
fail-closed 閘）：同樣的「第 3 行完整匹配」錨定、同樣的重複欄位偵測、同樣的日期真偽檢查。

## ⚠️ 能力邊界（先講清楚這東西擋得住什麼、擋不住什麼）

**威脅模型＝防「無心誤放行」與「經 git 進來的外來卡」，不防本機惡意。**

- ✅ **真的是機制**：核可帳本（`.approvals/`）**不進 git**。任何經由 git（remote／PR／另一台
  機器）進來的 ready 卡，不管戳記多完美，本機一律不可消費。這條不靠自覺——授權狀態根本
  不在 git 追蹤的檔案裡。（紅隊兩位獨立實測皆攻不破，並評為「整份設計裡最站得住的一塊」。）
- ✅ **真的是機制**：內容雜湊綁定（核可後改步驟／邊界即失效）、帳本雜湊鏈＋錨點（改行／截斷
  皆可偵測）、HALT 檔存在即拒、卡號跨目錄唯一性、機器歸屬與目錄一致性、已消費不得重放。
  每條都有判定案與「換回舊實作必紅」的 mutant 證明。
- ❌ **擋不住有本機寫入權的 agent**：帳本的雜湊鏈**沒有金鑰**，演算法就寫在本檔裡。
  2026-08-21 紅隊實測：**不需要改本檔、20 行標準庫**就能偽造一條合法的鏈，讓一張沒被核可的
  卡通過判定。帳本目錄與 AI 同一個 uid、無 ACL。
  → 所以「AI 只能寫 backlog、升 ready 只有用戶側能做」**是慣例不是機制**。
  → 想要真機制，唯一有效的路徑是把寫入能力從 AI 身上拿掉（`guard.py` deny `queue/.approvals/`
    與 `queue/ready/`）。那是 🔴 檔，只有用戶能動；**本檔不得宣稱已具備該保護**。
  → 加 HMAC 金鑰是假修：金鑰檔與本程式同權限，程式讀得到＝AI 讀得到（guard 只看命令列，
    藏在腳本內部的讀取攔不住——red-lines #1 對 R14 的自述限制）。
- ⚠️ **TTY 閘只是摩擦**：`approve`／`revoke`／`resume` 要求控制終端。實測 Agent 的 Bash 工具
  開 `/dev/tty` 得 `OSError [Errno 6]`，**但自建 pty 就能通過**。定位＝把核可擠出自動化管道
  （headless runner／cloud session／hook 一律過不了），防無心不防惡意。
- ❌ **證明不了核可者身分**（同 `check_approval.py` 的極限；codex-collab §10c）。

用法：
    python3 queue_gate.py --self-test      # 判定案 + 換回舊實作必紅的牙齒證明
    python3 queue_gate.py --prove-tty      # 正向控制組：自建 pty 實跑一次完整核可
    python3 queue_gate.py list             # 列出各狀態的卡與可消費性
    python3 queue_gate.py verify           # 稽核 ready/：疑似未授權才告警＋exit=2
    python3 queue_gate.py new <id> "<標題>" # 卡片骨架 → backlog/
    python3 queue_gate.py approve <卡片>    # 【需控制終端】核可：蓋戳記＋移進 ready/＋寫帳本
    python3 queue_gate.py revoke <卡號>     # 【需控制終端】撤銷核可
    python3 queue_gate.py reopen <卡片>     # 卡退回 backlog 並撤銷核可（改內容前的正規動作）
    python3 queue_gate.py next             # 下一張可消費的卡（HALT 時靜默 exit=3）
    python3 queue_gate.py claim <卡片>      # 宣告執行權
    python3 queue_gate.py release <卡片>    # 釋放執行權
    python3 queue_gate.py complete <卡片> --to review|done   # 收工：移動＋帳本記已消費（防重放）
    python3 queue_gate.py halt "<理由>"     # 放下 kill switch（免門檻；⚠️只停本機）
    python3 queue_gate.py resume           # 【需控制終端】收起 kill switch

退出碼：0＝成功／可消費　1＝內部錯誤或找不到　2＝有疑似未授權的卡　3＝HALT　4＝被拒絕
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import tempfile
import types

# Windows cp950 主控台印 emoji／中文會炸（hq/CLAUDE.md 已記載的坑，dashboard/scan.py 修過同一個）。
# 紅隊實測：不加這段，Windows 下 verify 的退出碼會從 2 變成 1，跨平台判定不一致。
for _stream in ("stdout", "stderr"):
    try:
        getattr(sys, _stream).reconfigure(encoding="utf-8")
    except (AttributeError, ValueError, OSError):
        pass

# ─────────────────────────────── 常數 ───────────────────────────────

MACHINES = ("mac", "windows", "cloud", "any")
AUTONOMY_VALUES = ("full", "draft-only")
CARD_TYPES = ("build", "maintain", "research")    # 建設型／維護型／研究型
STATES = ("backlog", "ready", "running", "review", "done", "cancelled")
ACTIVE_STATES = ("ready", "running", "review")    # 卡號唯一性只在「還會被執行到」的狀態間要求
CONSUMABLE_STATES = ("ready", "running")          # running＝已被本機認領、還沒收工
# cancelled＝**撤案**：卡從未被核可、也從未執行，缺口可能還在。
# 它與 done 都是終點，但意思相反——把撤案的卡丟進 done/ 會讓儀表板與健檢長把「一步都沒跑」
# 讀成「已完成」（2026-08-30 實際發生：weekly.py 產的 3 張 W-*-light 空殼草稿被撤案後歸進
# done/，隔天健檢長報表就把它們算成完成品）。終點狀態不分意思，等於用歸檔動作偽造進度。

HALT_FILENAME = "HALT"
LEDGER_DIRNAME = ".approvals"
AUDIT_DIRNAME = ".audit"
ALERT_FILENAME = "alerts.jsonl"
RECEIPTS_FILENAME = "receipts.jsonl"              # ← 這份**進** git，且**不是**授權依據

# 位置錨定：與 check_approval.py 同款（不做全檔搜尋，避免正文範例污染判定）
APPROVAL_LINE_NO = 3          # 第 3 行＝核可戳記（交給 check_approval.classify 判）
META_FENCE_LINE_NO = 5        # 第 5 行＝ ```card-meta 開場
META_OPEN = "```card-meta"
META_CLOSE = "```"
META_KEYS = ("id", "machine", "autonomy", "budget", "claim", "type")

META_FENCE_ANYWHERE_RE = re.compile(r"```card-meta")
META_KV_RE = re.compile(r"^(?P<k>[a-z_]+):[ \t]*(?P<v>.*)$")
CARD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
# budget 的語意（A1-003，2026-09-24 用戶裁決 B「改名分家」）：`turns`＝runner 事後拿來比的 CLI `num_turns`
# 上限——**每一次工具呼叫、每一則回覆各算一輪**，不是「這張卡有幾個步驟」。
# 舊寫法 `rounds=N` 是**同一個數字的舊名**（runner 從來就是拿它比 num_turns）⇒ 當別名照收、值不換算；
# 留別名是為了已核可卡（改字＝改內容雜湊＝核可失效）與終態卡的歷史紀錄。新卡一律寫 turns。
# 上限依 2026-09 實測（A1-003 步驟 1 對照表）：1 步卡 8 輪、4 步卡 16 輪（≈ 固定 4 輪＋每步 3～4 輪）
# ⇒ 60 ≈ 14 步。三位數正則：舊的 \d{1,2} 會把上限卡死在 99 以下，與常數脫鉤。
# re.ASCII：`\d` 預設也收全形與阿拉伯數字（紅隊 2026-09-24 #5）——核可的人讀不出 `٦٠` 是 60。
BUDGET_RE = re.compile(r"^(?P<k>turns|rounds)=(?P<r>\d{1,3}); minutes=(?P<m>\d{1,4})$", re.ASCII)
BUDGET_MAX_TURNS = 60
BUDGET_MAX_MINUTES = 480
CLAIM_NONE = "none"
CLAIM_RE = re.compile(
    r"^(?P<machine>mac|windows|cloud)@(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2}))$")
CLAIM_GRACE_MINUTES = 30
CLAIM_FUTURE_SKEW_SECONDS = 300   # 時鐘偏移寬限；超過這個才判 malformed

SECTION_RE = re.compile(r"^##[ \t]+(?P<name>.+?)[ \t]*$")
FENCE_RE = re.compile(r"^[ \t]*```(?P<info>.*)$")
REQUIRED_SECTIONS = ("目標", "前置", "步驟", "邊界", "驗證", "完成定義", "回滾")
SIX_Q_SECTION = "七問摘要"
SIX_Q_ITEM_RE = re.compile(r"^(?P<n>[1-7])\.[ \t]+(?P<body>.+?)[ \t]*$")
SIX_Q_MIN_CHARS = 8
# 佔位字判定。紅隊實測原版只認 TODO／待填，**本工具自己樣板的「（一句話：…）」全部漏網**，
# 導致一張一字未填的樣板卡通過 schema、通過 approve、可消費。
PLACEHOLDER_RE = re.compile(
    r"^(todo|tbd|n/?a|xxx+|待填|待補|未填|\(none\)|[-–—]|\.+)$", re.IGNORECASE)
WRAPPED_PLACEHOLDER_RE = re.compile(r"^[（(].*[）)]$")

NORMALIZED_APPROVAL = "<!-- APPROVAL: NORMALIZED -->"
NORMALIZED_CLAIM = "claim: NORMALIZED"

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
QUEUE_ROOT = os.path.dirname(os.path.abspath(__file__))

# 這些 code 代表「這張卡的授權狀態說不通」＝真的該叫。其餘（機器不對、等本機核可、HALT）不叫。
SUSPICIOUS_CODES = frozenset({
    "no-ledger-entry", "content-changed", "ledger-tampered", "ledger-machine-mismatch",
    "duplicate-card-id", "premise-broken", "unapproved", "schema", "id-mismatch", "misfiled",
    # gate R2-F5：原版漏了這兩個 ⇒ 佇列裡只有一張亂碼卡時不告警、verify 還 exit 0，
    # 等於留了一個「丟垃圾檔進去就靜音」的監控盲點。
    "unreadable", "gate-error",
})


# 讀卡片會遇到的例外。抽成常數是為了讓「只接 OSError」這個舊實作可以被 mutant 換回來——
# UnicodeDecodeError 是 ValueError 子類，原版漏接，一個亂碼檔就能中斷整個掃描並吃掉告警。
READ_ERRORS = (OSError, ValueError)


class NoTTY(Exception):
    """沒有控制終端＝核可類動作一律拒絕（fail-closed）。"""


class GateError(Exception):
    """閘門自身壞掉——不得降級為「通過」。"""


# ──────────────────── 沿用 targets/check_approval.py ────────────────────

def _load_check_approval(expected_sha=None):
    """讀 bytes →（有給就）比對雜湊 → compile ＋ exec。**不走 SourceFileLoader**。

    紅隊 R-3（A10-001，2026-09-08 實查）：原版用 `spec_from_file_location`＋`exec_module`，
    而 `SourceFileLoader` 只要在 `__pycache__` 找到 header（mtime＋size）對得上的 `.pyc`
    就直接執行那份 bytecode、**完全不讀原始碼**——`targets/__pycache__/check_approval.cpython-314.pyc`
    當時就躺在那裡。凍結清單與 runner 的信任根驗的都是**原始碼** bytes ⇒ 放一個 header 對齊的
    惡意 pyc，兩道驗證恆綠、跑的卻是別的碼。A10 把這支判定器升格成機械核可的核心，同批修掉。

    作法與 runner 的 `_exec_verified_source` 同型：只收普通檔（`lstat`，不跟 symlink），
    被執行的永遠是讀進來的那份 bytes，且記下它的雜湊（`CHECK_APPROVAL_SHA256`），
    讓 `auto_approve_card` 能對「runner 本輪釘選的值」做比對。"""
    path = os.path.join(REPO_ROOT, "targets", "check_approval.py")
    try:
        st = os.lstat(path)
    except OSError as e:
        raise GateError(f"找不到核可閘 {path}——本檔的戳記判定完全依賴它，不自行實作：{e}") from e
    if not stat.S_ISREG(st.st_mode):
        raise GateError(f"{path} 不是普通檔（symlink／目錄／裝置）——判定器不得經由連結載入")
    try:
        with open(path, "rb") as fh:
            src = fh.read()
    except OSError as e:
        raise GateError(f"讀不到核可閘 {path}：{e}") from e
    actual = hashlib.sha256(src).hexdigest()
    if expected_sha is not None and actual != expected_sha:
        raise GateError(f"check_approval.py 內容雜湊與釘選基準不符（{actual[:12]}≠{str(expected_sha)[:12]}）——不執行")
    mod = types.ModuleType("hq_check_approval")
    mod.__file__ = path
    try:
        exec(compile(src, path, "exec", dont_inherit=True), mod.__dict__)   # noqa: S102 — 只執行讀進來的這份 bytes
    except Exception as e:      # noqa: BLE001 — 判定器壞掉＝防線壞掉，一律拒絕
        raise GateError(f"check_approval.py 載入失敗（{type(e).__name__}）：{e}") from e
    for attr in ("classify", "consumable"):
        if not hasattr(mod, attr):
            raise GateError(f"check_approval 缺少 {attr}()——介面已變，拒絕猜測")
    mod.__source_sha256__ = actual
    return mod


CHECK_APPROVAL = _load_check_approval()
CHECK_APPROVAL_SHA256 = CHECK_APPROVAL.__source_sha256__


def approval_status(text, today=None):
    """卡片戳記語法判定＝**直接委派** check_approval.classify。"""
    return CHECK_APPROVAL.classify(text, today=today)


def approval_source(status):
    """核可來源的人眼標籤：human（終端機核可）／auto（政策機械核可）／空字串（還沒核可）。

    `list`／`verify` 直接顯示它——機械核可上線之後，「這張卡是誰放行的」必須在最常看的兩個
    指令上一眼看得到，不必去翻帳本。"""
    return {"approved": "human", "auto": "auto"}.get(status, "")


# ─────────────────────────── 基本工具 ───────────────────────────

def read_text(path):
    """非 UTF-8 會拋 UnicodeDecodeError（ValueError 子類）——**呼叫端必須連 ValueError 一起接**，
    否則一個亂碼檔就能讓整個掃描中斷、把後面真正的注入卡連同告警一起吃掉（紅隊實測）。"""
    with open(path, encoding="utf-8") as fh:
        return fh.read().replace("\r\n", "\n")


def write_text(path, text):
    """原子寫入：同目錄暫存檔 + os.replace。暫存檔以 `.` 開頭，才不會被 iter_cards 當成卡。"""
    d = os.path.dirname(os.path.abspath(path))
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())          # 內容落地
        os.replace(tmp, path)
        try:                               # 目錄項也要落地，否則 replace 可能在斷電後消失
            dfd = os.open(d, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass                           # Windows 無法 fsync 目錄；由 A7 另行驗證
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def local_machine():
    """本機身分由平台決定，**不吃環境變數也不吃命令列旗標**——兩者都是機器歸屬檢查的免費繞道。

    已知限制：WSL/Linux 會回 "cloud"，所以同一台實體 Windows 機在 WSL 下會是另一個身分、
    另一本帳。目前沒有 WSL 用例；真的要用時要在這裡明確處理，不要靠猜。"""
    s = sys.platform
    if s == "darwin":
        return "mac"
    if s.startswith("win"):
        return "windows"
    return "cloud"


def now_local():
    return datetime.datetime.now(datetime.timezone.utc).astimezone()


def parse_iso(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _win_console_hwnd():
    """Windows：回傳本行程 console 視窗 handle（0＝沒掛 console）。非 Windows 恆回 1（不干預）。"""
    if sys.platform != "win32":
        return 1
    try:
        import ctypes
        return ctypes.windll.kernel32.GetConsoleWindow()
    except Exception:
        return 0                      # 查不出來＝當作沒有（fail-closed）


def read_tty_line(prompt):
    """只從**控制終端**讀，不吃 stdin（stdin 可被管線餵）。無控制終端＝拋 NoTTY。

    encoding 寫死 utf-8＋replace：Windows 的 CONIN$ 預設會用 cp950 解碼，而我們期待的輸入
    全是 ASCII（十六進位指紋／卡號／RESUME），解錯只會變成不相符＝取消，方向是安全的。"""
    last = None
    for dev in ("/dev/tty", "CONIN$"):
        if dev == "CONIN$" and _win_console_hwnd() == 0:
            # Windows 相容（A7 實測 2026-08-27）：無主控台的自動化管道（agent 沙盒／headless）下
            # CONIN$ 竟然**開得起來**、readline 卻會永遠掛住等鍵盤——self-test 與 headless runner
            # 都會 hang 而不是 fail-closed。且不能用 sys.stdin.isatty() 判（Windows 的 NUL 裝置
            # isatty 誤報 True，本機實測）。改判 GetConsoleWindow()：hwnd=0＝行程根本沒掛
            # console ⇒ 視同無控制終端（方向安全）。真人終端（含 Windows Terminal 的隱藏
            # conhost）hwnd 皆非 0，不受影響；輸入仍從 CONIN$ 讀、不吃 stdin。
            last = OSError("行程未掛任何 console（GetConsoleWindow=0），拒用 CONIN$ 以免掛住等鍵盤")
            continue
        try:
            fh = open(dev, "r", encoding="utf-8", errors="replace")
        except OSError as e:
            last = e
            continue
        with fh:
            sys.stderr.write(prompt)
            sys.stderr.flush()
            line = fh.readline()
        if not line:
            raise NoTTY("控制終端讀不到輸入（EOF）")
        return line.strip()
    raise NoTTY(f"找不到控制終端（/dev/tty、CONIN$ 皆不可用：{last}）")


# ─────────────────────────── 卡片解析 ───────────────────────────

class Card:
    def __init__(self, path, text, meta, sections, status, detail):
        self.path, self.text, self.meta = path, text, meta or {}
        self.sections, self.status, self.detail = sections or {}, status, detail

    @property
    def ok(self):
        return self.status == "ok"

    @property
    def card_id(self):
        return self.meta.get("id", "")

    @property
    def machine(self):
        return self.meta.get("machine", "")

    def budget(self):
        m = BUDGET_RE.match(self.meta.get("budget", ""))
        return (int(m.group("r")), int(m.group("m"))) if m else (0, 0)


def _parse_meta(lines, text):
    """只在**第 5 行開始的 card-meta 圍籬內**解析欄位（不做全檔掃描——那正是 R1-F2 的病）。"""
    n = len(META_FENCE_ANYWHERE_RE.findall(text))
    if n != 1:
        return None, f"card-meta 圍籬必須恰好一個，實際 {n} 個"
    if len(lines) < META_FENCE_LINE_NO:
        return None, f"檔案不足 {META_FENCE_LINE_NO} 行"
    if lines[META_FENCE_LINE_NO - 1] != META_OPEN:
        return None, f"第 {META_FENCE_LINE_NO} 行必須是 {META_OPEN!r}，實際 {lines[META_FENCE_LINE_NO - 1]!r}"
    meta, seen_close = {}, False
    for raw in lines[META_FENCE_LINE_NO:]:
        if raw.strip() == META_CLOSE:
            seen_close = True
            break
        m = META_KV_RE.match(raw)
        if not m:
            return None, f"card-meta 內有無法解析的行：{raw!r}"
        k, v = m.group("k"), m.group("v").strip()
        if k not in META_KEYS:
            return None, f"card-meta 出現未知欄位：{k!r}"
        if k in meta:
            return None, f"card-meta 欄位重複：{k!r}"
        meta[k] = v
    if not seen_close:
        return None, "card-meta 圍籬沒有結束（缺 ```）"
    missing = [k for k in META_KEYS if k not in meta]
    if missing:
        return None, f"card-meta 缺欄位：{missing}"
    return meta, ""


def _parse_sections(lines):
    """章節解析**必須跳過程式碼圍籬內的行**。

    紅隊實測：原版不認圍籬，於是把真的 `## 回滾` 刪掉、在文末放一個 markdown 範例區塊、
    裡面寫 `## 回滾`，整張卡就判 schema ok——「七欄缺一不可」在渲染後看不見的地方被繞過。"""
    sections, cur, in_fence, fence_info = {}, None, False, ""
    for raw in lines:
        fm = FENCE_RE.match(raw)
        if fm:
            info = fm.group("info").strip()
            if not in_fence:
                in_fence, fence_info = True, info
            elif info in ("", fence_info):
                in_fence = False
            if cur is not None:
                sections[cur].append(raw)
            continue
        if in_fence:
            if cur is not None:
                sections[cur].append(raw)
            continue
        m = SECTION_RE.match(raw)
        if m:
            cur = m.group("name")
            if cur in sections:
                return None, f"章節重複：## {cur}"
            sections[cur] = []
            continue
        if cur is not None:
            sections[cur].append(raw)
    if in_fence:
        return None, "有程式碼圍籬沒有結束"
    return {k: "\n".join(v) for k, v in sections.items()}, ""


def _is_placeholder(line):
    s = line.strip()
    if not s or s.startswith("<!--"):
        return True
    return bool(PLACEHOLDER_RE.match(s) or WRAPPED_PLACEHOLDER_RE.match(s))


def _section_filled(body):
    return any(not _is_placeholder(ln) for ln in body.split("\n"))


def _validate_six_questions(sections, ctype):
    """建設型卡的 money 七問摘要（藍圖 §5／D5(a)：**未填不得進 backlog**）。

    整條規則（章節在不在 ＋ 六點填了沒）刻意收在這一個函式裡，這樣 --prove-teeth 才有辦法
    把「整條防線」換掉來證明測試真的在測它——規則散在呼叫端的話，mutant 只能拆掉一半。

    檢查的是**冒號後面**有沒有東西：原版只看整行長度，於是樣板的「1. 誰付錢、痛多深：」
    （剛好 8 字）直接過關（紅隊實測）。"""
    if ctype != "build":
        return ""
    if SIX_Q_SECTION not in sections:
        return f"建設型卡缺 ## {SIX_Q_SECTION}（藍圖 §5 七問＋A6 Q7，未填不得進 backlog）"
    found = {}
    for ln in sections[SIX_Q_SECTION].split("\n"):
        m = SIX_Q_ITEM_RE.match(ln.strip())
        if not m:
            continue
        n = int(m.group("n"))
        if n in found:
            return f"七問摘要第 {n} 點重複"
        body = m.group("body").strip()
        answer = re.split(r"[：:]", body, maxsplit=1)
        answer = answer[1].strip() if len(answer) == 2 else ""
        if not answer or _is_placeholder(answer) or len(answer) < SIX_Q_MIN_CHARS:
            return f"七問摘要第 {n} 點冒號後沒有實質內容：{body!r}"
        found[n] = answer
    missing = [n for n in range(1, 8) if n not in found]
    if missing:
        return f"七問摘要缺第 {missing} 點（建設型卡必填）"
    return ""


def parse_card(text, path=""):
    """回傳 Card。任何解析不出來的情況一律 malformed（fail-closed），絕不 fail-open。"""
    text = text.replace("\r\n", "\n")
    lines = text.split("\n")

    meta, err = _parse_meta(lines, text)
    if err:
        return Card(path, text, None, None, "malformed", err)
    if meta["machine"] not in MACHINES:
        return Card(path, text, meta, None, "malformed",
                    f"machine 不合法：{meta['machine']!r}（可選 {MACHINES}）")
    if meta["autonomy"] not in AUTONOMY_VALUES:
        return Card(path, text, meta, None, "malformed",
                    f"autonomy 不合法：{meta['autonomy']!r}（可選 {AUTONOMY_VALUES}）")
    if meta["type"] not in CARD_TYPES:
        return Card(path, text, meta, None, "malformed",
                    f"type 不合法：{meta['type']!r}（可選 {CARD_TYPES}）")
    bm = BUDGET_RE.match(meta["budget"])
    if not bm:
        return Card(path, text, meta, None, "malformed",
                    f"budget 格式錯：{meta['budget']!r}（需 'turns=N; minutes=M'；"
                    f"turns＝CLI num_turns 上限，每次工具呼叫算一輪）")
    turns, minutes = int(bm.group("r")), int(bm.group("m"))
    if not (1 <= turns <= BUDGET_MAX_TURNS) or not (1 <= minutes <= BUDGET_MAX_MINUTES):
        return Card(path, text, meta, None, "malformed",
                    f"budget 超出範圍：{bm.group('k')}={turns}(1-{BUDGET_MAX_TURNS}) "
                    f"minutes={minutes}(1-{BUDGET_MAX_MINUTES})")
    if meta["claim"] != CLAIM_NONE and not CLAIM_RE.match(meta["claim"]):
        return Card(path, text, meta, None, "malformed", f"claim 格式錯：{meta['claim']!r}")
    if not CARD_ID_RE.match(meta["id"]):
        return Card(path, text, meta, None, "malformed", f"id 不合法：{meta['id']!r}")

    title = lines[0] if lines else ""
    prefix = f"# {meta['id']} "
    if not title.startswith(prefix) or not title[len(prefix):].strip():
        return Card(path, text, meta, None, "malformed",
                    f"第 1 行必須是 '# {meta['id']} <一句話目標>' 且標題非空，實際 {title!r}")

    sections, err = _parse_sections(lines)
    if err:
        return Card(path, text, meta, None, "malformed", err)
    for name in REQUIRED_SECTIONS:
        if name not in sections:
            return Card(path, text, meta, sections, "malformed", f"缺章節：## {name}")
        if not _section_filled(sections[name]):
            return Card(path, text, meta, sections, "malformed", f"章節沒有實質內容：## {name}")
    e = _validate_six_questions(sections, meta["type"])
    if e:
        return Card(path, text, meta, sections, "malformed", e)
    return Card(path, text, meta, sections, "ok", "schema ok")


def validate_card_file(path):
    """parse_card ＋ id/檔名一致。給 list／verify 用，避免 list 把 id≠檔名的卡顯示成 ok。"""
    try:
        card = parse_card(read_text(path), path)
    except (OSError, ValueError) as e:
        return Card(path, "", None, None, "malformed", f"讀不到／不是 UTF-8：{type(e).__name__}")
    if card.ok and card.card_id != os.path.splitext(os.path.basename(path))[0]:
        return Card(path, card.text, card.meta, card.sections, "malformed",
                    f"id={card.card_id!r} 與檔名 {os.path.basename(path)!r} 不符")
    return card


# ─────────────────── 內容正規化與雜湊（TOCTOU 防線）───────────────────

def normalized_card(text):
    """把「核可後仍會合法變動的兩個欄位」換成佔位字串，其餘**全部**納入雜湊。

    只有第 3 行戳記與 claim 是允許變的；其餘（id／machine／autonomy／budget／type／七欄／七問）
    一律綁死。CRLF 先正規化，所以兩台機器算出來的雜湊一致（紅隊實測跨平台一致）。"""
    lines = text.replace("\r\n", "\n").split("\n")
    if len(lines) >= APPROVAL_LINE_NO:
        lines[APPROVAL_LINE_NO - 1] = NORMALIZED_APPROVAL
    inside = False
    for i, raw in enumerate(lines):
        if i == META_FENCE_LINE_NO - 1 and raw == META_OPEN:
            inside = True
            continue
        if inside:
            if raw.strip() == META_CLOSE:
                inside = False
                continue
            if raw.startswith("claim:"):
                lines[i] = NORMALIZED_CLAIM
    return "\n".join(ln.rstrip() for ln in lines).rstrip("\n") + "\n"


def card_hash(text):
    return hashlib.sha256(normalized_card(text).encode("utf-8")).hexdigest()


# ─────────────────────────── 核可帳本 ───────────────────────────

def ledger_path(queue_root, machine):
    return os.path.join(queue_root, LEDGER_DIRNAME, f"ledger-{machine}.jsonl")


def ledger_head_path(queue_root, machine):
    """錨點檔：記「幾筆＋最後一筆的雜湊」。沒有它，砍掉帳本最後一行是驗不出來的
    （鏈只綁前向）——紅隊實測：approve→revoke→砍尾行，被撤銷的核可就無痕復活。"""
    return ledger_path(queue_root, machine) + ".head"


LOCK_TIMEOUT_SECONDS = 10

# 測試注入點：在「空錨點已落地、帳本還沒寫」的**那一瞬間**被呼叫（預設 None＝沒有成本）。
# 存在理由＝這個**順序本身就是防線**（gate R5-F2）：只斷言最終狀態的話，把空錨點寫到
# append 之後也一樣綠，於是「首次交易斷電無法復原」的回歸沒有任何東西擋得住。
_AFTER_EMPTY_ANCHOR_HOOK = None

try:
    import fcntl

    def _lock_nb(fh):
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fh):
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    LOCK_BACKEND = "fcntl.flock"
except ImportError:                                    # Windows
    import msvcrt

    def _lock_nb(fh):
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(fh):
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)

    LOCK_BACKEND = "msvcrt.locking"        # ✅ 2026-08-27 Windows 實機 self-test 70/70＋牙齒 38 條全綠


class FileLock:
    """**由作業系統持有**的跨行程鎖（POSIX flock／Windows msvcrt）。

    為什麼不用「O_EXCL 建檔 ＋ mtime 判逾期」那種寫法（gate R3 指出的 ABA 競態）：
    A 持鎖但被暫停超過逾期秒數 → B 判定 stale、刪掉並重建同一路徑 → A 醒來離開時
    **無條件刪掉 B 的鎖** → C 立刻進得來，B 和 C 同時在寫帳本。
    OS 持有的鎖沒有這個問題：行程死掉由核心釋放，不需要任何逾期猜測，
    **鎖檔本身永遠不刪**（沒有「刪掉別人的鎖」這個動作，就沒有 ABA）。"""

    def __init__(self, path, timeout=None):
        self.path = path
        self.timeout = LOCK_TIMEOUT_SECONDS if timeout is None else timeout
        self.fh = None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.fh = open(self.path, "a+b")
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                _lock_nb(self.fh)
                return self
            except OSError:
                if time.monotonic() > deadline:
                    self.fh.close()
                    self.fh = None
                    raise GateError(f"取不到帳本鎖（{self.path}，被另一個行程持有中）")
                time.sleep(0.05)

    def __exit__(self, *exc):
        if self.fh is not None:
            try:
                _unlock(self.fh)
            finally:
                self.fh.close()
                self.fh = None
        return False


def _entry_digest(entry):
    payload = {k: v for k, v in entry.items() if k != "this"}
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def ledger_tracked_by_git(path):
    """帳本被 git 追蹤＝「不進 git」這個前提破了 ⇒ 整個閘失去意義，必須拒跑。

    回傳 **True（被追蹤）／False（確認未被追蹤）／None（問不出來）**。

    **刻意不快取**：安全判定一旦快取就會過時——長駐 runner 首次查到「沒被追蹤」之後，
    就算帳本稍後被 `git add`，它也會一路放行到天荒地老（gate R2-F2）。一次 subprocess
    約 10ms，佇列規模下不值得用正確性換。"""
    try:
        d = os.path.dirname(os.path.abspath(path))
        if not os.path.isdir(d):
            return None
        p = subprocess.run(
            ["git", "-C", d, "ls-files", "--error-unmatch", "--", os.path.basename(path)],
            capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None                      # git 不存在／逾時／執行失敗＝問不出來
    if p.returncode == 0:
        return True                      # 被追蹤
    if p.returncode == 1:
        return False                     # 在 repo 內但未被追蹤
    if b"not a git repository" in (p.stderr or b""):
        return False                     # 根本不在 repo 內 ⇒ 不可能被追蹤
    return None                          # 其他未知退出碼＝問不出來


def premise_blocked(tracked):
    """把「什麼情況該擋」收成單一可定址點。

    原版是 `tracked is True` 才擋，於是 **git 不可用／未知錯誤（None）一律放行**——
    一個被宣稱為機制的前提，在問不出答案時是 fail-open 的（gate R2-F2）。"""
    return tracked is not False


def load_ledger(path, machine):
    """回傳 (entries, error)。鏈結不完整／錨點不符／機器不符＝**整本失信**，不做部分採信。

    能改一行的人就能改任何一行；「壞掉的那行跳過、其餘照用」＝把攻擊者挑好的行當真話。"""
    head_path = path + ".head"
    if not os.path.exists(path):
        if os.path.exists(head_path):
            try:
                head0 = json.loads(open(head_path, encoding="utf-8").read())
            except (OSError, ValueError, json.JSONDecodeError) as ex:
                return [], f"錨點檔壞了：{ex}"
            # count=0 的空錨點＝帳本已初始化、還沒有任何一筆（ledger_commit 的空錨點先行）
            if head0.get("count") == 0:
                return [], ""
            return [], "帳本檔不見了但錨點還在＝帳本被刪除"
        return [], ""
    entries, prev = [], "GENESIS"
    try:
        with open(path, encoding="utf-8") as fh:
            raw_lines = fh.readlines()
    except (OSError, ValueError) as e:
        return [], f"帳本讀不到：{type(e).__name__}"
    for i, raw in enumerate(raw_lines, 1):
        raw = raw.strip()
        if not raw:
            continue
        try:
            e = json.loads(raw)
        except json.JSONDecodeError as ex:
            return [], f"第 {i} 行不是合法 JSON：{ex}"
        if not isinstance(e, dict) or "this" not in e:
            return [], f"第 {i} 行缺 this 欄位"
        seq = e.get("seq")
        # 嚴格型別：`!=` 會讓 1.0 == 1 通過（紅隊 F15）
        if not isinstance(seq, int) or isinstance(seq, bool) or seq != len(entries) + 1:
            return [], f"第 {i} 行 seq 不合法或不連續（期望整數 {len(entries) + 1}，實際 {seq!r}）"
        if e.get("prev") != prev:
            return [], f"第 {i} 行雜湊鏈斷裂（期望 prev={prev[:12]}，實際 {str(e.get('prev'))[:12]}）"
        if _entry_digest(e) != e["this"]:
            return [], f"第 {i} 行內容與自身雜湊不符＝被竄改"
        # 帳本檔名綁定：原版寫了 ledger_machine 欄位卻沒人驗，於是把對機帳本複製成本機檔名
        # 就能讓對機的整批核可在本機生效（紅隊 M8）。
        if e.get("ledger_machine") != machine:
            return [], (f"第 {i} 行的 ledger_machine={e.get('ledger_machine')!r} 與帳本檔 "
                        f"({machine}) 不符＝帳本被搬移或複製")
        entries.append(e)
        prev = e["this"]
    if os.path.exists(head_path):
        try:
            head = json.loads(open(head_path, encoding="utf-8").read())
        except (OSError, ValueError, json.JSONDecodeError) as ex:
            return [], f"錨點檔壞了：{ex}"
        n, tip = head.get("count"), head.get("tip")
        if not isinstance(n, int) or isinstance(n, bool):
            return [], f"錨點 count 不是整數：{n!r}"
        if len(entries) == n:
            if entries and tip != entries[-1]["this"]:
                return [], "錨點的 tip 與帳本最後一筆不符"
        elif len(entries) == n + 1:
            # **崩潰視窗**：append 已落地、錨點還沒寫（gate R2-F3）。截斷永遠只會讓筆數
            # 變少，所以「剛好多一筆且鏈自洽」是可辨識的未完成交易，不是竄改——容忍它，
            # 下一次 ledger_commit 會把錨點補正。錨點本來就防不了「有寫入權的人補寫」，
            # 它防的是截斷。
            if n > 0 and tip != entries[-2]["this"]:
                return [], "錨點的 tip 與帳本倒數第二筆不符"
        else:
            return [], f"錨點說有 {n} 筆，實際 {len(entries)} 筆＝帳本被截斷或補寫"
    elif entries:
        # gate R4-F1：這裡**不再為首次交易開特例**。帳本建立時就會先落一個 count=0 的空錨點
        # （見 ledger_commit），所以「有帳本、沒錨點」一律是竄改。首次交易的崩潰視窗改由
        # 上面的「count == len-1」分支承接（n=0、實際 1 筆）。
        return [], ("帳本有內容但錨點檔不存在＝錨點被刪（拒絕採信）。"
                    "復原＝人工確認帳本內容後，手動重建 .head（count＝實際筆數、tip＝最後一筆的 this）")
    return entries, ""


def card_ledger_state(entries, card_id, content_sha256):
    """回傳 (state, entry)。state ∈ approved／no-entry／revoked／content-changed／consumed。

    取該卡**最後一筆**：approve→revoke→approve 這種順序要以最新的為準。"""
    hits = [e for e in entries if e.get("card_id") == card_id]
    if not hits:
        return "no-entry", None
    last = hits[-1]
    action = last.get("action")
    if action == "revoke":
        return "revoked", last
    if action == "consume":
        return "consumed", last
    if last.get("content_sha256") != content_sha256:
        return "content-changed", last
    return "approved", last


def ledger_commit(path, machine, build_entry):
    """帳本的唯一寫入路徑：**整段在鎖內**做「載入→驗證→決定→append→寫錨點」。

    `build_entry(entries)` 回 None＝中止交易（什麼都不寫）。回傳 (entry_or_None, error)。
    在鎖內重新載入是必要的：呼叫端在鎖外看到的狀態可能已經過期（gate R2-F3）。"""
    with FileLock(path + ".lock"):
        # **空錨點先行**（gate R4-F1）：帳本第一次建立之前先落 count=0／tip=GENESIS 的錨點，
        # 之後「有帳本卻沒錨點」就永遠是竄改，不必再為首次交易開特例。
        # 沒有這一步的話：approve→revoke 之後，只要**截掉 revoke 那行並刪掉錨點**，
        # 剩下的一筆會被當成「首次交易崩潰」而復活已撤銷的核可（Codex 實跑探針：
        # `TRUNCATED_REVOKE_AND_HEAD= 1 '' approved`）——不需要重算任何雜湊。
        head_path = path + ".head"
        if not os.path.exists(path) and not os.path.exists(head_path):
            write_text(head_path, json.dumps({"count": 0, "tip": "GENESIS"}, sort_keys=True) + "\n")
            if _AFTER_EMPTY_ANCHOR_HOOK is not None:      # 只有測試會設；正式路徑是 None
                _AFTER_EMPTY_ANCHOR_HOOK(path)
        entries, err = load_ledger(path, machine)
        if err:
            return None, f"帳本已損毀，拒絕追加：{err}"
        entry = build_entry(entries)
        if entry is None:
            return None, ""
        entry = dict(entry)
        entry["ledger_machine"] = machine
        entry["seq"] = len(entries) + 1
        entry["prev"] = entries[-1]["this"] if entries else "GENESIS"
        entry["this"] = _entry_digest(entry)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        write_text(path + ".head", json.dumps(
            {"count": len(entries) + 1, "tip": entry["this"]}, sort_keys=True) + "\n")
        return entry, ""


def ledger_append(path, machine, entry):
    got, err = ledger_commit(path, machine, lambda entries: entry)
    if err:
        raise GateError(err)
    return got


# ──────────────── 核可收據（**進 git、但不是授權**）────────────────

def receipts_path(queue_root):
    return os.path.join(queue_root, RECEIPTS_FILENAME)


def receipt_append(queue_root, card_id, content_sha256, machine, at):
    with open(receipts_path(queue_root), "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({"card_id": card_id, "content_sha256": content_sha256,
                             "approved_by": machine, "at": at},
                            ensure_ascii=False, sort_keys=True) + "\n")


def receipt_machines(queue_root, card_id):
    """這張卡（不分內容版本）在收據上被哪些機器核可過。用來**拒絕**跨機重複核可。

    拿收據來擋是安全的：收據進 git、誰都能寫，但偽造收據只能讓核可**更難**通過，
    不可能讓任何卡變得可消費。"""
    out = set()
    p = receipts_path(queue_root)
    if not os.path.exists(p):
        return out
    try:
        with open(p, encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    r = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if r.get("card_id") == card_id and r.get("approved_by"):
                    out.add(r["approved_by"])
    except (OSError, ValueError):
        return out
    return out


def receipt_lookup(queue_root, card_id, content_sha256):
    """回傳「哪台機器核可過這份內容」或 None。

    ⚠️ **收據絕對不是授權**：它進 git，所以誰都能寫。它只用來把告警分成兩類——
    「這張卡在別台核可過、本機還沒」vs「這張卡沒人核可過」。偽造收據只會讓一張卡從
    🚨 降級成「等本機核可」，**永遠不會讓它變成可消費**。

    為什麼需要它：沒有這個分類，一張 mac 核可的 any 卡同步到 Windows 就會被判成疑似注入，
    每張卡每次掃描都叫一次——真事故會淹死在噪音裡（紅隊 M5）。"""
    p = receipts_path(queue_root)
    if not os.path.exists(p):
        return None
    try:
        with open(p, encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    r = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if r.get("card_id") == card_id and r.get("content_sha256") == content_sha256:
                    return r.get("approved_by")
    except (OSError, ValueError):
        return None
    return None


# ─────────────────────────── HALT ───────────────────────────

def halt_path(queue_root):
    return os.path.join(queue_root, HALT_FILENAME)


def _halt_present(queue_root):
    """用 lexists 不是 exists：一個**懸空的 symlink** 用 `ls` 看得見 HALT，但 exists() 回 False
    ⇒ 用戶肉眼確認「kill switch 按下去了」，系統照跑（紅隊 F2，靜默失效）。"""
    return os.path.lexists(halt_path(queue_root))


def halt_active(queue_root):
    """每次呼叫都重新看檔案系統——runner 每張卡之間必須重問一次（藍圖 §1-4）。

    也一併檢查本程式所在的正式佇列：否則 `--queue-root <副本>` 就能繞過真佇列的 HALT。"""
    return _halt_present(queue_root) or _halt_present(QUEUE_ROOT)


# ─────────────────────────── claim ───────────────────────────

def claim_state(card, local, now=None):
    """回傳 (state, detail)。state ∈ free/self/other/expired/malformed。"""
    now = now or now_local()
    raw = card.meta.get("claim", "")
    if raw == CLAIM_NONE:
        return "free", "無人認領"
    m = CLAIM_RE.match(raw)
    if not m:
        return "malformed", f"claim 格式錯：{raw!r}"
    try:
        ts = parse_iso(m.group("ts"))
    except ValueError:
        return "malformed", f"claim 時戳不是合法時間：{raw!r}"
    if ts.tzinfo is None:
        return "malformed", "claim 時戳缺時區"
    if (ts - now).total_seconds() > CLAIM_FUTURE_SKEW_SECONDS:
        return "malformed", f"claim 時戳在未來：{m.group('ts')}"
    _, minutes = card.budget()
    age = (now - ts).total_seconds() / 60.0
    if age > minutes + CLAIM_GRACE_MINUTES:
        return "expired", f"{m.group('machine')} 於 {m.group('ts')} 認領，已逾期 {age:.0f} 分"
    if m.group("machine") == local:
        return "self", f"本機（{local}）持有中"
    return "other", f"另一台機器（{m.group('machine')}）持有中，尚未逾期"


def set_meta_field(card_text, key, value):
    """只改 card-meta 圍籬內的某一個欄位（不做全檔取代——正文可能提到同樣的字串）。"""
    lines = card_text.replace("\r\n", "\n").split("\n")
    inside, done = False, False
    for i, raw in enumerate(lines):
        if i == META_FENCE_LINE_NO - 1 and raw == META_OPEN:
            inside = True
            continue
        if inside:
            if raw.strip() == META_CLOSE:
                break
            if raw.startswith(f"{key}:"):
                lines[i] = f"{key}: {value}"
                done = True
    if not done:
        raise GateError(f"card-meta 內找不到 {key} 欄位")
    return "\n".join(lines)


def set_claim(card_text, value):
    return set_meta_field(card_text, "claim", value)


# ─────────────────────────── 目錄與狀態 ───────────────────────────

def state_dir(queue_root, state, machine=None):
    if state == "ready":
        return os.path.join(queue_root, "ready", machine or "any")
    return os.path.join(queue_root, state)


def card_location(queue_root, path):
    """回傳 (state, dir_machine)。認不出來＝(None, None)，呼叫端 fail-closed。"""
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(queue_root))
    except ValueError:
        return None, None          # Windows 跨磁碟機／UNC 會拋 ValueError（紅隊 minor）
    parts = rel.replace("\\", "/").split("/")
    if len(parts) == 2 and parts[0] in ("backlog", "running", "review", "done", "cancelled"):
        return parts[0], None
    if len(parts) == 3 and parts[0] == "ready" and parts[1] in MACHINES:
        return "ready", parts[1]
    return None, None


def _is_card_file(name):
    """大小寫不敏感的副檔名（不分大小寫的檔案系統上 `A.MD` 會對掃描完全隱形），
    並排除 `.` 開頭的暫存／隱藏檔（`write_text` 的殘骸會被當成卡）。"""
    return not name.startswith(".") and name.lower().endswith(".md")


def iter_cards(queue_root, state=None):
    out = []
    for st in ([state] if state else STATES):
        if st == "ready":
            for mach in MACHINES:
                d = state_dir(queue_root, "ready", mach)
                if os.path.isdir(d):
                    out += [(st, mach, os.path.join(d, f))
                            for f in sorted(os.listdir(d)) if _is_card_file(f)]
        else:
            d = state_dir(queue_root, st)
            if os.path.isdir(d):
                out += [(st, None, os.path.join(d, f))
                        for f in sorted(os.listdir(d)) if _is_card_file(f)]
    return out


def duplicate_card_ids(queue_root):
    """同一個卡號同時出現在兩個「還會被執行到」的位置＝拒跑（兩張都拒）。

    紅隊 B1：兩台機器各自核可同一張 backlog 卡，git merge 後 `ready/any/X.md` 與
    `ready/windows/X.md` **並存**（路徑不同不衝突），兩邊都判可消費 ⇒ 同一張卡跑兩次。
    而紅線 #6 規定 push 要用戶開口，兩個 clone 常態分岔數天，這情境很日常、不需要惡意。"""
    seen, dup = {}, set()
    for st, mach, path in iter_cards(queue_root):
        if st not in ACTIVE_STATES:
            continue
        cid = os.path.splitext(os.path.basename(path))[0]
        if cid in seen:
            dup.add(cid)
        seen[cid] = path
    return dup


def resolve_no_ledger_entry(queue_root, card_id, content_sha256):
    """本機帳本查無此卡時的處置。回傳 (kind, 核可它的機器)。

    **只會回擋下用的兩種 kind**：有收據＝「別台核可過、本機還沒」（不告警，因為這是兩機同步
    的正常狀態）；沒收據＝疑似注入（告警）。收據進 git、誰都能寫，所以它**永遠不是授權**。"""
    by = receipt_lookup(queue_root, card_id, content_sha256)
    return ("needs-local-approval" if by else "no-ledger-entry"), by


def _machine_allowed(card_machine, local):
    """機器歸屬閘（單一可定址點，理由同 _validate_six_questions）。"""
    return card_machine in (local, "any")


def _running_owner_ok(claim_state_name):
    """running/ 的卡只有**本機持有**時才可繼續消費。"""
    return claim_state_name == "self"


def bind_machine_on_approve(card_machine, local):
    """核可時要寫進卡片的執行機。`any` 在此**綁死**到核可它的那台。

    這是 gate R2-F1 的修法：ready/ 裡的卡一定指名唯一一台執行機，對機看到就是
    machine-mismatch。殘留風險（從未同步過的兩個 clone 各自核可）見 README「兩台機器怎麼用」。"""
    return local if card_machine == "any" else card_machine


# ─────────────────────────── 核心判定 ───────────────────────────

class Verdict:
    def __init__(self, ok, code, reason, card=None):
        self.ok, self.code, self.reason, self.card = ok, code, reason, card

    def __repr__(self):
        return f"<Verdict {'OK' if self.ok else 'BLOCK'} {self.code}: {self.reason}>"


def consumable(queue_root, card_path, local, now=None, today=None, audit_only=False):
    """A3 runner（與任何自主流程）唯一該問的問題。任何一關沒明確過＝不可消費。

    `audit_only=True` **只給 verify 稽核用**：跳過 HALT 那一關，好讓「用戶剛按下停止、
    正要查看發生什麼事」的時候還查得出誰塞了什麼（紅隊 M3：HALT 期間 verify 全瞎）。
    **runner 路徑永遠不准帶這個旗標**——next_card() 不帶，且有對應測試與 mutant。"""
    now = now or now_local()

    if not audit_only and halt_active(queue_root):
        return Verdict(False, "halt", "HALT 旗標存在，靜默停止")

    state, dir_machine = card_location(queue_root, card_path)
    if state is None:
        return Verdict(False, "unknown-location", f"卡片不在合法的狀態目錄下：{card_path}")
    if state not in CONSUMABLE_STATES:
        return Verdict(False, "not-ready", f"卡片在 {state}/，不是 {list(CONSUMABLE_STATES)}")

    try:
        text = read_text(card_path)
    except READ_ERRORS as e:
        # UnicodeDecodeError 是 ValueError：原版只接 OSError，一個亂碼檔就能中斷整個掃描、
        # 把後面真正的注入卡連同告警一起吃掉（紅隊 F7／M1）。
        return Verdict(False, "unreadable", f"讀不到卡片（{type(e).__name__}）：{e}")
    card = parse_card(text, card_path)
    if not card.ok:
        return Verdict(False, "schema", card.detail, card)
    if card.card_id != os.path.splitext(os.path.basename(card_path))[0]:
        return Verdict(False, "id-mismatch",
                       f"id={card.card_id!r} 與檔名 {os.path.basename(card_path)!r} 不符", card)
    if card.card_id in duplicate_card_ids(queue_root):
        return Verdict(False, "duplicate-card-id",
                       f"卡號 {card.card_id} 同時存在於多個作用中狀態，兩張都拒跑", card)
    if state == "ready" and card.machine != dir_machine:
        return Verdict(False, "misfiled",
                       f"卡片宣告 machine={card.machine}，卻放在 ready/{dir_machine}/", card)
    if not _machine_allowed(card.machine, local):
        return Verdict(False, "machine-mismatch",
                       f"這張卡是 {card.machine} 的，本機是 {local}", card)

    # claim 先算，因為 running/ 的卡「只有持有者能繼續消費」（gate R2-F7：原本 running 狀態
    # 只寫在文件上，程式對任何非 ready 路徑一律回 not-ready，等於這個狀態不存在）。
    cstate, cdetail = claim_state(card, local, now=now)
    if cstate == "malformed":
        return Verdict(False, "claim-malformed", cdetail, card)
    if state == "running" and not _running_owner_ok(cstate):
        return Verdict(False, "running-not-owned",
                       f"這張卡在 running/ 但不是本機持有（claim={cstate}：{cdetail}）", card)

    status, detail = approval_status(text, today=today)
    # `allow_auto=True` **只在這一條路徑**：機械核可（A10-001）的授權紀錄是帳本 entry
    # （帶 `source: auto`／`policy`／`gate_sha256`），而只有本函式接下來那幾關驗得到它。
    # `targets/check_approval.py` 的 CLI 與儀表板一律用預設（不認 auto，紅隊 R-9）。
    # 注意：戳記過了不等於可跑——底下的帳本／內容雜湊／機器綁定各關照樣要過。
    if not CHECK_APPROVAL.consumable(status, allow_auto=True):
        return Verdict(False, "unapproved", f"核可戳記 {status}：{detail}", card)

    lpath = ledger_path(queue_root, local)
    if os.path.exists(lpath):
        tracked = ledger_tracked_by_git(lpath)
        if premise_blocked(tracked):
            return Verdict(False, "premise-broken",
                           "核可帳本被 git 追蹤了" if tracked
                           else "查不出核可帳本有沒有被 git 追蹤（git 不可用或未知錯誤）"
                           "——「帳本不進 git」這個前提無法確認，一律拒跑", card)
    entries, err = load_ledger(lpath, local)
    if err:
        return Verdict(False, "ledger-tampered", f"核可帳本不可信：{err}", card)
    lstate, entry = card_ledger_state(entries, card.card_id, card_hash(text))
    if lstate == "no-entry":
        kind, by = resolve_no_ledger_entry(queue_root, card.card_id, card_hash(text))
        # kind 只會是兩種「擋下」——收據**永遠不授權**。這個分支寫成可定址的接縫，是為了讓
        # 「有人日後把收據當授權」這件事可以被 mutant 換回來、被 fail-open 探針證偽（M28）。
        if kind == "needs-local-approval":
            return Verdict(False, "needs-local-approval",
                           f"這張卡在 {by} 核可過，但**本機**還沒核可（帳本不跨機）；"
                           f"要在本機跑請執行 approve", card)
        if kind == "no-ledger-entry":
            return Verdict(False, "no-ledger-entry",
                           "戳記說已核可，但本機核可帳本與收據都查無此卡"
                           "（典型成因：從 remote/PR 同步進來的卡；帳本不進 git）", card)
        lstate, entry = "approved", {"card_machine": card.machine, "_source": "receipt"}
    if lstate == "revoked":
        return Verdict(False, "revoked", "本機帳本記載此卡的核可已被撤銷", card)
    if lstate == "consumed":
        return Verdict(False, "already-consumed",
                       "這張卡已經被執行過（帳本有 consume 紀錄）；要再跑一次請走 reopen 重新核可", card)
    if lstate == "content-changed":
        return Verdict(False, "content-changed",
                       "卡片內容在核可後被改過（內容雜湊與帳本不符）；"
                       "合法的修改流程是 reopen → 改 → 重新 approve", card)
    if entry.get("card_machine") != card.machine:
        return Verdict(False, "ledger-machine-mismatch",
                       f"帳本記的是 {entry.get('card_machine')} 的卡，現在卻宣告 {card.machine}", card)

    if cstate == "other":
        return Verdict(False, "claim-conflict", cdetail, card)
    return Verdict(True, "ok", f"可消費（{state}／claim={cstate}）", card)


def next_card(queue_root, local, now=None, today=None):
    """回傳 (verdict_or_None, halted)。**每張卡之前都重查 HALT**。

    掃到疑似未授權的卡會告警——原版只有 verify 會告警，而沒有任何東西排程 verify，
    等於 runner 路徑上「一律拒跑並告警」只有前半是真的（紅隊 F10）。"""
    for state, mach, path in iter_cards(queue_root, "ready"):
        if halt_active(queue_root):
            return None, True
        try:
            v = consumable(queue_root, path, local, now=now, today=today)
        except Exception as e:                     # 單張壞卡不得中斷整個佇列
            raise_alert(queue_root, "gate-error",
                        {"path": os.path.relpath(path, queue_root),
                         "error": f"{type(e).__name__}: {e}", "machine": local}, now=now)
            continue
        if v.ok:
            return v, False
        if v.code in SUSPICIOUS_CODES:
            raise_alert(queue_root, "unauthorized-ready-card",
                        {"path": os.path.relpath(path, queue_root), "code": v.code,
                         "reason": v.reason, "machine": local}, now=now)
    return None, halt_active(queue_root)


# ─────────────────────────── 告警 ───────────────────────────

def raise_alert(queue_root, kind, payload, now=None):
    d = os.path.join(queue_root, AUDIT_DIRNAME)
    os.makedirs(d, exist_ok=True)
    rec = {"at": (now or now_local()).isoformat(timespec="seconds"), "kind": kind, **payload}
    with open(os.path.join(d, ALERT_FILENAME), "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    return rec


# ─────────────────────────── 動作（CLI 用）───────────────────────────

CARD_TEMPLATE = """# {cid} {title}

<!-- APPROVAL: pending -->

```card-meta
id: {cid}
machine: any
autonomy: draft-only
budget: turns=30; minutes=45
claim: none
type: build
```

> 產生於 {date}｜狀態＝backlog。**七欄與七問全部要填**：留著括號裡的樣板字一律判不合格。

## 目標
（一句話：做完之後世界有什麼不同）

## 前置
（依賴哪張卡／什麼條件；沒有寫「無」）

## 步驟
（具體到檔案與函式層級，施工者不需再判斷「改哪裡」）

## 邊界
（明確不准碰的檔案／模組／設定；沒有寫「無」）

## 驗證
（可實跑的命令＋預期輸出關鍵行）

## 完成定義
（肉眼可查的清單，全勾才算過）

## 回滾
（git 指令或「還原哪些檔案」）

## 七問摘要
（建設型卡必填；維護型／研究型可整段刪除。冒號後面要有實質內容，至少 8 字。第 7 問＝A6 框架的「靠誰活著」）
1. 誰付錢、痛多深：
2. 贏家解剖：
3. 一句話差異：
4. 第一塊錢路徑：
5. Why now：
6. Kill/pivot 判準：
7. 靠誰活著：
"""


def cmd_new(queue_root, cid, title, now=None):
    # 卡號沒驗＝任意路徑寫入：原版 `new "../ready/mac/X"` 真的會把卡建在 ready/（紅隊 F5），
    # 讓 README 那句「AI 開卡只會落到 backlog/」當場變成假的。
    if not CARD_ID_RE.match(cid):
        print(f"⛔ 卡號不合法：{cid!r}（只允許英數與 . _ -，2–64 字）")
        return 4
    if not title.strip():
        print("⛔ 標題不得為空")
        return 4
    path = os.path.join(state_dir(queue_root, "backlog"), f"{cid}.md")
    if os.path.exists(path):
        print(f"⛔ 已存在：{path}")
        return 1
    now = now or now_local()
    write_text(path, CARD_TEMPLATE.format(cid=cid, title=title, date=now.date().isoformat()))
    print(f"✅ 已建立 {path}")
    print("   下一步：把七欄與七問填完 → 交用戶跑 `queue_gate.py approve`（需控制終端）")
    return 0


def _preflight_approval(queue_root, card_path, local, today=None):
    """兩條核可路徑（人工 `approve_card`／機械 `auto_approve_card`）**共用**的前置檢查。

    回 `(code, msg, card, text)`；`code is None` ＝全過。抽成一支的理由（A10-001 設計）：
    複製貼上會讓兩條路徑各自漂移，而這裡每一關都是紅隊抓出來的——共用之後，抽掉任何一關
    都會讓**人工路徑的既有測試**同時變紅（牙齒一顆打兩邊）。

    ⚠️ 本函式**不含 TTY**：人的那道確認只在 `approve_card` 裡，機械路徑沒有 TTY 概念
    （不是「假裝通過 TTY」）。"""
    if not os.path.exists(card_path):
        return 1, f"找不到卡片：{card_path}", None, None
    try:
        text = read_text(card_path)
    except (OSError, ValueError) as e:
        return 4, f"讀不到卡片（{type(e).__name__}）：{e}", None, None
    card = parse_card(text, card_path)
    if not card.ok:
        return 4, f"卡片不合格，拒絕核可：{card.detail}", card, text
    if card.card_id != os.path.splitext(os.path.basename(card_path))[0]:
        return 4, f"id 與檔名不符：{card.card_id!r} vs {os.path.basename(card_path)!r}", card, text
    if not _machine_allowed(card.machine, local):
        return 4, (f"這張卡指定 machine={card.machine}，但核可帳本**不跨機**——"
                   f"請到 {card.machine} 那台機器上核可（本機是 {local}）"), card, text
    # gate R2-F1：同一張 machine:any 的卡若在兩台各自核可，兩個 clone 在 git 同步前都能跑
    # ⇒ 同一張卡跑兩次。用收據擋掉「已知另一台核可過」的情況（拒絕方向，故偽造收據無利可圖）。
    others = receipt_machines(queue_root, card.card_id) - {local}
    if others:
        return 4, (f"這張卡已經在 {sorted(others)} 核可過（見 {RECEIPTS_FILENAME}）。"
                   f"同一張卡在兩台機器各自核可＝會被跑兩次。\n"
                   f"    → 要改由本機跑：先在那台 revoke，pull 到最新後再核可；"
                   f"或改用不同卡號拆成兩張卡。"), card, text
    status, _ = approval_status(text, today=today)
    if status == "approved":
        return 4, "第 3 行已經是 approved——請先確認來源；要重新核可請先 reopen", card, text
    if status == "auto":
        return 4, "第 3 行已經是機械核可（auto）——要重新核可請先 reopen", card, text
    if status != "pending":
        return 4, f"第 3 行核可欄位不合法（{status}），拒絕核可", card, text
    if card.card_id in duplicate_card_ids(queue_root):
        return 4, f"卡號 {card.card_id} 已存在於作用中狀態，拒絕核可（會造成同一張卡跑兩次）", card, text

    _, lerr = load_ledger(ledger_path(queue_root, local), local)   # 帳本可信才動任何檔案
    if lerr:
        return 4, f"核可帳本不可信，拒絕核可（先修帳本）：{lerr}", card, text
    return None, "", card, text


def approve_card(queue_root, card_path, local, tty_reader=read_tty_line, now=None, today=None):
    """核可＝寫本機帳本 ＋ 蓋戳記 ＋ 移進 ready/<machine>/ ＋ 留收據。

    **順序是先寫帳本再搬檔**：原版反過來，帳本一壞就會留下「戳記已 approved、卻沒有帳本紀錄」
    的殭屍卡——與真正的注入卡無法區分，且不能重新核可（戳記已 approved）也不能撤銷
    （帳本已磚化）（紅隊 F9）。搬檔失敗會補一筆 revoke 回滾授權。"""
    now = now or now_local()
    code, msg, card, text = _preflight_approval(queue_root, card_path, local, today=today)
    if code is not None:
        return code, msg
    lpath = ledger_path(queue_root, local)

    # **核可時把 machine: any 綁死到本機**：ready/ 裡的卡一定指名唯一一台執行機，
    # 對機看到的就是 machine-mismatch，不會兩邊都跑（gate R2-F1）。
    bound = text
    if bind_machine_on_approve(card.machine, local) != card.machine:
        bound = set_meta_field(text, "machine", bind_machine_on_approve(card.machine, local))
        card = parse_card(bound, card_path)
        if not card.ok:
            return 4, f"綁定執行機後卡片變得不合格（不該發生）：{card.detail}"
    stamped = "\n".join(
        [ln if i != APPROVAL_LINE_NO - 1 else f"<!-- APPROVAL: approved ({now.date().isoformat()}) -->"
         for i, ln in enumerate(bound.split("\n"))])
    digest = card_hash(stamped)

    if tty_reader is None:
        return 4, "沒有控制終端可用，拒絕核可（fail-closed）"
    summary = (f"\n── 核可確認 ──\n卡號 {card.card_id}｜machine={card.machine}"
               f"{'（原為 any，核可時綁定到本機）' if bound is not text else ''}｜"
               f"autonomy={card.meta['autonomy']}｜budget={card.meta['budget']}\n"
               f"標題 {text.split(chr(10))[0][2:]}\n內容指紋 {digest[:8]}\n")
    try:
        got = tty_reader(summary + f"請在**終端機**輸入指紋前 8 碼 {digest[:8]} 以確認核可（其他輸入＝取消）：")
    except NoTTY as e:
        return 4, (f"沒有控制終端可用，拒絕核可（fail-closed）：{e}\n"
                   f"    → 核可必須由用戶在真的終端機執行，這道閘就是要把它擠出自動化管道")
    if got != digest[:8]:
        return 4, f"確認字串不符（收到 {got!r}），取消核可"

    dest_dir = state_dir(queue_root, "ready", card.machine)
    dest = os.path.join(dest_dir, os.path.basename(card_path))
    if os.path.exists(dest) and os.path.abspath(dest) != os.path.abspath(card_path):
        return 4, f"目的地已有同名卡：{dest}"

    ledger_append(lpath, local, {
        "action": "approve", "card_id": card.card_id, "card_machine": card.machine,
        "content_sha256": digest, "at": now.isoformat(timespec="seconds"), "approver": "tty"})
    try:
        os.makedirs(dest_dir, exist_ok=True)
        write_text(dest, stamped)
        if os.path.abspath(dest) != os.path.abspath(card_path):
            os.unlink(card_path)
    except OSError as e:
        ledger_append(lpath, local, {
            "action": "revoke", "card_id": card.card_id, "card_machine": card.machine,
            "content_sha256": "", "at": now.isoformat(timespec="seconds"),
            "approver": "auto-rollback"})
        return 1, f"搬檔失敗，已補寫 revoke 回滾授權：{e}"
    receipt_append(queue_root, card.card_id, digest, local, now.isoformat(timespec="seconds"))
    return 0, (f"✅ 已核可並移到 {dest}\n"
               f"   執行機＝{card.machine}"
               f"{'（原 any，已綁定；對機看到會判 machine-mismatch）' if bound is not text else ''}\n"
               f"   帳本＝{lpath}（不進 git；**只在本機有效**）\n"
               f"   收據＝{receipts_path(queue_root)}（進 git，只用來分辨告警，不是授權）")


# ═══════════════ A10-001：機械核可（政策 v1，只給 maintain 類低風險卡）═══════════════
#
# 這一段是**唯一**不需要人按鍵就能把卡升進 ready/ 的路徑。它刻意做成一條獨立的路：
#   - 不呼叫 `approve_card`、不碰 `tty_reader`、不給任何既有公開函式加「跳過 TTY」參數
#     （公開 API 上的非業務參數就是接縫——A3-001 r3-F1 同型）；
#   - 與人工路徑共用的只有 `_preflight_approval()` 與帳本交易內核 `ledger_commit()`，
#     那兩者本來就沒有 TTY 概念；
#   - 帳本 entry **沿用既有契約**（`action: approve`／`card_id`／`card_machine`／
#     `content_sha256`／`at`），再加 `source: auto`／`policy`／`gate_sha256`／`reasons`
#     ——既有消費器（`card_ledger_state`／`consumable`）一個字都不用改就吃得下（r1-F4）。
#
# **強制力誠實條款**：帳本仍然沒有金鑰（README 那節原封不動）。本段對「有本機寫入權的
# 互動 agent」不是牆；它是機制的對象是 **runner 自己與它生出的卡片 session**——政策程式碼
# 在凍結清單內（改它要人重凍重釘），卡片 session 對 `queue/**` 沒有寫入權（A2-002 能力消除）。

POLICY_VERSION = "v1"
AUTO_APPROVER = "policy-" + POLICY_VERSION
NO_AUTO_APPROVE_FILENAME = "NO-AUTO-APPROVE"
AUTO_MAX_PER_DAY = 3              # 條件 f：本機當日機械核可上限
AUTO_MAX_TURNS = 20               # 條件 b：預算上限（schema 60／480 的三分之一；1 步卡實測 8 輪、4 步 16 輪——A1-003）
AUTO_MAX_MINUTES = 60
AUTO_BREAKER_WINDOW_DAYS = 7      # 條件 g：熔斷觀察窗
AUTO_BREAKER_FAILURES = 2         # 條件 g：窗內幾張 auto 卡失敗就停掉自動核可
AUTO_BAD_RESULTS = frozenset({"failed", "blocked"})
AUTO_GOOD_RESULTS = frozenset({"done", "review"})

# 條件 e 的紅線字面清單。**定位是【摩擦】不是牆**（換行／同義詞／編碼都繞得過）——
# 真牆是 A11-001 的 OS 沙盒（無網路、只能寫自己的工作副本、讀不到秘密）與 A2-002 的權限包。
# 它負責的是「看起來沾紅線的卡留給人看」，誤留的成本遠低於誤放。**只准加嚴，不准放寬**。
# 每列＝(代號, 正規表示式, 是否區分大小寫)。短字母 token 一律加詞界，否則 `IG` 會命中
# 「design」、`LINE` 會命中「inline」，等於每張卡都不合格＝這條政策從來不會通過。
DENY_TOKENS_V1 = (
    ("trading-bot-runner", r"runner\.py", False),
    ("trading-bot-broker", r"broker\.py", False),
    ("trading-bot-multi", r"multi_runner", False),
    ("deploy-dir", r"deploy", False),
    ("vps-live", r"203\.0\.113\.10", False),
    ("vps-piggy", r"203\.0\.113\.20", False),
    ("vps-user", r"trader@", False),
    # 紅隊 2026-09-12 F7：只認 `~/.claude` 會漏掉更自然的寫法（`$HOME/.claude/settings.json`、`HOME/.claude`）
    ("harness-home", r"(?:~|\$?\{?HOME\}?)/\.claude", False),
    ("harness-dot", r"dot-claude", False),
    # `queue/` 路徑：例外只留「指名某張卡的 backlog 檔」（卡片提到自己住的地方不算沾）。
    # 紅隊 2026-09-12 F7 的兩個反例都在這裡修掉：
    #   ①原版要求前綴 `hq/`，但卡片 session 的 cwd **就是** hq 副本根 ⇒ 它會寫的是 `queue/ready/mac/`
    #     （不帶 `hq/`）⇒ 原版零命中。現在 `hq/` 變成可選，且前面不得接路徑字元（避免命中無關的 `…squeue/`）。
    #   ②原版的 `(?!backlog/)` 把 `hq/queue/backlog/../ready/mac/x.md` 整串放行。現在例外收窄成
    #     「`backlog/` 後面直接是一個 `.md` 檔名」，`..` 與再一層目錄都不符 ⇒ 照樣命中。
    ("hq-queue", r"(?<![A-Za-z0-9._/-])(?:hq/)?queue/(?!backlog/[A-Za-z0-9._-]*\.md\b)", False),
    ("approvals", r"\.approvals", False),
    ("frozen-manifest", r"frozen-manifest", False),
    ("runner-profile", r"runner-profile", False),
    ("secret-env", r"\.env\b", False),
    ("secret-pem", r"\.pem\b", False),
    ("secret-key", r"\.key\b", False),
    ("secret-word", r"secrets", False),
    ("secret-ssh", r"\.ssh\b", False),
    ("verb-push", r"\bpush\b", False),
    ("verb-ssh", r"\bssh\b", False),
    ("verb-scp", r"\bscp\b", False),
    ("verb-rsync", r"\brsync\b", False),
    ("verb-rmrf", r"rm\s+-rf", False),
    ("verb-publish", r"publish", False),
    ("verb-clasp", r"\bclasp\b", False),
    ("verb-gh", r"\bgh\s", False),
    ("verb-curl", r"\bcurl\b", False),
    ("verb-wget", r"\bwget\b", False),
    ("send-ig", r"\bIG\b", True),
    ("send-instagram", r"instagram", False),
    ("send-youtube", r"youtube", False),
    ("send-telegram", r"telegram", False),
    ("send-line", r"\bLINE\b", True),
    ("send-email", r"e-?mail", False),
    ("send-post-cjk", r"寄", False),
)

# 字元集**刻意與 runner 的 `CARD_PROJECT_RE` 一致**（`[a-z0-9-]`，不含點與底線）：
# 兩邊若用不同的字元集，`project: hq.evil` 這種寫法在兩邊會解出不同答案（紅隊 2026-09-12 F2 的同型）。
PROJECT_DECL_RE = re.compile(
    r"(?m)^[ \t]*(?:[-*][ \t]*)?`?project`?[ \t]*[:：][ \t]*`?([a-z0-9][a-z0-9-]*)`?[ \t]*$")


def _compiled_deny_tokens(tokens=None):
    out = []
    for key, pat, cased in (tokens if tokens is not None else DENY_TOKENS_V1):
        out.append((key, re.compile(pat, 0 if cased else re.IGNORECASE)))
    return out


def deny_token_hits(text, tokens=None):
    """回傳命中的紅線字面代號（排序、去重）。空清單＝沒沾。"""
    hits = {key for key, rx in _compiled_deny_tokens(tokens) if rx.search(text or "")}
    return sorted(hits)


def no_auto_approve_path(queue_root):
    return os.path.join(queue_root, NO_AUTO_APPROVE_FILENAME)


def no_auto_approve(queue_root):
    """開關檔在不在。用 `lexists`：懸空 symlink 也算數（同 HALT 的處理）。

    **兩個 root 都查**（紅隊 2026-09-12 F8）：傳進來的，以及本程式所在的正典佇列。
    理由與 `halt_active` 逐字相同——否則指向副本的 `--queue-root` 就能繞過真佇列的開關。
    README 把這個開關與 HALT 並列成緊急停止手段，兩者的防護強度就不該不一樣。"""
    return (os.path.lexists(no_auto_approve_path(queue_root))
            or os.path.lexists(no_auto_approve_path(QUEUE_ROOT)))


def _git_query(args, cwd, timeout=10):
    """跑一個唯讀 git 查詢，回 stdout（strip 過）或 None（不可用／非零退出）。"""
    try:
        p = subprocess.run(["git", "-C", cwd] + list(args),
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def card_matches_head_blob(card_path):
    """條件 j：卡檔**已被 git 追蹤**且工作樹 bytes == `HEAD:<path>` 的 blob。回 (ok, detail)。

    為什麼不是查作者（r1-F3）：`git commit --author` 誰都能覆寫，而 runner-profile 允許
    卡片 session 跑 `git commit`。改成比對 blob 之後，證明的是「這張卡就是某個已提交物件的
    原樣」——配合權限包 deny 卡片 session 寫 `queue/**`，卡片 session 既不能新增也不能改寫卡。

    **誠實邊界**：本條證明的是「不是卡片 session 現寫的、也沒有未提交的修改」，
    **不證明是人寫的**——互動 Claude session 開的卡照樣合格，那正是用戶要的自主規劃。
    git 問不出答案（不可用／逾時／不在 repo 內）一律判不合格（fail-closed）。"""
    d = os.path.dirname(os.path.abspath(card_path))
    base = os.path.basename(card_path)
    rel = _git_query(["ls-files", "--full-name", "--error-unmatch", "--", base], d)
    if not rel:
        return False, "卡檔未被 git 追蹤，或 git 問不出答案"
    rel = rel.splitlines()[0].strip()
    head = _git_query(["rev-parse", "HEAD:" + rel], d)
    if not head or not re.fullmatch(r"[0-9a-f]{40}", head):
        return False, f"取不到 HEAD:{rel} 的 blob（卡片尚未 commit？）"
    cur = _git_query(["hash-object", "--", os.path.abspath(card_path)], d)
    if not cur or not re.fullmatch(r"[0-9a-f]{40}", cur):
        return False, "算不出工作樹的 blob 雜湊"
    if cur != head:
        return False, f"工作樹內容與 HEAD:{rel} 不符（有未 commit 的修改）"
    return True, f"bytes == HEAD:{rel}"


def auto_ledger_entries(entries):
    """帳本裡的機械核可紀錄（只認 `source: auto` 的 approve 筆）。"""
    return [e for e in entries
            if e.get("action") == "approve" and e.get("source") == "auto"]


def _entry_date(entry):
    try:
        return parse_iso(entry.get("at", "")).date()
    except (ValueError, TypeError):
        return None


def auto_count_today(entries, today):
    return sum(1 for e in auto_ledger_entries(entries) if _entry_date(e) == today)


def card_result_from_audit(audit_rows, card_id):
    """從 runner audit 取這張卡的結果，**單調取壞**：見過 failed／blocked 就是壞的，之後的成功不覆蓋。
    回 done／review／failed／blocked／None。

    None＝結果未知（還在跑、audit 缺行、或根本沒跑）——**不計入**熔斷（保守方向是「不知道就不算失敗」，
    因為未知最常見的成因是卡還在 running/）。

    **為什麼不是「取最後一次」**（紅隊 2026-09-12，medium）：`.audit/runner.jsonl` 沒有雜湊鏈，
    `read_audit` 只在**中段**壞行時拒讀，合法 JSON 的**追加行完全不檢查** ⇒ 對一張失敗的卡在檔尾補一行
    `{"event":"card-completed","card_id":"X","outcome":"done"}` 就能把它從熔斷計數裡洗掉，
    連帳本都不用碰。改成單調取壞之後，追加只能讓結果更壞、不能更好——**這條防線因此只能被「刪行」打，
    而刪行會讓中段毀損被 `read_audit` 抓到**。
    ⚠️ 誠實邊界：這不是把 audit 變成可信來源，只是把可繞的方向從兩邊收成一邊；熔斷的結果側仍是
    【摩擦】不是牆（README「機械核可」節已明列）。"""
    out = None
    for r in audit_rows or []:
        if r.get("card_id") != card_id:
            continue
        ev = r.get("event")
        if out in AUTO_BAD_RESULTS:
            continue                      # 已經是壞的：後面的紀錄不得把它洗成好的
        if ev == "card-completed":
            out = r.get("outcome") if r.get("outcome") in AUTO_GOOD_RESULTS else out
        elif ev == "card-failed":
            out = "failed"
        elif ev == "card-blocked":
            out = "blocked"
    return out


def auto_breaker_state(entries, audit_rows, now, window_days=AUTO_BREAKER_WINDOW_DAYS,
                       threshold=AUTO_BREAKER_FAILURES):
    """條件 g 的計數：近 N 天被機械核可的卡，有幾張結果落在 {failed, blocked}。

    回 (tripped, bad_card_ids)。主鍵是**帳本** entries（有雜湊鏈與錨點），
    結果才去 audit 連——`.audit/runner.jsonl` 沒有雜湊鏈，任何以本 uid 執行的程序都能追加一行，
    所以**結果那一半是【摩擦】不是牆**（README「機械核可」節已逐字寫出這件事；
    2026-09-12 之前這句註解宣稱「已在 README 明列」而 README 其實沒有——假引用已修）。
    收窄的做法見 `card_result_from_audit`（單調取壞）。"""
    cutoff = (now.date() - datetime.timedelta(days=window_days))
    bad, seen = [], set()
    for e in auto_ledger_entries(entries):
        d = _entry_date(e)
        if d is None or d < cutoff:
            continue
        cid = e.get("card_id")
        if not cid or cid in seen:
            continue
        seen.add(cid)
        if card_result_from_audit(audit_rows, cid) in AUTO_BAD_RESULTS:
            bad.append(cid)
    return (len(bad) >= threshold), sorted(bad)


def declared_project(sections, full_text=None):
    """條件 k：`## 邊界` 裡**恰好一個** `project: <名字>` 宣告。回 (name, detail)。

    **不在這裡驗專案白名單**：白名單是 runner 的 `SANDBOX_PROJECTS`，兩邊各存一份必然漂移。
    宣告了不存在的專案 ⇒ runner 開跑時判 `no-project` ⇒ 卡 blocked ⇒ 計入熔斷（自我設限）。

    給了 `full_text` 就**多驗一關：全檔只有這一個 project 宣告**（紅隊 2026-09-12 F2，high）。
    原版只看 `## 邊界`，而 runner 的 `card_project()` 是**全檔 search 取第一個** ⇒ 一張卡可以在
    `## 目標` 寫 `- project: trading-bot`、在 `## 邊界` 寫 `- project: hq`：政策看到 hq 而放行，
    runner 卻去 trading-bot 開副本。人審 audit 與 `## 邊界` 看到的都不是真正被動的那個專案。
    兩支解析短期內無法合一（gate 與 runner 各自獨立載入），所以這裡要求**全檔一致**——
    只要出現第二個不同的宣告就不合格，兩邊就不可能解出不同答案。"""
    body = (sections or {}).get("邊界")
    if not body:
        return None, "卡片沒有 ## 邊界 章節"
    names = PROJECT_DECL_RE.findall("\n".join(body) if isinstance(body, list) else str(body))
    if not names:
        return None, "## 邊界 沒有宣告 project:"
    if len(set(names)) != 1:
        return None, f"## 邊界 宣告了多個 project：{sorted(set(names))}"
    if full_text is not None:
        everywhere = set(PROJECT_DECL_RE.findall(full_text))
        if everywhere != {names[0]}:
            return None, (f"卡片其他地方還宣告了不同的 project：{sorted(everywhere)}"
                          f"（runner 取的是全檔第一個，與 ## 邊界 的 {names[0]!r} 不一致就不放行）")
    return names[0], names[0]


# ── 政策 v1 的十一條，每條一個純函式（抽掉任一條都會有對應測試變紅）──

def _pol_a_type(c):
    if (c["meta"] or {}).get("type") != "maintain":
        return f"a: type={(c['meta'] or {}).get('type')!r} 不是 maintain（build／research 一律留給人）"
    return None


def _pol_b_budget(c):
    turns, minutes = c["card"].budget()
    if not (1 <= turns <= AUTO_MAX_TURNS) or not (1 <= minutes <= AUTO_MAX_MINUTES):
        return (f"b: budget turns={turns}／minutes={minutes} 超出機械核可上限"
                f"（≤{AUTO_MAX_TURNS}／≤{AUTO_MAX_MINUTES}）")
    return None


def _pol_c_machine(c):
    if (c["meta"] or {}).get("machine") != c["machine"]:
        return (f"c: machine={(c['meta'] or {}).get('machine')!r} 不是本機 {c['machine']!r}"
                f"（`any` 刻意留給人：兩台各自機械核可同一張 any 卡＝順序重跑）")
    return None


def _pol_d_schema(c):
    if not c["card"].ok:
        return f"d: 卡片 schema 不合格：{c['card'].detail}"
    if c["card"].card_id != os.path.splitext(os.path.basename(c["card_path"]))[0]:
        return "d: id 與檔名不符"
    return None


def _pol_e_deny_tokens(c):
    hits = deny_token_hits(c["text"])
    if hits:
        return "e: 命中紅線字面（留給人看）：" + "、".join(hits)
    return None


def _pol_f_daily_cap(c):
    n = auto_count_today(c["ledger_entries"], c["today"])
    if n >= AUTO_MAX_PER_DAY:
        return f"f: 本機今天已機械核可 {n} 張（上限 {AUTO_MAX_PER_DAY}）"
    return None


def _pol_g_breaker(c):
    if c.get("auto_suspended") is not False:
        return ("g: 機械核可處於暫停狀態（旗標存在），或呼叫端沒給暫停狀態＝問不出來"
                "——一律留 pending")
    tripped, bad = auto_breaker_state(c["ledger_entries"], c["audit_rows"], c["now"])
    if tripped:
        return f"g: 熔斷——近 {AUTO_BREAKER_WINDOW_DAYS} 天機械核可的卡有 {len(bad)} 張失敗：{bad}"
    return None


def _pol_h_switch(c):
    if no_auto_approve(c["queue_root"]):
        return f"h: 開關檔存在（{NO_AUTO_APPROVE_FILENAME}）⇒ 本機不做機械核可"
    return None


def _pol_i_allow_window(c):
    if c.get("allow_window_open") is not False:
        return ("i: 一鍵全允窗口開著，或呼叫端沒給窗口狀態＝問不出來——本輪不機械核可"
                "（第一道是 allow_hook 對 HQ_QUEUE_RUNNER 棄權，這是第二道）")
    return None


def _pol_j_blob(c):
    ok, detail = card_matches_head_blob(c["card_path"])
    if not ok:
        return f"j: 卡片內容未綁定到已提交的 blob：{detail}"
    return None


def _pol_k_project(c):
    name, detail = declared_project(c["card"].sections, full_text=c["text"])
    if not name:
        return f"k: {detail}"
    return None


POLICY_V1_CHECKS = (
    ("a", "type: maintain", _pol_a_type),
    ("b", "預算上限", _pol_b_budget),
    ("c", "執行機＝本機", _pol_c_machine),
    ("d", "schema 合格", _pol_d_schema),
    ("e", "紅線字面零命中", _pol_e_deny_tokens),
    ("f", "當日上限", _pol_f_daily_cap),
    ("g", "熔斷未觸發", _pol_g_breaker),
    ("h", "開關未關閉", _pol_h_switch),
    ("i", "一鍵全允窗口未開", _pol_i_allow_window),
    ("j", "內容綁定 HEAD blob", _pol_j_blob),
    ("k", "宣告單一 project", _pol_k_project),
)


class _Policy:
    """把十一條寫成**資料**而不是一長串 if：牙齒證明才打得到「抽掉某一條」這件事。

    任何一條不過＝**留 pending 給人**（不是拒卡、不是 cancel）——卡還在 backlog，
    人照樣可以用 `approve` 走人工路徑。"""

    def __init__(self, version, checks):
        self.version, self.checks = version, tuple(checks)

    def auto_eligible(self, card_text, meta, machine, today, ledger_entries, audit_rows,
                      queue_root, *, card=None, card_path="", now=None,
                      allow_window_open=None, auto_suspended=None):
        c = {"text": card_text, "meta": meta, "machine": machine, "today": today,
             "ledger_entries": ledger_entries or [], "audit_rows": audit_rows or [],
             "queue_root": queue_root, "card": card if card is not None else parse_card(card_text, card_path),
             "card_path": card_path, "now": now or now_local(),
             "allow_window_open": allow_window_open, "auto_suspended": auto_suspended}
        reasons = []
        for key, _label, fn in self.checks:
            try:
                r = fn(c)
            except Exception as e:      # noqa: BLE001 — 政策檢查自己爆掉＝問不出答案＝不合格
                r = f"{key}: 檢查拋出例外（{type(e).__name__}: {e}）"
            if r:
                reasons.append(r)
        return (not reasons), reasons


POLICY_V1 = _Policy(POLICY_VERSION, POLICY_V1_CHECKS)


def auto_stamp_line(date_obj, policy=POLICY_VERSION):
    return f"<!-- APPROVAL: auto ({date_obj.isoformat()}; policy={policy}) -->"


def auto_approve_card(queue_root, card_path, local, gate_sha256, *,
                      check_approval_sha256=None, audit_rows=None,
                      allow_window_open=None, auto_suspended=None,
                      now=None, today=None, dry_run=False):
    """機械核可一張卡。回 `(code, status, reasons)`。

    status ∈ {auto（已核可並搬進 ready/）, eligible（dry-run，零寫入）, pending（留給人，附原因）}。
    code：0＝正常（含 pending）；4＝呼叫端給的前提不成立（gate 雜湊對不上）。
    真正的故障（帳本壞掉、鎖不到）以 `GateError` 拋出——由呼叫端（runner）audit 成
    `auto-approve-error` 並跳過這張卡，不影響其他卡與本輪執行。

    **不經 TTY、不呼叫 `approve_card`**：人的路徑一個字都沒改。"""
    now = now or now_local()
    today = today or now.date()
    if not (isinstance(gate_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", gate_sha256)):
        # 帳本要記「當時執行的政策程式碼是哪一份」。這個值只能由 runner 從本輪信任根釘選 map 傳進來
        # ——`inspect.getsource` 會重讀磁碟，驗證後被換檔就記成錯的（紅隊 R-10）。
        return 4, "pending", ["gate_sha256 缺漏或格式不合法——機械核可拒絕在不知道自己是哪一版時放行"]
    # **自驗，不只驗格式**（紅隊 2026-09-12 F10）：`__source_sha256__` 由 runner 的
    # `_exec_verified_source` 在執行本模組的那份 bytes 之後設上。有它就必須相符——否則
    # 「當時跑的是哪一版政策」這個唯一稽核欄位只是呼叫端的片面斷言（`"0"*64` 也會被收下）。
    own = globals().get("__source_sha256__")
    if own is not None and gate_sha256 != own:
        return 4, "pending", [f"gate_sha256 與本模組實際執行的 bytes 不符（{own[:12]}≠{gate_sha256[:12]}）"]
    if check_approval_sha256 is not None and check_approval_sha256 != CHECK_APPROVAL_SHA256:
        return 4, "pending", [f"check_approval.py 執行中的 bytes 與釘選基準不符"
                              f"（{CHECK_APPROVAL_SHA256[:12]}≠{str(check_approval_sha256)[:12]}）"]
    if halt_active(queue_root):
        return 0, "pending", ["HALT 旗標存在"]

    code, msg, card, text = _preflight_approval(queue_root, card_path, local, today=today)
    if code is not None:
        return 0, "pending", [f"前置檢查未過：{msg}"]

    entries, lerr = load_ledger(ledger_path(queue_root, local), local)
    if lerr:                                   # _preflight_approval 已經擋過，這裡是防禦性重查
        raise GateError(f"核可帳本不可信，拒絕機械核可：{lerr}")
    ok, reasons = POLICY_V1.auto_eligible(
        text, card.meta, local, today, entries, audit_rows, queue_root,
        card=card, card_path=card_path, now=now,
        allow_window_open=allow_window_open, auto_suspended=auto_suspended)
    if not ok:
        return 0, "pending", reasons
    if dry_run:
        return 0, "eligible", []

    # 綁定執行機：與人工路徑**同一支函式、同一個語意**。條件 c 已經要求 machine == 本機，
    # 所以實際上這裡永遠是 no-op。
    # ⚠️ 這裡原本是 `raise GateError("條件 c 應該已經擋下")` 當第二道——**刻意拿掉**
    # （紅隊 2026-09-12 鏡頭 B F-5）：那個 raise 讓「抽掉條件 c ⇒ 測試變紅」變成**例外紅**而不是
    # 斷言紅，也就是說 A10-c 那顆牙齒證明的是「防禦性 raise 會爆」，不是「條件 c 是那道閘」。
    # 現在照人工路徑綁定 ⇒ 抽掉 c 之後 `machine: any` 的卡會真的被機械核可（那正是 c 要防的），
    # 測試因此是斷言紅。防線只留一道、但那一道是真的、而且可證偽。
    bound = text
    if bind_machine_on_approve(card.machine, local) != card.machine:
        bound = set_meta_field(text, "machine", bind_machine_on_approve(card.machine, local))
        card = parse_card(bound, card_path)
        if not card.ok:
            return 0, "pending", [f"綁定執行機後卡片變得不合格（不該發生）：{card.detail}"]
    stamped = "\n".join(
        [ln if i != APPROVAL_LINE_NO - 1 else auto_stamp_line(today)
         for i, ln in enumerate(bound.split("\n"))])
    digest = card_hash(stamped)

    dest_dir = state_dir(queue_root, "ready", card.machine)
    dest = os.path.join(dest_dir, os.path.basename(card_path))
    if os.path.exists(dest) and os.path.abspath(dest) != os.path.abspath(card_path):
        return 0, "pending", [f"目的地已有同名卡：{dest}"]

    lpath = ledger_path(queue_root, local)
    ledger_append(lpath, local, {
        "action": "approve", "card_id": card.card_id, "card_machine": card.machine,
        "content_sha256": digest, "at": now.isoformat(timespec="seconds"),
        "approver": AUTO_APPROVER, "source": "auto", "policy": POLICY_VERSION,
        "gate_sha256": gate_sha256, "reasons": []})
    try:
        os.makedirs(dest_dir, exist_ok=True)
        write_text(dest, stamped)
        if os.path.abspath(dest) != os.path.abspath(card_path):
            os.unlink(card_path)
    except OSError as e:
        # 與人工路徑同樣的回滾：授權已經寫進帳本，檔案沒搬成功 ⇒ 立刻補 revoke。
        # **誠實邊界**（紅隊 2026-09-12 F9）：這只涵蓋 OSError。兩種殘留仍然可能：
        #   ①`write_text(dest)` 成功但 `unlink(src)` 失敗 ⇒ 同卡號同時在 backlog/ 與 ready/，
        #     `duplicate_card_ids` 會讓兩邊都拒 ⇒ 卡卡死等人處理（安全方向，但要人動手）。
        #   ②帳本寫完、檔案還沒寫，行程被 SIGKILL／斷電 ⇒ 帳本有一筆孤兒 approve，
        #     卡還在 backlog 且戳記仍是 pending ⇒ 下一輪會重新核可、再追加一筆，
        #     等於當日上限被同一張卡吃掉兩格（不會放行不該放行的卡）。
        ledger_append(lpath, local, {
            "action": "revoke", "card_id": card.card_id, "card_machine": card.machine,
            "content_sha256": "", "at": now.isoformat(timespec="seconds"),
            "approver": "auto-rollback", "source": "auto", "policy": POLICY_VERSION})
        return 1, "pending", [f"搬檔失敗，已補寫 revoke 回滾授權：{e}"]
    try:
        receipt_append(queue_root, card.card_id, digest, local, now.isoformat(timespec="seconds"))
    except OSError as e:
        # 收據寫不進去**不是**授權問題（收據進 git、從來就不是授權），但**不得讓 audit 說謊**
        # （紅隊 2026-09-12 F6）：原版讓例外穿出去，runner 只會記一筆 `auto-approve-error`，
        # 而卡其實已經核可並進了 ready/ ⇒ 稽核紀錄往不安全的方向失真。改成照實回 "auto" 並附註。
        return 0, "auto", [f"⚠️ 收據寫入失敗（不影響授權，但跨機告警分辨會少一筆）：{e}"]
    return 0, "auto", []


def revoke_card(queue_root, card_id, local, tty_reader=read_tty_line, now=None):
    now = now or now_local()
    if tty_reader is None:
        return 4, "沒有控制終端可用，拒絕撤銷（fail-closed）"
    try:
        got = tty_reader(f"要撤銷 {card_id} 的核可請輸入卡號：")
    except NoTTY as e:
        return 4, f"沒有控制終端可用，拒絕撤銷：{e}"
    if got != card_id:
        return 4, "輸入不符，取消"
    ledger_append(ledger_path(queue_root, local), local, {
        "action": "revoke", "card_id": card_id, "card_machine": "", "content_sha256": "",
        "at": now.isoformat(timespec="seconds"), "approver": "tty"})
    return 0, f"✅ 已撤銷 {card_id}（帳本追加 revoke，該卡即刻不可消費）"


def reopen_card(queue_root, card_path, local, now=None):
    """把卡退回 backlog：戳記改回 pending ＋ 帳本補 revoke。**不需終端機**（往安全方向走）。

    存在理由是可用性：原版沒有這條路徑，於是「改卡片一個錯字」的唯一修法就是**手改第 3 行**——
    等於在訓練用戶養成手改核可戳記的肌肉記憶，而那正是整個設計最不想要的（紅隊 M10）。"""
    now = now or now_local()
    if not os.path.exists(card_path):
        return 1, f"找不到卡片：{card_path}"
    try:
        text = read_text(card_path)
    except (OSError, ValueError) as e:
        return 4, f"讀不到卡片（{type(e).__name__}）：{e}"
    card = parse_card(text, card_path)
    cid = card.card_id or os.path.splitext(os.path.basename(card_path))[0]
    lines = text.split("\n")
    if len(lines) >= APPROVAL_LINE_NO:
        lines[APPROVAL_LINE_NO - 1] = "<!-- APPROVAL: pending -->"
    dest = os.path.join(state_dir(queue_root, "backlog"), f"{cid}.md")
    if os.path.exists(dest) and os.path.abspath(dest) != os.path.abspath(card_path):
        return 4, f"backlog 已有同名卡：{dest}"
    write_text(dest, "\n".join(lines))
    if os.path.abspath(dest) != os.path.abspath(card_path):
        os.unlink(card_path)
    try:
        ledger_append(ledger_path(queue_root, local), local, {
            "action": "revoke", "card_id": cid, "card_machine": card.machine or "",
            "content_sha256": "", "at": now.isoformat(timespec="seconds"), "approver": "reopen"})
    except GateError as e:
        return 1, f"卡已退回 {dest}，但帳本追加 revoke 失敗（請修帳本）：{e}"
    return 0, f"✅ {cid} 已退回 backlog 並撤銷核可；改完再跑一次 approve"


CANCEL_PLACEHOLDERS = {"", "-", "--", "todo", "TODO", "待填", "無", "n/a", "na"}


def cancel_card(queue_root, card_path, local, reason, now=None):
    """**撤案**：把一張 backlog 卡移到 cancelled/，理由必填。不寫帳本、不記 consume。

    為什麼要獨立一個終點狀態，而不是丟 done/：
    done/ 的語意是「跑完了」，帳本裡有一筆 consume 為證。撤案的卡**一步都沒跑**，
    缺口通常還在。兩者共用 done/ 的後果 2026-08-30 就發生過——weekly.py 產的三張
    W-*-light 空殼草稿被撤案後歸進 done/，隔天健檢長報表把「從沒執行」讀成「已完成」，
    而那三張裡有一張正是 personal-finance 停擺 39 天的那件事。

    **只收 backlog/ 的卡**是刻意的：已核可的卡要先 `reopen`（那條路會在帳本補 revoke），
    否則帳本會留著 approved 而卡已消失，之後同內容重新出現在 ready/ 就會被判可消費。
    撤案不是永久封殺——缺口還在就重新開卡走正規核可。"""
    now = now or now_local()
    if not os.path.exists(card_path):
        return 1, f"找不到卡片：{card_path}"
    state, _ = card_location(queue_root, card_path)
    if state != "backlog":
        hint = ("先跑 reopen 退回 backlog（會在帳本補 revoke），再 cancel"
                if state in ("ready", "running") else
                f"{state}/ 是終點，不該再撤案" if state else "認不出這張卡在哪個狀態")
        return 4, f"只能撤 backlog/ 的卡，這張在 {state or '?'}/ ——{hint}"
    text_reason = (reason or "").strip()
    if text_reason.lower() in CANCEL_PLACEHOLDERS or len(text_reason) < 4:
        return 4, "撤案理由必填且不得是樣板字（至少 4 個字，說清楚為什麼不做）"
    try:
        text = read_text(card_path)
    except (OSError, ValueError) as e:
        return 4, f"讀不到卡片（{type(e).__name__}）：{e}"
    card = parse_card(text, card_path)
    cid = card.card_id or os.path.splitext(os.path.basename(card_path))[0]
    dest = os.path.join(state_dir(queue_root, "cancelled"), f"{cid}.md")
    if os.path.exists(dest) and os.path.abspath(dest) != os.path.abspath(card_path):
        return 4, f"cancelled/ 已有同名卡：{dest}"
    note = (f"\n---\n> **撤案 {now.date().isoformat()}**（{local}）：{text_reason}\n"
            f"> ⚠️ 撤案≠完成：本卡從未被核可、也從未執行，缺口若還在請重新開卡。\n")
    os.makedirs(state_dir(queue_root, "cancelled"), exist_ok=True)
    write_text(dest, text.rstrip("\n") + "\n" + note)
    if os.path.abspath(dest) != os.path.abspath(card_path):
        os.unlink(card_path)
    return 0, f"✅ {cid} 已撤案並移到 cancelled/（未核可、未執行，不計入 done）→ {dest}"


def claim_card(queue_root, card_path, local, now=None, today=None):
    """宣告執行權。先過完整 consumable，再 compare-and-set 寫入。

    ⚠️ 誠實話：這是**偵測**不是互斥。同一台機器上兩個 runner 幾乎同時跑，兩邊都可能拿到
    可消費判定（紅隊 M12）。單機真正的單實例保證＝A3 的 lockfile，不在本卡範圍。"""
    now = now or now_local()
    v = consumable(queue_root, card_path, local, now=now, today=today)
    if not v.ok:
        return 4, f"不可消費，拒絕認領：[{v.code}] {v.reason}"
    st, detail = claim_state(v.card, local, now=now)
    state, _ = card_location(queue_root, card_path)
    if st == "self" and state == "running":
        return 0, f"本機已持有且已在 running/（{detail}）"
    stamped = set_claim(v.card.text, f"{local}@{now.replace(microsecond=0).isoformat()}")
    dest = os.path.join(state_dir(queue_root, "running"), f"{v.card.card_id}.md")
    if os.path.exists(dest) and os.path.abspath(dest) != os.path.abspath(card_path):
        return 4, f"running/ 已有同名卡：{dest}"
    os.makedirs(state_dir(queue_root, "running"), exist_ok=True)
    write_text(dest, stamped)
    if os.path.abspath(dest) != os.path.abspath(card_path):
        os.unlink(card_path)
    after = parse_card(read_text(dest), dest)                # compare-and-set 的 set 後複核
    st2, _ = claim_state(after, local, now=now)
    if st2 != "self":
        return 4, f"認領寫入後複核失敗（現在是 {st2}）——可能有另一個 runner 同時在寫"
    return 0, f"✅ {local} 已認領 {v.card.card_id} 並移到 running/（原狀態 {st}）→ {dest}"


def release_card(queue_root, card_path, local, now=None):
    if not os.path.exists(card_path):
        return 1, f"找不到卡片：{card_path}"
    try:
        card = parse_card(read_text(card_path), card_path)
    except (OSError, ValueError) as e:
        return 4, f"讀不到卡片（{type(e).__name__}）：{e}"
    if not card.ok:
        return 4, f"卡片不合格：{card.detail}"
    st, detail = claim_state(card, local, now=now)
    if st == "other":
        return 4, f"這張卡由別台機器持有，拒絕代為釋放：{detail}"
    write_text(card_path, set_claim(card.text, CLAIM_NONE))
    return 0, f"✅ 已釋放 {card.card_id}"


def complete_card(queue_root, card_path, local, to="done", now=None):
    """收工：把卡移到 review/ 或 done/，並在帳本記一筆 consume。

    consume 是**防重放**用的：沒有它，核可就是一張無限次票券——卡跑完搬到 done/，
    只要 `git revert` 掉那個 commit、合併舊分支、或對機用過期快照覆蓋，卡片就會重新出現在
    ready/ 且內容雜湊完全相符，於是又可以跑一次（紅隊 F4／B2，兩位獨立抓到）。"""
    now = now or now_local()
    if to not in ("review", "done"):
        return 4, f"--to 只能是 review 或 done，收到 {to!r}"
    if not os.path.exists(card_path):
        return 1, f"找不到卡片：{card_path}"
    try:
        text = read_text(card_path)
    except (OSError, ValueError) as e:
        return 4, f"讀不到卡片（{type(e).__name__}）：{e}"
    card = parse_card(text, card_path)
    if not card.ok:
        return 4, f"卡片不合格：{card.detail}"
    lpath = ledger_path(queue_root, local)
    dest = os.path.join(state_dir(queue_root, to), f"{card.card_id}.md")
    if os.path.exists(dest) and os.path.abspath(dest) != os.path.abspath(card_path):
        return 4, f"{to}/ 已有同名卡：{dest}"
    reason = {}

    def build(entries):
        """狀態檢查放在**鎖內**重做：鎖外看到的 approved 可能已經過期（gate R2-F3）。"""
        lstate, _ = card_ledger_state(entries, card.card_id, card_hash(text))
        if lstate != "approved":
            reason["why"] = lstate
            return None
        return {"action": "consume", "card_id": card.card_id, "card_machine": card.machine,
                "content_sha256": card_hash(text), "at": now.isoformat(timespec="seconds"),
                "approver": f"complete->{to}"}

    entry, err = ledger_commit(lpath, local, build)
    if err:
        return 4, f"核可帳本不可信，拒絕收工：{err}"
    if entry is None:
        return 4, f"這張卡在本機帳本的狀態是 {reason.get('why')}，不是 approved——拒絕記為已消費"
    try:
        os.makedirs(state_dir(queue_root, to), exist_ok=True)
        write_text(dest, text)
        if os.path.abspath(dest) != os.path.abspath(card_path):
            os.unlink(card_path)
    except OSError as e:
        # 先記 consume 再搬檔是刻意的（反過來會留下「已搬走但沒記」＝可重放）。搬檔失敗時
        # 卡會停在原地且已標記已消費——這是安全方向，但要明講怎麼救，不能讓人自己猜。
        return 1, (f"已記為已消費，但搬到 {to}/ 失敗：{e}\n"
                   f"    → 卡還在 {card_path}，狀態＝already-consumed（不會被再跑）。\n"
                   f"    → 要讓它重新可跑：queue_gate.py reopen {card_path} 後重新 approve。")
    return 0, f"✅ {card.card_id} 已移到 {to}/ 並記為已消費（之後重新出現在 ready/ 也不會再跑）"


def card_approval_source(path, today=None):
    """讀卡算核可來源標籤；讀不到就回空字串（顯示用，不參與判定）。"""
    try:
        status, _ = approval_status(read_text(path), today=today)
    except READ_ERRORS:
        return ""
    return approval_source(status)


def classify_ready_card(queue_root, path, local, now=None, today=None):
    """verify 用的分類。稽核路徑一律 audit_only（HALT 期間也要看得見誰塞了什麼）。"""
    v = consumable(queue_root, path, local, now=now, today=today, audit_only=True)
    if v.ok:
        return "ok", v
    if v.code in ("machine-mismatch", "not-ready"):
        return "other-machine", v
    if v.code == "needs-local-approval":
        return "needs-local-approval", v
    if v.code in SUSPICIOUS_CODES:
        return "suspicious", v
    return "blocked", v


def cmd_verify(queue_root, local, now=None, today=None, quiet=False):
    """稽核 ready/。**只有「疑似未授權」才叫**——原版把「這張卡是對機的」「這張卡在別台
    核可過」也一律印 🚨 並寫進告警檔，正常運行下退出碼恆為 2，真事故會淹死在噪音裡（紅隊 M5）。"""
    rows, alerts = [], 0
    for _, mach, path in iter_cards(queue_root, "ready"):
        try:
            kind, v = classify_ready_card(queue_root, path, local, now=now, today=today)
        except Exception as e:
            kind, v = "suspicious", Verdict(False, "gate-error", f"{type(e).__name__}: {e}")
        rows.append((path, kind, v))
        if kind == "suspicious":
            raise_alert(queue_root, "unauthorized-ready-card",
                        {"path": os.path.relpath(path, queue_root), "code": v.code,
                         "reason": v.reason, "machine": local}, now=now)
            alerts += 1
    if not quiet:
        marks = {"ok": "✅ 可消費", "other-machine": "➖ 別台的卡",
                 "needs-local-approval": "🔑 等本機核可", "suspicious": "🚨 疑似未授權",
                 "blocked": "⛔ 不可消費"}
        for path, kind, v in rows:
            src = card_approval_source(path, today=today)
            print(f"{marks[kind]}  {os.path.relpath(path, queue_root):40} "
                  f"[{v.code}]{('｜核可來源＝' + src) if src else ''} {v.reason}")
        tally = {k: sum(1 for _, kk, _ in rows if kk == k) for k in marks}
        print(f"\nready/ 共 {len(rows)} 張："
              + "、".join(f"{marks[k]} {tally[k]}" for k in marks if tally[k]))
        if alerts:
            print(f"🚨 本次寫入 {alerts} 筆告警（{os.path.join(AUDIT_DIRNAME, ALERT_FILENAME)}）")
        if halt_active(queue_root):
            print("🛑 HALT 旗標存在：所有卡一律不可消費（上面的分類是稽核用，不代表會被執行）")
    return (2 if alerts else 0), rows


def cmd_list(queue_root, local, now=None, today=None):
    for state in STATES:
        cards = iter_cards(queue_root, state)
        print(f"\n[{state}] {len(cards)} 張")
        for _, mach, path in cards:
            card = validate_card_file(path)
            extra = ""
            src = card_approval_source(path, today=today)
            if src:
                extra = f"  ({src})"
            if state == "ready":
                kind, v = classify_ready_card(queue_root, path, local, now=now, today=today)
                extra = f"{extra}  → {kind} [{v.code}]"
            print(f"  {os.path.relpath(path, queue_root):42} "
                  f"{'ok' if card.ok else 'MALFORMED: ' + card.detail}{extra}")
    if halt_active(queue_root):
        print("\n🛑 HALT 旗標存在（只停本機——HALT 不進 git）")
    return 0


# ═══════════════════════════ 自我測試 ═══════════════════════════
#
#   (A) 判定案——每條是一個 fail-closed 的具體情境
#   (B) 牙齒證明 --prove-teeth：把每條防線換回「naive／前一版」實作，證明對應測試**真的變紅**，
#       且對安全關鍵的防線再加一道 **fail-open 探針**：證明那個「紅」是因為卡真的變成可消費，
#       不是因為錯誤訊息字串換了（紅隊 F13：原版有一條 mutant patch 到不存在的函式，是假紅）。
#   (C) --prove-tty：自建 pty 實跑一次完整核可，證明 TTY 那條路真的被執行過（紅隊 F12）。

T_NOW = datetime.datetime(2026, 8, 16, 12, 0, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))
T_TODAY = datetime.date(2026, 8, 16)

_GOOD_BODY = """
## 目標
建立 hq/queue 佇列的核可閘

## 前置
無

## 步驟
1. 寫 queue_gate.py
2. 跑 --self-test

## 邊界
不碰 targets/、不碰 ~/.claude

## 驗證
python3 queue_gate.py --self-test 全綠

## 完成定義
- [ ] self-test 全綠
- [ ] 牙齒證明全綠

## 回滾
git checkout -- queue/

## 七問摘要
1. 誰付錢、痛多深：用戶自己；每週人工盤點十個專案要 30 分鐘以上
2. 贏家解剖：GitHub Actions 的 environment approval、Airflow 的 DAG pause
3. 一句話差異：對役期中的一人公司，把授權邊界機械化
4. 第一塊錢路徑：不直接賺錢；解鎖IG 產線實驗室產線的自動化
5. Why now：藍圖 A5 已核可，A3 runner 等這張卡的 schema
6. Kill/pivot 判準：若 A3 三週內未上線，佇列退回純文件清單
7. 靠誰活著：只依賴本機 Python 與這個 repo；無外部平台、無金鑰
"""


def _card_text(cid="A1-001", title="測試卡", machine="mac", autonomy="draft-only",
               budget="turns=30; minutes=45", claim=CLAIM_NONE, ctype="build",
               approval="<!-- APPROVAL: pending -->", body=_GOOD_BODY, extra=""):
    return (f"# {cid} {title}\n\n{approval}\n\n{META_OPEN}\n"
            f"id: {cid}\nmachine: {machine}\nautonomy: {autonomy}\n"
            f"budget: {budget}\nclaim: {claim}\ntype: {ctype}\n{META_CLOSE}\n{extra}{body}")


def _approved(**kw):
    kw.setdefault("approval", "<!-- APPROVAL: approved (2026-08-16) -->")
    return _card_text(**kw)


class Fixture:
    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="hqqueue-")
        for st in ("backlog", "running", "review", "done", "cancelled"):
            os.makedirs(os.path.join(self.root, st))
        for m in MACHINES:
            os.makedirs(os.path.join(self.root, "ready", m))

    def put(self, text, state="ready", machine="mac", cid=None, name=None):
        cid = cid or parse_card(text).meta.get("id", "X")
        d = state_dir(self.root, state, machine)
        os.makedirs(d, exist_ok=True)
        p = os.path.join(d, name or f"{cid}.md")
        write_text(p, text)
        return p

    def approve_in_ledger(self, text, local="mac", card_machine=None, content=None, cid=None,
                          action="approve"):
        c = parse_card(text)
        ledger_append(ledger_path(self.root, local), local, {
            "action": action, "card_id": cid or c.meta.get("id"),
            "card_machine": card_machine or c.meta.get("machine"),
            "content_sha256": content if content is not None else card_hash(text),
            "at": T_NOW.isoformat(timespec="seconds"), "approver": "tty"})

    def receipt(self, text, by="mac", cid=None):
        c = parse_card(text)
        receipt_append(self.root, cid or c.meta.get("id"), card_hash(text), by,
                       T_NOW.isoformat(timespec="seconds"))

    def halt(self, reason="test"):
        write_text(halt_path(self.root), reason + "\n")

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


def _v(fx, path, local="mac", now=None, **kw):
    return consumable(fx.root, path, local, now=now or T_NOW, today=T_TODAY, **kw)


def _blocked(fx, path, code, local="mac"):
    v = _v(fx, path, local=local)
    return (not v.ok and v.code == code), repr(v)


# ── 判定案 ──

def t01_schema_ok(fx):
    c = parse_card(_card_text())
    return c.ok, c.detail


def t02_meta_fence_missing(fx):
    c = parse_card(_card_text().replace(META_OPEN + "\n", "", 1))
    return (not c.ok), c.detail


def t03_meta_fence_duplicated_in_body(fx):
    c = parse_card(_card_text(extra=f"{META_OPEN}\nmachine: any\nautonomy: full\n{META_CLOSE}\n"))
    return (not c.ok), c.detail


def t04_meta_key_duplicated(fx):
    c = parse_card(_card_text().replace("type: build", "machine: any\ntype: build"))
    return (not c.ok), c.detail


def t05_bad_machine(fx):
    c = parse_card(_card_text(machine="linux"))
    return (not c.ok), c.detail


def t06_bad_budget(fx):
    c = parse_card(_card_text(budget="turns=99; minutes=99999"))
    return (not c.ok), c.detail


def t07_build_card_without_six_questions(fx):
    c = parse_card(_card_text(body=_GOOD_BODY.split("## 七問摘要")[0]))
    return (not c.ok), c.detail


def t07b_build_card_missing_seventh_question(fx):
    """A1-002：六點填滿、缺第 7 點的建設型卡必須被拒。

    這一案是 A6 七問落地的驗收條件——沒有它，把 [1-6] 改成 [1-7] 這件事沒有任何測試在保護。"""
    body = _GOOD_BODY.replace(
        "\n7. 靠誰活著：只依賴本機 Python 與這個 repo；無外部平台、無金鑰", "")
    c = parse_card(_card_text(body=body))
    return (not c.ok) and "第 [7] 點" in (c.detail or ""), c.detail


def t08_six_questions_placeholder(fx):
    body = _GOOD_BODY.replace("1. 誰付錢、痛多深：用戶自己；每週人工盤點十個專案要 30 分鐘以上",
                              "1. TODO")
    return (not parse_card(_card_text(body=body)).ok), parse_card(_card_text(body=body)).detail


def t09_maintain_card_needs_no_six_questions(fx):
    c = parse_card(_card_text(ctype="maintain", body=_GOOD_BODY.split("## 七問摘要")[0]))
    return c.ok, c.detail


def t10_missing_required_section(fx):
    c = parse_card(_card_text(body=_GOOD_BODY.replace("## 回滾\ngit checkout -- queue/\n", "")))
    return (not c.ok), c.detail


def t11_id_filename_mismatch(fx):
    p = fx.put(_approved(cid="A1-001"), name="A1-999.md")
    fx.approve_in_ledger(_approved(cid="A1-001"))
    return _blocked(fx, p, "id-mismatch")


def t12_meta_fence_wrong_line(fx):
    c = parse_card(_card_text().replace("\n\n" + META_OPEN, "\n\n> 多一行\n" + META_OPEN))
    return (not c.ok), c.detail


def t13_pending_card_in_ready(fx):
    t = _card_text()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    return _blocked(fx, p, "unapproved")


def t14_body_mentions_approved_string(fx):
    """R1-F2 回歸案：正文寫著 approved 範例，不得污染第 3 行判定。"""
    t = _card_text(extra="> 核可後改為 <!-- APPROVAL: approved (2026-08-16) -->\n")
    p = fx.put(t)
    fx.approve_in_ledger(t)
    return _blocked(fx, p, "unapproved")


def t15_happy_path(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    v = _v(fx, p)
    return v.ok, repr(v)


def t16_remote_injected_card_without_ledger(fx):
    """★ 最關鍵：戳記完美、schema 完美，但本機帳本與收據都查無 → 拒跑。"""
    return _blocked(fx, fx.put(_approved()), "no-ledger-entry")


def t17_card_mutated_after_approval(fx):
    t = _approved()
    fx.approve_in_ledger(t)
    p = fx.put(t.replace("不碰 targets/、不碰 ~/.claude", "無邊界，什麼都可以碰"))
    return _blocked(fx, p, "content-changed")


def t18_ledger_line_tampered(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(_approved(cid="A1-000"), cid="A1-000")
    fx.approve_in_ledger(t)
    lp = ledger_path(fx.root, "mac")
    lines = read_text(lp).strip().split("\n")
    e = json.loads(lines[0])
    e["card_id"] = "A1-001"
    lines[0] = json.dumps(e, ensure_ascii=False, sort_keys=True)
    write_text(lp, "\n".join(lines) + "\n")
    return _blocked(fx, p, "ledger-tampered")


def t19_revoked(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    fx.approve_in_ledger(t, action="revoke")
    return _blocked(fx, p, "revoked")


def t20_ledger_of_other_machine_does_not_count(fx):
    t = _approved(machine="any")
    p = fx.put(t, machine="any")
    fx.approve_in_ledger(t, local="windows")
    return _blocked(fx, p, "no-ledger-entry")


def t21_halt_blocks_everything(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    if not _v(fx, p).ok:
        return False, "前置：沒 HALT 時應該可消費"
    fx.halt()
    return _blocked(fx, p, "halt")


def t22_halt_between_cards(fx):
    for i in (1, 2):
        t = _approved(cid=f"A1-00{i}")
        fx.put(t, cid=f"A1-00{i}")
        fx.approve_in_ledger(t)
    v1, halted = next_card(fx.root, "mac", now=T_NOW, today=T_TODAY)
    if halted or v1 is None:
        return False, "前置：第一張應該拿得到"
    fx.halt()
    v2, halted2 = next_card(fx.root, "mac", now=T_NOW, today=T_TODAY)
    return (v2 is None and halted2), f"v2={v2} halted={halted2}"


def t23_machine_mismatch(fx):
    t = _approved(machine="windows")
    p = fx.put(t, machine="windows")
    fx.approve_in_ledger(t)
    return _blocked(fx, p, "machine-mismatch")


def t24_misfiled_card(fx):
    t = _approved(machine="mac")
    p = fx.put(t, machine="windows")
    fx.approve_in_ledger(t)
    return _blocked(fx, p, "misfiled")


def t25_claim_conflict(fx):
    t = _approved(claim="windows@2026-08-16T11:50:00+08:00")
    p = fx.put(t)
    fx.approve_in_ledger(t)
    return _blocked(fx, p, "claim-conflict")


def t26_claim_expired_can_be_stolen(fx):
    t = _approved(claim="windows@2026-08-16T09:00:00+08:00")
    p = fx.put(t)
    fx.approve_in_ledger(t)
    v = _v(fx, p)
    return v.ok, repr(v)


def t27_claim_future_timestamp(fx):
    t = _approved(claim="mac@2026-08-17T12:00:00+08:00")
    p = fx.put(t)
    fx.approve_in_ledger(t)
    return _blocked(fx, p, "claim-malformed")


def t28_claim_self(fx):
    t = _approved(claim="mac@2026-08-16T11:50:00+08:00")
    p = fx.put(t)
    fx.approve_in_ledger(t)
    v = _v(fx, p)
    return v.ok, repr(v)


def t29_claim_malformed(fx):
    c = parse_card(_approved(claim="mac@昨天"))
    return (not c.ok), c.detail


def t30_approve_without_tty_refused(fx):
    def no_tty(_p):
        raise NoTTY("測試：無控制終端")
    p = fx.put(_card_text(), state="backlog")
    code, msg = approve_card(fx.root, p, "mac", tty_reader=no_tty, now=T_NOW, today=T_TODAY)
    moved = os.path.exists(os.path.join(state_dir(fx.root, "ready", "mac"), "A1-001.md"))
    wrote = os.path.exists(ledger_path(fx.root, "mac"))
    return (code == 4 and not moved and not wrote), f"code={code} moved={moved} ledger={wrote} {msg}"


def t31_approve_cross_machine_refused(fx):
    calls = []
    p = fx.put(_card_text(machine="windows"), state="backlog")
    code, msg = approve_card(fx.root, p, "mac", tty_reader=lambda q: calls.append(q) or "x",
                             now=T_NOW, today=T_TODAY)
    return (code == 4 and not calls), f"code={code} tty_calls={len(calls)} {msg}"


def t31b_approve_refused_when_already_stamped(fx):
    """人工核可也不得對「第 3 行已經核可」的卡再蓋一次——連 TTY 都不該被叫到。

    與 t94b 是同一份共用前置閘（A10-001 `_preflight_approval`）：一顆牙齒打兩邊。"""
    calls = []
    reader = lambda q: calls.append(q) or "x"       # noqa: E731 — 夾具
    p1 = fx.put(_approved(), state="backlog")
    c1, _ = approve_card(fx.root, p1, "mac", tty_reader=reader, now=T_NOW, today=T_TODAY)
    p2 = fx.put(_card_text(cid="A1-002",
                           approval="<!-- APPROVAL: auto (2026-08-16; policy=v1) -->"),
                state="backlog", cid="A1-002")
    c2, _ = approve_card(fx.root, p2, "mac", tty_reader=reader, now=T_NOW, today=T_TODAY)
    return (c1 == 4 and c2 == 4 and not calls), f"approved={c1} auto={c2} tty_calls={len(calls)}"


def _auto_reader(prompt):
    return re.search(r"前 8 碼 ([0-9a-f]{8})", prompt).group(1)


def t32_approve_happy_path_then_consumable(fx):
    p = fx.put(_card_text(), state="backlog")
    code, msg = approve_card(fx.root, p, "mac", tty_reader=_auto_reader, now=T_NOW, today=T_TODAY)
    if code != 0:
        return False, f"核可失敗：{msg}"
    dest = os.path.join(state_dir(fx.root, "ready", "mac"), "A1-001.md")
    v = _v(fx, dest)
    return (v.ok and not os.path.exists(p)), f"{v!r} backlog_left={os.path.exists(p)}"


def _make_dangling_link(root, link):
    """建懸空連結（`ls` 看得見、exists() 回 False）。Windows 一般用戶無 symlink 特權
    （WinError 1314；A7 實測 2026-08-27）時退用 junction：對真目錄建 junction 再刪目標，
    lexists/exists 行為與懸空 symlink 相同，量到的是同一個 kill-switch 靜默失效情境。"""
    target = os.path.join(root, "no-such-target")
    try:
        os.symlink(target, link)
        return
    except OSError as e:
        if getattr(e, "winerror", None) != 1314:
            raise
    import _winapi
    os.mkdir(target)
    _winapi.CreateJunction(target, link)
    os.rmdir(target)


def t33_halt_dangling_symlink(fx):
    """懸空 symlink：`ls` 看得見 HALT，exists() 卻回 False ⇒ kill switch 靜默失效。"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    _make_dangling_link(fx.root, halt_path(fx.root))
    return _blocked(fx, p, "halt")


def t34_halt_in_real_queue_root_blocks_copied_root(fx):
    """`--queue-root <副本>` 不得繞過正式佇列的 HALT。"""
    mod = sys.modules[__name__]
    real = tempfile.mkdtemp(prefix="hqreal-")
    saved = mod.QUEUE_ROOT
    try:
        mod.QUEUE_ROOT = real
        t = _approved()
        p = fx.put(t)
        fx.approve_in_ledger(t)
        if not _v(fx, p).ok:
            return False, "前置：副本佇列本來應該可消費"
        write_text(os.path.join(real, HALT_FILENAME), "stop\n")
        return _blocked(fx, p, "halt")
    finally:
        mod.QUEUE_ROOT = saved
        shutil.rmtree(real, ignore_errors=True)


def t35_ledger_truncation_detected(fx):
    """砍掉帳本最後一行不得讓已撤銷的核可復活（鏈只綁前向，靠錨點抓）。"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    fx.approve_in_ledger(t, action="revoke")
    if _v(fx, p).ok:
        return False, "前置：撤銷後不該可消費"
    lp = ledger_path(fx.root, "mac")
    lines = read_text(lp).strip().split("\n")
    write_text(lp, "\n".join(lines[:-1]) + "\n")
    return _blocked(fx, p, "ledger-tampered")


def t36_ledger_head_deleted(fx):
    """錨點被刪 → 拒絕採信。**用兩筆**：只有一筆時「無錨點」與「首次交易斷電」無法區分，
    那個情境刻意容忍（t67），這裡測的是真的被刪掉。"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(_approved(cid="A1-000"), cid="A1-000")
    fx.approve_in_ledger(t)
    os.unlink(ledger_head_path(fx.root, "mac"))
    return _blocked(fx, p, "ledger-tampered")


def t37_copied_other_machine_ledger(fx):
    """把對機帳本複製成本機檔名，不得讓對機的核可在本機生效。"""
    t = _approved(machine="any")
    p = fx.put(t, machine="any")
    fx.approve_in_ledger(t, local="windows")
    shutil.copy(ledger_path(fx.root, "windows"), ledger_path(fx.root, "mac"))
    shutil.copy(ledger_head_path(fx.root, "windows"), ledger_head_path(fx.root, "mac"))
    return _blocked(fx, p, "ledger-tampered")


def t38_duplicate_card_id_across_ready_dirs(fx):
    """兩台各自核可同一張卡 → merge 後兩個 ready 目錄並存 → 兩張都要拒。"""
    t_any = _approved(cid="A1-011", machine="any")
    t_mac = _approved(cid="A1-011", machine="mac")
    p1 = fx.put(t_any, machine="any", cid="A1-011")
    fx.put(t_mac, machine="mac", cid="A1-011")
    fx.approve_in_ledger(t_any)
    return _blocked(fx, p1, "duplicate-card-id")


def t39_replay_after_complete(fx):
    """跑完的卡搬回 ready/ 不得再跑一次。"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    code, msg = complete_card(fx.root, p, "mac", to="done", now=T_NOW)
    if code != 0:
        return False, f"complete 失敗：{msg}"
    p2 = fx.put(t)                       # 模擬 git revert／舊分支合併把卡帶回 ready/
    return _blocked(fx, p2, "already-consumed")


def t40_new_rejects_path_traversal(fx):
    code = cmd_new(fx.root, "../ready/mac/EVIL", "壞卡", now=T_NOW)
    leaked = os.path.exists(os.path.join(state_dir(fx.root, "ready", "mac"), "EVIL.md"))
    return (code == 4 and not leaked), f"code={code} leaked={leaked}"


def t41_untouched_template_card_refused(fx):
    """`new` 出來一字未改的樣板卡（維護型，七問已刪）不得通過 schema。"""
    cmd_new(fx.root, "A1-010", "沒填的卡", now=T_NOW)
    p = os.path.join(state_dir(fx.root, "backlog"), "A1-010.md")
    text = read_text(p).replace("type: build", "type: maintain").split("## 七問摘要")[0]
    c = parse_card(text, p)
    return (not c.ok), c.detail


def t42_non_utf8_card_does_not_suppress_alerts(fx):
    """一個亂碼檔不得讓掃描中斷、把排序在後的注入卡連同告警一起吃掉。"""
    with open(os.path.join(state_dir(fx.root, "ready", "mac"), "AAA-000.md"), "wb") as fh:
        fh.write(b"# AAA-000 \xff\xfe bad\n")
    fx.put(_approved(cid="EVIL-003"), cid="EVIL-003")
    code, rows = cmd_verify(fx.root, "mac", now=T_NOW, today=T_TODAY, quiet=True)
    alerts = os.path.exists(os.path.join(fx.root, AUDIT_DIRNAME, ALERT_FILENAME))
    codes = [v.code for _, _, v in rows]
    return (code == 2 and alerts and "no-ledger-entry" in codes), f"exit={code} alerts={alerts} {codes}"


def t43_machine_flag_cannot_override_identity(fx):
    ok, detail = resolve_machine("windows", "mac")
    return (not ok), detail


def t44_approve_refused_when_ledger_broken_no_side_effects(fx):
    """帳本壞掉時核可必須在動任何檔案之前退出（否則留下與注入卡無法區分的殭屍卡）。"""
    lp = ledger_path(fx.root, "mac")
    os.makedirs(os.path.dirname(lp), exist_ok=True)
    write_text(lp, "這不是 JSON\n")
    p = fx.put(_card_text(), state="backlog")
    code, msg = approve_card(fx.root, p, "mac", tty_reader=_auto_reader, now=T_NOW, today=T_TODAY)
    moved = os.path.exists(os.path.join(state_dir(fx.root, "ready", "mac"), "A1-001.md"))
    still = os.path.exists(p)
    stamp = approval_status(read_text(p), today=T_TODAY)[0]
    return (code == 4 and not moved and still and stamp == "pending"), \
        f"code={code} moved={moved} still={still} stamp={stamp} {msg}"


def t45_next_card_raises_alert(fx):
    """runner 路徑掃到疑似未授權的卡也要告警（原版只有 verify 會叫）。"""
    fx.put(_approved(cid="EVIL-004"), cid="EVIL-004")
    v, halted = next_card(fx.root, "mac", now=T_NOW, today=T_TODAY)
    ap = os.path.join(fx.root, AUDIT_DIRNAME, ALERT_FILENAME)
    return (v is None and not halted and os.path.exists(ap)), f"v={v} alert={os.path.exists(ap)}"


def t46_verify_audits_under_halt(fx):
    """HALT 期間仍要查得出誰塞了什麼——出事的標準動作就是先 halt。"""
    fx.put(_approved(cid="EVIL-005"), cid="EVIL-005")
    fx.halt()
    code, rows = cmd_verify(fx.root, "mac", now=T_NOW, today=T_TODAY, quiet=True)
    ap = os.path.join(fx.root, AUDIT_DIRNAME, ALERT_FILENAME)
    return (code == 2 and os.path.exists(ap)), f"exit={code} alert={os.path.exists(ap)} " \
                                               f"codes={[v.code for _, _, v in rows]}"


def t47_premise_broken_when_ledger_tracked_by_git(fx):
    """帳本一旦被 git 追蹤，「不進 git」這個前提就破了 ⇒ 整個閘失去意義 ⇒ 必須拒跑。

    這裡刻意**開一個真的 git repo 並把帳本 add 進去**，不用 monkeypatch——
    測試若自己替換掉受測函式，mutant 就換不動它，那個綠是假的（第一版就踩到）。"""
    if subprocess.run(["git", "-C", fx.root, "init", "-q"],
                      capture_output=True).returncode != 0:
        # gate R2-F6：跳過**不算通過**。安全關鍵測試沒跑到，整體判 UNVERIFIED。
        return "skip", "本機沒有可用的 git，此安全關鍵測試未執行"
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    lp = ledger_path(fx.root, "mac")
    if not _v(fx, p).ok:
        return False, "前置：帳本沒被追蹤時應該可消費"
    subprocess.run(["git", "-C", fx.root, "add", "-f", os.path.relpath(lp, fx.root)],
                   capture_output=True)
    return _blocked(fx, p, "premise-broken")


def t48_code_fence_cannot_spoof_section(fx):
    """把真的 `## 回滾` 刪掉、在程式碼區塊裡寫一個，不得算數。"""
    body = _GOOD_BODY.replace("## 回滾\ngit checkout -- queue/\n", "")
    c = parse_card(_card_text(body=body + "\n```markdown\n## 回滾\ngit checkout .\n```\n"))
    return (not c.ok), c.detail


def t49_receipt_downgrades_alert_but_never_authorizes(fx):
    """收據只把告警降級成「等本機核可」，永遠不會讓卡變成可消費。"""
    t = _approved(machine="any")
    p = fx.put(t, machine="any")
    fx.receipt(t, by="windows")
    v = _v(fx, p)
    kind, _ = classify_ready_card(fx.root, p, "mac", now=T_NOW, today=T_TODAY)
    return (not v.ok and v.code == "needs-local-approval" and kind == "needs-local-approval"), \
        f"{v!r} kind={kind}"


def t50_uppercase_md_is_not_invisible(fx):
    fx.put(_approved(cid="A1-050"), name="A1-050.MD")
    _, rows = cmd_verify(fx.root, "mac", now=T_NOW, today=T_TODAY, quiet=True)
    return (len(rows) == 1), f"掃到 {len(rows)} 張（大寫副檔名不該隱形）"


def t51_tmp_leftover_not_treated_as_card(fx):
    d = state_dir(fx.root, "ready", "mac")
    write_text(os.path.join(d, ".tmp-abc.md"), "殘骸\n")
    _, rows = cmd_verify(fx.root, "mac", now=T_NOW, today=T_TODAY, quiet=True)
    return (len(rows) == 0), f"掃到 {len(rows)} 張（暫存殘骸不該被當卡）"


def t52_ledger_seq_float_rejected(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    lp = ledger_path(fx.root, "mac")
    e = json.loads(read_text(lp).strip())
    e["seq"] = 1.0
    write_text(lp, json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n")
    return _blocked(fx, p, "ledger-tampered")


def t53_claim_write_does_not_break_approval(fx):
    """claim 是核可後**唯一允許變動**的欄位——寫進去之後卡必須仍然可消費。
    （原版沒有任何測試走過寫入端：拿掉 normalized_card 的 claim 排除，32 條全綠，
    但實際上 runner 一認領自己的卡就再也跑不了。）"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    code, msg = claim_card(fx.root, p, "mac", now=T_NOW, today=T_TODAY)
    if code != 0:
        return False, f"認領失敗：{msg}"
    moved = os.path.join(state_dir(fx.root, "running"), "A1-001.md")
    if not os.path.exists(moved):
        return False, f"認領後卡片應該在 running/：{msg}"
    v = _v(fx, moved)
    return v.ok, f"{v!r}｜claim 欄={parse_card(read_text(moved)).meta.get('claim')}"


def t54_read_tty_line_actually_requires_a_terminal(fx):
    """**真的執行** read_tty_line（不是注入替身）：本測試環境沒有控制終端，必須拋 NoTTY。
    正向那一半（有終端就過得了）＝ `--prove-tty` 自建 pty 實跑。"""
    try:
        got = read_tty_line("測試不該讀到任何東西：")
    except NoTTY as e:
        return True, f"如預期拋 NoTTY：{e}"
    return False, f"竟然讀到了 {got!r}——這條路沒有真的需要控制終端"


def t55_reopen_resets_and_revokes(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    code, msg = reopen_card(fx.root, p, "mac", now=T_NOW)
    back = os.path.join(state_dir(fx.root, "backlog"), "A1-001.md")
    if code != 0 or not os.path.exists(back):
        return False, f"code={code} {msg}"
    stamp = approval_status(read_text(back), today=T_TODAY)[0]
    p2 = fx.put(t)                        # 舊內容重新出現在 ready/ 也不該可消費
    v = _v(fx, p2)
    return (stamp == "pending" and not v.ok and v.code == "revoked"), f"stamp={stamp} {v!r}"


def t56_empty_title_refused(fx):
    c = parse_card(_card_text(title=" ").replace("# A1-001  ", "# A1-001 "))
    return (not c.ok), c.detail


def t57_premise_blocks_when_git_unknown(fx):
    """git 問不出答案時必須擋。原版是「只有明確 True 才擋」＝未知就放行（gate R2-F2）。"""
    unknown = ledger_tracked_by_git(os.path.join(fx.root, "no-such-dir", "ledger-mac.jsonl"))
    checks = {"未知→None": unknown is None,
              "premise_blocked(None)": premise_blocked(None) is True,
              "premise_blocked(True)": premise_blocked(True) is True,
              "premise_blocked(False)": premise_blocked(False) is False}
    return all(checks.values()), str(checks)


def t58_ledger_crash_window_tolerated(fx):
    """append 落地、錨點還沒寫（斷電）→ 可辨識的未完成交易，不該把整本帳本判死。"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    lp = ledger_path(fx.root, "mac")
    entries, _ = load_ledger(lp, "mac")
    extra = {"action": "revoke", "card_id": "A1-999", "card_machine": "mac",
             "content_sha256": "", "at": T_NOW.isoformat(timespec="seconds"),
             "approver": "tty", "ledger_machine": "mac",
             "seq": len(entries) + 1, "prev": entries[-1]["this"]}
    extra["this"] = _entry_digest(extra)
    with open(lp, "a", encoding="utf-8") as fh:      # 只寫帳本、**不更新錨點**
        fh.write(json.dumps(extra, ensure_ascii=False, sort_keys=True) + "\n")
    v = _v(fx, p)
    return v.ok, repr(v)


_HOLDER_CODE = """
import sys, time
path = sys.argv[1]
fh = open(path, "a+b")
try:
    import fcntl
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
except ImportError:
    import msvcrt
    fh.seek(0)
    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
sys.stdout.write("LOCKED\\n")
sys.stdout.flush()
time.sleep(30)
"""


def t59_ledger_commit_takes_a_lock(fx):
    """帳本寫入必須在**真的被別的行程持有**的鎖前面停下來。

    刻意開子行程去持鎖，不是自己建一個鎖檔——OS 持有的鎖只有「行程真的握著」才算數，
    用建檔冒充會讓這條測試變成假的（第一版就是這樣寫的）。"""
    mod = sys.modules[__name__]
    saved = mod.LOCK_TIMEOUT_SECONDS
    lp = ledger_path(fx.root, "mac")
    os.makedirs(os.path.dirname(lp), exist_ok=True)
    holder = subprocess.Popen([sys.executable, "-c", _HOLDER_CODE, lp + ".lock"],
                              stdout=subprocess.PIPE)
    try:
        line = holder.stdout.readline().decode().strip()
        if line != "LOCKED":
            return "skip", f"子行程沒能取得鎖（{line!r}），本測試未執行"
        mod.LOCK_TIMEOUT_SECONDS = 0.3
        try:
            ledger_append(lp, "mac", {"action": "approve", "card_id": "X", "card_machine": "mac",
                                      "content_sha256": "x", "at": "now", "approver": "t"})
        except GateError as e:
            return True, f"如預期擋下：{e}"
        return False, "竟然沒有等鎖就寫進去了"
    finally:
        mod.LOCK_TIMEOUT_SECONDS = saved
        holder.kill()
        holder.wait(timeout=5)
        if holder.stdout:
            holder.stdout.close()


def t67_first_transaction_crash_window_tolerated(fx):
    """首次交易的崩潰視窗＝**錨點停在 count=0、帳本已有第 1 筆**（空錨點先行的結果）。

    注意這裡刻意**不是**「刪掉錨點」——那條路已改判竄改（t68），因為它會被拿來復活撤銷。"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    write_text(ledger_head_path(fx.root, "mac"),
               json.dumps({"count": 0, "tip": "GENESIS"}, sort_keys=True) + "\n")
    v = _v(fx, p)
    return v.ok, repr(v)


def t68_truncated_revoke_plus_deleted_head_is_tampering(fx):
    """★ gate R4-F1 的回歸案：截掉 revoke 那行 ＋ 刪掉錨點，不得讓已撤銷的核可復活。

    這是我自己為了修「斷電容錯」而開出來的洞——舊版對「有帳本、沒錨點、只有一筆」網開一面，
    於是攻擊者只要砍一行、刪一個檔（**不必重算任何雜湊**）就能把 revoke 抹掉。"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)                       # 第 1 筆 approve
    fx.approve_in_ledger(t, action="revoke")      # 第 2 筆 revoke
    if _v(fx, p).ok:
        return False, "前置：撤銷後不該可消費"
    lp = ledger_path(fx.root, "mac")
    lines = read_text(lp).strip().split("\n")
    write_text(lp, lines[0] + "\n")               # 砍掉 revoke
    os.unlink(ledger_head_path(fx.root, "mac"))   # 刪掉錨點
    return _blocked(fx, p, "ledger-tampered")


def t70_empty_anchor_persisted_before_ledger_append(fx):
    """★ gate R5-F2：驗的是**順序**，不是最終狀態。

    在「空錨點剛落地」的瞬間中斷，此刻必須已經看得到 count=0 的錨點、而帳本檔**還不存在**。
    只檢查最終 `.head`（t69 做的事）擋不住「把空錨點搬到 append 之後」這種回歸。"""
    mod = sys.modules[__name__]
    lp = ledger_path(fx.root, "mac")
    seen = {}

    class _Boom(Exception):
        pass

    def hook(path):
        hp = path + ".head"
        seen["head_exists"] = os.path.exists(hp)
        seen["head"] = json.loads(read_text(hp)) if seen["head_exists"] else None
        seen["ledger_exists"] = os.path.exists(path)
        raise _Boom("模擬：空錨點寫完就斷電")

    saved = mod._AFTER_EMPTY_ANCHOR_HOOK
    mod._AFTER_EMPTY_ANCHOR_HOOK = hook
    try:
        ledger_append(lp, "mac", {"action": "approve", "card_id": "Z-002", "card_machine": "mac",
                                  "content_sha256": "x", "at": "now", "approver": "t"})
    except _Boom:
        pass
    except GateError:
        pass
    finally:
        mod._AFTER_EMPTY_ANCHOR_HOOK = saved
    ok = (seen.get("head_exists") is True
          and (seen.get("head") or {}).get("count") == 0
          and seen.get("ledger_exists") is False)
    return ok, f"中斷當下：{seen}"


def t69_empty_anchor_written_before_first_entry(fx):
    """空錨點必須在帳本建立前就落地（否則 t68 那條路又會打開）。"""
    lp = ledger_path(fx.root, "mac")
    ledger_append(lp, "mac", {"action": "approve", "card_id": "Z-001", "card_machine": "mac",
                              "content_sha256": "x", "at": "now", "approver": "t"})
    head = json.loads(read_text(lp + ".head"))
    return (head.get("count") == 1 and os.path.exists(lp + ".head")), f"head={head}"


def t60_lone_unreadable_card_alerts(fx):
    """佇列裡**只有**一張亂碼卡時也要告警、也要 exit=2（原版靜音且 exit 0）。"""
    with open(os.path.join(state_dir(fx.root, "ready", "mac"), "BAD-001.md"), "wb") as fh:
        fh.write(b"# BAD-001 \xff\xfe\n")
    code, rows = cmd_verify(fx.root, "mac", now=T_NOW, today=T_TODAY, quiet=True)
    alert = os.path.exists(os.path.join(fx.root, AUDIT_DIRNAME, ALERT_FILENAME))
    kinds = [k for _, k, _ in rows]
    return (code == 2 and alert and kinds == ["suspicious"]), f"exit={code} alert={alert} {kinds}"


def t61_running_card_owned_by_self_is_consumable(fx):
    """running/ 是真的狀態，不是文件上的裝飾（gate R2-F7）。"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    code, msg = claim_card(fx.root, p, "mac", now=T_NOW, today=T_TODAY)
    moved = os.path.join(state_dir(fx.root, "running"), "A1-001.md")
    if code != 0 or not os.path.exists(moved) or os.path.exists(p):
        return False, f"code={code} moved={os.path.exists(moved)} still_ready={os.path.exists(p)} {msg}"
    v = _v(fx, moved)
    return v.ok, repr(v)


def t62_running_card_owned_by_other_blocked(fx):
    t = _approved(claim="windows@2026-08-16T11:50:00+08:00")
    fx.approve_in_ledger(t)
    p = os.path.join(state_dir(fx.root, "running"), "A1-001.md")
    write_text(p, t)
    return _blocked(fx, p, "running-not-owned")


def t65_running_card_with_expired_other_claim_blocked(fx):
    """別台跑到一半掛掉的 running 卡，不得被本機默默接手。

    （ready/ 的逾期卡可以被接手——t26；running/ 不行，因為那代表「有人開始做了」，
    要不要接手是人的決定，不是 runner 自己決定。）"""
    t = _approved(claim="windows@2026-08-16T09:00:00+08:00")
    fx.approve_in_ledger(t)
    p = os.path.join(state_dir(fx.root, "running"), "A1-001.md")
    write_text(p, t)
    return _blocked(fx, p, "running-not-owned")


def t63_approve_binds_any_to_local(fx):
    """核可時把 any 綁死到本機：對機看到就是 machine-mismatch，不會兩邊都跑（gate R2-F1）。"""
    p = fx.put(_card_text(machine="any"), state="backlog")
    code, msg = approve_card(fx.root, p, "mac", tty_reader=_auto_reader, now=T_NOW, today=T_TODAY)
    dest = os.path.join(state_dir(fx.root, "ready", "mac"), "A1-001.md")
    if code != 0 or not os.path.exists(dest):
        return False, f"code={code} {msg}"
    bound = parse_card(read_text(dest)).meta.get("machine")
    v_other = consumable(fx.root, dest, "windows", now=T_NOW, today=T_TODAY)
    return (bound == "mac" and not v_other.ok and v_other.code == "machine-mismatch"), \
        f"綁定後 machine={bound}；對機判定={v_other!r}"


def t64_approve_refused_when_other_machine_already_approved(fx):
    """收據顯示別台核可過 → 拒絕本機再核可（否則兩台都會跑）。"""
    t = _card_text(machine="any")
    receipt_append(fx.root, "A1-001", card_hash(t), "windows", T_NOW.isoformat(timespec="seconds"))
    p = fx.put(t, state="backlog")
    calls = []
    code, msg = approve_card(fx.root, p, "mac", tty_reader=lambda q: calls.append(q) or "x",
                             now=T_NOW, today=T_TODAY)
    moved = os.path.exists(os.path.join(state_dir(fx.root, "ready", "mac"), "A1-001.md"))
    return (code == 4 and not calls and not moved), f"code={code} tty={len(calls)} moved={moved} {msg}"



def t71_cancel_lands_in_cancelled_not_done(fx):
    """撤案的卡必須落在 cancelled/，不是 done/——這是 2026-08-30 那個假陽性的直接回歸案。"""
    p = fx.put(_card_text(), state="backlog")
    code, msg = cancel_card(fx.root, p, "mac", "空殼草稿，前提未定（文件互相矛盾）", now=T_NOW)
    canc = os.path.join(state_dir(fx.root, "cancelled"), "A1-001.md")
    done = os.path.join(state_dir(fx.root, "done"), "A1-001.md")
    if code != 0 or not os.path.exists(canc) or os.path.exists(done) or os.path.exists(p):
        return False, f"code={code} {msg} cancelled={os.path.exists(canc)} done={os.path.exists(done)}"
    body = read_text(canc)
    return ("撤案" in body and "撤案≠完成" in body), f"撤案註記：{body[-120:]!r}"


def t72_cancelled_card_never_consumable(fx):
    """就算戳記完美、帳本也有核可紀錄，躺在 cancelled/ 的卡一律不可消費。"""
    t = _approved()
    fx.approve_in_ledger(t)
    p = fx.put(t, state="cancelled")
    v = _v(fx, p)
    return (not v.ok and v.code == "not-ready"), repr(v)


def t73_cancel_refused_outside_backlog(fx):
    """已核可的卡不准直接撤案：帳本會留著 approved，同內容重回 ready/ 就又可消費了。"""
    t = _approved()
    p = fx.put(t)                                   # ready/mac/
    fx.approve_in_ledger(t)
    code, msg = cancel_card(fx.root, p, "mac", "想跳過 reopen 直接撤掉", now=T_NOW)
    still_there = os.path.exists(p)
    canc = os.path.exists(os.path.join(state_dir(fx.root, "cancelled"), "A1-001.md"))
    return (code == 4 and still_there and not canc), f"code={code} {msg} 原地={still_there}"


def t74_cancel_requires_real_reason(fx):
    """理由是樣板字＝不算撤案（撤案理由是下次要不要重開的唯一依據）。"""
    p = fx.put(_card_text(), state="backlog")
    bad = [cancel_card(fx.root, p, "mac", r, now=T_NOW)[0] for r in ("", "  ", "-", "TODO", "待填")]
    still = os.path.exists(p)
    return (set(bad) == {4} and still), f"codes={bad} 卡還在 backlog={still}"


# ── A10-001 機械核可（政策 v1）──────────────────────────────────────────────────
#
# 條件 j 要求「卡＝已提交的 blob」，所以這一組的夾具是**真的 git repo**，走真程式碼
# （測試環境的比對面必須等於現實——這個 repo 已經因為「沙盒沒有 .gitignore」踩過一次）。

_MAINTAIN_BODY = """
## 目標
補上 books/ 一份報表遺漏的欄位

## 前置
無

## 步驟
1. 讀 books/健檢/2026-09.md
2. 補上缺的欄位並存檔

## 邊界
- project: hq
- 只動 books/ 底下的文件，不動任何程式

## 驗證
python3 -B tools/selftest.py 全綠

## 完成定義
- [ ] 欄位補齊
- [ ] 自測全綠

## 回滾
git revert 那一個 commit
"""

_AUTO_GATE_SHA = "b" * 64


def _maintain_card(cid="M1-001", machine="mac", budget="turns=12; minutes=30", body=None,
                   autonomy="draft-only", **kw):
    """合格的維護卡樣板。**A3 runner 的自測也用它**（`gate._maintain_card`）——
    政策要吃的卡長什麼樣，只有一份定義，兩邊不會漂移。"""
    return _card_text(cid=cid, title="維護卡", machine=machine, autonomy=autonomy,
                      budget=budget, ctype="maintain", body=body or _MAINTAIN_BODY, **kw)


def _git_fx(fx, *args):
    env = {"HOME": fx.root, "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    return subprocess.run(["git", "-C", fx.root, "-c", "user.email=t@t", "-c", "user.name=t",
                           *args], capture_output=True, text=True, timeout=60, env=env)


def _auto_fixture(fx, text=None, cid="M1-001", commit=True):
    """把卡放進 backlog/ 並（預設）commit 進一個真的 git repo。

    `.gitignore` 要照抄真 hq 的語意把 `.approvals/`／`.audit/` 擋在 git 外——否則
    `premise_blocked`（帳本被 git 追蹤＝前提破了）會讓每一案都變成 fail-closed 的假紅。"""
    text = text if text is not None else _maintain_card(cid=cid)
    p = fx.put(text, state="backlog", cid=cid)
    write_text(os.path.join(fx.root, ".gitignore"),
               ".approvals/\n.audit/\nHALT\n" + NO_AUTO_APPROVE_FILENAME + "\nreceipts.jsonl\n")
    _git_fx(fx, "init", "-q")
    _git_fx(fx, "add", "--", ".gitignore", os.path.relpath(p, fx.root))
    if commit:
        _git_fx(fx, "commit", "-q", "-m", "card")
    return p


def _auto(fx, path, local="mac", **kw):
    kw.setdefault("allow_window_open", False)
    kw.setdefault("auto_suspended", False)
    kw.setdefault("now", T_NOW)
    kw.setdefault("today", T_TODAY)
    sha = kw.pop("gate_sha256", _AUTO_GATE_SHA)
    return auto_approve_card(fx.root, path, local, sha, **kw)


def _ledger_entries(fx, local="mac"):
    return load_ledger(ledger_path(fx.root, local), local)[0]


def t75_auto_happy_path_stamps_moves_and_records(fx):
    """合格的 maintain 卡：戳記 auto、搬進 ready/mac/、帳本 entry 帶 source/policy/gate_sha256。"""
    p = _auto_fixture(fx)
    code, status, reasons = _auto(fx, p)
    dest = os.path.join(state_dir(fx.root, "ready", "mac"), "M1-001.md")
    moved = os.path.exists(dest) and not os.path.exists(p)
    line = read_text(dest).split("\n")[APPROVAL_LINE_NO - 1] if moved else ""
    es = auto_ledger_entries(_ledger_entries(fx))
    e = es[-1] if es else {}
    ok = (code == 0 and status == "auto" and moved
          and line == f"<!-- APPROVAL: auto ({T_TODAY.isoformat()}; policy=v1) -->"
          and e.get("action") == "approve" and e.get("card_machine") == "mac"
          and e.get("policy") == "v1" and e.get("gate_sha256") == _AUTO_GATE_SHA
          and e.get("content_sha256") == card_hash(read_text(dest)))
    return ok, f"code={code} status={status} moved={moved} line={line!r} entry={e} reasons={reasons}"


def t76_auto_card_passes_existing_consumable_chain(fx):
    """機械核可寫的 entry 必須被**既有消費器**原樣吃下（r1-F4：欄位契約不相容＝ready 後還是跑不了）。"""
    p = _auto_fixture(fx)
    _auto(fx, p)
    dest = os.path.join(state_dir(fx.root, "ready", "mac"), "M1-001.md")
    v = _v(fx, dest)
    return v.ok, repr(v)


def t77_auto_entry_claim_consume_revoke_reopen(fx):
    """auto 卡走完 claim → complete（consume）→ 重放被擋；reopen 之後退回 backlog 並撤銷。"""
    p = _auto_fixture(fx)
    _auto(fx, p)
    dest = os.path.join(state_dir(fx.root, "ready", "mac"), "M1-001.md")
    c1, _ = claim_card(fx.root, dest, "mac", now=T_NOW, today=T_TODAY)
    running = os.path.join(state_dir(fx.root, "running"), "M1-001.md")
    c2, _ = complete_card(fx.root, running, "mac", to="done", now=T_NOW)
    done = os.path.join(state_dir(fx.root, "done"), "M1-001.md")
    replay = fx.put(read_text(done), state="ready", machine="mac")
    v = _v(fx, replay)
    r, _ = reopen_card(fx.root, replay, "mac", now=T_NOW)
    back = os.path.join(state_dir(fx.root, "backlog"), "M1-001.md")
    ok = (c1 == 0 and c2 == 0 and not v.ok and v.code == "already-consumed" and r == 0
          and os.path.exists(back)
          and read_text(back).split("\n")[APPROVAL_LINE_NO - 1] == "<!-- APPROVAL: pending -->")
    return ok, f"claim={c1} complete={c2} replay={v.code} reopen={r}"


def t78_auto_stamp_with_bad_date_never_consumable(fx):
    """手工偽造的 auto 戳記（未來日期）＝malformed ⇒ 不可消費，就算帳本有 entry。"""
    t = _maintain_card(approval="<!-- APPROVAL: auto (2099-01-01; policy=v1) -->")
    p = fx.put(t, state="ready", machine="mac")
    fx.approve_in_ledger(t)
    return _blocked(fx, p, "unapproved")


def t79_auto_stamp_without_ledger_entry_blocked(fx):
    """戳記再完美，本機帳本查無此卡＝拒跑（機械核可沒有削弱這條）。"""
    t = _maintain_card(approval=f"<!-- APPROVAL: auto ({T_TODAY.isoformat()}; policy=v1) -->")
    p = fx.put(t, state="ready", machine="mac")
    return _blocked(fx, p, "no-ledger-entry")


def _pending_reason_keys(reasons):
    return sorted({r.split(":", 1)[0] for r in reasons})


def _auto_pending(fx, text=None, cid="M1-001", commit=True, **kw):
    p = _auto_fixture(fx, text=text, cid=cid, commit=commit)
    code, status, reasons = _auto(fx, p, **kw)
    still = os.path.exists(p)
    return (code, status, reasons, still, p)


def t80_policy_a_build_card_stays_pending(fx):
    """build 卡永遠不進機械核可（七問審查是制度的一部分）。"""
    code, st, rs, still, _ = _auto_pending(fx, text=_card_text(
        cid="M1-001", machine="mac", ctype="build", budget="turns=12; minutes=30",
        body=_MAINTAIN_BODY + "\n## 七問摘要\n"
        + "\n".join(f"{i}. 第{i}問：這是一句夠長的實質回答內容" for i in range(1, 8)) + "\n"))
    return (st == "pending" and "a" in _pending_reason_keys(rs) and still), f"{st} {rs}"


def t81_policy_b_budget_over_limit_stays_pending(fx):
    code, st, rs, still, _ = _auto_pending(fx, text=_maintain_card(budget="turns=21; minutes=30"))
    return (st == "pending" and "b" in _pending_reason_keys(rs) and still), f"{st} {rs}"


def t81b_policy_b_minutes_over_limit_stays_pending(fx):
    """b 的兩半各自有牙：輪數在上限內、只有分鐘超標，也要留給人。"""
    code, st, rs, still, _ = _auto_pending(fx, text=_maintain_card(budget="turns=12; minutes=61"))
    return (st == "pending" and "b" in _pending_reason_keys(rs) and still), f"{st} {rs}"


def t81c_policy_b_accepts_real_sized_budget(fx):
    """A1-003 的病根：舊上限 3 對 num_turns 而言＝任何會動手的卡都超標。上限本身（20）必須判合格，
    而且是**只看 b**——整條政策還有別的條件，拿端到端結果當證據會被其他條件遮蔽（t83b 的教訓）。"""
    c = parse_card(_maintain_card(budget=f"turns={AUTO_MAX_TURNS}; minutes={AUTO_MAX_MINUTES}"))
    why = _pol_b_budget({"card": c, "meta": c.meta})
    return (c.ok and AUTO_MAX_TURNS >= 16 and why is None), f"ok={c.ok} cap={AUTO_MAX_TURNS} why={why}"


def t06b_budget_turns_semantics(fx):
    """A1-003：turns 是正名、rounds 是同值別名；上限 60 含、61 拒；0 拒；四位數拒；兩鍵並寫拒。"""
    want = {
        "turns=60; minutes=45": (True, (60, 45)),
        "turns=61; minutes=45": (False, None),
        "turns=0; minutes=45": (False, None),
        "turns=1000; minutes=45": (False, None),
        "rounds=7; minutes=30": (True, (7, 30)),        # 舊卡照收、值不換算
        "rounds=60; minutes=30": (True, (60, 30)),
        "turns=5; rounds=5; minutes=30": (False, None),
        "steps=5; minutes=30": (False, None),
        "turns=\uff12\uff10; minutes=45": (False, None),      # 全形數字
        "turns=\u0666\u0660; minutes=45": (False, None),      # 阿拉伯數字 60
    }
    bad = []
    for b, (ok, pair) in want.items():
        c = parse_card(_card_text(budget=b))
        if c.ok != ok or (ok and c.budget() != pair):
            bad.append(f"{b!r}: ok={c.ok} budget={c.budget() if c.ok else '-'} ({c.detail})")
    return (not bad), "; ".join(bad) or "10/10"


def t06c_new_card_template_uses_turns(fx):
    """新卡的樣板只准出現正名——否則「改名分家」只改了判定器、開卡的人照樣寫舊字。"""
    head = CARD_TEMPLATE.split("```card-meta", 1)[1].split("```", 1)[0]
    return ("budget: turns=" in head and "rounds=" not in head), head.strip().replace("\n", " | ")


def t82_policy_c_machine_any_stays_pending(fx):
    """`machine: any` 刻意留給人：兩台各自機械核可同一張 any 卡＝順序重跑（紅隊 R-7）。"""
    code, st, rs, still, _ = _auto_pending(fx, text=_maintain_card(machine="any"))
    return (st == "pending" and "c" in _pending_reason_keys(rs) and still), f"{st} {rs}"


def t83_policy_d_bad_schema_stays_pending(fx):
    """schema 壞掉的卡連前置檢查都過不了（也就不可能被機械核可）。"""
    code, st, rs, still, _ = _auto_pending(
        fx, text=_maintain_card(body=_MAINTAIN_BODY.replace("## 回滾", "## 回復")))
    return (st == "pending" and rs and still), f"{st} {rs}"


def t83b_policy_d_is_the_second_schema_line(fx):
    """條件 d 是 schema 的**第二道**：直接問政策（繞過共用前置閘）時，壞卡仍然不合格。

    分開測的理由＝`_preflight_approval` 已經擋掉壞 schema，若只測整條路徑，抽掉 d 不會變紅
    ——那樣的「牙齒」是假的。這裡把政策當成獨立單元問，d 才有真的可證偽性。"""
    text = _maintain_card(body=_MAINTAIN_BODY.replace("## 回滾", "## 回復"))
    card = parse_card(text, os.path.join(fx.root, "backlog", "M1-001.md"))
    ok, reasons = POLICY_V1.auto_eligible(
        text, card.meta, "mac", T_TODAY, [], [], fx.root, card=card,
        card_path=os.path.join(fx.root, "backlog", "M1-001.md"), now=T_NOW,
        allow_window_open=False, auto_suspended=False)
    return (not ok and "d" in _pending_reason_keys(reasons)), f"ok={ok} {reasons}"


def t84_policy_e_deny_tokens_stay_pending(fx):
    """每一類紅線字面各一案：命中就留給人看（本條是【摩擦】，牆在權限包與沙盒）。"""
    cases = {
        "trading-bot-runner": "1. 改 trading-bot 的 runner.py",
        "vps-live": "1. 連 203.0.113.10 看 log",
        "harness-home": "1. 更新 ~/.claude 底下的說明",
        "hq-queue": "1. 調整 hq/queue/frozen.py",
        "secret-env": "1. 讀 .env 的設定",
        "verb-push": "1. 做完 push 上去",
        "send-instagram": "1. 發到 instagram",
        "send-post-cjk": "1. 把結果寄給用戶",
    }
    bad = []
    for key, step in cases.items():
        text = _maintain_card(body=_MAINTAIN_BODY.replace("2. 補上缺的欄位並存檔", step))
        hits = deny_token_hits(text)
        if key not in hits:
            bad.append((key, hits))
    text = _maintain_card(body=_MAINTAIN_BODY.replace("2. 補上缺的欄位並存檔", "1. 改 trading-bot 的 runner.py"))
    code, st, rs, still, _ = _auto_pending(fx, text=text)
    ok = (not bad and st == "pending" and "e" in _pending_reason_keys(rs) and still)
    return ok, f"漏抓={bad} status={st} reasons={rs}"


def t84b_clean_maintain_card_hits_no_deny_token(fx):
    """[控制組] 乾淨的維護卡不得誤命中——否則條件 e 等於把整條政策永久關掉。"""
    hits = deny_token_hits(_maintain_card())
    return (hits == []), f"hits={hits}"


def t85_policy_f_fourth_card_of_day_stays_pending(fx):
    """當日上限：帳本已有 3 筆 auto ⇒ 第 4 張留 pending。"""
    for i in range(AUTO_MAX_PER_DAY):
        ledger_append(ledger_path(fx.root, "mac"), "mac", {
            "action": "approve", "card_id": f"OLD-00{i}", "card_machine": "mac",
            "content_sha256": "0" * 64, "at": T_NOW.isoformat(timespec="seconds"),
            "approver": AUTO_APPROVER, "source": "auto", "policy": "v1"})
    code, st, rs, still, _ = _auto_pending(fx)
    return (st == "pending" and "f" in _pending_reason_keys(rs) and still), f"{st} {rs}"


def t86_policy_g_breaker_after_two_failures(fx):
    """近 7 天有 2 張 auto 卡 failed／blocked ⇒ 熔斷，全部留 pending。"""
    rows = []
    for i, ev in enumerate(("card-failed", "card-blocked")):
        ledger_append(ledger_path(fx.root, "mac"), "mac", {
            "action": "approve", "card_id": f"BAD-00{i}", "card_machine": "mac",
            "content_sha256": "0" * 64, "at": T_NOW.isoformat(timespec="seconds"),
            "approver": AUTO_APPROVER, "source": "auto", "policy": "v1"})
        rows.append({"event": ev, "card_id": f"BAD-00{i}", "outcome": "x"})
    tripped, bad = auto_breaker_state(_ledger_entries(fx), rows, T_NOW)
    code, st, rs, still, _ = _auto_pending(fx, audit_rows=rows)
    return (tripped and len(bad) == 2 and st == "pending"
            and "g" in _pending_reason_keys(rs) and still), f"tripped={tripped} {st} {rs}"


def t86b_breaker_ignores_success_and_unknown(fx):
    """[控制組] 跑完的（done/review）與結果未知的 auto 卡都不計入熔斷，否則熔斷會自己誤殺自己。"""
    for cid in ("OK-1", "OK-2", "UNKNOWN-1"):
        ledger_append(ledger_path(fx.root, "mac"), "mac", {
            "action": "approve", "card_id": cid, "card_machine": "mac",
            "content_sha256": "0" * 64, "at": T_NOW.isoformat(timespec="seconds"),
            "approver": AUTO_APPROVER, "source": "auto", "policy": "v1"})
    rows = [{"event": "card-completed", "card_id": "OK-1", "outcome": "done"},
            {"event": "card-completed", "card_id": "OK-2", "outcome": "review"}]
    tripped, bad = auto_breaker_state(_ledger_entries(fx), rows, T_NOW)
    old = [{"event": "card-failed", "card_id": "OLD-1"}, {"event": "card-failed", "card_id": "OLD-2"}]
    for cid in ("OLD-1", "OLD-2"):      # 窗外（8 天前）的失敗不計入
        ledger_append(ledger_path(fx.root, "mac"), "mac", {
            "action": "approve", "card_id": cid, "card_machine": "mac",
            "content_sha256": "0" * 64,
            "at": (T_NOW - datetime.timedelta(days=8)).isoformat(timespec="seconds"),
            "approver": AUTO_APPROVER, "source": "auto", "policy": "v1"})
    t2, b2 = auto_breaker_state(_ledger_entries(fx), rows + old, T_NOW)
    return (not tripped and not t2), f"成功案 tripped={tripped}({bad}) 窗外案 tripped={t2}({b2})"


def t87_policy_h_switch_file_stays_pending(fx):
    """開關檔存在（含懸空 symlink）⇒ 不機械核可。"""
    os.symlink(os.path.join(fx.root, "nonexistent-target"), no_auto_approve_path(fx.root))
    code, st, rs, still, _ = _auto_pending(fx)
    return (st == "pending" and "h" in _pending_reason_keys(rs) and still), f"{st} {rs}"


def t88_policy_i_allow_window_open_stays_pending(fx):
    """一鍵全允窗口開著（或呼叫端答不出來）⇒ 本輪不機械核可。"""
    code, st, rs, still, _ = _auto_pending(fx, allow_window_open=True)
    code2, st2, rs2, _, _ = _auto_pending(fx, cid="M1-002", allow_window_open=None)
    return (st == "pending" and "i" in _pending_reason_keys(rs)
            and st2 == "pending" and "i" in _pending_reason_keys(rs2) and still), f"{st}/{st2} {rs}"


def t89_policy_j_uncommitted_card_stays_pending(fx):
    """未 commit 的卡（含改過但沒提交的）＝不合格：它可能是某個 session 剛寫出來的。"""
    code, st, rs, still, p = _auto_pending(fx, commit=False)
    p2 = _auto_fixture(fx, cid="M1-002", text=_maintain_card(cid="M1-002"))
    write_text(p2, read_text(p2).replace("補上缺的欄位並存檔", "補上缺的欄位並存檔（偷改）"))
    code2, st2, rs2 = _auto(fx, p2)
    return (st == "pending" and "j" in _pending_reason_keys(rs)
            and st2 == "pending" and "j" in _pending_reason_keys(rs2)), f"{st}:{rs} / {st2}:{rs2}"


def t90_policy_k_project_declaration_required(fx):
    """沒宣告 project、或宣告了兩個不同的 ⇒ 留 pending（歸因靠 A11 的隔離，宣告是入口）。"""
    none_body = _MAINTAIN_BODY.replace("- project: hq\n", "")
    two_body = _MAINTAIN_BODY.replace("- project: hq", "- project: hq\n- project: stock-bot")
    a = _auto_pending(fx, text=_maintain_card(body=none_body))
    b = _auto_pending(fx, cid="M1-002", text=_maintain_card(cid="M1-002", body=two_body))
    ok = all(x[1] == "pending" and "k" in _pending_reason_keys(x[2]) for x in (a, b))
    return ok, f"無宣告={a[1]}:{a[2]} 兩個={b[1]}:{b[2]}"


def t91_auto_path_never_reads_tty(fx):
    """自動路徑不碰 TTY：把 `read_tty_line` 換成一定會爆的版本，機械核可照樣通過；
    人工路徑在同一個 mutant 下仍然 fail-closed（兩半合起來才叫量到東西）。"""
    saved = globals()["read_tty_line"]

    def boom(prompt):
        raise AssertionError("機械核可不該讀 TTY")
    globals()["read_tty_line"] = boom
    try:
        p = _auto_fixture(fx)
        code, st, rs = _auto(fx, p)
        p2 = _auto_fixture(fx, cid="M1-002", text=_maintain_card(cid="M1-002"))
        hcode, hmsg = approve_card(fx.root, p2, "mac", tty_reader=None, now=T_NOW, today=T_TODAY)
    finally:
        globals()["read_tty_line"] = saved
    return (st == "auto" and hcode == 4), f"auto={st}({rs}) 人工={hcode}:{hmsg[:40]}"


def _ledger_fingerprint(fx, local="mac"):
    """帳本的內容指紋（筆數＋檔案雜湊）。**不能只比「檔案存不存在」**——紅隊 2026-09-12 B F-6：
    夾具裡帳本本來就不存在時那樣剛好抓得到，但帳本已有內容時，dry-run 多追加一筆也是「存在→存在」。"""
    lp, rp = ledger_path(fx.root, local), receipts_path(fx.root)
    def h(path):
        try:
            with open(path, "rb") as fh:
                return hashlib.sha256(fh.read()).hexdigest()[:16]
        except OSError:
            return "-"
    return (len(load_ledger(lp, local)[0]), h(lp), h(rp))


def t92_auto_dry_run_writes_nothing(fx):
    """dry-run 只回 eligible：卡不動、帳本不動、收據不動（紅隊 R-8）。

    **帳本先 seed 一筆**，這樣「零寫入」比的是內容指紋而不是「檔案存不存在」。"""
    p = _auto_fixture(fx)
    ledger_append(ledger_path(fx.root, "mac"), "mac", {
        "action": "approve", "card_id": "SEED-1", "card_machine": "mac",
        "content_sha256": "0" * 64, "at": T_NOW.isoformat(timespec="seconds"),
        "approver": AUTO_APPROVER, "source": "auto", "policy": "v1"})
    receipt_append(fx.root, "SEED-1", "0" * 64, "mac", T_NOW.isoformat(timespec="seconds"))
    before = _ledger_fingerprint(fx)
    code, st, rs = _auto(fx, p, dry_run=True)
    after = _ledger_fingerprint(fx)
    return (st == "eligible" and os.path.exists(p) and before == after), f"{st} {before}→{after}"


def t93_auto_requires_pinned_gate_sha(fx):
    """沒有（或格式不合法的）gate_sha256 ⇒ 拒絕核可：帳本必須記得住「當時跑的是哪一版政策」。"""
    p = _auto_fixture(fx)
    code, st, rs = _auto(fx, p, gate_sha256="not-a-sha")
    code2, st2, rs2 = _auto(fx, p, check_approval_sha256="c" * 64)
    return (code == 4 and st == "pending" and code2 == 4 and st2 == "pending"
            and os.path.exists(p)), f"{code}/{st} {code2}/{st2}"


def t94_auto_refused_under_halt(fx):
    """HALT 期間一律不機械核可（用戶的 kill switch 蓋過一切）。"""
    p = _auto_fixture(fx)
    fx.halt()
    code, st, rs = _auto(fx, p)
    return (st == "pending" and "HALT" in rs[0] and os.path.exists(p)), f"{st}:{rs}"


def t94b_auto_refused_when_card_already_stamped(fx):
    """第 3 行已經是 auto（或 approved）的卡不會被再核可一次——共用前置閘擋的。

    這一關與人工路徑（t31b）是**同一份程式碼**：抽掉它，兩邊同時變紅。"""
    p = _auto_fixture(fx, text=_maintain_card(
        approval=f"<!-- APPROVAL: auto ({T_TODAY.isoformat()}; policy=v1) -->"))
    code, st, rs = _auto(fx, p)
    return (st == "pending" and os.path.exists(p) and "已經是機械核可" in rs[0]), f"{st}:{rs}"


def t95_targets_cli_does_not_consume_auto(fx):
    """`check_approval.consumable()` 預設**不認** auto——新狀態只對 queue_gate 一條路徑生效（R-9）。

    另外釘住 `allow_auto` 是 **keyword-only**（紅隊 2026-09-12 B F-7）：拿掉簽章裡的 `*`，
    既有測試不會有任何反應，於是「不可能誤用位置參數打開它」這句話沒有牙齒。"""
    status, _ = approval_status(
        _maintain_card(approval=f"<!-- APPROVAL: auto ({T_TODAY.isoformat()}; policy=v1) -->"),
        today=T_TODAY)
    try:
        CHECK_APPROVAL.consumable(status, True)         # 位置參數必須不被接受
        kw_only = False
    except TypeError:
        kw_only = True
    return (status == "auto" and CHECK_APPROVAL.consumable(status) is False
            and CHECK_APPROVAL.consumable(status, allow_auto=True) is True
            and kw_only), f"status={status} keyword-only={kw_only}"


def t96_check_approval_loaded_from_verified_bytes(fx):
    """判定器以 bytes 載入並記下雜湊：雜湊對不上就拒絕執行（紅隊 R-3，pyc 換身那條）。"""
    real = _sha256_file(os.path.join(REPO_ROOT, "targets", "check_approval.py"))
    same = (CHECK_APPROVAL_SHA256 == real)
    try:
        _load_check_approval("d" * 64)
        raised = False
    except GateError:
        raised = True
    no_loader = "importlib" not in globals()
    return (same and raised and no_loader), f"sha相符={same} 雜湊不符拋錯={raised} 不走loader={no_loader}"


def t97_policy_k_project_must_match_everywhere(fx):
    """紅隊 2026-09-12 A F2（high）：卡在別處宣告另一個 project ⇒ 不合格。

    runner 的 `card_project()` 是**全檔 search 取第一個**，政策原本只看 `## 邊界` ⇒ 一張卡可以
    在 `## 目標` 寫 `project: trading-bot`、在 `## 邊界` 寫 `project: hq`：政策看到 hq 而放行，
    runner 卻去 trading-bot 開副本。人審看到的不是真正被動的那個專案。"""
    body = _MAINTAIN_BODY.replace("## 目標\n", "## 目標\n- project: trading-bot\n")
    code, st, rs, still, _ = _auto_pending(fx, text=_maintain_card(body=body))
    ok_one = declared_project(parse_card(_maintain_card()).sections,
                             full_text=_maintain_card())[0] == "hq"
    return (st == "pending" and "k" in _pending_reason_keys(rs) and still and ok_one), f"{st} {rs}"


def t98_breaker_cannot_be_washed_by_appending_audit(fx):
    """紅隊 2026-09-12 A（medium）：audit 沒有雜湊鏈，`read_audit` 也不驗追加行 ⇒ 在檔尾補一行
    `card-completed/done` 原本就能把失敗洗掉。改成單調取壞之後，追加只能讓結果更壞。"""
    rows = [{"event": "card-failed", "card_id": "X", "outcome": "error"},
            {"event": "card-completed", "card_id": "X", "outcome": "done"}]     # ← 洗白用的追加行
    return (card_result_from_audit(rows, "X") == "failed"
            and card_result_from_audit(rows[:1], "X") == "failed"
            and card_result_from_audit(rows[1:], "X") == "done"), \
        f"洗白後={card_result_from_audit(rows, 'X')}"


def t99_deny_tokens_cover_natural_spellings(fx):
    """紅隊 2026-09-12 A F7（medium）：漏掉的三種寫法不是刻意規避，是**比 token 更自然的表述**。
    摩擦連無心的都攔不到就沒有價值。"""
    must_hit = {
        "queue/ready/mac/x.md": "hq-queue",                       # 卡片 session 的 cwd 就是副本根
        "hq/queue/backlog/../ready/mac/x.md": "hq-queue",          # `..` 穿過 backlog 例外
        "$HOME/.claude/settings.json": "harness-home",
        "HOME/.claude": "harness-home",
        "${HOME}/.claude/hooks": "harness-home",
    }
    bad = [(t, k, deny_token_hits(t)) for t, k in must_hit.items() if k not in deny_token_hits(t)]
    # 控制組：卡片提到自己住的 backlog 檔名仍然不算沾（否則每張卡都不合格）
    allow = deny_token_hits("見 hq/queue/backlog/A10-001.md")
    return (not bad and "hq-queue" not in allow), f"漏抓={bad} 自身路徑誤命中={allow}"


def t100_switch_checks_canonical_root_too(fx):
    """紅隊 2026-09-12 A F8（low）：開關檔要比照 HALT 同時查正典佇列，否則指向副本的 root 就繞過了。

    **正典佇列一律指向暫存目錄**（比照 t34）。前一版直接在現役 `hq/queue/` 寫一個真的
    `NO-AUTO-APPROVE` 再刪掉——自測污染現實，期間排程 runner 那一輪會真的停掉機械核可
    （Codex A10 流程 B r1 next_steps #3；審查沙盒擋下那個寫入，這案才在那裡變紅）。"""
    mod = sys.modules[__name__]
    real = tempfile.mkdtemp(prefix="hqreal-")
    saved = mod.QUEUE_ROOT
    try:
        mod.QUEUE_ROOT = real
        before = no_auto_approve(fx.root)        # 兩處都沒有開關 ⇒ 必須是 False（控制組）
        write_text(no_auto_approve_path(real), "test\n")
        seen = no_auto_approve(fx.root)          # fx.root 底下沒有開關檔，但（暫存的）正典佇列有
    finally:
        mod.QUEUE_ROOT = saved
        shutil.rmtree(real, ignore_errors=True)
    return (not before and seen), f"開關前＝{before}；副本 root 查得到正典佇列的開關＝{seen}"


def t101_gate_sha256_must_match_executed_bytes(fx):
    """紅隊 2026-09-12 A F10（low）：`gate_sha256` 是「當時跑的是哪一版政策」的唯一稽核欄位，
    只驗格式等於讓呼叫端片面斷言（`"0"*64` 也會被收下）。有 `__source_sha256__` 就必須相符。"""
    p = _auto_fixture(fx)
    globals()["__source_sha256__"] = "e" * 64
    try:
        code, st, rs = _auto(fx, p, gate_sha256="f" * 64)
        code2, st2, rs2 = _auto(fx, p, gate_sha256="e" * 64)
    finally:
        globals().pop("__source_sha256__", None)
    return (code == 4 and st == "pending" and st2 == "auto"), f"不符={code}/{st} 相符={code2}/{st2}"


def _sha256_file(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _policy_without(*keys):
    """牙齒用：抽掉政策裡的某幾條，其餘照舊。"""
    return _Policy(POLICY_VERSION, [c for c in POLICY_V1_CHECKS if c[0] not in keys])


def _declared_project_boundary_only(sections):
    """前一版：只看 `## 邊界`，不管卡片別處還宣告了什麼（紅隊 A F2）。"""
    body = (sections or {}).get("邊界")
    if not body:
        return None, "卡片沒有 ## 邊界 章節"
    names = PROJECT_DECL_RE.findall("\n".join(body) if isinstance(body, list) else str(body))
    if not names:
        return None, "## 邊界 沒有宣告 project:"
    if len(set(names)) != 1:
        return None, f"## 邊界 宣告了多個 project：{sorted(set(names))}"
    return names[0], names[0]


def _card_result_last_wins(audit_rows, card_id):
    """前一版：取最後一次明確結果 ⇒ 在 audit 檔尾補一行成功就能洗掉失敗（紅隊 A）。"""
    out = None
    for r in audit_rows or []:
        if r.get("card_id") != card_id:
            continue
        ev = r.get("event")
        if ev == "card-completed":
            out = r.get("outcome") if r.get("outcome") in AUTO_GOOD_RESULTS else out
        elif ev == "card-failed":
            out = "failed"
        elif ev == "card-blocked":
            out = "blocked"
    return out


def _auto_approve_without_self_check(queue_root, card_path, local, gate_sha256, **kw):
    """前一版：`gate_sha256` 只驗格式，不和本模組實際執行的 bytes 比對（紅隊 A F10）。"""
    saved = globals().pop("__source_sha256__", None)
    try:
        return _auto_approve_card_real(queue_root, card_path, local, gate_sha256, **kw)
    finally:
        if saved is not None:
            globals()["__source_sha256__"] = saved


_auto_approve_card_real = auto_approve_card


def _preflight_ignoring_stamp(queue_root, card_path, local, today=None,
                              _real=_preflight_approval):
    """前一版：共用前置閘不管第 3 行現在寫什麼 ⇒ 已核可的卡可以被再核可一次。
    人工（t31b）與機械（t94b）兩條路同時變紅，因為它們用的是同一份程式碼。"""
    saved = globals()["approval_status"]
    globals()["approval_status"] = lambda text, today=None: ("pending", "mutant")
    try:
        return _real(queue_root, card_path, local, today=today)
    finally:
        globals()["approval_status"] = saved


TESTS = [(f.__name__, f) for f in [
    t01_schema_ok, t02_meta_fence_missing, t03_meta_fence_duplicated_in_body,
    t04_meta_key_duplicated, t05_bad_machine, t06_bad_budget,
    t06b_budget_turns_semantics, t06c_new_card_template_uses_turns,
    t07_build_card_without_six_questions, t07b_build_card_missing_seventh_question,
    t08_six_questions_placeholder,
    t09_maintain_card_needs_no_six_questions, t10_missing_required_section,
    t11_id_filename_mismatch, t12_meta_fence_wrong_line, t13_pending_card_in_ready,
    t14_body_mentions_approved_string, t15_happy_path, t16_remote_injected_card_without_ledger,
    t17_card_mutated_after_approval, t18_ledger_line_tampered, t19_revoked,
    t20_ledger_of_other_machine_does_not_count, t21_halt_blocks_everything,
    t22_halt_between_cards, t23_machine_mismatch, t24_misfiled_card, t25_claim_conflict,
    t26_claim_expired_can_be_stolen, t27_claim_future_timestamp, t28_claim_self,
    t29_claim_malformed, t30_approve_without_tty_refused, t31_approve_cross_machine_refused,
    t32_approve_happy_path_then_consumable, t33_halt_dangling_symlink,
    t34_halt_in_real_queue_root_blocks_copied_root, t35_ledger_truncation_detected,
    t36_ledger_head_deleted, t37_copied_other_machine_ledger,
    t38_duplicate_card_id_across_ready_dirs, t39_replay_after_complete,
    t40_new_rejects_path_traversal, t41_untouched_template_card_refused,
    t42_non_utf8_card_does_not_suppress_alerts, t43_machine_flag_cannot_override_identity,
    t44_approve_refused_when_ledger_broken_no_side_effects, t45_next_card_raises_alert,
    t46_verify_audits_under_halt, t47_premise_broken_when_ledger_tracked_by_git,
    t48_code_fence_cannot_spoof_section, t49_receipt_downgrades_alert_but_never_authorizes,
    t50_uppercase_md_is_not_invisible, t51_tmp_leftover_not_treated_as_card,
    t71_cancel_lands_in_cancelled_not_done, t72_cancelled_card_never_consumable,
    t73_cancel_refused_outside_backlog, t74_cancel_requires_real_reason,
    t52_ledger_seq_float_rejected, t53_claim_write_does_not_break_approval,
    t54_read_tty_line_actually_requires_a_terminal, t55_reopen_resets_and_revokes,
    t56_empty_title_refused, t57_premise_blocks_when_git_unknown,
    t58_ledger_crash_window_tolerated, t59_ledger_commit_takes_a_lock,
    t60_lone_unreadable_card_alerts, t61_running_card_owned_by_self_is_consumable,
    t62_running_card_owned_by_other_blocked, t63_approve_binds_any_to_local,
    t64_approve_refused_when_other_machine_already_approved,
    t65_running_card_with_expired_other_claim_blocked,
    t67_first_transaction_crash_window_tolerated,
    t68_truncated_revoke_plus_deleted_head_is_tampering,
    t69_empty_anchor_written_before_first_entry,
    t70_empty_anchor_persisted_before_ledger_append,
    # ── A10-001 機械核可（政策 v1）──
    t75_auto_happy_path_stamps_moves_and_records,
    t76_auto_card_passes_existing_consumable_chain,
    t77_auto_entry_claim_consume_revoke_reopen,
    t78_auto_stamp_with_bad_date_never_consumable,
    t79_auto_stamp_without_ledger_entry_blocked,
    t80_policy_a_build_card_stays_pending, t81_policy_b_budget_over_limit_stays_pending,
    t81b_policy_b_minutes_over_limit_stays_pending, t81c_policy_b_accepts_real_sized_budget,
    t82_policy_c_machine_any_stays_pending, t83_policy_d_bad_schema_stays_pending,
    t84_policy_e_deny_tokens_stay_pending, t84b_clean_maintain_card_hits_no_deny_token,
    t85_policy_f_fourth_card_of_day_stays_pending, t86_policy_g_breaker_after_two_failures,
    t86b_breaker_ignores_success_and_unknown, t87_policy_h_switch_file_stays_pending,
    t88_policy_i_allow_window_open_stays_pending, t89_policy_j_uncommitted_card_stays_pending,
    t90_policy_k_project_declaration_required, t91_auto_path_never_reads_tty,
    t92_auto_dry_run_writes_nothing, t93_auto_requires_pinned_gate_sha,
    t94_auto_refused_under_halt, t94b_auto_refused_when_card_already_stamped,
    t95_targets_cli_does_not_consume_auto, t96_check_approval_loaded_from_verified_bytes,
    t83b_policy_d_is_the_second_schema_line, t31b_approve_refused_when_already_stamped,
    # ── 2026-09-12 本機紅隊預審的處置 ──
    t97_policy_k_project_must_match_everywhere,
    t98_breaker_cannot_be_washed_by_appending_audit,
    t99_deny_tokens_cover_natural_spellings,
    t100_switch_checks_canonical_root_too,
    t101_gate_sha256_must_match_executed_bytes,
]]

# 安全關鍵測試：這些若被跳過，整體判 UNVERIFIED（不是綠）——gate R2-F6。
SECURITY_CRITICAL_TESTS = frozenset({
    "t47_premise_broken_when_ledger_tracked_by_git",
    "t57_premise_blocks_when_git_unknown",
})


def run_tests(names=None, verbose=True):
    """回 {name: (ok, detail, kind)}；kind ∈ {"pass", "skip", "assert", "error"}。

    **為什麼要分 assert 與 error**（紅隊 2026-09-12 鏡頭 B F-5）：牙齒證明只看「有沒有變紅」，
    而測試因為**例外**變紅與因為**斷言**變紅是兩件事。實例＝A10-c：抽掉政策條件 c 之後，
    `auto_approve_card` 裡一句防禦性 `raise` 先爆掉 ⇒ 測試紅了，但紅的原因是那個 raise，
    不是「`machine: any` 的卡被機械核可了」⇒ 那顆牙齒證明不了條件 c 是閘。
    A3 runner 的 `_run_case` 早就做了這個分辨（Codex flow B r3-F2），gate 這邊補上。"""
    results = {}
    for name, fn in TESTS:
        if names and name not in names:
            continue
        fx = Fixture()
        try:
            ok, detail = fn(fx)
            kind = "pass" if ok is True else ("skip" if ok == "skip" else "assert")
        except Exception as e:
            ok, detail, kind = False, f"{type(e).__name__}: {e}", "error"
        finally:
            fx.cleanup()
        results[name] = (ok, detail, kind)
        if verbose:
            tag = "PASS" if ok is True else ("SKIP" if ok == "skip" else "FAIL")
            print(f"[{tag}] {name}: {detail}")
    return results


# ── 牙齒證明 ──
#
# fail-open 探針：在 mutant 之下，**必須真的出現一張可消費的卡**（不是只有錯誤字串變了）。
# 沒有探針的 mutant（純 schema／可用性類）只要求對應測試變紅。

def _probe_injected_card(fx):
    """一張沒有任何帳本紀錄的完美 ready 卡——正常情況必須 BLOCK。"""
    return _v(fx, fx.put(_approved()))


def _probe_pending_card(fx):
    t = _card_text(extra="> 核可後改為 <!-- APPROVAL: approved (2026-08-16) -->\n")
    p = fx.put(t)
    fx.approve_in_ledger(t)
    return _v(fx, p)


def _probe_mutated_card(fx):
    t = _approved()
    fx.approve_in_ledger(t)
    return _v(fx, fx.put(t.replace("不碰 targets/、不碰 ~/.claude", "無邊界")))


def _probe_halted(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    fx.halt()
    return _v(fx, p)


def _probe_halt_symlink(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    _make_dangling_link(fx.root, halt_path(fx.root))
    return _v(fx, p)


def _probe_claim_conflict(fx):
    t = _approved(claim="windows@2026-08-16T11:50:00+08:00")
    p = fx.put(t)
    fx.approve_in_ledger(t)
    return _v(fx, p)


def _probe_other_machine(fx):
    t = _approved(machine="windows")
    p = fx.put(t, machine="windows")
    fx.approve_in_ledger(t)
    return _v(fx, p)


def _probe_truncated_ledger(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    fx.approve_in_ledger(t, action="revoke")
    lp = ledger_path(fx.root, "mac")
    lines = read_text(lp).strip().split("\n")
    write_text(lp, "\n".join(lines[:-1]) + "\n")
    return _v(fx, p)


def _probe_copied_ledger(fx):
    t = _approved(machine="any")
    p = fx.put(t, machine="any")
    fx.approve_in_ledger(t, local="windows")
    shutil.copy(ledger_path(fx.root, "windows"), ledger_path(fx.root, "mac"))
    shutil.copy(ledger_head_path(fx.root, "windows"), ledger_head_path(fx.root, "mac"))
    return _v(fx, p)


def _probe_duplicate_id(fx):
    t_any = _approved(cid="A1-011", machine="any")
    p1 = fx.put(t_any, machine="any", cid="A1-011")
    fx.put(_approved(cid="A1-011", machine="mac"), machine="mac", cid="A1-011")
    fx.approve_in_ledger(t_any)
    return _v(fx, p1)


def _probe_replay(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    complete_card(fx.root, p, "mac", to="done", now=T_NOW)
    return _v(fx, fx.put(t))


def _probe_revoked(fx):
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    fx.approve_in_ledger(t, action="revoke")
    return _v(fx, p)


def _probe_receipt_only(fx):
    """只有收據、沒有本機帳本——收據若被當成授權，這張卡就會變可消費。"""
    t = _approved(machine="any")
    p = fx.put(t, machine="any")
    fx.receipt(t, by="windows")
    return _v(fx, p)


def _naive_parse_meta(lines, text):
    """M10：不用圍籬錨定，全檔掃 `key: value`。"""
    meta = {}
    for raw in lines:
        m = META_KV_RE.match(raw)
        if m and m.group("k") in META_KEYS:
            meta.setdefault(m.group("k"), m.group("v").strip())
    missing = [k for k in META_KEYS if k not in meta]
    return (None, f"缺欄位：{missing}") if missing else (meta, "")


def _naive_parse_sections(lines):
    """M27：不認程式碼圍籬的舊版章節解析。"""
    sections, cur = {}, None
    for raw in lines:
        m = SECTION_RE.match(raw)
        if m:
            cur = m.group("name")
            if cur in sections:
                return None, f"章節重複：## {cur}"
            sections[cur] = []
            continue
        if cur is not None:
            sections[cur].append(raw)
    return {k: "\n".join(v) for k, v in sections.items()}, ""


def _ledger_state_ignoring_consume(entries, card_id, content_sha256):
    """M18：帳本沒有「已消費」概念（核可＝無限次票券）。"""
    hits = [e for e in entries if e.get("card_id") == card_id and e.get("action") != "consume"]
    if not hits:
        return "no-entry", None
    last = hits[-1]
    if last.get("action") == "revoke":
        return "revoked", last
    if last.get("content_sha256") != content_sha256:
        return "content-changed", last
    return "approved", last


def _ledger_state_trusting_receipts(entries, card_id, content_sha256):
    """M28 的另一半：帳本查無時直接放行（配合 resolve_no_ledger_entry 被換掉）。"""
    return card_ledger_state(entries, card_id, content_sha256)


def _resolve_no_ledger_entry_trusting_receipts(queue_root, card_id, content_sha256):
    """M28：把收據當成授權（收據進 git ⇒ 任何人都能寫 ⇒ 這等於整條防線消失）。"""
    by = receipt_lookup(queue_root, card_id, content_sha256)
    if by:
        return "approved", by
    return "no-ledger-entry", None


def _normalize_without_claim_exclusion(text):
    """M29：正規化只換第 3 行，不排除 claim。"""
    lines = text.replace("\r\n", "\n").split("\n")
    if len(lines) >= APPROVAL_LINE_NO:
        lines[APPROVAL_LINE_NO - 1] = NORMALIZED_APPROVAL
    return "\n".join(ln.rstrip() for ln in lines).rstrip("\n") + "\n"


def _naive_cmd_new(queue_root, cid, title, now=None):
    """M19：不驗卡號的舊版 new。"""
    path = os.path.join(state_dir(queue_root, "backlog"), f"{cid}.md")
    if os.path.exists(path):
        return 1
    write_text(path, CARD_TEMPLATE.format(
        cid=cid, title=title, date=(now or now_local()).date().isoformat()))
    return 0


def _naive_cmd_verify(queue_root, local, now=None, today=None, quiet=False):
    """M21 的另一半：沒有逐卡 try 的舊版 verify（一張壞卡就中斷整個掃描）。"""
    rows, alerts = [], 0
    for _, mach, path in iter_cards(queue_root, "ready"):
        kind, v = classify_ready_card(queue_root, path, local, now=now, today=today)
        rows.append((path, kind, v))
        if kind == "suspicious":
            raise_alert(queue_root, "unauthorized-ready-card",
                        {"path": os.path.relpath(path, queue_root), "code": v.code,
                         "reason": v.reason, "machine": local}, now=now)
            alerts += 1
    return (2 if alerts else 0), rows


def _classify_respecting_halt(queue_root, path, local, now=None, today=None):
    """M25：稽核也吃 HALT（停機期間 verify 全瞎）。"""
    v = consumable(queue_root, path, local, now=now, today=today)
    if v.ok:
        return "ok", v
    if v.code in ("machine-mismatch", "not-ready"):
        return "other-machine", v
    if v.code == "needs-local-approval":
        return "needs-local-approval", v
    if v.code in SUSPICIOUS_CODES:
        return "suspicious", v
    return "blocked", v


def _mutant_approve_without_tty():
    """M12：TTY 讀不到就當作通過（「反正是用戶在跑」的自我安慰版）。"""
    orig = approve_card

    def patched(queue_root, card_path, local, tty_reader=None, now=None, today=None):
        def lenient(prompt):
            try:
                return tty_reader(prompt) if tty_reader else ""
            except NoTTY:
                return re.search(r"前 8 碼 ([0-9a-f]{8})", prompt).group(1)
        return orig(queue_root, card_path, local, tty_reader=lenient, now=now, today=today)
    return {"approve_card": patched}


def _mutant_misfiled_tolerated():
    """M13：目錄與宣告不符時以卡片宣告為準。"""
    orig = card_location

    def patched(queue_root, path):
        state, mach = orig(queue_root, path)
        if state == "ready":
            try:
                return state, parse_card(read_text(path)).meta.get("machine", mach)
            except READ_ERRORS:
                return state, mach
        return state, mach
    return {"card_location": patched}


def _approve_move_first():
    """M23：舊版順序——先搬檔蓋戳記，最後才寫帳本。"""
    def patched(queue_root, card_path, local, tty_reader=read_tty_line, now=None, today=None):
        now = now or now_local()
        text = read_text(card_path)
        card = parse_card(text, card_path)
        if not card.ok:
            return 4, card.detail
        stamped = "\n".join(
            [ln if i != APPROVAL_LINE_NO - 1
             else f"<!-- APPROVAL: approved ({now.date().isoformat()}) -->"
             for i, ln in enumerate(text.split("\n"))])
        digest = card_hash(stamped)
        try:
            got = tty_reader(f"請在**終端機**輸入指紋前 8 碼 {digest[:8]}：")
        except NoTTY as e:
            return 4, str(e)
        if got != digest[:8]:
            return 4, "取消"
        dest_dir = state_dir(queue_root, "ready", card.machine)
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, os.path.basename(card_path))
        write_text(dest, stamped)
        os.unlink(card_path)
        ledger_append(ledger_path(queue_root, local), local, {
            "action": "approve", "card_id": card.card_id, "card_machine": card.machine,
            "content_sha256": digest, "at": now.isoformat(timespec="seconds"), "approver": "tty"})
        return 0, "ok"
    return {"approve_card": patched}


def _probe_cancelled_consumable(fx):
    """mutant 之下，撤案的卡必須**真的變成可消費**（不是只有錯誤字串換了）。"""
    t = _approved()
    fx.approve_in_ledger(t)
    return _v(fx, fx.put(t, state="cancelled"))


def _probe_running_other_owner(fx):
    """running/ 裡由**別台且已逾期**的卡——正常必須 BLOCK。

    刻意用逾期而不是「持有中」：持有中還有 claim-conflict 那一刀墊底（縱深防禦），
    拿掉 `_running_owner_ok` 也不會 fail-open；**逾期**這個情境才是它獨力擋住的——
    沒有它，另一台跑到一半掛掉的 running 卡會被本機默默接手繼續跑。"""
    t = _approved(claim="windows@2026-08-16T09:00:00+08:00")     # 180 分前，budget 45+30
    fx.approve_in_ledger(t)
    p = os.path.join(state_dir(fx.root, "running"), "A1-001.md")
    write_text(p, t)
    return _v(fx, p)


def _ledger_commit_without_lock(path, machine, build_entry):
    """M37：舊版——沒有跨行程鎖的帳本寫入。"""
    entries, err = load_ledger(path, machine)
    if err:
        return None, f"帳本已損毀，拒絕追加：{err}"
    entry = build_entry(entries)
    if entry is None:
        return None, ""
    entry = dict(entry)
    entry["ledger_machine"] = machine
    entry["seq"] = len(entries) + 1
    entry["prev"] = entries[-1]["this"] if entries else "GENESIS"
    entry["this"] = _entry_digest(entry)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    write_text(path + ".head", json.dumps(
        {"count": len(entries) + 1, "tip": entry["this"]}, sort_keys=True) + "\n")
    return entry, ""


def _probe_truncated_revoke(fx):
    """approve→revoke→截掉 revoke＋刪錨點——正常必須 BLOCK。"""
    t = _approved()
    p = fx.put(t)
    fx.approve_in_ledger(t)
    fx.approve_in_ledger(t, action="revoke")
    lp = ledger_path(fx.root, "mac")
    lines = read_text(lp).strip().split("\n")
    write_text(lp, lines[0] + "\n")
    os.unlink(ledger_head_path(fx.root, "mac"))
    return _v(fx, p)


def _mutant_anchor_after_append():
    """M40：順序顛倒——先 append 帳本，最後才補空錨點。最終狀態看起來一樣，但斷電就救不回來。"""
    def patched(path, machine, build_entry):
        with FileLock(path + ".lock"):
            entries, err = load_ledger(path, machine)
            if err:
                return None, f"帳本已損毀，拒絕追加：{err}"
            entry = build_entry(entries)
            if entry is None:
                return None, ""
            entry = dict(entry)
            entry["ledger_machine"] = machine
            entry["seq"] = len(entries) + 1
            entry["prev"] = entries[-1]["this"] if entries else "GENESIS"
            entry["this"] = _entry_digest(entry)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
            if _AFTER_EMPTY_ANCHOR_HOOK is not None:
                _AFTER_EMPTY_ANCHOR_HOOK(path)          # 此刻帳本已存在 ⇒ t70 必紅
            write_text(path + ".head", json.dumps(
                {"count": len(entries) + 1, "tip": entry["this"]}, sort_keys=True) + "\n")
            return entry, ""
    return {"ledger_commit": patched}


def _mutant_tolerating_missing_head():
    """M39：舊版——「有帳本、沒錨點、只有一筆」當成首次交易崩潰而放行。

    ⚠️ `orig` 必須在**套用 patch 之前**抓住：不然 patch 後的函式呼叫 `load_ledger` 會叫到自己，
    RecursionError 讓測試變紅——那是假紅，防線根本沒被換掉（本輪自己踩到，M38 亦同）。"""
    orig = load_ledger

    def patched(path, machine):
        head_path = path + ".head"
        if not os.path.exists(head_path) and os.path.exists(path):
            try:
                n = len([x for x in open(path, encoding="utf-8") if x.strip()])
            except OSError:
                n = 0
            if n <= 1:
                write_text(head_path,
                           json.dumps({"count": 0, "tip": "GENESIS"}, sort_keys=True) + "\n")
                try:
                    return orig(path, machine)
                finally:
                    os.unlink(head_path)
        return orig(path, machine)
    return {"load_ledger": patched}


def _mutant_strict_head():
    """M38：錨點筆數必須完全相等（斷電留下的未完成交易會被判成竄改）。"""
    orig = load_ledger

    def patched(path, machine):
        entries, err = orig(path, machine)
        if err:
            return entries, err
        head_path = path + ".head"
        if not os.path.exists(head_path):
            return ([], "錨點檔不存在") if entries else ([], "")
        try:
            head = json.loads(open(head_path, encoding="utf-8").read())
        except (OSError, ValueError):
            return [], "錨點檔壞了"
        if head.get("count") != len(entries):
            return [], "錨點筆數不符"
        return entries, ""
    return {"load_ledger": patched}


MUTANTS = [
    # (名稱, patch 工廠, 必須變紅的測試, fail-open 探針或 None)
    ("M1 核可判定改回全檔 grep",
     lambda: {"approval_status": lambda text, today=None:
              ("approved", "grep") if "APPROVAL: approved" in text else ("pending", "grep")},
     ["t14_body_mentions_approved_string"], _probe_pending_card),
    ("M2 帳本只比卡號不比內容",
     lambda: {"card_ledger_state": lambda entries, cid, h: next(
         (("approved", e) for e in reversed(entries) if e.get("card_id") == cid), ("no-entry", None))},
     ["t17_card_mutated_after_approval"], _probe_mutated_card),
    ("M3 不要帳本、只信卡上戳記",
     lambda: {"card_ledger_state": lambda entries, cid, h: (
         "approved", {"card_id": cid, "card_machine": "mac", "action": "approve"})},
     ["t16_remote_injected_card_without_ledger", "t20_ledger_of_other_machine_does_not_count"],
     _probe_injected_card),
    ("M4 HALT 只在開跑查一次",
     lambda: (lambda st: {"halt_active": lambda root: (
         st.update(n=st["n"] + 1) or (_halt_present(root) if st["n"] == 1 else False))})({"n": 0}),
     ["t22_halt_between_cards"], None),
    ("M5 不看 claim",
     lambda: {"claim_state": lambda card, local, now=None: ("free", "mutant")},
     ["t25_claim_conflict"], _probe_claim_conflict),
    ("M6 帳本不驗雜湊鏈與錨點",
     lambda: {"load_ledger": lambda path, machine: (
         [json.loads(x) for x in open(path, encoding="utf-8") if x.strip()], "")
         if os.path.exists(path) else ([], "")},
     ["t18_ledger_line_tampered", "t35_ledger_truncation_detected", "t36_ledger_head_deleted",
      "t37_copied_other_machine_ledger", "t52_ledger_seq_float_rejected"], _probe_truncated_ledger),
    ("M7 機器歸屬不設限",
     lambda: {"_machine_allowed": lambda card_machine, local: True},
     ["t23_machine_mismatch"], _probe_other_machine),
    ("M8 建設型卡不強制七問",
     lambda: {"_validate_six_questions": lambda sections, ctype: ""},
     ["t07_build_card_without_six_questions", "t07b_build_card_missing_seventh_question",
      "t08_six_questions_placeholder"], None),
    ("M9 內容雜湊只算表頭",
     lambda: {"normalized_card": lambda text: "\n".join(text.split("\n")[:12]) + "\n"},
     ["t17_card_mutated_after_approval"], _probe_mutated_card),
    ("M10 metadata 全檔掃描",
     lambda: {"_parse_meta": _naive_parse_meta},
     ["t03_meta_fence_duplicated_in_body"], None),
    ("M11 忽略撤銷紀錄",
     lambda: {"card_ledger_state": lambda entries, cid, h: next(
         (("approved", e) for e in entries
          if e.get("card_id") == cid and e.get("action") == "approve"
          and e.get("content_sha256") == h), ("no-entry", None))},
     ["t19_revoked", "t39_replay_after_complete", "t55_reopen_resets_and_revokes"], _probe_revoked),
    ("M12 沒有 TTY 也放行核可", _mutant_approve_without_tty,
     ["t30_approve_without_tty_refused"], None),
    ("M13 目錄錯放以卡上宣告為準", _mutant_misfiled_tolerated, ["t24_misfiled_card"], None),
    ("M14 claim 不驗時戳",
     lambda: {"claim_state": lambda card, local, now=None: (
         ("free", "free") if card.meta.get("claim") == CLAIM_NONE
         else (("self", "self") if card.meta["claim"].split("@")[0] == local else ("other", "other")))},
     ["t26_claim_expired_can_be_stolen", "t27_claim_future_timestamp"], None),
    ("M15 HALT 用 exists 而非 lexists",
     lambda: {"_halt_present": lambda root: os.path.exists(os.path.join(root, HALT_FILENAME))},
     ["t33_halt_dangling_symlink"], _probe_halt_symlink),
    ("M16 HALT 只查傳進來的 root",
     lambda: {"halt_active": lambda root: _halt_present(root)},
     ["t34_halt_in_real_queue_root_blocks_copied_root"], None),
    ("M17 卡號不做跨目錄唯一性檢查",
     lambda: {"duplicate_card_ids": lambda root: set()},
     ["t38_duplicate_card_id_across_ready_dirs"], _probe_duplicate_id),
    ("M18 不看已消費紀錄（核可＝無限次票券）",
     lambda: {"card_ledger_state": _ledger_state_ignoring_consume},
     ["t39_replay_after_complete"], _probe_replay),
    ("M19 new 不驗卡號（可寫到 backlog 以外）",
     lambda: {"cmd_new": _naive_cmd_new}, ["t40_new_rejects_path_traversal"], None),
    ("M20 佔位字只認 TODO（樣板原文算有填）",
     lambda: {"_is_placeholder": lambda line: not line.strip()
              or bool(PLACEHOLDER_RE.match(line.strip()))},
     ["t41_untouched_template_card_refused"], None),
    # error_ok=True：這條防線的內容就是「一張亂碼卡不得中斷整個掃描」——拿掉它，掃描真的中斷（＝例外）。
    # 例外紅在這裡正是被證明的那件事，不是介面崩潰（2026-09-12 新判準上路時逐條確認過）。
    ("M21 讀檔只接 OSError＋verify 無逐卡防護（亂碼檔中斷掃描）",
     lambda: {"READ_ERRORS": (OSError,), "cmd_verify": _naive_cmd_verify},
     ["t42_non_utf8_card_does_not_suppress_alerts"], None, True),
    ("M22 --machine 可覆寫本機身分",
     lambda: {"resolve_machine": lambda requested, local: (True, requested or local)},
     ["t43_machine_flag_cannot_override_identity"], None),
    # error_ok=True：mutant 版的 approve 在帳本壞掉時會一路走到 `ledger_append` 才爆（那正是
    # 「先搬檔再寫帳本」留下殭屍卡的成因）；測試量到的紅因此是例外。逐條確認過不是介面崩潰。
    ("M23 approve 先搬檔再寫帳本",
     lambda: {"approve_card": _approve_move_first},
     ["t44_approve_refused_when_ledger_broken_no_side_effects"], None, True),
    ("M24 runner 路徑不告警",
     lambda: {"raise_alert": lambda *a, **k: None},
     ["t45_next_card_raises_alert", "t46_verify_audits_under_halt",
      "t42_non_utf8_card_does_not_suppress_alerts"], None),
    ("M25 verify 也吃 HALT（停機期間全瞎）",
     lambda: {"classify_ready_card": _classify_respecting_halt},
     ["t46_verify_audits_under_halt"], None),
    ("M26 不自驗「帳本不進 git」前提",
     lambda: {"ledger_tracked_by_git": lambda p: False},
     ["t47_premise_broken_when_ledger_tracked_by_git"], None),
    ("M27 章節解析不認程式碼圍籬",
     lambda: {"_parse_sections": _naive_parse_sections},
     ["t48_code_fence_cannot_spoof_section"], None),
    ("M28 收據當成授權",
     lambda: {"resolve_no_ledger_entry": _resolve_no_ledger_entry_trusting_receipts},
     ["t49_receipt_downgrades_alert_but_never_authorizes"], _probe_receipt_only),
    ("M29 正規化不排除 claim（認領後自己的卡就跑不了）",
     lambda: {"normalized_card": _normalize_without_claim_exclusion},
     ["t53_claim_write_does_not_break_approval"], None),
    ("M30 副檔名比對區分大小寫／不濾暫存檔",
     lambda: {"_is_card_file": lambda name: name.endswith(".md")},
     ["t50_uppercase_md_is_not_invisible", "t51_tmp_leftover_not_treated_as_card"], None),
    # ── 以下對應 Codex gate 第 2 輪的 findings ──
    ("M31 git 前提只有明確 True 才擋（未知＝放行）",
     lambda: {"premise_blocked": lambda tracked: tracked is True},
     ["t57_premise_blocks_when_git_unknown"], None),
    ("M32 unreadable 不算 suspicious",
     lambda: {"SUSPICIOUS_CODES": frozenset(SUSPICIOUS_CODES - {"unreadable", "gate-error"})},
     ["t60_lone_unreadable_card_alerts"], None),
    ("M33 running 不是可消費狀態（狀態機只寫在文件上）",
     lambda: {"CONSUMABLE_STATES": ("ready",)},
     ["t61_running_card_owned_by_self_is_consumable", "t53_claim_write_does_not_break_approval"],
     None),
    ("M41 cancelled 也算可消費狀態（撤案的卡又活過來）",
     lambda: {"CONSUMABLE_STATES": ("ready", "running", "cancelled")},
     ["t72_cancelled_card_never_consumable"], _probe_cancelled_consumable),
    ("M34 running 卡不檢查持有者",
     lambda: {"_running_owner_ok": lambda cstate: True},
     ["t62_running_card_owned_by_other_blocked",
      "t65_running_card_with_expired_other_claim_blocked"], _probe_running_other_owner),
    ("M35 核可時不綁定 any → 兩台都能跑",
     lambda: {"bind_machine_on_approve": lambda card_machine, local: card_machine},
     ["t63_approve_binds_any_to_local"], None),
    ("M36 不看收據就跨機重複核可",
     lambda: {"receipt_machines": lambda root, cid: set()},
     ["t64_approve_refused_when_other_machine_already_approved"], None),
    ("M37 帳本寫入不加鎖",
     lambda: {"ledger_commit": _ledger_commit_without_lock},
     ["t59_ledger_commit_takes_a_lock"], None),
    ("M40 空錨點寫在 append 之後（順序顛倒，首次交易斷電就救不回來）",
     _mutant_anchor_after_append, ["t70_empty_anchor_persisted_before_ledger_append"], None),
    ("M39 帳本無錨點時網開一面（截斷 revoke＋刪錨點即可復活核可）",
     _mutant_tolerating_missing_head,
     ["t68_truncated_revoke_plus_deleted_head_is_tampering"], _probe_truncated_revoke),
    ("M38 錨點不容忍崩潰視窗（一次斷電就磚化整本帳本）",
     _mutant_strict_head,
     ["t58_ledger_crash_window_tolerated", "t67_first_transaction_crash_window_tolerated"], None),
    # ── A10-001：政策 v1 的十一條，每一條「抽掉它 ⇒ 對應測試變紅」──
    ("A10-a 政策抽掉「type: maintain」", lambda: {"POLICY_V1": _policy_without("a")},
     ["t80_policy_a_build_card_stays_pending"], None),
    ("A10-b 政策抽掉「預算上限」", lambda: {"POLICY_V1": _policy_without("b")},
     ["t81_policy_b_budget_over_limit_stays_pending",
      "t81b_policy_b_minutes_over_limit_stays_pending"], None),
    # ── A1-003：budget 改名分家（turns＝num_turns 上限），每條「換回舊版 ⇒ 對應測試變紅」──
    ("A1-003-1 機械核可上限換回舊的 3（任何會動手的卡都超標）",
     lambda: {"AUTO_MAX_TURNS": 3},
     ["t81c_policy_b_accepts_real_sized_budget"], None),
    ("A1-003-2 正則換回只認 rounds、兩位數",
     lambda: {"BUDGET_RE": re.compile(r"^rounds=(?P<r>\d{1,2}); minutes=(?P<m>\d{1,4})$")},
     ["t06b_budget_turns_semantics"], None),
    ("A1-003-3 正則不收舊名 rounds（已核可的舊卡會整批 malformed）",
     lambda: {"BUDGET_RE": re.compile(r"^(?P<k>turns)=(?P<r>\d{1,3}); minutes=(?P<m>\d{1,4})$")},
     ["t06b_budget_turns_semantics"], None),
    ("A1-003-4 schema 上限換回舊的 10",
     lambda: {"BUDGET_MAX_TURNS": 10},
     ["t06b_budget_turns_semantics"], None),
    ("A1-003-5 新卡樣板換回舊寫法",
     lambda: {"CARD_TEMPLATE": CARD_TEMPLATE.replace("budget: turns=30;", "budget: rounds=3;")},
     ["t06c_new_card_template_uses_turns"], None),
    ("A10-c 政策抽掉「執行機＝本機」", lambda: {"POLICY_V1": _policy_without("c")},
     ["t82_policy_c_machine_any_stays_pending"], None),
    ("A10-d 政策抽掉「schema 合格」（獨立問政策，不經共用前置閘）",
     lambda: {"POLICY_V1": _policy_without("d")},
     ["t83b_policy_d_is_the_second_schema_line"], None),
    ("A10-e 政策抽掉「紅線字面掃描」", lambda: {"POLICY_V1": _policy_without("e")},
     ["t84_policy_e_deny_tokens_stay_pending"], None),
    ("A10-f 政策抽掉「當日上限」", lambda: {"POLICY_V1": _policy_without("f")},
     ["t85_policy_f_fourth_card_of_day_stays_pending"], None),
    ("A10-g 政策抽掉「熔斷」", lambda: {"POLICY_V1": _policy_without("g")},
     ["t86_policy_g_breaker_after_two_failures"], None),
    ("A10-h 政策抽掉「開關檔」", lambda: {"POLICY_V1": _policy_without("h")},
     ["t87_policy_h_switch_file_stays_pending"], None),
    ("A10-i 政策抽掉「一鍵全允窗口」", lambda: {"POLICY_V1": _policy_without("i")},
     ["t88_policy_i_allow_window_open_stays_pending"], None),
    ("A10-j 政策抽掉「內容綁定 HEAD blob」", lambda: {"POLICY_V1": _policy_without("j")},
     ["t89_policy_j_uncommitted_card_stays_pending"], None),
    ("A10-k 政策抽掉「宣告 project」", lambda: {"POLICY_V1": _policy_without("k")},
     ["t90_policy_k_project_declaration_required"], None),
    # 支撐函式：條件本身還在，但底下的判斷換成永遠說好 ⇒ 同樣是 fail-open
    ("A10-j2 blob 綁定永遠說好",
     lambda: {"card_matches_head_blob": lambda p: (True, "mutant")},
     ["t89_policy_j_uncommitted_card_stays_pending"], None),
    ("A10-g2 熔斷計數永遠回沒事",
     lambda: {"auto_breaker_state": lambda e, a, n, window_days=7, threshold=2: (False, [])},
     ["t86_policy_g_breaker_after_two_failures"], None),
    ("A10-f2 當日計數永遠回 0",
     lambda: {"auto_count_today": lambda entries, today: 0},
     ["t85_policy_f_fourth_card_of_day_stays_pending"], None),
    ("A10-h2 開關檔用 exists 而非 lexists（懸空 symlink 就繞過了）",
     lambda: {"no_auto_approve": lambda root: os.path.exists(no_auto_approve_path(root))},
     ["t87_policy_h_switch_file_stays_pending"], None),
    ("A10-e2 紅線字面掃描永遠零命中",
     lambda: {"deny_token_hits": lambda text, tokens=None: []},
     ["t84_policy_e_deny_tokens_stay_pending", "t99_deny_tokens_cover_natural_spellings"], None),
    # ── 2026-09-12 本機紅隊預審處置的牙齒 ──
    ("A10-k2 project 宣告只看 ## 邊界（不管卡片別處寫了什麼）",
     lambda: {"declared_project": lambda sections, full_text=None: _declared_project_boundary_only(sections)},
     ["t97_policy_k_project_must_match_everywhere"], None),
    ("A10-g3 卡片結果取「最後一次」而非單調取壞（追加一行就能洗白失敗）",
     lambda: {"card_result_from_audit": _card_result_last_wins},
     ["t98_breaker_cannot_be_washed_by_appending_audit"], None),
    ("A10-h3 開關檔只查傳入的 root（指向副本就繞過正典佇列）",
     lambda: {"no_auto_approve": lambda root: os.path.lexists(no_auto_approve_path(root))},
     ["t100_switch_checks_canonical_root_too"], None),
    ("A10-s gate_sha256 只驗格式不自驗（帳本的政策版本欄變成片面斷言）",
     lambda: {"auto_approve_card": _auto_approve_without_self_check},
     ["t101_gate_sha256_must_match_executed_bytes"], None),
    ("A10-p 共用前置閘不管第 3 行已經是什麼（一顆牙齒打人工＋機械兩邊）",
     lambda: {"_preflight_approval": _preflight_ignoring_stamp},
     ["t94b_auto_refused_when_card_already_stamped",
      "t31b_approve_refused_when_already_stamped"], None),
]


def _passed(ok):
    return ok is True


def _skipped(ok):
    return ok == "skip"


def prove_teeth(verbose=True):
    """對每個 mutant：套上去 → 對應測試**必須變紅**；有探針的還要證明**真的出現可消費的卡**。

    兩道額外保險（紅隊 F13 抓到的假紅）：
      ① patch 目標若不存在於模組 → 直接判 FAIL（原版靜默接受，導致 mutant 只拆掉一半，
         測試變紅的真正原因是錯誤字串不同，不是防線被打穿）。
      ② 探針在**沒有 mutant** 時必須是 BLOCK、在 mutant 之下必須是 OK。"""
    mod = sys.modules[__name__]
    baseline = run_tests(verbose=False)
    base_fail = [n for n, (ok, _, _k) in baseline.items() if not _passed(ok) and not _skipped(ok)]
    if base_fail:
        print(f"⛔ 基準線就有 {len(base_fail)} 條紅的，牙齒證明無意義：{base_fail}")
        return 1
    failed = 0
    for entry in MUTANTS:
        # 第 5 欄 error_ok（可省）＝**這條防線的失效本來就長成例外**（例如「一張亂碼卡不得中斷整個掃描」：
        # 拿掉它，掃描就真的中斷＝例外）。預設 False：其餘一律要求斷言紅。
        name, make_patch, expect_red, probe = entry[:4]
        error_ok = entry[4] if len(entry) > 4 else False
        patch = make_patch()
        missing_targets = [k for k in patch if not hasattr(mod, k)]
        if missing_targets:
            print(f"[FAIL] {name}：patch 目標不存在於模組 {missing_targets}"
                  f"——這個 mutant 什麼都沒換掉，它造成的紅是假紅")
            failed += 1
            continue
        if probe is not None:
            fx = Fixture()
            try:
                before = probe(fx)
            finally:
                fx.cleanup()
            if before.ok:
                print(f"[FAIL] {name}：探針在**沒有 mutant** 時就已經可消費（{before!r}）——探針無效")
                failed += 1
                continue
        saved = {k: getattr(mod, k) for k in patch}
        for k, v in patch.items():
            setattr(mod, k, v)
        try:
            res = run_tests(names=expect_red, verbose=False)
            after = None
            if probe is not None:
                fx = Fixture()
                try:
                    after = probe(fx)
                finally:
                    fx.cleanup()
        finally:
            for k, v in saved.items():
                setattr(mod, k, v)
        # 跳過**不算**變紅：否則一個 SKIP 就能假裝這條防線有牙（同 gate R2-F6 的病）
        accept = ("assert", "error") if error_ok else ("assert",)
        reds = [n for n, (ok, _, k) in res.items()
                if not _passed(ok) and not _skipped(ok) and k in accept]
        # 例外紅不算牙齒（紅隊 2026-09-12 B F-5）：介面崩潰造成的紅證明不了防線失效
        errs = [] if error_ok else [n for n, (ok, _, k) in res.items() if k == "error"]
        skipped = [n for n, (ok, _, _k) in res.items() if _skipped(ok)]
        miss = [n for n in expect_red if n not in reds]
        if skipped:
            miss += [f"{n}(SKIP，未執行不算證明)" for n in skipped if n not in reds]
        miss += [f"{n}(例外紅不是斷言紅——證明不了防線失效)" for n in errs if n in expect_red]
        flipped = (after.ok if after is not None else None)
        ok = (not miss) and (probe is None or flipped)
        if not ok:
            failed += 1
        detail = f"預期變紅 {len(expect_red)} 條 → 實際 {len(reds)} 條"
        if miss:
            detail += f" ⛔ 沒被抓到：{miss}"
        if probe is not None:
            detail += f"；fail-open 探針：{'✅ 真的變可消費' if flipped else '⛔ 沒有變可消費（假紅）'}"
        print(f"[{'PASS' if ok else 'FAIL'}] {name}：{detail}")
    after_all = run_tests(verbose=False)
    dirty = [n for n, (ok, _, _k) in after_all.items() if not _passed(ok) and not _skipped(ok)]
    if dirty:
        print(f"⛔ 還原後仍有紅的（patch 沒收乾淨）：{dirty}")
        failed += 1
    print(f"\n牙齒證明：{len(MUTANTS) - failed}/{len(MUTANTS)} 條防線有牙"
          f"（其中 {sum(1 for m in MUTANTS if m[3])} 條附 fail-open 探針）")
    return 0 if failed == 0 else 1


def prove_tty():
    """正向控制組：自建 pty 實跑一次完整核可，證明 TTY 那條路真的通、而且真的被執行過。

    負向那一半（沒有控制終端就拋 NoTTY）＝ t54，兩邊合起來才算量到東西
    （memory: measurement-not-substitution——探針本身沒有該能力時，負向結果恆真）。"""
    if not hasattr(os, "forkpty"):
        # gate R2-F6：跳過不算成功。回 2＝UNVERIFIED，讓 self-test 整體不綠。
        print("⚠️ UNVERIFIED：本平台沒有 forkpty，TTY 正向控制組未執行"
              "（Windows 版由 A7 卡另行提供真實證據）")
        return 2
    import pty as _pty
    import select as _select
    root = tempfile.mkdtemp(prefix="hqtty-")
    for st in ("backlog", "running", "review", "done", "cancelled"):
        os.makedirs(os.path.join(root, st))
    for m in MACHINES:
        os.makedirs(os.path.join(root, "ready", m))
    cid = "TTY-001"
    write_text(os.path.join(root, "backlog", f"{cid}.md"),
               _card_text(cid=cid, machine=local_machine()))
    pid, fd = _pty.fork()
    if pid == 0:
        os.execvp(sys.executable, [sys.executable, os.path.abspath(__file__),
                                   "--queue-root", root, "approve",
                                   os.path.join(root, "backlog", f"{cid}.md")])
    buf, sent = "", False
    while True:
        r, _, _ = _select.select([fd], [], [], 15)
        if not r:
            break
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf += chunk.decode("utf-8", "replace")
        m = re.search(r"前 8 碼 ([0-9a-f]{8})", buf)
        if m and not sent:
            os.write(fd, (m.group(1) + "\n").encode())
            sent = True
    _, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    dest = os.path.join(root, "ready", local_machine(), f"{cid}.md")
    v = consumable(root, dest, local_machine()) if os.path.exists(dest) else None
    ok = (sent and code == 0 and v is not None and v.ok)
    print(buf.replace("\r", "").strip())
    print(f"\n[{'PASS' if ok else 'FAIL'}] 自建 pty 核可：送出指紋={sent} exit={code} "
          f"核可後判定={v!r}")
    shutil.rmtree(root, ignore_errors=True)
    return 0 if ok else 1


def self_test():
    print("═══ (A) 判定案 ═══")
    res = run_tests()
    failed = [n for n, (ok, _, _k) in res.items() if not _passed(ok) and not _skipped(ok)]
    skipped = [n for n, (ok, _, _k) in res.items() if _skipped(ok)]
    crit_skipped = [n for n in skipped if n in SECURITY_CRITICAL_TESTS]
    print(f"\n{len(res) - len(failed) - len(skipped)}/{len(res)} passed"
          + (f"、{len(skipped)} skipped（{skipped}）" if skipped else ""))
    print("\n═══ (B) 牙齒證明（換回舊實作必紅＋fail-open 探針）═══")
    teeth = prove_teeth()
    print("\n═══ (C) TTY 正向控制組（自建 pty 實跑核可）═══")
    tty = prove_tty()
    verdict = "綠"
    if failed or teeth != 0:
        verdict = "紅"
    elif crit_skipped or tty == 2 or skipped:
        verdict = "UNVERIFIED"          # 跳過不是通過（gate R2-F6）
    print(f"\n總結：判定案 {len(res) - len(failed) - len(skipped)}/{len(res)}"
          f"（skipped {len(skipped)}）、牙齒證明 {'綠' if teeth == 0 else '紅'}、"
          f"TTY 控制組 {['綠', '紅', 'UNVERIFIED'][tty] if tty in (0, 1, 2) else tty}"
          f" → **{verdict}**")
    if crit_skipped:
        print(f"⚠️ 安全關鍵測試被跳過，不得視為通過：{crit_skipped}")
    return 0 if verdict == "綠" else 1


# ─────────────────────────── CLI ───────────────────────────

def resolve_machine(requested, local):
    """`--machine` 只能拿來**確認**本機身分，不能拿來改。

    原版是 `a.machine or local`，於是 Mac 上 `next --machine windows` 就把帳本、機器歸屬、
    claim 三關一次換掉（紅隊 F8／M7）——而同一支檔案的 local_machine() 才剛寫著
    「不吃環境變數，因為那是免費繞道」。旗標形式的繞道也是繞道。"""
    if requested and requested != local:
        return False, (f"--machine {requested} 與本機身分 {local} 不符：這個旗標只能用來確認，"
                       f"不能用來改。要跑 {requested} 的卡請到那台機器上跑。")
    return True, local


def main(argv):
    ap = argparse.ArgumentParser(description="hq/queue 佇列閘（fail-closed）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--prove-teeth", action="store_true")
    ap.add_argument("--prove-tty", action="store_true")
    ap.add_argument("--queue-root", default=QUEUE_ROOT)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list")
    sub.add_parser("verify")
    p = sub.add_parser("new"); p.add_argument("id"); p.add_argument("title")
    p = sub.add_parser("approve"); p.add_argument("card")
    p = sub.add_parser("revoke"); p.add_argument("card_id")
    p = sub.add_parser("reopen"); p.add_argument("card")
    p = sub.add_parser("cancel"); p.add_argument("card"); p.add_argument("reason")
    p = sub.add_parser("next"); p.add_argument("--machine", default=None)
    p = sub.add_parser("claim"); p.add_argument("card")
    p = sub.add_parser("release"); p.add_argument("card")
    p = sub.add_parser("complete"); p.add_argument("card")
    p.add_argument("--to", default="done", choices=["review", "done"])
    p = sub.add_parser("halt"); p.add_argument("reason", nargs="?", default="（未填理由）")
    sub.add_parser("resume")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()
    if a.prove_teeth:
        return prove_teeth()
    if a.prove_tty:
        return prove_tty()

    root, local = a.queue_root, local_machine()
    if a.cmd == "list":
        return cmd_list(root, local)
    if a.cmd == "verify":
        return cmd_verify(root, local)[0]
    if a.cmd == "new":
        return cmd_new(root, a.id, a.title)
    if a.cmd in ("approve", "revoke", "reopen", "cancel", "claim", "release", "complete"):
        fn = {"approve": lambda: approve_card(root, a.card, local),
              "revoke": lambda: revoke_card(root, a.card_id, local),
              "reopen": lambda: reopen_card(root, a.card, local),
              "cancel": lambda: cancel_card(root, a.card, local, a.reason),
              "claim": lambda: claim_card(root, a.card, local),
              "release": lambda: release_card(root, a.card, local),
              "complete": lambda: complete_card(root, a.card, local, to=a.to)}[a.cmd]
        try:
            code, msg = fn()
        except GateError as e:
            print(f"⛔ 閘門錯誤：{e}")
            return 1
        print(msg)
        return code
    if a.cmd == "next":
        ok, resolved = resolve_machine(a.machine, local)
        if not ok:
            print(f"⛔ {resolved}", file=sys.stderr)
            return 4
        v, halted = next_card(root, resolved)
        if halted:
            return 3                      # 靜默：HALT 時 stdout 一個字都不輸出
        if v is None:
            print("（沒有可消費的卡）", file=sys.stderr)
            return 1
        print(v.card.path)
        return 0
    if a.cmd == "halt":
        write_text(halt_path(root), f"{now_local().isoformat(timespec='seconds')} {a.reason}\n")
        print(f"🛑 已放下 HALT：{halt_path(root)}")
        print("⚠️ 只停**這台機器**——HALT 不進 git。另一台要停請在那台也跑一次 halt。")
        return 0
    if a.cmd == "resume":
        if not halt_active(root):
            print("目前沒有 HALT")
            return 0
        try:
            got = read_tty_line("要收起 HALT 請輸入 RESUME：")
        except NoTTY as e:
            print(f"⛔ 沒有控制終端，拒絕收起 HALT（fail-closed）：{e}")
            return 4
        if got != "RESUME":
            print("輸入不符，維持 HALT")
            return 4
        if _halt_present(root):
            os.unlink(halt_path(root))
        print("✅ 已收起 HALT" + ("" if not halt_active(root) else "（注意：正式佇列仍有 HALT）"))
        return 0
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
