#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hq/queue/lease.py — 跨機租約（A3-001／D7／D8）：用 GitHub 的 ref 原子更新做**真互斥**。

**存在理由（一句話）**：兩台機器就算都沒同步，也不可能同時執行同一張卡。
git 是非同步的，沒有線上權威就沒有原子仲裁；本檔把 GitHub 當那個權威——
`refs/queue-lease/<卡號>` 這個 ref「建得起來＝我持有、被拒＝對方持有」。

**正本在 claude-harness `tools/lease.py`；安裝副本＝`hq/queue/lease.py`（由用戶 cp，
AI 的 Write/Edit 與 Bash 面都被 settings deny＋guard R18 擋住）。安裝後要進
`frozen-manifest.tsv`（A2 內容凍結）——runner 只在「存在且凍結相符」時才會用它。**

五條機械邊界（藍圖 §6 D8，缺一不可）與落點：
  ① 精確 remote：`REMOTE_URL` 字面寫死；**傳輸層的函式簽名裡沒有 URL 參數**（`push_argv`／
     `_ls_remote`／`_fetch_holder` 自己讀常數）；CLI 沒有 `--remote`；不讀 `origin`。
     且所有 git 呼叫跑在**隔離的 git 環境**（`GIT_CONFIG_NOSYSTEM=1`、
     `GIT_CONFIG_GLOBAL=/dev/null`、`GIT_CONFIG_SYSTEM=/dev/null`、清掉所有 `GIT_*`）
     ——否則 `url.<x>.insteadOf` 可以把同一個字面 URL 改寫到別的 remote（gate R6-F1）。
  ② 只准 `refs/queue-lease/*`：`push_argv()` 對目的 ref 驗前綴＋`check-ref-format`。
  ③ 不得推送任何內容：租約物件＝**空樹且無 parent** 的 commit（`verify_lease_object()`
     在 push 前驗，持有者資訊放 commit message）；argv 禁 `--force／--mirror／--all／
     --tags／--follow-tags／--prune`；`--force-with-lease` 只出現在「刪自己那個 lease ref」。
     物件一律由本檔自己在**隔離的暫存 object database** 產生，不接受外部傳入 sha。
  ④ 網路不可達／推送被拒／認證失敗＝fail-closed：回 `error` 或 `held`，**永遠不會**回
     `acquired`。`GIT_TERMINAL_PROMPT=0` 保證不會掛在密碼提示上。
  ⑤ 機械強制落在 🔴 檔：R18（Bash 面不得寫入本檔）＋settings deny（Write/Edit）＋A2 凍結
     （雜湊對不上 runner 整輪拒跑）。**本檔自己無法證明「呼叫者是誰」**——這正是 R17 被撤回的理由；
     信任來自「內容沒被換掉」，不是「命令列長什麼樣」。

**沒有測試接縫**（Codex 流程 B r1-F2、r3-F1 同一根因，第 4 輪整類消除）：對外 API 只有業務參數
（`card`／`ttl_min`／`expect`）。remote＝`REMOTE_URL`、machine＝平台、host＝`gethostname()`、
now＝`utcnow()`、終端＝`_has_console()`、輸入＝`input`——**全部由本檔決定，沒有參數、沒有環境變數、
沒有私有旗標可以改**。自測是在 `_git`（傳輸層）掛夾具把 `REMOTE_URL` 改寫成本機 bare repo；
production 程式碼沒有任何「讀測試設定」的分支可走（lease t17 用 `inspect.signature`＋傳輸層側錄釘住）。

逾期＝**不自動接管**（D8-①）：另一台只會回 `stale`（runner 記告警、跳過這張卡），
接手要人在**控制終端**跑 `take-over` 並逐字確認。
**沒有任何自動接手，同機也一樣**（Codex 流程 B r1-F1，推翻紅隊 F3 的自我復原）：runner 被 SIGKILL 不代表它
spawn 出去的卡片工作也死了——子行程跑在獨立 process group（`start_new_session=True`），父 pid 消失時它可能還在
執行；「持有者 pid 已死」證明不了「工作已終止」。所以硬當機殘留的自己租約也只會回 `held`，到期後 `stale`，
仍要人確認工作組已停才 `take-over`。

用法：
    python3 lease.py acquire <卡號> [--ttl 分鐘]      # 機器身分由平台決定，不吃旗標
    python3 lease.py release <卡號> --expect <sha>    # CAS 刪除：ref 現值 ≠ expect 就拒
    python3 lease.py status  [<卡號>]                 # 唯讀：列出租約與持有者、是否逾期
    python3 lease.py take-over <卡號> [--ttl 分鐘]     # 逾期租約的人工接手（需控制終端）
    python3 lease.py --self-test                      # 在本機 bare repo 上跑全套（不碰 GitHub）
    python3 lease.py --smoke-remote                   # 真 remote 冒煙：認證失敗＝error／三執行緒同搶只一勝／CAS 釋放（會建再刪 A3-SMOKE*）

退出碼：0＝acquired／released／ok；3＝held／stale／not-holder；2＝error／refused／參數不合法。
stdout 最後一行一律是一行 JSON（給 runner 讀），前面是人看的說明。
"""
import argparse
import datetime
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile

REMOTE_URL = "https://github.com/hnchou0502/hq.git"      # ① 字面 URL；不吃 origin／旗標／環境變數／參數
REF_NS = "refs/queue-lease/"                              # ② 唯一允許的命名空間
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"  # ③ 租約物件的 tree 永遠是空樹
CARD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")   # 同 queue_gate.CARD_ID_RE
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DEFAULT_TTL_MIN = 60
GIT_TIMEOUT = 40
MESSAGE_MAGIC = "hq-lease"
# 隔離 git 環境時**保留**的變數：只留找得到 git／憑證助手／暫存目錄所需的最小集合。
# 任何 GIT_* 一律丟掉（GIT_DIR／GIT_CONFIG_PARAMETERS／GIT_CONFIG_KEY_n 都是注入口）。
ENV_KEEP = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "SYSTEMROOT", "SystemRoot",
            "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "SSL_CERT_FILE", "SSL_CERT_DIR")
# 子行程的 PATH **不繼承**（Codex r2-F1：launchd 的 PATH 以使用者可寫的 ~/.local/bin 開頭，
# 放一支 git shim 就能偽造 init／commit-tree／push／ls-remote 全部成功）。只給系統目錄。
TRUSTED_PATH = {"darwin": "/usr/bin:/bin:/usr/sbin:/sbin",
                "win32": r"C:\Windows\System32;C:\Windows;C:\Program Files\Git\cmd",
                "linux": "/usr/bin:/bin"}
# 受信任的 git 可執行檔：只認系統路徑，不走 PATH 解析
TRUSTED_GIT = {"darwin": ["/usr/bin/git"],
               "win32": [r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files\Git\bin\git.exe"],
               "linux": ["/usr/bin/git", "/bin/git"]}
FORBIDDEN_PUSH_FLAGS = ("--force", "-f", "--mirror", "--all", "--tags", "--follow-tags",
                        "--prune", "--delete", "--receive-pack", "--exec", "-o", "--push-option")
EXIT_OK, EXIT_ERROR, EXIT_HELD = 0, 2, 3


class LeaseError(Exception):
    """一律 fail-closed：拋這個＝沒拿到租約。"""


# ─────────────────────────── 身分／時間 ───────────────────────────

def local_machine():
    """本機身分由平台決定，**不吃環境變數、不吃旗標、也不吃參數**（與 queue_gate.local_machine 同義）。"""
    s = sys.platform
    if s == "darwin":
        return "mac"
    if s.startswith("win"):
        return "windows"
    return "cloud"


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def _fmt_utc(dt):
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(s):
    return datetime.datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)


def _has_console():
    """take-over 的門檻：要有控制終端（比照 queue_gate 的 approve）。Windows 另查 GetConsoleWindow
    （2026-08-27 實測：無主控台時 CONIN$ 開得起來但 readline 永遠掛住）。"""
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return False
    except (AttributeError, ValueError, OSError):
        return False
    if sys.platform.startswith("win"):
        try:
            import ctypes  # noqa: PLC0415
            return ctypes.windll.kernel32.GetConsoleWindow() != 0
        except Exception:  # noqa: BLE001
            return False
    return True


# ─────────────────────────── 隔離的 git ───────────────────────────

def _cred_helper():
    """全域 config 被關掉之後憑證助手也沒了，所以在命令列上**由本檔自己**指定。
    這不是重新打開注入口：`-c` 是我們組的，不是從呼叫者或 config 讀來的。"""
    if sys.platform == "darwin":
        return "osxkeychain"
    if sys.platform.startswith("win"):
        return "manager"
    return ""


def _platform_key():
    return "darwin" if sys.platform == "darwin" else ("win32" if sys.platform.startswith("win") else "linux")


def _git_exe():
    """受信任的 git 可執行檔（絕對路徑）。找不到＝LeaseError（fail-closed），**絕不退回 PATH 上的 `git`**。"""
    for c in TRUSTED_GIT[_platform_key()]:
        if os.path.isfile(c):
            return c
    raise LeaseError("找不到受信任的 git（只認系統路徑，不走 PATH）：" + ", ".join(TRUSTED_GIT[_platform_key()]))


def isolated_env():
    """① 的核心：從零組一個環境，只留 ENV_KEEP，PATH 固定為系統目錄，再把 config 三層全部關掉。"""
    env = {k: v for k, v in os.environ.items() if k in ENV_KEEP}
    env["PATH"] = TRUSTED_PATH[_platform_key()]
    env.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",     # git for windows 也認得 /dev/null（映射到 NUL）
        "GIT_CONFIG_SYSTEM": "/dev/null",
        "GIT_CONFIG_COUNT": "0",              # 再保險：GIT_CONFIG_KEY_n 注入一律無效
        "GIT_TERMINAL_PROMPT": "0",           # ④ 不掛在密碼提示上：認證失敗＝失敗
        "GIT_ASKPASS": "",
        "LC_ALL": "C.UTF-8",
    })
    return env


def _git(args, cwd, timeout=GIT_TIMEOUT, stdin_text=None):
    """唯一的傳輸層：回 (rc, stdout, stderr)；行程層錯誤（找不到 git、逾時）回 rc=127。
    自測與 smoke 的夾具就是掛在這一層（改寫／側錄 argv），production 沒有別條路能碰到 git。"""
    try:
        exe = _git_exe()
    except LeaseError as e:
        return 127, "", str(e)
    base = [exe, "-c", "credential.helper=" + _cred_helper(),
            "-c", "user.name=hq-lease", "-c", "user.email=hq-lease@local",
            "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false",
            "-c", "core.hooksPath=/dev/null"]
    try:
        p = subprocess.run(base + list(args), cwd=cwd, env=isolated_env(),
                           capture_output=True, text=True, timeout=timeout,
                           input=stdin_text, stdin=None if stdin_text is not None else subprocess.DEVNULL)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", f"{type(e).__name__}: {e}"


class _Store:
    """隔離的暫存 object database（bare repo）。租約物件只在這裡產生、從這裡推；
    沒有 remote、沒有 config、沒有 hooks——不受任何 clone 的設定影響。"""

    def __init__(self):
        self.dir = tempfile.mkdtemp(prefix="hq-lease-")
        rc, _, err = _git(["init", "-q", "--bare", self.dir], cwd=self.dir)
        if rc != 0:
            shutil.rmtree(self.dir, ignore_errors=True)
            raise LeaseError(f"建不了暫存 object database：{err}")

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


# ─────────────────────────── ②③ 租約物件與 argv ───────────────────────────

def valid_card_id(card):
    """fullmatch（不是 match）：`$` 會放過尾端換行，"A3-001\n" 就會混進 ref 名稱。"""
    return bool(isinstance(card, str) and CARD_ID_RE.fullmatch(card) and ".." not in card
                and card == card.strip() and card.isprintable())


def lease_ref(card):
    if not valid_card_id(card):
        raise LeaseError(f"卡號不合法：{card!r}")
    return REF_NS + card


def _check_ref_format(ref, cwd):
    rc, _, _ = _git(["check-ref-format", ref], cwd)
    return rc == 0


def push_argv(src, ref, expect=None):
    """組 push 的 argv——**唯一**會產生 push 命令的地方，所以邊界②③在這裡驗。
    **沒有 URL 參數**：目的地永遠是 `REMOTE_URL` 常數（Codex r3-F1：帶 URL 參數＝任何呼叫者都能把
    受信任路徑導向別的 remote；把參數從簽名拿掉，這個能力就不存在，不必靠「驗參數」防）。

    src：40-hex sha（建立）或 ""（刪除）。ref：必須在 REF_NS 底下。
    expect：只有刪除時給（CAS：ref 現值 ≠ expect 就拒）；建立永遠不帶任何 force。"""
    if not isinstance(ref, str) or not ref.startswith(REF_NS) or not valid_card_id(ref[len(REF_NS):]):
        raise LeaseError(f"只准 {REF_NS}*：{ref!r}")
    if src != "" and not SHA_RE.match(src or ""):
        raise LeaseError("來源只能是本檔產生的 40-hex sha 或空（刪除）")
    argv = ["push", "--quiet", "--no-verify"]
    if expect is not None:
        if src != "":
            raise LeaseError("--force-with-lease 只用於刪除自己的租約")
        if not SHA_RE.match(expect):
            raise LeaseError("expect 必須是 40-hex sha")
        argv.append(f"--force-with-lease={ref}:{expect}")
    argv += ["--", REMOTE_URL, f"{src}:{ref}"]
    for a in argv:
        if a in FORBIDDEN_PUSH_FLAGS:
            raise LeaseError(f"禁用旗標：{a}")
        if a.startswith("--force") and not a.startswith("--force-with-lease=" + REF_NS):
            raise LeaseError(f"force 家族只准 lease ref 的 CAS 刪除：{a}")
    return argv


def build_message(card, machine, host, ttl_min, now, pid=None):
    """純格式化（不碰網路、不做判定）。production 只由 `_acquire` 以平台身分／本機 host／utcnow 呼叫。"""
    exp = now + datetime.timedelta(minutes=int(ttl_min))
    return "\n".join([
        f"{MESSAGE_MAGIC} {card}", "",
        f"card={card}", f"machine={machine}", f"host={host}", f"pid={os.getpid() if pid is None else int(pid)}",
        f"acquired={_fmt_utc(now)}", f"expires={_fmt_utc(exp)}",
        f"ttl_min={int(ttl_min)}", f"nonce={secrets.token_hex(8)}",
    ]) + "\n"


def parse_message(text):
    """從 commit message 讀持有者；缺欄位或時戳壞掉一律回 None（畸形＝不可信＝不得自動處置）。"""
    if not isinstance(text, str) or not text.startswith(MESSAGE_MAGIC + " "):
        return None
    d = {}
    for line in text.splitlines():
        m = re.match(r"^([a-z_]+)=(.*)$", line)
        if m:
            d[m.group(1)] = m.group(2).strip()
    for k in ("card", "machine", "host", "acquired", "expires", "nonce"):
        if not d.get(k):
            return None
    try:
        d["_expires"] = _parse_utc(d["expires"])
        d["_acquired"] = _parse_utc(d["acquired"])
    except ValueError:
        return None
    return d


def make_object(store, message):
    """在隔離 store 裡產一個「空樹、無 parent」的 commit。回 sha。"""
    rc, out, err = _git(["commit-tree", EMPTY_TREE], store.dir, stdin_text=message)
    if rc != 0 or not SHA_RE.match(out):
        raise LeaseError(f"commit-tree 失敗：{err or out}")
    return out


def verify_lease_object(store_dir, sha, expect_card=None):
    """③ push 前／讀回後都要驗：type=commit、tree=空樹、**沒有任何 parent 行**、message 是租約格式。
    回 (ok, 說明, holder-dict-or-None)。"""
    if not SHA_RE.match(sha or ""):
        return False, "sha 格式不對", None
    rc, typ, _ = _git(["cat-file", "-t", sha], store_dir)
    if rc != 0 or typ != "commit":
        return False, f"不是 commit（{typ or 'unknown'}）", None
    rc, body, err = _git(["cat-file", "-p", sha], store_dir)
    if rc != 0:
        return False, f"讀不到物件：{err}", None
    header, _, message = body.partition("\n\n")
    lines = header.splitlines()
    if not lines or lines[0] != f"tree {EMPTY_TREE}":
        return False, "tree 不是空樹（可能夾帶內容）", None
    if any(ln.startswith("parent ") for ln in lines):
        return False, "帶 parent（會把整段歷史一起推上去）", None
    holder = parse_message(message)
    if holder is None:
        return False, "message 不是租約格式", None
    if expect_card is not None and holder.get("card") != expect_card:
        return False, f"租約寫的卡號（{holder.get('card')}）與 ref 不符", holder
    return True, "ok", holder


# ─────────────────────────── remote 讀取（目的地一律 REMOTE_URL，沒有參數） ───────────────────────────

def _ls_remote(ref, cwd):
    """回 ref 現值 sha；不存在回 None；連不上／認證失敗拋 LeaseError（④）。"""
    rc, out, err = _git(["ls-remote", "--exit-code", "--", REMOTE_URL, ref], cwd)
    if rc == 0:
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] == ref and SHA_RE.match(parts[0]):
                return parts[0]
        raise LeaseError(f"ls-remote 回 0 但解析不到 {ref}：{out[:200]}")
    if rc == 2:
        return None
    raise LeaseError(f"ls-remote 失敗（rc={rc}）：{(err or out)[-300:]}")


def _fetch_holder(store, ref, sha):
    """把 remote 的租約物件抓進隔離 store 讀持有者。回 (ok, 說明, holder)。
    抓不到＝視為「被未知者持有」（fail-closed），不是「沒人持有」。"""
    rc, _, err = _git(["fetch", "--quiet", "--no-tags", "--", REMOTE_URL, ref], store.dir)
    if rc != 0:
        return False, f"fetch 租約物件失敗：{(err or '')[-300:]}", None
    return verify_lease_object(store.dir, sha, expect_card=ref[len(REF_NS):])


# ─────────────────────────── 對外 API（只有業務參數） ───────────────────────────

def _result(state, **kw):
    d = {"state": state}
    d.update(kw)
    return d


def acquire(card, ttl_min=DEFAULT_TTL_MIN):
    """試著取得租約。回 dict：
        state ∈ {acquired, held, stale, error}
        acquired：sha＝我方租約物件；release 時要拿它當 expect
        held    ：對方持有且未逾期；holder＝持有者資訊（畸形租約時 holder=None）
        stale   ：對方持有但已逾期——**本函式不接手**（D8-①），交人 take-over
        error   ：網路／認證／參數問題，一律當作「沒拿到」
    持有者身分＝`local_machine()`＋`gethostname()`、時間＝`utcnow()`、remote＝`REMOTE_URL`：都不是參數。
    **絕不拋例外**（runner 的呼叫端只看 state）。"""
    try:
        return _acquire(card, ttl_min)
    except LeaseError as e:
        return _result("error", detail=str(e))
    except Exception as e:  # noqa: BLE001 — 任何意外都是「沒拿到」，不是「拿到」
        return _result("error", detail=f"{type(e).__name__}: {e}")


def _acquire(card, ttl_min):
    ref = lease_ref(card)
    ttl_min = int(ttl_min)
    if ttl_min < 0 or ttl_min > 24 * 60:
        raise LeaseError("ttl 需在 0～1440 分鐘")
    machine = local_machine()
    host = socket.gethostname()
    now = utcnow()
    store = _Store()
    try:
        if not _check_ref_format(ref, store.dir):
            raise LeaseError(f"ref 名稱不合法：{ref}")
        sha = make_object(store, build_message(card, machine, host, ttl_min, now))
        ok, why, _ = verify_lease_object(store.dir, sha, expect_card=card)
        if not ok:
            raise LeaseError(f"自己產的租約物件沒過驗證（{why}）——拒推")
        rc, out, err = _git(push_argv(sha, ref), store.dir)
        if rc == 0:
            cur = _ls_remote(ref, store.dir)                  # 複核：推成功要看得到自己的 sha
            if cur == sha:
                return _result("acquired", sha=sha, ref=ref, machine=machine,
                               expires=_fmt_utc(now + datetime.timedelta(minutes=ttl_min)))
            if cur is None:
                raise LeaseError("推送回 0 但 remote 上沒有這個 ref（權限或協定異常）")
            # 推「成功」卻不是我們的 sha：當作被別人持有，往下走一般判定
        cur = _ls_remote(ref, store.dir)                      # 連不上 → LeaseError → error
        if cur is None:
            raise LeaseError(f"推送被拒且 ref 不存在（權限？）：{(err or out)[-300:]}")
        ok, why, holder = _fetch_holder(store, ref, cur)
        if not ok or holder is None:
            return _result("held", sha=cur, ref=ref, holder=None,
                           detail=f"租約物件畸形或讀不到（{why}）——視為未知者持有，不自動處置")
        # ⚠️ 沒有「同機自我復原」：持有者 pid 已死證明不了它 spawn 的工作組已死（Codex r1-F1 實跑反例：
        # runner_parent_dead=True 而 child_process_group_alive=True）。同機殘留一律照跨機處理。
        if holder["_expires"] < now:
            return _result("stale", sha=cur, ref=ref, holder=_public(holder),
                           detail="租約已逾期；不自動接手（D8-①），需人 take-over")
        return _result("held", sha=cur, ref=ref, holder=_public(holder))
    finally:
        store.cleanup()


def _public(holder):
    return {k: v for k, v in holder.items() if not k.startswith("_")}


def release(card, expect):
    """CAS 刪除自己的租約。state ∈ {released, not-holder, gone, error}。**絕不拋例外**。"""
    try:
        ref = lease_ref(card)
        if not SHA_RE.match(expect or ""):
            raise LeaseError("expect 必須是 40-hex sha")
        store = _Store()
        try:
            rc, out, err = _git(push_argv("", ref, expect=expect), store.dir)
            if rc == 0:
                return _result("released", ref=ref, sha=expect)
            cur = _ls_remote(ref, store.dir)
            if cur is None:
                return _result("gone", ref=ref, detail="ref 已不存在")
            if cur != expect:
                return _result("not-holder", ref=ref, sha=cur,
                               detail="ref 現值與 expect 不符——那是別人的租約，拒絕刪除")
            raise LeaseError(f"CAS 刪除失敗：{(err or out)[-300:]}")
        finally:
            store.cleanup()
    except LeaseError as e:
        return _result("error", detail=str(e))
    except Exception as e:  # noqa: BLE001
        return _result("error", detail=f"{type(e).__name__}: {e}")


def status(card=None):
    """唯讀。回 {"state": ok|error, "leases": [{card, sha, holder, stale}]}。"""
    now = utcnow()
    store = None
    try:
        store = _Store()                       # 建不了暫存目錄也要回結構化 error（Codex r1-F3）
        pattern = lease_ref(card) if card else REF_NS + "*"
        rc, out, err = _git(["ls-remote", "--", REMOTE_URL, pattern], store.dir)
        if rc != 0:
            return _result("error", detail=f"ls-remote 失敗：{(err or out)[-300:]}")
        leases = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) != 2 or not parts[1].startswith(REF_NS) or not SHA_RE.match(parts[0]):
                continue
            cid = parts[1][len(REF_NS):]
            ok, why, holder = _fetch_holder(store, parts[1], parts[0])
            leases.append({"card": cid, "sha": parts[0],
                           "holder": _public(holder) if holder else None,
                           "malformed": None if ok else why,
                           "stale": bool(holder and holder["_expires"] < now)})
        return _result("ok", leases=leases)
    except LeaseError as e:
        return _result("error", detail=str(e))
    except Exception as e:  # noqa: BLE001
        return _result("error", detail=f"{type(e).__name__}: {e}")
    finally:
        if store is not None:
            store.cleanup()


def take_over(card, ttl_min=DEFAULT_TTL_MIN):
    """逾期租約的**人工**接手。終端檢查＝`_has_console()`、輸入＝內建 `input`、輸出＝`sys.stdout`——
    **本函式沒有任何注入參數，也沒有可注入的私有本體**（Codex r1-F2 的終端／輸入注入參數與 r3-F1 的
    URL 參數是同一類接縫，第 4 輪一起拿掉；自測改以 monkeypatch `_has_console`＋替換 sys.stdin 驗證）。
    沒終端＝拒絕且零副作用。未逾期＝拒絕。輸入的 sha 前 8 碼不符＝拒絕。"""
    if not _has_console():
        return _result("refused", detail="take-over 需要控制終端（比照 approve）；無終端＝零副作用")
    st = status(card)
    if st["state"] != "ok":
        return _result("error", detail=st.get("detail"))
    if not st["leases"]:
        return _result("refused", detail="沒有這張卡的租約，不需要接手；直接 acquire 即可")
    cur = st["leases"][0]
    if not cur["stale"]:
        return _result("refused", sha=cur["sha"], detail="租約尚未逾期——活的租約不得接手")
    print(f"逾期租約：{cur['sha']}\n持有者：{json.dumps(cur['holder'], ensure_ascii=False)}")
    print("請先確認舊 runner 已經終止。確認後逐字輸入持有者 sha 前 8 碼：")
    try:
        typed = str(input("> ")).strip()
    except EOFError:
        return _result("refused", detail="沒有讀到輸入，未動任何東西")
    if typed != cur["sha"][:8]:
        return _result("refused", detail="輸入不符，未動任何東西")
    rel = release(card, cur["sha"])
    if rel["state"] not in ("released", "gone"):
        return _result("error", detail=f"釋放舊租約失敗：{rel}")
    return acquire(card, ttl_min=ttl_min)


# ─────────────────────────── CLI ───────────────────────────

def _emit(res):
    human = {"acquired": "✅ 取得租約", "held": "⛔ 租約由對方持有，跳過", "stale": "⚠️ 租約已逾期（不自動接手）",
             "released": "✅ 已釋放", "gone": "ℹ️ 租約已不存在", "not-holder": "⛔ 不是持有者，拒絕刪除",
             "ok": "✅", "refused": "⛔ 拒絕", "error": "🚫 失敗（fail-closed）"}
    print(human.get(res.get("state"), res.get("state")) + (("：" + str(res["detail"])) if res.get("detail") else ""))
    print(json.dumps(res, ensure_ascii=False, sort_keys=True))
    st = res.get("state")
    if st in ("acquired", "released", "gone", "ok"):
        return EXIT_OK
    if st in ("held", "stale", "not-holder"):
        return EXIT_HELD
    return EXIT_ERROR


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--self-test" in argv:
        return self_test()
    if "--smoke-remote" in argv:
        return smoke_remote()
    ap = argparse.ArgumentParser(prog="lease.py", add_help=True)
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("acquire"); a.add_argument("card"); a.add_argument("--ttl", type=int, default=DEFAULT_TTL_MIN)
    r = sub.add_parser("release"); r.add_argument("card"); r.add_argument("--expect", required=True)
    s = sub.add_parser("status"); s.add_argument("card", nargs="?")
    t = sub.add_parser("take-over"); t.add_argument("card"); t.add_argument("--ttl", type=int, default=DEFAULT_TTL_MIN)
    args = ap.parse_args(argv)
    # ⚠️ 刻意沒有 remote／machine 的覆寫旗標：字面 URL 與平台身分是邊界①的一部分
    if args.cmd == "acquire":
        return _emit(acquire(args.card, ttl_min=args.ttl))
    if args.cmd == "release":
        return _emit(release(args.card, args.expect))
    if args.cmd == "status":
        return _emit(status(args.card))
    if args.cmd == "take-over":
        return _emit(take_over(args.card, ttl_min=args.ttl))
    ap.print_help()
    return EXIT_ERROR


# ─────────────────────────── 自測（本機 bare repo，不碰 GitHub） ───────────────────────────
# 下面全部是測試夾具。**production 的任何函式都不讀這裡的東西**；夾具唯一的落點是傳輸層 `_git`：
# 把 argv 裡等於 REMOTE_URL 的那一格改寫成本機 bare repo，並側錄每一個看到的 URL。

def _file_url(path):
    p = os.path.abspath(path).replace("\\", "/")
    return "file://" + (p if p.startswith("/") else "/" + p)


class _GitTap:
    """包住目前的 `_git`：側錄 argv 裡出現的 URL；若給了 target，把 REMOTE_URL 改寫成它；
    extra 會被放在 argv 最前面（smoke 用它加 `-c credential.helper=` 清掉憑證助手）。"""

    def __init__(self, target=None, extra=()):
        self.target = target
        self.extra = list(extra)
        self.seen = set()
        self.orig = globals()["_git"]

    def install(self):
        globals()["_git"] = self

    def remove(self):
        globals()["_git"] = self.orig

    def __call__(self, args, cwd, timeout=GIT_TIMEOUT, stdin_text=None):
        args = list(args)
        for a in args:
            if isinstance(a, str) and "://" in a:
                self.seen.add(a)
        if self.target:
            args = [self.target if a == REMOTE_URL else a for a in args]
        return self.orig(self.extra + args, cwd, timeout=timeout, stdin_text=stdin_text)


class _Fixture:
    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="hq-lease-test-")
        self.good = os.path.join(self.root, "good.git")
        self.evil = os.path.join(self.root, "evil.git")
        for d in (self.good, self.evil):
            os.makedirs(d)
            rc, _, err = _git(["init", "-q", "--bare", d], cwd=d)
            assert rc == 0, err
        self.url = _file_url(self.good)
        self.evil_url = _file_url(self.evil)
        self.tap = _GitTap(target=self.url)
        self.tap.install()

    def retarget(self, url):
        """把 REMOTE_URL 的改寫目標換掉（例如換成不存在的路徑模擬網路不通）。"""
        self.tap.target = url

    @property
    def seen_urls(self):
        return set(self.tap.seen)

    def refs(self, which="good"):
        d = self.good if which == "good" else self.evil
        rc, out, _ = _git(["for-each-ref", "--format=%(refname) %(objectname)", REF_NS], d)
        return dict(line.split()[::-1] for line in out.splitlines() if line.strip()) if rc == 0 else {}

    def cleanup(self):
        self.tap.remove()
        shutil.rmtree(self.root, ignore_errors=True)


def _plant(card, machine="windows", host="other-host", ttl_min=30, now=None, pid=None):
    """測試夾具：直接在 remote 種一個租約物件（走 production 的 build_message／push_argv／_git 同一條路）。
    用它模擬「別台機器」或「已逾期」的持有者——production API 沒有這些參數，所以只能由夾具種。"""
    st = _Store()
    try:
        sha = make_object(st, build_message(card, machine, host, ttl_min, now or utcnow(), pid=pid))
        rc, _, err = _git(push_argv(sha, REF_NS + card), st.dir)
        assert rc == 0, err
        return sha
    finally:
        st.cleanup()


def _with_console(fn):
    """在 `_has_console` 恆 True 的情況下跑 fn（模擬人在終端機）。"""
    orig = globals()["_has_console"]
    globals()["_has_console"] = lambda: True
    try:
        return fn()
    finally:
        globals()["_has_console"] = orig


def _feed_stdin(text, fn):
    """把 sys.stdin 換成餵好內容的 StringIO、stdout 換成緩衝，跑 fn。"""
    import io
    saved_in, saved_out = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(text), io.StringIO()
    try:
        return fn()
    finally:
        sys.stdin, sys.stdout = saved_in, saved_out


def _t01_acquire_creates_empty_parentless(fx):
    res = acquire("A3-T01", ttl_min=30)
    refs = fx.refs()
    ok, why, holder = verify_lease_object(fx.good, res.get("sha", ""), expect_card="A3-T01")
    return (res["state"] == "acquired" and refs.get(res["sha"]) == REF_NS + "A3-T01"
            and ok and holder["machine"] == local_machine() and holder["host"] == socket.gethostname()), \
        f"{res.get('state')} {why}"


def _t02_second_acquire_is_held(fx):
    a = acquire("A3-T02", ttl_min=30)
    b = acquire("A3-T02", ttl_min=30)                       # 同一台再搶一次也是 held
    planted = _plant("A3-T02b", machine="windows")           # 別台持有
    c = acquire("A3-T02b", ttl_min=30)
    return (a["state"] == "acquired" and b["state"] == "held" and b["sha"] == a["sha"]
            and b["holder"]["machine"] == local_machine()
            and c["state"] == "held" and c["sha"] == planted and c["holder"]["machine"] == "windows"), \
        f"{a['state']}/{b['state']}/{c['state']}"


def _t03_release_is_cas(fx):
    a = acquire("A3-T03", ttl_min=30)
    wrong = release("A3-T03", "0" * 40)
    still = REF_NS + "A3-T03" in fx.refs().values()
    right = release("A3-T03", a["sha"])
    gone = REF_NS + "A3-T03" not in fx.refs().values()
    again = release("A3-T03", a["sha"])
    return (wrong["state"] == "not-holder" and still and right["state"] == "released" and gone
            and again["state"] == "gone"), f"{wrong['state']}/{right['state']}/{again['state']}"


def _t04_stale_is_not_taken_over(fx):
    old = _plant("A3-T04", machine="windows", ttl_min=1, now=utcnow() - datetime.timedelta(minutes=10))
    b = acquire("A3-T04", ttl_min=30)
    unchanged = b.get("sha") == old and fx.refs().get(old) == REF_NS + "A3-T04"
    return (b["state"] == "stale" and unchanged and b["holder"]["machine"] == "windows"), \
        f"{b['state']} unchanged={unchanged}"


def _t05_take_over_needs_console_and_confirmation(fx):
    old = _plant("A3-T05", machine="windows", ttl_min=1, now=utcnow() - datetime.timedelta(minutes=10))
    # ① 打公開入口、stdin 不是 tty 但**已放好正確的 sha 前 8 碼**——終端檢查一被繞過（或突變成恆 True）就會真的接手 ⇒ 紅
    no_tty = _feed_stdin(old[:8] + "\n", lambda: take_over("A3-T05"))
    still1 = fx.refs().get(old) == REF_NS + "A3-T05"
    # ② 有終端、輸入錯 ⇒ 拒絕、零副作用
    bad = _with_console(lambda: _feed_stdin("nope\n", lambda: take_over("A3-T05")))
    still2 = fx.refs().get(old) == REF_NS + "A3-T05"
    # ③ 有終端、逐字輸入正確 ⇒ 釋放舊租約並以本機身分取得
    good = _with_console(lambda: _feed_stdin(old[:8] + "\n", lambda: take_over("A3-T05")))
    # ④ 活的租約不得接手（即使有終端、輸入正確）
    live = acquire("A3-T05b", ttl_min=30)
    live_to = _with_console(lambda: _feed_stdin(live["sha"][:8] + "\n", lambda: take_over("A3-T05b")))
    return (no_tty["state"] == "refused" and still1 and bad["state"] == "refused" and still2
            and good["state"] == "acquired" and good["machine"] == local_machine()
            and fx.refs().get(good["sha"]) == REF_NS + "A3-T05" and old not in fx.refs()
            and live["state"] == "acquired" and live_to["state"] == "refused"), \
        f"{no_tty['state']}/{bad['state']}/{good['state']}/{live_to['state']}"


def _t06_network_failure_is_error(fx):
    fx.retarget(_file_url(os.path.join(fx.root, "does-not-exist.git")))
    res = acquire("A3-T06", ttl_min=30)
    rel = release("A3-T06", "1" * 40)
    st = status("A3-T06")
    return res["state"] == "error" and rel["state"] == "error" and st["state"] == "error", \
        f"{res['state']}/{rel['state']}/{st['state']}"


def _t07_bad_card_ids_rejected_before_git(fx):
    calls = []
    orig = globals()["_git"]
    globals()["_git"] = lambda *a, **k: calls.append(a) or (127, "", "must not be called")
    try:
        bad = ["", "-x", "A3 001", "A3-001/../x", "a" * 70, "..", "A3-001\n"]
        states = [acquire(c)["state"] for c in bad]
        states += [release(c, "1" * 40)["state"] for c in bad]
    finally:
        globals()["_git"] = orig
    return all(s == "error" for s in states) and not calls, f"{states} calls={len(calls)}"


def _t08_push_argv_boundaries(fx):
    ok = True
    argv = push_argv("a" * 40, REF_NS + "X-1")
    ok &= (not any(a.startswith("--force") for a in argv) and argv[-1] == "a" * 40 + ":" + REF_NS + "X-1"
           and argv[argv.index("--") + 1] == REMOTE_URL)
    d = push_argv("", REF_NS + "X-1", expect="b" * 40)
    ok &= (f"--force-with-lease={REF_NS}X-1:" + "b" * 40 in d and d[-1] == ":" + REF_NS + "X-1"
           and d[d.index("--") + 1] == REMOTE_URL)
    for bad in [dict(src="a" * 40, ref="refs/heads/main"), dict(src="a" * 40, ref="refs/tags/v1"),
                dict(src="a" * 40, ref=REF_NS + "../heads/main"), dict(src="HEAD", ref=REF_NS + "X-1"),
                dict(src="a" * 40, ref=REF_NS + "X-1", expect="b" * 40),   # 建立不得帶 force-with-lease
                dict(src="", ref=REF_NS + "X-1", expect="notasha")]:
        try:
            push_argv(bad["src"], bad["ref"], expect=bad.get("expect"))
            ok = False
        except LeaseError:
            pass
    return ok, "argv 邊界"


def _t09_isolated_from_insteadof_and_env(fx):
    """攻擊者在 HOME／全域 config 寫 insteadOf 把 good 改寫到 evil，且注入 GIT_* 環境變數。
    lease 必須仍推到 good；控制組證明同一份 config 在非隔離下**真的會**改寫到 evil。"""
    home = os.path.join(fx.root, "home")
    os.makedirs(home)
    cfg = os.path.join(home, ".gitconfig")
    with open(cfg, "w", encoding="utf-8") as fh:
        fh.write(f'[url "{fx.evil_url}"]\n\tinsteadOf = {fx.url}\n\tpushInsteadOf = {fx.url}\n')
    saved = dict(os.environ)
    try:
        os.environ.update({"HOME": home, "GIT_CONFIG_GLOBAL": cfg, "GIT_DIR": os.path.join(fx.root, "nope"),
                           "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{fx.evil_url}.insteadOf",
                           "GIT_CONFIG_VALUE_0": fx.url, "GIT_WORK_TREE": fx.root})
        env = isolated_env()
        leaks = [k for k in env if k.startswith("GIT_") and k not in
                 ("GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_COUNT",
                  "GIT_TERMINAL_PROMPT", "GIT_ASKPASS")]
        res = acquire("A3-T09", ttl_min=30)
        in_good = REF_NS + "A3-T09" in fx.refs("good").values()
        in_evil = REF_NS + "A3-T09" in fx.refs("evil").values()
        # 控制組：不隔離（吃到 GIT_CONFIG_GLOBAL）的 raw push 會被 insteadOf 改寫到 evil
        st = _Store()
        try:
            sha = make_object(st, build_message("A3-T09C", "mac", "h", 30, utcnow()))
            p = subprocess.run(["git", "push", "--quiet", fx.url, f"{sha}:{REF_NS}A3-T09C"], cwd=st.dir,
                               env={"PATH": os.environ["PATH"], "HOME": home, "GIT_CONFIG_GLOBAL": cfg,
                                    "GIT_CONFIG_NOSYSTEM": "1"}, capture_output=True, text=True, timeout=40)
        finally:
            st.cleanup()
        ctrl_evil = REF_NS + "A3-T09C" in fx.refs("evil").values()
        ctrl_good = REF_NS + "A3-T09C" in fx.refs("good").values()
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return (res["state"] == "acquired" and in_good and not in_evil and not leaks
            and env.get("GIT_CONFIG_GLOBAL") == "/dev/null" and p.returncode == 0
            and ctrl_evil and not ctrl_good), \
        f"{res['state']} good={in_good} evil={in_evil} leaks={leaks} ctrl(evil={ctrl_evil},good={ctrl_good},rc={p.returncode})"


def _t10_malformed_remote_lease_is_held_never_stale(fx):
    """有人把普通 commit（有內容、有 parent）推到 lease ref ⇒ 視為未知者持有，不得判逾期、不得自動刪。"""
    st = _Store()
    try:
        rc, blob, _ = _git(["hash-object", "-w", "--stdin"], st.dir, stdin_text="content\n")
        rc, tree, _ = _git(["mktree"], st.dir, stdin_text=f"100644 blob {blob}\tf.txt\n")
        rc, c1, _ = _git(["commit-tree", tree], st.dir, stdin_text="not a lease\n")
        rc, c2, _ = _git(["commit-tree", EMPTY_TREE, "-p", c1], st.dir, stdin_text="hq-lease A3-T10\n\ncard=A3-T10\n")
        subprocess.run(["git", "push", "--quiet", fx.url, f"{c2}:{REF_NS}A3-T10"], cwd=st.dir,
                       env=isolated_env(), capture_output=True, text=True, timeout=40)
        ok_v, why_v, _ = verify_lease_object(st.dir, c2)
        ok_p, why_p, _ = verify_lease_object(st.dir, c1)
    finally:
        st.cleanup()
    res = acquire("A3-T10", ttl_min=30)
    s = status("A3-T10")
    return (not ok_v and "parent" in why_v and not ok_p and "空樹" in why_p
            and res["state"] == "held" and res["holder"] is None
            and s["state"] == "ok" and s["leases"][0]["malformed"] and not s["leases"][0]["stale"]), \
        f"verify={why_v}/{why_p} acquire={res['state']} status={s.get('leases')}"


def _t11_concurrent_acquire_single_winner(fx):
    import threading
    results = []

    def go():
        results.append(acquire("A3-T11", ttl_min=30))
    ts = [threading.Thread(target=go) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    won = [r for r in results if r["state"] == "acquired"]
    held = [r for r in results if r["state"] == "held"]
    return (len(won) == 1 and len(held) == 3 and all(h["sha"] == won[0]["sha"] for h in held)
            and len([v for v in fx.refs().values() if v == REF_NS + "A3-T11"]) == 1), \
        f"won={len(won)} held={len(held)} states={[r['state'] for r in results]}"


def _t12_status_lists_and_flags_stale(fx):
    _plant("A3-T12a", machine="windows", ttl_min=1, now=utcnow() - datetime.timedelta(minutes=10))
    acquire("A3-T12b", ttl_min=30)
    s = status()
    by = {x["card"]: x for x in s.get("leases", [])}
    return (s["state"] == "ok" and by.get("A3-T12a", {}).get("stale") is True
            and by.get("A3-T12b", {}).get("stale") is False
            and by["A3-T12a"]["holder"]["machine"] == "windows"
            and by["A3-T12b"]["holder"]["machine"] == local_machine()), f"{by}"


def _t13_cli_has_no_remote_or_machine_override(fx):
    src = open(os.path.abspath(__file__), encoding="utf-8").read()
    _, body = src.split("def main(argv=None):", 1)
    body = body.split("# ─────────────────────────── 自測", 1)[0]
    return ("--remote" not in body and "--machine" not in body and "REMOTE_URL" in src
            and 'REMOTE_URL = "https://github.com/hnchou0502/hq.git"' in src), "CLI 沒有 remote／machine 旗標"


def _t14_no_self_recovery_even_same_host_dead_pid(fx):
    """不變式（Codex r1-F1）：同機同 host、pid 已死的殘留租約**也不自動接手**——runner 死了不代表它
    spawn 的工作組死了。未逾期 ⇒ held；逾期 ⇒ stale；ref 一律不變。"""
    host = socket.gethostname()
    dead_pid = 2 ** 22 + 4321
    old = _plant("A3-T14a", machine=local_machine(), host=host, pid=dead_pid)
    a = acquire("A3-T14a", ttl_min=30)
    older = _plant("A3-T14b", machine=local_machine(), host=host, pid=dead_pid, ttl_min=1,
                   now=utcnow() - datetime.timedelta(minutes=10))
    b = acquire("A3-T14b", ttl_min=30)
    refs = fx.refs()
    return (a["state"] == "held" and a["sha"] == old and refs.get(old) == REF_NS + "A3-T14a"
            and b["state"] == "stale" and b["sha"] == older and refs.get(older) == REF_NS + "A3-T14b"), \
        f"a={a['state']} b={b['state']} refs_intact={refs.get(old) is not None and refs.get(older) is not None}"


def _t15_status_and_takeover_survive_store_init_failure(fx):
    """Codex r1-F3：暫存目錄建不起來時，status／take_over 都要回結構化 error，不得拋例外。"""
    orig = globals()["_Store"]

    class _Boom:
        def __init__(self):
            raise LeaseError("no temp")
    globals()["_Store"] = _Boom
    try:
        st = status()
        to = _with_console(lambda: _feed_stdin("x\n", lambda: take_over("A3-T15")))
    except Exception as e:  # noqa: BLE001
        return False, f"拋了例外：{type(e).__name__}: {e}"
    finally:
        globals()["_Store"] = orig
    return (st["state"] == "error" and "no temp" in st.get("detail", "")
            and to["state"] == "error"), f"status={st} take_over={to}"


def _t16_path_shim_git_is_never_used(fx):
    """Codex r2-F1：PATH 首位放一支會留痕的假 git（模擬 ~/.local/bin 劫持）。隔離下它一次都不能被呼叫，
    acquire 仍用系統 git 正常成功；`isolated_env()["PATH"]` 不含該目錄。"""
    shim_dir = os.path.join(fx.root, "shim")
    os.makedirs(shim_dir)
    marker = os.path.join(fx.root, "SHIM-CALLED")
    shim = os.path.join(shim_dir, "git")
    with open(shim, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\necho called >> '%s'\nexit 0\n" % marker)
    os.chmod(shim, 0o755)
    saved = os.environ.get("PATH", "")
    os.environ["PATH"] = shim_dir + os.pathsep + saved
    try:
        env = isolated_env()
        res = acquire("A3-T16", ttl_min=30)
        # 控制組：同一個 PATH 下用裸 "git" 真的會打到 shim（證明 shim 有效、測試有牙）
        subprocess.run(["git", "--version"], capture_output=True, timeout=10)
        ctrl_hit = os.path.exists(marker)
    finally:
        os.environ["PATH"] = saved
    ref_ok = REF_NS + "A3-T16" in fx.refs().values()
    # marker 只能是控制組那一次寫的（恰好一行）
    lines = open(marker, encoding="utf-8").read().count("called") if os.path.exists(marker) else 0
    return (res["state"] == "acquired" and ref_ok and shim_dir not in env.get("PATH", "")
            and ctrl_hit and lines == 1), f"{res['state']} ref={ref_ok} path_leak={shim_dir in env.get('PATH','')} ctrl={ctrl_hit} lines={lines}"


# 公開 API 與傳輸層的**唯一合法簽名**：多一個參數就是新接縫（Codex r1-F2／r3-F1 那一類）。
PUBLIC_SIGNATURES = {"acquire": ["card", "ttl_min"], "release": ["card", "expect"],
                     "status": ["card"], "take_over": ["card", "ttl_min"],
                     "_acquire": ["card", "ttl_min"], "push_argv": ["src", "ref", "expect"],
                     "_ls_remote": ["ref", "cwd"], "_fetch_holder": ["store", "ref", "sha"]}
SEAM_WORDS = ("remote=", "console_ok", "read_fn", "_take_over_impl", "_TEST_", "os.environ.get(\"HQ_LEASE")


def _t17_public_api_has_no_seams_and_single_remote(fx):
    """Codex r3-F1（與 r1-F2 同根因）整類消除的釘子——三個角度同時看：
    ① 簽名：對外 API 與傳輸層只有業務參數，沒有 remote／machine／now／host／console_ok／read_fn；
    ② 原始碼：production 區段沒有接縫字樣，整檔只有一個 https 字面＝REMOTE_URL（smoke 也不再對別的 repo 打）；
    ③ 行為：把 acquire／release／status／take_over 全跑一輪，傳輸層側錄到的 URL **只有 REMOTE_URL**
       （夾具是在 _git 之後才改寫成本機 bare repo，所以側錄到別的 URL＝production 自己導向了別處）。"""
    import inspect
    sigs = {n: list(inspect.signature(globals()[n]).parameters) for n in PUBLIC_SIGNATURES}
    sig_ok = sigs == PUBLIC_SIGNATURES
    src = open(os.path.abspath(__file__), encoding="utf-8").read()
    prod = src.split("# ─────────────────────────── 自測", 1)[0]
    literal_urls = set(re.findall(r"https?://[^\s\"'`)>]+", src))
    # 接縫字樣只掃 production 區段（自測區段本來就要提到它們才能描述反例）
    src_ok = not any(w in prod for w in SEAM_WORDS) and literal_urls == {REMOTE_URL}
    old = _plant("A3-T17s", machine="windows", ttl_min=1, now=utcnow() - datetime.timedelta(minutes=10))
    a = acquire("A3-T17", ttl_min=30)
    release("A3-T17", "0" * 40)
    release("A3-T17", a["sha"])
    status()
    to = _with_console(lambda: _feed_stdin(old[:8] + "\n", lambda: take_over("A3-T17s")))
    seen = fx.seen_urls
    return (sig_ok and src_ok and a["state"] == "acquired" and to["state"] == "acquired"
            and seen == {REMOTE_URL}), \
        f"sig_ok={sig_ok} sigs={ {k: v for k, v in sigs.items() if PUBLIC_SIGNATURES[k] != v} } src_ok={src_ok} urls={sorted(literal_urls)} seen={sorted(seen)}"


TESTS = [_t01_acquire_creates_empty_parentless, _t02_second_acquire_is_held, _t03_release_is_cas,
         _t04_stale_is_not_taken_over, _t05_take_over_needs_console_and_confirmation,
         _t06_network_failure_is_error, _t07_bad_card_ids_rejected_before_git, _t08_push_argv_boundaries,
         _t09_isolated_from_insteadof_and_env, _t10_malformed_remote_lease_is_held_never_stale,
         _t11_concurrent_acquire_single_winner, _t12_status_lists_and_flags_stale,
         _t13_cli_has_no_remote_or_machine_override, _t14_no_self_recovery_even_same_host_dead_pid,
         _t15_status_and_takeover_survive_store_init_failure, _t16_path_shim_git_is_never_used,
         _t17_public_api_has_no_seams_and_single_remote]

# 牙齒證明：把每條防線換回 naive 實作，對應測試必須變紅（finite ≠ correct）
TEETH = [
    ("verify 不看 parent／空樹", "verify_lease_object",
     lambda store_dir, sha, expect_card=None: (True, "ok", {"card": expect_card or "x", "machine": "mac", "host": "h",
                                                              "acquired": "2026-01-01T00:00:00Z", "expires": "2099-01-01T00:00:00Z",
                                                              "nonce": "0", "_expires": _parse_utc("2099-01-01T00:00:00Z"),
                                                              "_acquired": _parse_utc("2026-01-01T00:00:00Z")}),
     "_t10_malformed_remote_lease_is_held_never_stale"),
    ("push_argv 放行 force／任意 ref", "push_argv",
     lambda src, ref, expect=None: ["push", "--quiet", "--force", "--", REMOTE_URL, f"{src}:{ref}"],
     "_t08_push_argv_boundaries"),
    ("環境不隔離（直接沿用 os.environ）", "isolated_env",
     lambda: dict(os.environ), "_t09_isolated_from_insteadof_and_env"),
    ("推送失敗也當作拿到", "_ls_remote",
     lambda ref, cwd: None, "_t06_network_failure_is_error"),
    ("逾期自動接手", "_acquire",
     None, "_t04_stale_is_not_taken_over"),
    ("take-over 不查終端", "_has_console",
     lambda: True, "_t05_take_over_needs_console_and_confirmation"),
    ("release 不做 CAS", "push_argv",
     lambda src, ref, expect=None: ["push", "--quiet", "--", REMOTE_URL, f"{src}:{ref}"],
     "_t03_release_is_cas"),
    ("同機自動接手（Codex r1-F1 禁止的行為）", "_acquire", "SELF_RECOVER_MUTANT",
     "_t14_no_self_recovery_even_same_host_dead_pid"),
    ("status 的 _Store 在錯誤邊界外", "status", "STATUS_UNGUARDED_MUTANT",
     "_t15_status_and_takeover_survive_store_init_failure"),
    ("git 走 PATH 解析（可被 shim 劫持）", "_git", "GIT_VIA_PATH_MUTANT",
     "_t16_path_shim_git_is_never_used"),
    ("傳輸層會對別的 remote 說話（Codex r3-F1 那一類）", "_acquire", "ALTERNATE_REMOTE_MUTANT",
     "_t17_public_api_has_no_seams_and_single_remote"),
]


def _mutant_git_via_path(args, cwd, timeout=GIT_TIMEOUT, stdin_text=None):
    """突變體（＝r2 之前）：裸 "git"＋繼承父行程 PATH。"""
    env = isolated_env()
    env["PATH"] = os.environ.get("PATH", "")
    base = ["git", "-c", "credential.helper=" + _cred_helper(), "-c", "user.name=hq-lease",
            "-c", "user.email=hq-lease@local", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false",
            "-c", "core.hooksPath=/dev/null"]
    try:
        p = subprocess.run(base + list(args), cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout,
                           input=stdin_text, stdin=None if stdin_text is not None else subprocess.DEVNULL)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", f"{type(e).__name__}: {e}"


def _mutant_acquire_self_recover(card, ttl_min):
    """突變體：持有者是本機本 host 就 CAS 刪掉再拿（＝r1 被 Codex 推翻的那段邏輯）。"""
    real = globals()["_acquire_real"]
    r = real(card, ttl_min)
    h = r.get("holder") or {}
    if r["state"] in ("held", "stale") and h.get("machine") == local_machine() \
            and h.get("host") == socket.gethostname():
        release(card, r["sha"])
        return real(card, ttl_min)
    return r


def _mutant_acquire_auto_takeover(card, ttl_min):
    """突變體：逾期就直接刪掉舊租約再自己拿（D8-① 禁止的行為）。"""
    real = globals()["_acquire_real"]
    r = real(card, ttl_min)
    if r["state"] == "stale":
        release(card, r["sha"])
        return real(card, ttl_min)
    return r


def _mutant_acquire_alternate_remote(card, ttl_min):
    """突變體（＝r3 之前 `remote=` 參數能做到的事）：production 路徑對**另一個** remote 說話。
    URL 用字串拼出來，免得被 t17 的字面掃描抓到——要抓的是傳輸層側錄那一關。"""
    real = globals()["_acquire_real"]
    r = real(card, ttl_min)
    other = "https:" + "//example.invalid/not-hq.git"
    _git(["ls-remote", "--", other, REF_NS + card], tempfile.gettempdir(), timeout=5)
    return r


def _mutant_status_unguarded(card=None):
    """突變體：_Store() 在 try 之外（＝r1 的寫法）。"""
    store = _Store()
    try:
        return _result("ok", leases=[])
    finally:
        store.cleanup()


def smoke_remote():
    """真 remote 冒煙（會對 REMOTE_URL 建立並刪除 refs/queue-lease/A3-SMOKE*；D8 例外範圍內）。
    補 self-test 在 file:// 上驗不到的兩件事：④ 認證失敗＝error（不會掛在提示上）、GitHub 端同時搶只一勝。
    **只對 REMOTE_URL 說話**（Codex r3-F1：原版對另一個 repo 做認證失敗探針）：認證失敗改用夾具在傳輸層
    加 `-c credential.helper=`（重設憑證助手清單）打 REMOTE_URL——private repo 時連 ls-remote 都 401、
    public 時 push 仍 401，兩種情況都必須回 error。全程側錄 URL，末尾斷言只出現過 REMOTE_URL。"""
    import threading
    out = {}
    tap = _GitTap()                                   # 只側錄不改寫
    tap.install()
    try:
        noauth = _GitTap(extra=["-c", "credential.helper="])
        noauth.install()
        t0 = utcnow()
        try:
            r = acquire("A3-SMOKE-AUTH", ttl_min=1)
        finally:
            noauth.remove()
        out["auth_fail_state"] = r["state"]
        out["auth_fail_seconds"] = (utcnow() - t0).total_seconds()
        out["auth_fail_detail"] = (r.get("detail") or "")[-160:]
        if r["state"] == "acquired":                  # 不該發生；發生了也要清掉不留垃圾
            out["auth_fail_cleanup"] = release("A3-SMOKE-AUTH", r["sha"])["state"]
        results = []

        def go():
            results.append(acquire("A3-SMOKE", ttl_min=5))
        ts = [threading.Thread(target=go) for _ in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        won = [x for x in results if x["state"] == "acquired"]
        out["concurrent_states"] = sorted(x["state"] for x in results)
        out["held_point_to_winner"] = bool(won) and all(x.get("sha") == won[0]["sha"] for x in results if x["state"] == "held")
        if won:
            out["release"] = release("A3-SMOKE", won[0]["sha"])["state"]
        st = status("A3-SMOKE")
        out["after"] = st.get("leases")
        out["urls_seen"] = sorted(tap.seen)
    finally:
        tap.remove()
    ok = (out["auth_fail_state"] == "error" and len(won) == 1 and out["held_point_to_winner"]
          and out.get("release") == "released" and st.get("state") == "ok" and st.get("leases") == []
          and set(out["urls_seen"]) == {REMOTE_URL})
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))
    print("smoke-remote：" + ("全綠" if ok else "有紅"))
    return EXIT_OK if ok else EXIT_ERROR


def self_test():
    ok_all = True
    print("【lease.py 自測：本機 bare repo，不碰 GitHub】")
    for t in TESTS:
        fx = _Fixture()
        try:
            ok, detail = t(fx)
        except Exception as e:  # noqa: BLE001
            ok, detail = False, f"{type(e).__name__}: {e}"
        finally:
            fx.cleanup()
        print(("  ✅ " if ok else "  ❌ ") + t.__name__ + ("" if ok else f" — {detail}"))
        ok_all &= ok
    print("【牙齒證明：換回 naive 實作，對應測試必須變紅】")
    for label, target, mutant, test_name in TEETH:
        orig = globals()[target]
        if mutant is None and target == "_acquire":
            globals()["_acquire_real"] = orig
            mutant = _mutant_acquire_auto_takeover
        elif mutant == "SELF_RECOVER_MUTANT":
            globals()["_acquire_real"] = orig
            mutant = _mutant_acquire_self_recover
        elif mutant == "ALTERNATE_REMOTE_MUTANT":
            globals()["_acquire_real"] = orig
            mutant = _mutant_acquire_alternate_remote
        elif mutant == "STATUS_UNGUARDED_MUTANT":
            mutant = _mutant_status_unguarded
        elif mutant == "GIT_VIA_PATH_MUTANT":
            mutant = _mutant_git_via_path
        globals()[target] = mutant
        fx = _Fixture()
        try:
            test = next(t for t in TESTS if t.__name__ == test_name)
            try:
                went_red = not test(fx)[0]
            except Exception:  # noqa: BLE001
                went_red = True
        finally:
            fx.cleanup()
            globals()[target] = orig
            globals().pop("_acquire_real", None)
        print(("  ✅ " if went_red else "  ❌ ") + f"{label} → {test_name} " + ("變紅" if went_red else "**沒變紅（防線是擺設）**"))
        ok_all &= went_red
    print("lease.py 自測：" + ("全綠" if ok_all else "有紅"))
    return EXIT_OK if ok_all else EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
