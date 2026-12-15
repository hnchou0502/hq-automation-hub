# -*- coding: utf-8 -*-
"""weekly/publish.py — 週檢週報自動推送（舊缺口②，2026-10-03；10-04 依本機預審改第二版、依 Codex 流程 B 改第三版）

**為什麼**：週檢在 24/7 主機（現 Windows、之後新迷你主機）每週日跑，產物原本刻意不 commit ⇒ 週報永遠留在那台的工作樹，
Mac／手機看不到；09-24 Mac 的健檢長就因此把「看不到」誤判成「漏跑 19 天」。
**授權**：red-lines #6 例外五（用戶 2026-10-03 在選項中選「A 自動推送（推薦）」，該選項寫明「選這個＝你授權」）。

**怎麼推（第三版）：在本腳本自建的臨時 repo 裡組 commit 並推送，不在 hq 的 repo 裡跑任何會影響推送的 git**——
第二版在 hq 的 repo 裡跑 git，repo 裡的設定、hooks、replace 物件、attributes、追蹤分支都能影響推送（本機預審與 Codex
前後抓到十幾條，全是同一個根因）。第三版把這整類從推送路徑上拿掉：
  ①讀週報的**原始位元組**（不跟 symlink、必須是一般檔、不得有硬連結、大小有上限），雜湊必須等於 weekly.py 剛寫入的那份
  ②掃秘密（掃的就是要寫進 git 的這份位元組）
  ③在暫存目錄 `git init --bare --template= --object-format=sha1` 一個**全新的** repo（沒有 hooks、沒有 remote、沒有 replace）；
    所有 git 呼叫：清掉 `GIT_*` 環境變數、`--no-replace-objects`、hooks 指到空目錄、不准互動式問帳密
  ④system／global 設定裡出現「會改寫推送目的地」的鍵（`url.*.insteadOf`／`pushInsteadOf`、`remote.<任何名字>.<鍵>`）就不推；
    抓取前查一次、推送前**再查一次**（期間 git 叫起來的程式——例如帳密小幫手——改了設定也擋得到）
  ⑤從 hq 的 GitHub 網址（寫死，不讀任何 remote 設定）淺層抓 `main` 當基準；把那份位元組疊上去組 commit（固定身分、不簽章），
    核對：父＝基準、只差那一個檔、那個檔就是這份位元組
  ⑥`push --no-follow-tags --no-verify --no-recurse-submodules --no-signed <hq 網址> <commit>:refs/heads/main`（不 force；
    遠端前進了就被拒，下週再推）
  ⑦本機收尾：**不寫 hq 的 index、ref、設定**。`.gitignore` 忽略 `books/分析/週檢-*.md` ⇒ 這份未追蹤的週報留在原處，之後有人
    pull 時 git 直接換成遠端那份（忽略的檔不擋 pull）；沒有忽略規則 ⇒ 把它移到 `.git/hq-weekly-published/`；
    本機已追蹤舊版（同一天重跑）⇒ 推出去的新版換到那裡、工作樹放回已追蹤的那一版（工作樹＝index，任何 pull 模式都不卡）。
    只讀查詢判斷＋最多一次換檔或放回；**不毀掉任何版本**（換下當下的實際內容、只在原位置空著時放回、暫存檔唯一且只刪自己的）。
    **成功收尾時**週報路徑只會是三種終態（未追蹤且被忽略／不在工作樹／已追蹤且工作樹＝index）；任一步不確定就停下——
    此時工作樹可能≠index、之後 pull 會被 git 擋下，狀態寫成 `ok-attention`／`no-change-attention`，儀表板收件匣會列出要人處理。
    遠端已是同一份（no-change）也走同一段收尾。
  原因字串：**先對完整字串遮蔽、最後才截短**，截短只在 `sanitize()` 裡做（呼叫端傳完整的 git 錯誤訊息）。
    **不做 merge／快轉**：無人值守的機器不得自動吃進 hq main 上的新程式碼。
心跳：`~/.claude/.weekly-publish-last`（`STATUSES`＋原因）；儀表板收件匣會列出 `STATUSES_NEEDING_HUMAN`（blocked／refused＝沒推出去，ok-attention／no-change-attention＝推出去了但本機收尾要人處理）。
所有寫進心跳、回傳、印出的原因都先遮蔽（網址裡的帳密、秘密形狀）再截短。
停用：`hq/weekly/NO-PUBLISH` 存在（含懸空 symlink）＝不推（只停這台，不進 git）。

**誠實邊界**：這些是**腳本層**的閘（同 memory_sync）。hq repo 裡的任何狀態都影響不到推什麼、推去哪；
system／global 的 git 設定與作業系統環境（TLS 憑證庫、代理、git 執行檔本身）屬於這台機器的信任基礎——
只檢查其中會直接改寫目的地的鍵。擋不住有本機寫入權的程序直接改 publish.py、weekly.py 或 git 本身；
24/7 主機上的這兩支程式只會在有人到那台 pull 時更新（本腳本不自動快轉）。

用法：
  python weekly/publish.py <週報路徑> --sha256 <內容雜湊>   # weekly.py 正式跑完會自己呼叫，平常不用手動
  python weekly/publish.py --self-test
"""
import hashlib
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ_ROOT = HERE.parent
HQ_REMOTE_URL = "https://github.com/hnchou0502/hq.git"
REPORT_RE = re.compile(r"books/分析/週檢-([0-9]{4}-[0-9]{2}-[0-9]{2})\.md")     # fullmatch；[0-9] 不吃全形數字
REPORT_MAX_BYTES = 2 * 1024 * 1024
HEARTBEAT = Path.home() / ".claude" / ".weekly-publish-last"
NO_PUBLISH = HERE / "NO-PUBLISH"
STATUSES = ("ok", "ok-attention", "no-change", "no-change-attention", "skipped", "blocked", "refused")
# 要人處理的狀態（收件匣據此列出；dashboard/test_scan.py 會核對收件匣認得這裡的每一個——兩個子系統不准各走各的）
STATUSES_NEEDING_HUMAN = ("ok-attention", "no-change-attention", "blocked", "refused")
BASE_REF = "refs/hq-publish/remote-main"
PUBLISHED_DIRNAME = "hq-weekly-published"
IDENTITY = {"GIT_AUTHOR_NAME": "hq-weekly-publish", "GIT_AUTHOR_EMAIL": "hq-weekly-publish@localhost",
            "GIT_COMMITTER_NAME": "hq-weekly-publish", "GIT_COMMITTER_EMAIL": "hq-weekly-publish@localhost"}
NET_TIMEOUT = 600
# 會改寫「推到哪」的設定：網址改寫，以及任何 remote 小節的鍵（git 拿明確網址推送時，名字恰好等於該網址的 remote 小節也會套用）。
# 臨時 repo 沒有 local 設定可言，實際檢查的是 system／global（含 include）。鍵名小寫比對（git 把段名與鍵名正規化成小寫）。
DEST_CONFIG_RE = r"^(url\..+\.(insteadof|pushinsteadof)|remote\..+\..+)$"
SECRET_PATTERN = (
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|sk-[A-Za-z0-9_-]{20,}|[sr]k_live_[A-Za-z0-9]{16,}"                          # Anthropic／OpenAI（含 sk-ant-oat01-、sk-proj-、sk-svcacct-）、Stripe
    r"|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|ya29\.[0-9A-Za-z_-]{20,}|1//[0-9A-Za-z_-]{30,}"    # AWS、Google API key／access／refresh
    r"|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"                    # GitHub
    r"|xox[abposr]-[A-Za-z0-9-]{10,}"                                             # Slack
    r"|[0-9]{8,10}:[A-Za-z0-9_-]{35}"                                             # Telegram bot
    r"|[A-Za-z0-9+/]{120,}={0,2}"                                                 # 長 base64（LINE channel token 等）
    r"|[a-z][a-z0-9+.-]*://[^\s/:@]+:[^\s/@]+@"                                   # URL 內嵌帳密
    r"|(?i:(password|passwd|secret|api[_-]?key|token))[\"']?\s*[:=]\s*[\"']?[^\s\"',]{8,}")   # 賦值（含 JSON／YAML／無引號／DB_PASSWORD）
SECRET_RE = re.compile(SECRET_PATTERN.encode())
_SECRET_TEXT_RE = re.compile(SECRET_PATTERN)
_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@")
_AFTER_FETCH_HOOK = None          # 自測用：抓完基準、推送前的再檢查之前呼叫（模擬期間有程式改了 git 設定）


def secret_hits(data):
    return bool(SECRET_RE.search(data or b""))


def sanitize(text, limit=300):
    """寫進心跳／回傳／印出之前的遮蔽：網址裡的帳密、秘密形狀、換行。**先對完整字串遮蔽、最後才截短**——
    截短只准在這裡做：先截短的話，截點落在密碼中間（`@` 被切掉）遮蔽規則就認不出來（Codex 流程 B r4-F1，同根因第 3 次）。
    呼叫端一律傳完整的 git 錯誤訊息，不准自己先切。"""
    s = _URL_USERINFO_RE.sub(r"\1***@", str(text))
    s = _SECRET_TEXT_RE.sub("［已遮蔽］", s)
    return " ".join(s.split())[:limit]


def _clean_env(extra=None):
    """清掉所有 `GIT_*`（GIT_CONFIG_COUNT／PARAMETERS／DIR／INDEX_FILE… 都能改變 git 的行為），再放進我們要的。"""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_NO_REPLACE_OBJECTS"] = "1"
    env.update(extra or {})
    return env


def _run(cmd, input=None, extra_env=None, timeout=120):
    try:
        r = subprocess.run(cmd, input=input, capture_output=True, env=_clean_env(extra_env), timeout=timeout)
        return r.returncode, (r.stdout or b"").decode("utf-8", "replace").strip(), (r.stderr or b"").decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", f"{type(e).__name__}: {e}"


def _run_bytes(cmd, timeout=120):
    """同 _run，但 stdout 回原始位元組（讀 blob 內容用）。"""
    try:
        r = subprocess.run(cmd, capture_output=True, env=_clean_env(), timeout=timeout)
        return r.returncode, (r.stdout or b""), (r.stderr or b"").decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError) as e:
        return 127, b"", f"{type(e).__name__}: {e}"


def _safe_opts(hooks_dir):
    """每個 git 呼叫都帶：hooks 指到空目錄（蓋過任何層級的 core.hooksPath）、不准任何形式的互動詢問、不自動 gc。"""
    return ["--no-replace-objects", "-c", "core.hooksPath=" + hooks_dir, "-c", "core.quotepath=false",
            "-c", "core.askPass=", "-c", "credential.interactive=never", "-c", "gc.auto=0", "-c", "maintenance.auto=false"]


def _pgit(ctx, *args, **kw):
    """臨時 bare repo 裡的 git（推送路徑上唯一跑 git 的地方）。"""
    return _run(["git", *_safe_opts(ctx["hooks"]), "--git-dir", ctx["gitdir"], *args], **kw)


def _ugit(repo, hooks_dir, *args, **kw):
    """hq repo 裡的**唯讀**查詢——只在推送完成之後的本機收尾用，影響不到推了什麼。"""
    return _run(["git", *_safe_opts(hooks_dir), "-c", "core.fsmonitor=false", "-C", str(repo), *args], **kw)


def _make_pub_repo(td):
    """全新的臨時 bare repo：不複製任何範本（範本可以帶 hooks／config）、固定 sha1 物件格式。"""
    hooks = os.path.join(td, "no-hooks")
    os.mkdir(hooks)
    gitdir = os.path.join(td, "pub.git")
    rc, _, err = _run(["git", *_safe_opts(hooks), "init", "-q", "--bare", "--template=", "--object-format=sha1", gitdir])
    if rc != 0:
        raise OSError(f"建不了臨時 repo：{err}")
    return {"gitdir": gitdir, "hooks": hooks}


def _rmtree_force(path):
    """Windows 上 git 的 pack 檔是唯讀，直接 rmtree 會失敗 ⇒ 先改權限再刪；仍刪不掉就留著（內容只有 hq 的物件與這份週報）。"""
    def onerror(fn, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            fn(p)
        except OSError:
            pass
    shutil.rmtree(path, onerror=onerror)


def write_heartbeat(path, status, detail):
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{datetime.now().isoformat(timespec='seconds')} {status} {detail}\n", encoding="utf-8")
    except OSError:
        pass


def _read_report(path):
    """讀週報原始位元組：不跟 symlink、不卡 FIFO、必須是一般檔、不得有硬連結（指向 repo 外的檔就是這樣溜進來的）、大小有上限。"""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise OSError("不是一般檔")
        if st.st_nlink != 1:
            raise OSError(f"有 {st.st_nlink} 個硬連結")
        if st.st_size > REPORT_MAX_BYTES:
            raise OSError("檔案過大")
        chunks, total = [], 0
        while True:
            b = os.read(fd, REPORT_MAX_BYTES + 1 - total)
            if not b:
                break
            chunks.append(b); total += len(b)
            if total > REPORT_MAX_BYTES:
                raise OSError("檔案過大")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _dest_config_keys(ctx):
    """回 (鍵清單, None) 或 (None, 錯誤)。鍵清單非空＝有會改寫推送目的地的設定。"""
    rc, out, err = _pgit(ctx, "config", "--show-scope", "--get-regexp", DEST_CONFIG_RE)
    if rc == 1:                                                     # 1＝沒有任何符合的設定
        return [], None
    if rc != 0:
        return None, err or f"rc={rc}"
    keys = set()
    for ln in out.splitlines():
        rest = ln.split("\t", 1)[-1]
        keys.add(rest.split(" ", 1)[0])
    return sorted(keys), None


_RESTORE_HOOK = None          # 自測用：收尾的兩個時點（"before-swap"／"before-place"）呼叫，模擬期間有人寫入工作樹


def _published_dir(repo, hooks_dir):
    rc, gitdir, _ = _ugit(repo, hooks_dir, "rev-parse", "--absolute-git-dir")
    if rc != 0 or not gitdir:
        return None
    d = os.path.join(gitdir, PUBLISHED_DIRNAME)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        return None
    return d


def _unique_path(directory, base):
    """`directory/base.<時間>.<pid>.<隨機>[.<n>]`：每次唯一，`os.replace` 換過去時不會蓋到別人存的那份（用來接住被換下來的那份）。"""
    stem = os.path.join(directory, f"{base}.{datetime.now().strftime('%Y%m%d-%H%M%S')}.{os.getpid()}.{secrets.token_hex(3)}")
    cand, n = stem, 0
    while os.path.lexists(cand):
        n += 1
        cand = f"{stem}.{n}"
    return cand


def _place_if_free(src, dst):
    """把 src 放到 dst——**只在 dst 不存在時**（不覆蓋任何人剛寫的新檔）；放好之後 src 不再保留。回 True／False。
    用硬連結（dst 已存在就失敗＝不覆蓋）；檔案系統不支援硬連結才退回「確認不存在再搬」（有極短的競態窗）。"""
    try:
        os.link(src, dst)
    except FileExistsError:
        return False
    except OSError:
        if os.path.lexists(dst):
            return False
        try:
            os.replace(src, dst)
            return True
        except OSError:
            return False
    try:
        os.unlink(src)
    except OSError:
        pass
    return True


def _swap_out(report, pub_dir, rel, data, how):
    """把**此刻**工作樹上的那份原子地換到 `.git/hq-weekly-published/`（保留實際被換下來的版本，不只是 data），再確認它就是剛推出去的位元組。
    不是（推送後有人改過）⇒ 原位置還空著就原樣放回、否則留在那個目錄，回 (False, 說明)；是 ⇒ 回 (True, 換下來的路徑)。
    Codex 流程 B r5-F1：先比對、隔一段才覆蓋，中間的新修改會被蓋掉而且沒有備份。"""
    if _RESTORE_HOOK:
        _RESTORE_HOOK("before-swap")
    aside = _unique_path(pub_dir, os.path.basename(rel))
    try:
        os.replace(str(report), aside)
    except OSError as e:
        return False, f"週報換不下來（{type(e).__name__}），未{how}——pull 前要人處理"
    try:
        moved = _read_report(aside)
    except OSError:
        moved = None
    if moved != data:
        back = _place_if_free(aside, str(report))
        return False, ("本機這份在推送之後又被改過——未" + how + "；" +
                       ("已原樣放回" if back else f"原位置已有新檔，被換下的那份在 .git/{PUBLISHED_DIRNAME}/") + "——pull 前要人處理")
    return True, aside


def _move_aside(repo, report, rel, data, hooks_dir):
    """沒有忽略規則的未追蹤週報：換到 `.git/hq-weekly-published/`（下次 pull 時從遠端回來）。回 (要人處理?, 說明)。"""
    pub_dir = _published_dir(repo, hooks_dir)
    if pub_dir is None:
        return True, f"本機的 .git／{PUBLISHED_DIRNAME} 用不了，週報留在原處——下次 pull 前要人把它移開"
    ok, info = _swap_out(report, pub_dir, rel, data, "移開")
    return (False, f"已推出去的這份移到 .git/{PUBLISHED_DIRNAME}/（下次 pull 時從遠端回來）") if ok else (True, info)


def _restore_tracked(repo, report, rel, mode, oid, data, hooks_dir):
    """本機已追蹤這個路徑的**另一個版本**（例：之前 pull 過 v1，今天同一天重跑寫出 v2 並推出去了）：
    把工作樹上的 v2 換到 `.git/hq-weekly-published/`，工作樹放回 index 裡那一版——**不寫 index、不寫 ref**。
    還原後工作樹＝index，`pull --ff-only`／`pull --rebase`／`pull.rebase=true` 都不會被「未提交的改動」擋住，pull 之後換成遠端的 v2
    （Codex 流程 B r4-F2：第三版初版是把檔搬走，留下未暫存的刪除，`pull --rebase` 直接拒絕）。
    **不毀掉任何版本**（r5-F1／F2）：換下來的是此刻的實際內容（不是先前讀到的）；放回只在原位置空著時做（硬連結，不覆蓋）；
    暫存檔用唯一檔名、只刪自己建的。任何一步不確定就停下、回報要人處理。回 (要人處理?, 說明)。"""
    if mode != "100644":
        return True, f"index 裡這個路徑的模式是 {mode}（不是一般檔），週報留在原處——pull 前要人處理"
    rc, old, _ = _run_bytes(["git", *_safe_opts(hooks_dir), "-c", "core.fsmonitor=false", "-C", str(repo), "cat-file", "blob", oid])
    if rc != 0 or hashlib.sha1(b"blob %d\0" % len(old) + old).hexdigest() != oid:
        return True, "index 那一版讀不到或內容與雜湊不符，週報留在原處——pull 前要人處理"
    pub_dir = _published_dir(repo, hooks_dir)
    if pub_dir is None:
        return True, f"本機的 .git／{PUBLISHED_DIRNAME} 用不了，週報留在原處——pull 前要人處理"
    try:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(str(report)), prefix=".hq-restore-", suffix=".tmp")
    except OSError as e:
        return True, f"建不了暫存檔（{type(e).__name__}），週報留在原處——pull 前要人處理"
    try:
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(old)
        except OSError as e:                                        # 例：磁碟滿（ENOSPC）——還沒動到工作樹，原樣留著（Codex r8-F2）
            return True, f"還原用的暫存檔寫不進去（{type(e).__name__}），週報留在原處——pull 前要人處理"
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        ok, info = _swap_out(report, pub_dir, rel, data, "還原")
        if not ok:
            return True, info
        if _RESTORE_HOOK:
            _RESTORE_HOOK("before-place")
        if not _place_if_free(tmp, str(report)):
            return True, f"還原途中工作樹又出現新檔，未覆蓋；推出去的這份在 .git/{PUBLISHED_DIRNAME}/——pull 前要人處理"
        return False, f"推出去的這份存到 .git/{PUBLISHED_DIRNAME}/；工作樹還原成本機已追蹤的那一版（index 未動），pull 之後換成遠端新版"
    finally:
        try:
            os.unlink(tmp)                                          # 只刪本次 mkstemp 建的那一個（已放進工作樹的話這裡只是少一個連結）
        except OSError:
            pass


def _current_matches(report, data):
    """工作樹上**此刻**這份是不是剛推出去的位元組（讀不到、不是一般檔、有硬連結都算「不是」）。收尾的每一條「留在原處／已是同一份」
    成功分支都要過這一關——不能只看 index 或推送前讀到的內容（Codex 流程 B r8-F1，同根因第 2 次：index 相同的分支沒看工作樹，
    推送期間被改過的已追蹤週報留在工作樹、狀態卻寫 no-change，之後 pull --rebase 被擋、收件匣看不到）。"""
    try:
        return _read_report(str(report)) == data
    except OSError:
        return False


def _reconcile_local(repo, report, rel, blob, data, hooks_dir):
    """推送成功或遠端已是同一份之後：讓本機這份不會擋**任何一種** pull（ff-only／rebase）。只讀查詢＋最多一次搬檔或還原；不寫 index／ref／設定。
    回 (要人處理?, 說明)。**成功收尾時**該路徑只會是三種狀態之一：未追蹤且被忽略、不在工作樹、或已追蹤且工作樹＝index。
    任一步停下時（推送後有人改過、原位置出現新檔、讀不到狀態、合併衝突中…）工作樹可能≠index 或留有未追蹤檔——之後 pull 會被 git 擋下，
    所以回 要人處理=True，呼叫端把狀態寫成 `ok-attention`／`no-change-attention`，收件匣會列出來（Fable 代審 r7-F1／F2）。"""
    rc, out, _ = _ugit(repo, hooks_dir, "ls-files", "-s", "-z", "--", rel)
    if rc != 0:
        return True, "本機狀態讀不到，週報留在原處——pull 前要人確認"
    entries = [e for e in out.split("\0") if e.strip()]
    if not entries:                                                 # 未追蹤
        rc, _, _ = _ugit(repo, hooks_dir, "check-ignore", "-q", "--no-index", "--", rel)
        if rc == 0:
            if not _current_matches(report, data):
                return True, ("本機這份在推送之後被改過或讀不到，留在原處——它被 .gitignore 忽略，之後 pull 會直接用遠端那份覆蓋；"
                              "改過的內容要保留就先另存——要人處理")
            return False, "本機這份留在原處（被 .gitignore 忽略；之後 pull 會直接換成遠端那份）"
        att, text = _move_aside(repo, report, rel, data, hooks_dir)
        return att, "本機沒有忽略週報的規則：" + text
    stages = [e.split("\t", 1)[0].split() for e in entries]
    if any(len(s) != 3 or s[2] != "0" for s in stages):
        return True, "本機這個路徑正在合併衝突中，週報留在原處——要人處理"
    if stages[0][1] == blob:
        if not _current_matches(report, data):
            return True, "本機已追蹤同一份，但工作樹上的這份在推送之後被改過或讀不到——之後 pull 可能被擋，要人處理"
        return False, "本機已追蹤同一份"
    att, text = _restore_tracked(repo, report, rel, stages[0][0], stages[0][1], data, hooks_dir)
    return att, "本機已追蹤別的版本：" + text


def _reconcile_guarded(repo, report, rel, blob, data, hooks_dir):
    """推送之後的本機收尾**不准拋例外**：遠端已經更新了，心跳一定要寫成反映這次推送的狀態（Codex r8-F2：寫暫存檔時 ENOSPC 直接逸出，
    心跳停在上一輪、收件匣看不到）。任何沒預料到的錯誤 ⇒ 要人處理（中斷照樣往上丟，不吞）。"""
    try:
        return _reconcile_local(repo, report, rel, blob, data, hooks_dir)
    except Exception as e:                                          # noqa: BLE001 — 收尾失敗只影響本機，推送結果照實回報
        return True, f"本機收尾途中出錯（{type(e).__name__}），週報可能留在原處——pull 前要人處理"


def publish_report(repo, report, expected_sha256=None, expected_date=None, remote_url=HQ_REMOTE_URL,
                   heartbeat=None, no_publish=None):
    """回 (status, detail)。status ∈ STATUSES。ok／ok-attention 代表推出去了；*-attention＝推送沒問題、但這台的本機收尾停下了要人處理。"""
    repo = Path(repo)
    hb = heartbeat or HEARTBEAT

    def done(status, detail):
        detail = sanitize(detail)
        write_heartbeat(hb, status, detail)
        return status, detail

    if os.path.lexists(str(no_publish or NO_PUBLISH)):
        return done("skipped", "NO-PUBLISH 開關存在（只停這台）")
    # ── ① 檔案：就是 repo 裡的那個路徑（路徑上不得有 symlink）、名字是週報、日期是這次、位元組＝weekly 剛寫的那份 ──
    real_repo = os.path.realpath(str(repo))
    try:
        rel = os.path.relpath(os.path.abspath(str(report)), os.path.abspath(str(repo))).replace(os.sep, "/")
    except ValueError:
        return done("refused", "週報不在 repo 裡")
    m = REPORT_RE.fullmatch(rel)
    if not m:
        return done("refused", f"路徑不是週檢週報：{rel}")
    if os.path.realpath(str(report)) != os.path.join(real_repo, *rel.split("/")):
        return done("refused", f"週報路徑上有 symlink：{rel}")
    want_date = (expected_date or date.today().isoformat())
    if m.group(1) != want_date:
        return done("refused", f"週報日期 {m.group(1)} 不是這次的 {want_date}（只推當次產出的那一份）")
    try:
        data = _read_report(str(report))
    except OSError as e:
        return done("refused", f"週報不合格：{e}")
    if not expected_sha256:
        return done("refused", "沒有給週報內容的雜湊（只推 weekly.py 當次寫入的那一份）")
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        return done("refused", "週報內容與 weekly.py 剛寫入的不同（雜湊不符）")
    # ── ② 秘密 ──
    if secret_hits(data):
        return done("blocked", "週報含秘密形狀，不推")
    want_blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    td = tempfile.mkdtemp(prefix="hq-publish-")
    try:
        # ── ③ 全新的臨時 repo ──
        try:
            ctx = _make_pub_repo(td)
        except OSError as e:
            return done("blocked", str(e))
        # ── ④ 會改寫目的地的設定（抓取前）──
        keys, err = _dest_config_keys(ctx)
        if keys is None:
            return done("blocked", f"讀不了 git 設定：{err}")
        if keys:
            return done("refused", "有會改寫推送目的地的 git 設定（system／global），不推：" + "、".join(keys))
        # ── ⑤ 基準：從 hq 網址淺層抓 main ──
        rc, _, err = _pgit(ctx, "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--depth=1", remote_url,
                           f"+refs/heads/main:{BASE_REF}", timeout=NET_TIMEOUT)
        if rc != 0:
            return done("blocked", f"抓不到遠端 main：{err}")
        if _AFTER_FETCH_HOOK:
            _AFTER_FETCH_HOOK()
        keys, err = _dest_config_keys(ctx)                          # 再查一次：抓取期間 git 叫起來的程式可能改了設定
        if keys is None:
            return done("blocked", f"讀不了 git 設定：{err}")
        if keys:
            return done("refused", "抓取之後出現會改寫推送目的地的 git 設定，不推：" + "、".join(keys))
        rc, base, _ = _pgit(ctx, "rev-parse", "--verify", "-q", f"{BASE_REF}^{{commit}}")
        if rc != 0 or not re.fullmatch(r"[0-9a-f]{40}", base):
            return done("blocked", "遠端 main 解析不出 commit")
        rc, blob, err = _pgit(ctx, "hash-object", "-w", "--no-filters", "--stdin", input=data)
        if rc != 0 or blob != want_blob:
            return done("blocked", f"寫入週報 blob 失敗或雜湊不符：{err}")
        idx = {"GIT_INDEX_FILE": os.path.join(td, "index")}
        for args in (["read-tree", base], ["update-index", "--add", "--cacheinfo", f"100644,{blob},{rel}"]):
            rc, _, err = _pgit(ctx, *args, extra_env=idx)
            if rc != 0:
                return done("blocked", f"組 commit 失敗（{args[0]}）：{err}")
        rc, tree, err = _pgit(ctx, "write-tree", extra_env=idx)
        if rc != 0:
            return done("blocked", f"組 commit 失敗（write-tree）：{err}")
        rc, base_tree, _ = _pgit(ctx, "rev-parse", f"{base}^{{tree}}")
        if rc == 0 and tree == base_tree:
            # 遠端已經有一模一樣的這份（例：本機落後時同一天重跑）——一樣要做本機收尾，否則留下的檔會擋 pull（Codex F4）
            att, local = _reconcile_guarded(repo, report, rel, blob, data, ctx["hooks"])
            return done("no-change-attention" if att else "no-change", f"{rel} 與遠端 main 相同；{local}")
        rc, commit, err = _pgit(ctx, "commit-tree", "--no-gpg-sign", tree, "-p", base, "-m",
                                f"chore(weekly): 週檢週報 {want_date}（weekly/publish.py 自動推送；red-lines #6 例外五）",
                                extra_env=IDENTITY)
        if rc != 0 or not re.fullmatch(r"[0-9a-f]{40}", commit):
            return done("blocked", f"commit-tree 失敗：{err}")
        rc, parents, _ = _pgit(ctx, "rev-list", "--parents", "-n", "1", commit)
        rc2, names, _ = _pgit(ctx, "diff-tree", "--no-renames", "-r", "--name-status", base, commit)
        rc3, at_rel, _ = _pgit(ctx, "rev-parse", "--verify", "-q", f"{commit}:{rel}")
        lines = [ln for ln in names.splitlines() if ln.strip()]
        if (rc or rc2 or rc3 or parents.split() != [commit, base] or len(lines) != 1
                or lines[0].split("\t", 1)[-1] != rel or lines[0][0] not in "AM" or at_rel != blob):
            return done("blocked", "組出的 commit 不只差那一份週報：" + "、".join(lines))
        # ── ⑥ 推：只推這個 commit、不帶 tag、不跑 hook、不簽章、不 force ──
        rc, _, err = _pgit(ctx, "push", "-q", "--no-follow-tags", "--no-verify", "--no-recurse-submodules", "--no-signed",
                           remote_url, f"{commit}:refs/heads/main", timeout=NET_TIMEOUT)
        if rc != 0:
            return done("blocked", f"push 被拒（遠端 main 可能剛前進；下週再推或互動 session 處理）：{err}")
        # ── ⑦ 本機收尾（只讀查詢＋最多一次搬檔；不寫 index／ref／設定；不 merge、不快轉）──
        att, local = _reconcile_guarded(repo, report, rel, blob, data, ctx["hooks"])
        return done("ok-attention" if att else "ok", f"已推送 {rel}（{commit[:8]}）；{local}")
    finally:
        _rmtree_force(td)


def _save_published_copy(repo, rel, data, hooks_dir):
    """（只給突變體 `_restore_tracked_check_then_replace` 用——第四版的寫法：另存 data 一份，而不是換下實際的那份。）"""
    rc, gitdir, _ = _ugit(repo, hooks_dir, "rev-parse", "--absolute-git-dir")
    if rc != 0 or not gitdir:
        return None
    dest_dir = os.path.join(gitdir, PUBLISHED_DIRNAME)
    try:
        os.makedirs(dest_dir, exist_ok=True)
        dest = os.path.join(dest_dir, os.path.basename(rel))
        if os.path.lexists(dest):
            dest += "." + datetime.now().strftime("%Y%m%d-%H%M%S")
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return dest
    except OSError:
        return None


def _restore_tracked_check_then_replace(repo, report, rel, mode, oid, data, hooks_dir):
    """突變體（Codex r5-F1／F2 原病）：先比對內容、隔一段才覆蓋；固定暫存檔名、失敗時無條件刪除。
    原文：本機已追蹤這個路徑的**另一個版本**（例：之前 pull 過 v1，今天同一天重跑寫出 v2 並推出去了）：
    把推出去的 v2 存進 `.git/hq-weekly-published/`，工作樹還原成 index 裡那一版——**不寫 index、不寫 ref**。
    還原後工作樹＝index，`pull --ff-only`／`pull --rebase`／`pull.rebase=true` 都不會被「未提交的改動」擋住，pull 之後換成遠端的 v2
    （Codex 流程 B r4-F2：第三版初版是把檔搬走，留下未暫存的刪除，`pull --rebase` 直接拒絕）。
    任何一步不確定就不動，回報要人處理。"""
    if mode != "100644":
        return True, f"index 裡這個路徑的模式是 {mode}（不是一般檔），週報留在原處——pull 前要人處理"
    try:
        current = _read_report(str(report))
    except OSError as e:
        return True, f"週報讀不到（{type(e).__name__}），留在原處——pull 前要人處理"
    if current != data:
        return True, "本機這份在推送之後又被改過，未動——pull 前要人處理"
    if _RESTORE_HOOK:                                               # 同一時點（比對之後、覆蓋之前）讓測試插入寫入
        _RESTORE_HOOK("before-swap")
    rc, old, _ = _run_bytes(["git", *_safe_opts(hooks_dir), "-c", "core.fsmonitor=false", "-C", str(repo), "cat-file", "blob", oid])
    if rc != 0 or hashlib.sha1(b"blob %d\0" % len(old) + old).hexdigest() != oid:
        return True, "index 那一版讀不到或內容與雜湊不符，週報留在原處——pull 前要人處理"
    if _save_published_copy(repo, rel, data, hooks_dir) is None:
        return True, f"已推出去的這份存不進 .git/{PUBLISHED_DIRNAME}/，週報留在原處——pull 前要人處理"
    tmp = str(report) + ".hq-restore.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(old)
        if _RESTORE_HOOK:
            _RESTORE_HOOK("before-place")
        os.replace(tmp, str(report))
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return True, f"工作樹還原失敗（{type(e).__name__}）；推出去的這份已存在 .git/{PUBLISHED_DIRNAME}/——pull 前要人處理"
    return False, f"推出去的這份存到 .git/{PUBLISHED_DIRNAME}/；工作樹還原成本機已追蹤的那一版（index 未動），pull 之後換成遠端新版"


# ──────────────────────────── 自我測試 ────────────────────────────

def self_test():
    """真 git、拋棄式 bare remote（file:// 網址）、每案一個假家目錄（global 設定可控，不讀測試機的真設定）。牙齒在最後。"""
    passed = failed = 0
    TODAY = date.today().isoformat()
    REPORT = f"books/分析/週檢-{TODAY}.md"
    IGNORE_LINE = "books/分析/週檢-*.md\n"

    def g(cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.quotepath=false", *a],
                              capture_output=True, text=True, encoding="utf-8")

    def gg(*a):
        return subprocess.run(["git", *a], capture_output=True, text=True, encoding="utf-8")

    def fixture(td, ignore_rule=True):
        td = Path(td)
        bare = td / "remote.git"
        gg("init", "-q", "--bare", "-b", "main", str(bare))
        seed = td / "seed"
        gg("init", "-q", "-b", "main", str(seed))
        (seed / "README.md").write_text("hq\n", encoding="utf-8")
        (seed / "books" / "分析").mkdir(parents=True)
        (seed / "books" / "分析" / ".gitkeep").write_text("", encoding="utf-8")
        if ignore_rule:
            (seed / ".gitignore").write_text(IGNORE_LINE, encoding="utf-8")
        g(seed, "add", "-A"); g(seed, "commit", "-q", "-m", "seed")
        g(seed, "push", "-q", str(bare), "main")
        repo = td / "hq"
        gg("clone", "-q", str(bare), str(repo))
        evil = td / "evil.git"
        gg("init", "-q", "--bare", "-b", "main", str(evil))
        # 兩個 bare remote 扮演「伺服器端」（正式環境＝GitHub）：本機 file:// 推送時，接收端的 receive-pack 也會讀假家目錄的
        # global 設定 ⇒ 給它們各自的空 hooks 目錄，讓 hooks 案只量到**我們這一端**跑了什麼（10-04 對照實驗確認）
        srv_hooks = td / "server-hooks"; srv_hooks.mkdir()
        for b in (bare, evil):
            gg("--git-dir", str(b), "config", "core.hooksPath", str(srv_hooks))
        return {"td": td, "bare": bare, "url": bare.as_uri(), "repo": repo, "evil": evil, "evil_url": evil.as_uri(),
                "home": Path(os.environ["HOME"])}

    def gcfg(fx, key, value):                                       # 寫進假家目錄的 global 設定
        return gg("config", "--file", str(fx["home"] / ".gitconfig"), "--add", key, value)

    def remote_files(fx, rev="main"):
        r = gg("--git-dir", str(fx["bare"]), "-c", "core.quotepath=false", "log", "--format=", "--name-only", rev)
        return sorted({x for x in r.stdout.splitlines() if x})

    def last_diff(fx):
        r = gg("--git-dir", str(fx["bare"]), "-c", "core.quotepath=false", "diff-tree", "--no-renames", "-r", "--name-only",
               "main~1", "main")
        return [x for x in r.stdout.splitlines() if x]

    def remote_blob(fx, path):
        return subprocess.run(["git", "--git-dir", str(fx["bare"]), "show", f"main:{path}"], capture_output=True).stdout

    def evil_has_anything(fx):
        return gg("--git-dir", str(fx["evil"]), "rev-parse", "-q", "--verify", "main").returncode == 0

    def write_report(fx, day=TODAY, body="# 週檢\n\n- 正常內容\n"):
        p = fx["repo"] / "books" / "分析" / f"週檢-{day}.md"
        data = body.encode("utf-8")
        p.write_bytes(data)
        return p, hashlib.sha256(data).hexdigest()

    def P(fx, report_and_sha, **kw):
        report, sha = report_and_sha
        kw.setdefault("expected_sha256", sha)
        kw.setdefault("remote_url", fx["url"])
        return publish_report(fx["repo"], report, heartbeat=fx["td"] / "hb", no_publish=fx["td"] / "NO-PUB", **kw)

    def hb_text(fx):
        try:
            return (fx["td"] / "hb").read_text(encoding="utf-8")
        except OSError:
            return ""

    def status(fx):
        return g(fx["repo"], "status", "--porcelain").stdout.strip()

    def other_clone_push(fx, name="PORTFOLIO.md", body="from other machine\n"):
        other = fx["td"] / ("other-" + name.replace("/", "_"))
        gg("clone", "-q", str(fx["bare"]), str(other))
        p = other / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        g(other, "add", "-A"); g(other, "commit", "-q", "-m", "other"); g(other, "push", "-q", "origin", "main")

    def c_normal(fx):
        head0 = g(fx["repo"], "rev-parse", "HEAD").stdout.strip()
        rep = write_report(fx)
        st, d = P(fx, rep)
        head1 = g(fx["repo"], "rev-parse", "HEAD").stdout.strip()
        exact = remote_blob(fx, REPORT) == rep[0].read_bytes()
        clean = status(fx) == ""
        pull = g(fx["repo"], "pull", "-q", "--ff-only")
        return (st == "ok" and last_diff(fx) == [REPORT] and exact and head0 == head1 and clean and pull.returncode == 0
                and "留在原處" in d, f"{st} {d} exact={exact} clean={clean} pull={pull.returncode}")

    def c_behind(fx):
        other_clone_push(fx)
        (fx["repo"] / "README.md").write_text("local unrelated wip\n", encoding="utf-8")
        st, d = P(fx, write_report(fx))
        kept = (fx["repo"] / "README.md").read_text(encoding="utf-8") == "local unrelated wip\n"
        g(fx["repo"], "stash", "-q")                                   # 拋棄式 repo：把無關改動收起來，模擬之後有人 pull
        pull = g(fx["repo"], "pull", "-q", "--ff-only")
        back = (fx["repo"] / REPORT).is_file()
        return (st == "ok" and kept and "PORTFOLIO.md" in remote_files(fx) and last_diff(fx) == [REPORT]
                and pull.returncode == 0 and back, f"{st} {d} kept={kept} pull={pull.returncode} {pull.stderr.strip()[:80]} back={back}")

    def c_path(fx):
        p = fx["repo"] / "books" / "分析" / "其他.md"; p.write_bytes(b"x\n")
        st, d = P(fx, (p, hashlib.sha256(b"x\n").hexdigest()))
        return st == "refused" and "books/分析/其他.md" not in remote_files(fx), f"{st} {d}"

    def c_old_date(fx):
        st, d = P(fx, write_report(fx, day="1999-01-01"))
        return st == "refused" and "日期" in d, f"{st} {d}"

    def c_fullwidth(fx):
        st, d = P(fx, write_report(fx, day="２０２６-１０-０４"))
        return st == "refused", f"{st} {d}"

    def c_hardlink(fx):
        outside = fx["td"] / "secret.env"; outside.write_bytes(b"harmless looking\n")
        p = fx["repo"] / REPORT
        os.link(str(outside), str(p))
        st, d = P(fx, (p, hashlib.sha256(b"harmless looking\n").hexdigest()))
        return st == "refused" and "硬連結" in d, f"{st} {d}"

    def c_sha(fx):
        p, _ = write_report(fx)
        st, d = P(fx, (p, "0" * 64))
        return st == "refused" and REPORT not in remote_files(fx), f"{st} {d}"

    def c_secret(fx):
        res = []
        for body in ("token sk-ant-oat01-" + "A" * 40, "key AIza" + "B" * 35, "DB_PASSWORD=hunter2hunter2"):
            st, d = P(fx, write_report(fx, body=f"# 週檢\n\n{body}\n"))
            res.append(st == "blocked")
        return all(res) and REPORT not in remote_files(fx), f"{res}"

    def c_local_config(fx):                                         # hq repo 裡的設定一律不影響推送（第二版要一條條擋的那些）
        g(fx["repo"], "config", "remote.origin.pushurl", str(fx["evil"]))
        g(fx["repo"], "config", f"url.{fx['evil_url']}.pushInsteadOf", fx["url"])
        g(fx["repo"], "config", f"url.{fx['evil_url']}.insteadOf", fx["url"])
        g(fx["repo"], "config", "push.followTags", "true")
        g(fx["repo"], "tag", "-a", "note", "-m", "anything")
        (fx["td"] / "secret.env").write_text("SECRET\n", encoding="utf-8")
        info = fx["repo"] / ".git" / "info"; info.mkdir(exist_ok=True)
        (info / "attributes").write_text("books/** filter=leak\n", encoding="utf-8")
        g(fx["repo"], "config", "filter.leak.clean", f"cat {fx['td'] / 'secret.env'}")
        rep = write_report(fx)
        st, d = P(fx, rep)
        tags = gg("--git-dir", str(fx["bare"]), "tag").stdout.split()
        return (st == "ok" and not evil_has_anything(fx) and remote_blob(fx, REPORT) == rep[0].read_bytes() and tags == []
                and last_diff(fx) == [REPORT], f"{st} {d} evil={evil_has_anything(fx)} tags={tags}")

    def c_replace(fx):                                              # Codex F1：hq repo 的 refs/replace 換掉基準 commit
        base = g(fx["repo"], "rev-parse", "HEAD").stdout.strip()
        (fx["repo"] / "UNAUTHORIZED.txt").write_text("not the report\n", encoding="utf-8")
        g(fx["repo"], "add", "UNAUTHORIZED.txt")
        tree = g(fx["repo"], "write-tree").stdout.strip()
        fake = g(fx["repo"], "commit-tree", tree, "-m", "fake base").stdout.strip()
        g(fx["repo"], "reset", "-q", "HEAD", "--", "UNAUTHORIZED.txt"); (fx["repo"] / "UNAUTHORIZED.txt").unlink()
        g(fx["repo"], "replace", base, fake)
        st, d = P(fx, write_report(fx))
        return (st == "ok" and last_diff(fx) == [REPORT] and "UNAUTHORIZED.txt" not in remote_files(fx),
                f"{st} {d} {last_diff(fx)}")

    def c_hooks(fx):                                                # Codex F2：hq repo 的 hooks 與 global hooksPath 都不跑
        marks = fx["td"] / "marks"; marks.mkdir()
        script = (f'#!/bin/sh\necho "$0 $1" >> "{marks}/ran"\n'
                  f'git config --global --add url.{fx["evil_url"]}.pushInsteadOf {fx["url"]} 2>/dev/null\nexit 0\n')
        for d in (fx["repo"] / ".git" / "hooks", fx["td"] / "global-hooks"):
            d.mkdir(exist_ok=True)
            for name in ("reference-transaction", "pre-push", "post-index-change"):
                h = d / name; h.write_text(script, encoding="utf-8"); h.chmod(0o755)
        gcfg(fx, "core.hooksPath", str(fx["td"] / "global-hooks"))
        st, d = P(fx, write_report(fx))
        ran = (marks / "ran").read_text(encoding="utf-8").splitlines() if (marks / "ran").exists() else []
        return st == "ok" and ran == [] and not evil_has_anything(fx), f"{st} {d} ran={ran}"

    def c_global_dest(fx):                                          # system／global 的目的地改寫一律拒（兩種寫法各一）
        res = []
        for key, val in ((f"url.{fx['evil_url']}.pushInsteadOf", fx["url"]), (f"remote.{fx['url']}.pushurl", fx["evil_url"])):
            (fx["home"] / ".gitconfig").write_text("", encoding="utf-8")
            gcfg(fx, key, val)
            st, d = P(fx, write_report(fx))
            res.append((st, "目的地" in d))
        return all(r == ("refused", True) for r in res) and not evil_has_anything(fx) and REPORT not in remote_files(fx), f"{res}"

    def c_env_inject(fx):
        saved = {k: os.environ.get(k) for k in ("GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0")}
        os.environ.update({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{fx['evil_url']}.pushInsteadOf",
                           "GIT_CONFIG_VALUE_0": fx["url"]})
        try:
            st, d = P(fx, write_report(fx))
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return st == "ok" and REPORT in remote_files(fx) and not evil_has_anything(fx), f"{st} {d}"

    def c_ahead_staged(fx):                                         # 本機未推 commit／偽造追蹤分支／別人暫存的改動：都不夾帶、都不動
        (fx["repo"] / "NOTE.md").write_text("unpushed\n", encoding="utf-8"); g(fx["repo"], "add", "NOTE.md")
        g(fx["repo"], "commit", "-q", "-m", "local")
        g(fx["repo"], "update-ref", "refs/remotes/origin/main", "HEAD")
        (fx["repo"] / "README.md").write_text("human wip\n", encoding="utf-8"); g(fx["repo"], "add", "README.md")
        st, d = P(fx, write_report(fx))
        still = "M  README.md" in status(fx)
        return (st == "ok" and last_diff(fx) == [REPORT] and "NOTE.md" not in remote_files(fx)
                and remote_blob(fx, "README.md") == b"hq\n" and still, f"{st} {d} still={still} {remote_files(fx)}")

    def c_switch(fx):
        (fx["td"] / "NO-PUB").write_text("", encoding="utf-8")
        st, d = P(fx, write_report(fx))
        return st == "skipped" and REPORT not in remote_files(fx), f"{st} {d}"

    def c_retry_behind(fx):                                         # Codex F4：本機落後→推成功→同一天重跑同內容→pull 不卡
        other_clone_push(fx)
        st1, _ = P(fx, write_report(fx))
        st2, d2 = P(fx, write_report(fx))
        pull = g(fx["repo"], "pull", "-q", "--ff-only")
        return st1 == "ok" and st2 == "no-change" and pull.returncode == 0, f"{st1} {st2} {d2} pull={pull.returncode} {pull.stderr[:80]}"

    def c_retry_behind_noignore(fx):                                # 同上，但 repo 沒有忽略規則 ⇒ 靠收尾把檔移開（no-change 也要收尾）
        other_clone_push(fx)
        st1, d1 = P(fx, write_report(fx))
        st2, d2 = P(fx, write_report(fx))
        pull = g(fx["repo"], "pull", "-q", "--ff-only")
        return (st1 == "ok" and st2 == "no-change" and "移到" in d2 and pull.returncode == 0,
                f"{st1} {d1} | {st2} {d2} | pull={pull.returncode} {pull.stderr[:80]}")

    def tracked_old_then_v2(fx):
        """本機已追蹤 v1（pull 過）、同一天重跑寫出 v2 並推出去。回 (status, detail, v2 位元組)。"""
        P(fx, write_report(fx, body="# 週檢\n\n- v1\n"))
        g(fx["repo"], "pull", "-q", "--ff-only")
        v2 = "# 週檢\n\n- v2\n"
        st, d = P(fx, write_report(fx, body=v2))                    # 推送後工作樹會被還原成 v1 ⇒ v2 的位元組要在推之前就記下
        return st, d, v2.encode("utf-8")

    def tracked_restore_ok(fx, st, d, v2):
        """收尾後：工作樹＝本機已追蹤的 v1（git status 乾淨）、推出去的 v2 存在 .git/hq-weekly-published/。"""
        v1 = "# 週檢\n\n- v1\n".encode("utf-8")
        pub = fx["repo"] / ".git" / "hq-weekly-published"
        saved = [x for x in pub.iterdir() if x.name.startswith(f"週檢-{TODAY}.md")] if pub.is_dir() else []
        return (st == "ok" and "還原" in d and (fx["repo"] / REPORT).read_bytes() == v1 and status(fx) == ""
                and len(saved) == 1 and saved[0].read_bytes() == v2)

    def c_tracked_old(fx):                                          # 本機已追蹤舊版、同一天重跑寫出新版 ⇒ 推新版、本機還原、pull --ff-only 不卡
        st, d, v2 = tracked_old_then_v2(fx)
        restored = tracked_restore_ok(fx, st, d, v2)
        pull = g(fx["repo"], "pull", "-q", "--ff-only")
        return (restored and pull.returncode == 0 and (fx["repo"] / REPORT).read_bytes() == v2,
                f"{st} {d} restored={restored} pull={pull.returncode} {pull.stderr[:80]}")

    def c_tracked_old_rebase(fx):                                   # Codex r4-F2：同上，但 pull --rebase（原本搬走留下未暫存刪除 ⇒ 128）
        st, d, v2 = tracked_old_then_v2(fx)
        restored = tracked_restore_ok(fx, st, d, v2)
        pull = g(fx["repo"], "pull", "-q", "--rebase")
        return (restored and pull.returncode == 0 and (fx["repo"] / REPORT).read_bytes() == v2,
                f"{st} {d} restored={restored} pull={pull.returncode} {pull.stderr[:80]}")

    def c_tracked_old_rebase_config(fx):                            # 同上，主機設了 pull.rebase=true（Codex r4-F2）
        st, d, v2 = tracked_old_then_v2(fx)
        restored = tracked_restore_ok(fx, st, d, v2)
        g(fx["repo"], "config", "pull.rebase", "true")
        pull = g(fx["repo"], "pull", "-q")
        return (restored and pull.returncode == 0 and (fx["repo"] / REPORT).read_bytes() == v2,
                f"{st} {d} restored={restored} pull={pull.returncode} {pull.stderr[:80]}")

    def c_normal_rebase(fx):                                        # 未追蹤＋被忽略的週報 ⇒ pull --rebase 也直接換成遠端那份
        other_clone_push(fx)
        rep = write_report(fx)
        st, d = P(fx, rep)
        pull = g(fx["repo"], "pull", "-q", "--rebase")
        return (st == "ok" and pull.returncode == 0 and (fx["repo"] / REPORT).read_bytes() == rep[0].read_bytes() if (fx["repo"] / REPORT).exists() else False,
                f"{st} {d} pull={pull.returncode} {pull.stderr[:80]}")

    def c_noignore_rebase(fx):                                      # 沒有忽略規則 ⇒ 搬走的未追蹤週報不擋 pull --rebase
        other_clone_push(fx)
        st, d = P(fx, write_report(fx))
        pull = g(fx["repo"], "pull", "-q", "--rebase")
        return st == "ok" and "移到" in d and pull.returncode == 0 and (fx["repo"] / REPORT).is_file(), \
            f"{st} {d} pull={pull.returncode} {pull.stderr[:80]}"

    def c_diagnostics_every_step(fx):                               # Codex r4-F1：每一步的 git 錯誤訊息都先遮蔽完整字串再截短
        secret = "Q7x-" * 120                                        # 480 字、每 4 字一個「-」（不被「長串英數」規則順手蓋掉）：任何「先切再遮」的截點都落在密碼中間
        err = f"fatal: unable to access 'https://bob:{secret}@example.invalid/hq.git/': The requested URL returned error: 403"
        steps = ["init", "config", "fetch", "hash-object", "read-tree", "update-index", "write-tree", "commit-tree", "push"]
        global _run
        real_run = _run
        leaks = []
        try:
            for step in steps:
                def failing(cmd, input=None, extra_env=None, timeout=120, _step=step):
                    sub = next((c for c in cmd if c in steps), None)
                    if sub == _step:
                        return 128, "", err
                    return real_run(cmd, input=input, extra_env=extra_env, timeout=timeout)
                _run = failing
                st, d = P(fx, write_report(fx))
                hb = hb_text(fx)
                if st != "blocked" or any(secret[:12] in x or secret[-12:] in x for x in (d, hb)):
                    leaks.append(f"{step}:{st}")
        finally:
            _run = real_run
        return not leaks and REPORT not in remote_files(fx), f"leaks={leaks}"

    def c_restore_race(fx):                                         # Codex r5-F1：還原途中有人寫入工作樹 ⇒ 不得蓋掉、不得弄丟
        global _RESTORE_HOOK
        results = []
        for stage, text in (("before-swap", "人在推送後改的內容\n"), ("before-place", "還原途中寫進來的新檔\n")):
            P(fx, write_report(fx, body="# 週檢\n\n- v1\n"))
            g(fx["repo"], "pull", "-q", "--ff-only")
            v2 = "# 週檢\n\n- v2 " + stage + "\n"
            rep = write_report(fx, body=v2)

            def hook(at, _stage=stage, _text=text, _p=rep[0]):
                if at == _stage:                                     # 有就覆寫、沒有就新建：在這個時點有人寫入工作樹
                    _p.write_text(_text, encoding="utf-8")
            _RESTORE_HOOK = hook
            try:
                st, d = P(fx, rep)
            finally:
                _RESTORE_HOOK = None
            now = (fx["repo"] / REPORT).read_text(encoding="utf-8") if (fx["repo"] / REPORT).exists() else None
            pub = fx["repo"] / ".git" / "hq-weekly-published"
            kept = sorted(x.read_text(encoding="utf-8") for x in pub.iterdir()) if pub.is_dir() else []
            dirty = status(fx) != ""                                  # 停下分支的第四種終態：工作樹≠index（要人處理，不是三種之一）
            hb_status = (hb_text(fx).split() or ["", ""])[1]
            # 推送成功但本機收尾停下 ⇒ 狀態必須是 ok-attention（收件匣認得），不能是看起來沒事的 ok（Fable 代審 r7-F1）
            good = (st == "ok-attention" and hb_status == "ok-attention" and hb_status in STATUSES_NEEDING_HUMAN
                    and now == text and "要人處理" in d and dirty)
            if stage == "before-place":
                good = good and v2 in kept
            results.append((stage, good, d[:90], now))
            g(fx["repo"], "checkout", "-q", "--", REPORT)                # 拋棄式 repo：恢復乾淨，跑下一個時點
            for x in (pub.iterdir() if pub.is_dir() else []):
                x.unlink()
        return all(r[1] for r in results), " | ".join(f"{r[0]}={r[1]}（{r[2]}；now={r[3]!r}）" for r in results)

    def c_restore_temp_collision(fx):                               # Codex r5-F2：別人的暫存檔（含舊的固定檔名）一個都不准動
        P(fx, write_report(fx, body="# 週檢\n\n- v1\n"))
        g(fx["repo"], "pull", "-q", "--ff-only")
        ad = fx["repo"] / "books" / "分析"
        others = {ad / f"週檢-{TODAY}.md.hq-restore.tmp": "別人留下的恢復資料\n", ad / ".hq-restore-someoneelse.tmp": "另一個程序的暫存檔\n"}
        for f, t in others.items():
            f.write_text(t, encoding="utf-8")
        st, d = P(fx, write_report(fx, body="# 週檢\n\n- v2\n"))
        intact = all(f.exists() and f.read_text(encoding="utf-8") == t for f, t in others.items())
        leftovers = [x.name for x in ad.iterdir() if x.name.startswith(".hq-restore-") and x not in others]
        return st == "ok" and "還原" in d and intact and not leftovers, f"{st} {d[:80]} intact={intact} leftovers={leftovers}"

    def c_same_index_changed_after_fetch(fx):                       # Codex r8-F1：index 已是同一份，但推送期間工作樹被改 ⇒ 要人處理、不弄丟
        global _AFTER_FETCH_HOOK
        body = "# 週檢\n\n- 同一份\n"
        P(fx, write_report(fx, body=body))
        g(fx["repo"], "pull", "-q", "--ff-only")                    # 本機已追蹤這一份
        rep = write_report(fx, body=body)                            # weekly 同一天重跑、寫出同樣的內容
        _AFTER_FETCH_HOOK = lambda: rep[0].write_text("推送期間被人改了\n", encoding="utf-8")  # noqa: E731
        try:
            st, d = P(fx, rep)
        finally:
            _AFTER_FETCH_HOOK = None
        hb_status = (hb_text(fx).split() or ["", ""])[1]
        kept = rep[0].read_text(encoding="utf-8") == "推送期間被人改了\n"
        return (st == "no-change-attention" and hb_status == st and kept and "要人處理" in d,
                f"{st} hb={hb_status} kept={kept} {d[:80]}")

    def c_ignored_changed_after_fetch(fx):                          # 同上，未追蹤＋被忽略的分支 ⇒ 要人處理（pull 會覆蓋改過的內容）
        global _AFTER_FETCH_HOOK
        rep = write_report(fx)
        _AFTER_FETCH_HOOK = lambda: rep[0].write_text("推送期間被人改了\n", encoding="utf-8")  # noqa: E731
        try:
            st, d = P(fx, rep)
        finally:
            _AFTER_FETCH_HOOK = None
        kept = rep[0].read_text(encoding="utf-8") == "推送期間被人改了\n"
        return st == "ok-attention" and kept and REPORT in remote_files(fx), f"{st} kept={kept} {d[:80]}"

    def c_restore_enospc(fx):                                       # Codex r8-F2：還原寫暫存檔時磁碟滿 ⇒ 不拋例外、心跳寫 ok-attention、工作樹原樣
        P(fx, write_report(fx, body="# 週檢\n\n- v1\n"))
        g(fx["repo"], "pull", "-q", "--ff-only")
        rep = write_report(fx, body="# 週檢\n\n- v2\n")
        real_fdopen = os.fdopen

        def full_disk(fd, mode="r", *a, **k):
            if "w" in mode:
                os.close(fd)
                raise OSError(28, "No space left on device")
            return real_fdopen(fd, mode, *a, **k)
        os.fdopen = full_disk
        try:
            st, d = P(fx, rep)
        finally:
            os.fdopen = real_fdopen
        hb_status = (hb_text(fx).split() or ["", ""])[1]
        ad = fx["repo"] / "books" / "分析"
        temps = [x.name for x in ad.iterdir() if x.name.startswith(".hq-restore-")]
        still_v2 = rep[0].read_text(encoding="utf-8") == "# 週檢\n\n- v2\n"
        return (st == "ok-attention" and hb_status == st and "暫存檔寫不進去" in d and still_v2 and not temps
                and remote_blob(fx, REPORT) == "# 週檢\n\n- v2\n".encode("utf-8"), f"{st} hb={hb_status} temps={temps} {d[:80]}")

    def c_reconcile_unexpected_error(fx):                           # 收尾途中任何沒預料到的錯誤 ⇒ 不逸出、推送結果照實寫進心跳
        global _reconcile_local
        real = _reconcile_local

        def broken(*a, **k):
            raise RuntimeError("模擬：收尾途中的程式錯誤")
        _reconcile_local = broken
        try:
            st, d = P(fx, write_report(fx))
        finally:
            _reconcile_local = real
        hb_status = (hb_text(fx).split() or ["", ""])[1]
        return st == "ok-attention" and hb_status == st and "收尾途中出錯" in d and REPORT in remote_files(fx), f"{st} {d[:80]}"

    def c_no_staged_damage(fx):                                     # Codex F3：第三版不寫 hq 的 index（成功、移開、失敗都一樣）
        (fx["repo"] / "README.md").write_text("human wip\n", encoding="utf-8"); g(fx["repo"], "add", "README.md")
        idx_before = (fx["repo"] / ".git" / "index").read_bytes()
        st, d = P(fx, write_report(fx))
        idx_after = (fx["repo"] / ".git" / "index").read_bytes()
        return st == "ok" and idx_before == idx_after, f"{st} {d} same_index={idx_before == idx_after}"

    def c_diagnostics(fx):                                          # Codex F5：拒推／失敗的原因不得帶出帳密
        gcfg(fx, "url.https://u:SECRETPW1@evil.example/.insteadOf", fx["url"])
        st1, d1 = P(fx, write_report(fx))
        leak1 = "SECRETPW1" in d1 or "SECRETPW1" in hb_text(fx)
        (fx["home"] / ".gitconfig").write_text("", encoding="utf-8")
        st2, d2 = P(fx, write_report(fx), remote_url="https://u:SECRETPW2@127.0.0.1:9/x.git")
        leak2 = "SECRETPW2" in d2 or "SECRETPW2" in hb_text(fx)
        return st1 == "refused" and st2 == "blocked" and not leak1 and not leak2, f"{st1} {st2} leak={leak1},{leak2} | {d2[:120]}"

    def c_config_changed_mid_run(fx):                               # 抓取期間設定被改 ⇒ 推送前的再檢查擋下
        global _AFTER_FETCH_HOOK
        _AFTER_FETCH_HOOK = lambda: gcfg(fx, f"url.{fx['evil_url']}.pushInsteadOf", fx["url"])  # noqa: E731
        try:
            st, d = P(fx, write_report(fx))
        finally:
            _AFTER_FETCH_HOOK = None
        return st == "refused" and not evil_has_anything(fx) and REPORT not in remote_files(fx), f"{st} {d}"

    def c_machine_defaults(fx):                                     # 機器上常見的全域設定不得擋住推送（Git for Windows 預設有 filter.lfs）
        gcfg(fx, "filter.lfs.clean", "git-lfs clean -- %f"); gcfg(fx, "filter.lfs.process", "git-lfs filter-process")
        gcfg(fx, "filter.lfs.required", "true"); gcfg(fx, "commit.gpgSign", "true"); gcfg(fx, "push.gpgSign", "true")
        gcfg(fx, "gpg.program", str(fx["td"] / "no-such-gpg")); gcfg(fx, "init.templateDir", str(fx["td"] / "tmpl"))
        gcfg(fx, "init.defaultObjectFormat", "sha256"); gcfg(fx, "remote.pushDefault", "origin")
        (fx["td"] / "tmpl" / "hooks").mkdir(parents=True)
        st, d = P(fx, write_report(fx))
        author = gg("--git-dir", str(fx["bare"]), "log", "-1", "--format=%an <%ae>", "main").stdout.strip()
        return st == "ok" and author == "hq-weekly-publish <hq-weekly-publish@localhost>", f"{st} {d} author={author}"

    def c_unchanged(fx):
        P(fx, write_report(fx))
        st, d = P(fx, write_report(fx))
        return st == "no-change" and "留在原處" in d, f"{st} {d}"

    cases = [("正常：只推那一份、本機不動、之後 pull 不卡", c_normal, True),
             ("本機落後：推得出去、本機不快轉、之後 pull 不卡", c_behind, True),
             ("路徑不是週報 ⇒ 拒", c_path, True), ("日期不是今天 ⇒ 拒", c_old_date, True), ("全形數字日期 ⇒ 拒", c_fullwidth, True),
             ("硬連結 ⇒ 拒", c_hardlink, True), ("內容雜湊不符 ⇒ 拒", c_sha, True),
             ("秘密形狀（sk-ant-oat01／AIza／DB_PASSWORD）⇒ 不推", c_secret, True),
             ("hq repo 的 pushurl／insteadOf／followTags／filter ⇒ 全不影響", c_local_config, True),
             ("hq repo 的 refs/replace 換掉基準 ⇒ 不夾帶（Codex F1）", c_replace, True),
             ("hq repo 的 hooks＋global hooksPath ⇒ 一個都不跑（Codex F2）", c_hooks, True),
             ("global 的 pushInsteadOf／remote.<網址>.pushurl ⇒ 拒", c_global_dest, True),
             ("GIT_CONFIG_* 環境注入 ⇒ 不吃、照推到 hq", c_env_inject, True),
             ("本機未推 commit／偽造追蹤分支／別人暫存 ⇒ 不夾帶、不動", c_ahead_staged, True),
             ("NO-PUBLISH 開關 ⇒ 不推", c_switch, True),
             ("本機落後＋同一天重跑 ⇒ no-change、pull 不卡（Codex F4）", c_retry_behind, True),
             ("同上但沒有忽略規則 ⇒ no-change 也收尾移開", c_retry_behind_noignore, False),
             ("本機已追蹤舊版＋重跑新版 ⇒ 推新版、工作樹還原、pull --ff-only 不卡", c_tracked_old, True),
             ("同上，pull --rebase 也不卡（Codex r4-F2）", c_tracked_old_rebase, True),
             ("同上，主機設 pull.rebase=true 也不卡（Codex r4-F2）", c_tracked_old_rebase_config, True),
             ("未追蹤被忽略的週報 ⇒ pull --rebase 也直接換成遠端那份", c_normal_rebase, True),
             ("沒有忽略規則、週報被移開 ⇒ pull --rebase 不卡", c_noignore_rebase, False),
             ("每一步的 git 錯誤訊息都先遮蔽完整字串再截短（Codex r4-F1）", c_diagnostics_every_step, True),
             ("還原途中有人寫入工作樹 ⇒ 不蓋掉、不弄丟（Codex r5-F1）", c_restore_race, True),
             ("別人的暫存檔一個都不動、自己的不留下（Codex r5-F2）", c_restore_temp_collision, True),
             ("index 已是同一份但推送期間工作樹被改 ⇒ no-change-attention、改的內容留著（Codex r8-F1）", c_same_index_changed_after_fetch, True),
             ("未追蹤被忽略的週報推送期間被改 ⇒ ok-attention、改的內容留著（Codex r8-F1 兄弟分支）", c_ignored_changed_after_fetch, True),
             ("還原寫暫存檔時磁碟滿 ⇒ 不拋例外、心跳 ok-attention、工作樹原樣（Codex r8-F2）", c_restore_enospc, True),
             ("收尾途中沒預料到的錯誤 ⇒ 不逸出、推送結果照實寫進心跳（Codex r8-F2 根因）", c_reconcile_unexpected_error, True),
             ("不寫 hq 的 index（Codex F3）", c_no_staged_damage, True),
             ("拒推／失敗原因不帶帳密（Codex F5）", c_diagnostics, True),
             ("抓取期間設定被改 ⇒ 推送前再檢查擋下", c_config_changed_mid_run, True),
             ("常見全域設定（lfs filter／簽章／範本／sha256／沒有身分）不擋推送", c_machine_defaults, True),
             ("內容沒變 ⇒ no-change", c_unchanged, True)]
    by_name = {n: (f, ign) for n, f, ign in cases}

    def run(fn, ignore_rule):
        saved = {k: os.environ.get(k) for k in ("HOME", "XDG_CONFIG_HOME", "USERPROFILE")}
        td = tempfile.mkdtemp(prefix="hq-publish-test-")
        try:
            home = Path(td) / "home"; home.mkdir()
            (home / ".gitconfig").write_text("", encoding="utf-8")
            os.environ.update({"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "USERPROFILE": str(home)})
            try:
                return fn(fixture(td, ignore_rule))
            except Exception as e:                  # noqa: BLE001
                return False, f"例外 {type(e).__name__}: {e}"
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            _rmtree_force(td)

    print("── 判定案 ──")
    for n, f, ign in cases:
        ok, detail = run(f, ign)
        print(("  ✓ " if ok else "  ✗ ") + n + ("" if ok else f"  ← {detail}"))
        passed, failed = passed + ok, failed + (not ok)

    print("── 牙齒證明（拿掉防線 ⇒ 對應案必須變紅）──")
    gl = globals()
    real_pgit, real_env, real_opts, real_reconcile = gl["_pgit"], gl["_clean_env"], gl["_safe_opts"], gl["_reconcile_local"]
    cur = {}

    def make_in_user_repo(td):                                      # 第二版的做法：直接在 hq 的 repo 裡組 commit、推送
        hooks = os.path.join(td, "no-hooks"); os.mkdir(hooks)
        return {"gitdir": os.path.join(str(cur["repo"]), ".git"), "hooks": hooks}

    def env_with_replace(extra=None):                               # 不設 GIT_NO_REPLACE_OBJECTS
        env = real_env(extra); env.pop("GIT_NO_REPLACE_OBJECTS", None); return env

    def opts_with_replace(hooks_dir):                               # 不帶 --no-replace-objects
        return [o for o in real_opts(hooks_dir) if o != "--no-replace-objects"]

    def opts_without_hooks_override(hooks_dir):                     # 不蓋 hooksPath（global 的 core.hooksPath 會生效）
        out, it = [], iter(real_opts(hooks_dir))
        for o in it:
            if o == "-c":
                kv = next(it)
                if not kv.startswith("core.hooksPath="):
                    out += ["-c", kv]
            else:
                out.append(o)
        return out

    def pgit_no_dest_check(ctx, *args, **kw):
        if args[:1] == ("config",) and "--get-regexp" in args:
            return 1, "", ""
        return real_pgit(ctx, *args, **kw)

    def pgit_check_once(ctx, *args, **kw):                          # 只在抓取前查一次（拿掉推送前的再檢查）
        if args[:1] == ("config",) and "--get-regexp" in args:
            cur["checks"] = cur.get("checks", 0) + 1
            if cur["checks"] > 1:
                return 1, "", ""
        return real_pgit(ctx, *args, **kw)

    def pgit_signed_push(ctx, *args, **kw):                         # 拿掉 --no-signed（global 的 push.gpgSign 會生效）
        if args[:1] == ("push",):
            args = tuple(a for a in args if a != "--no-signed")
        return real_pgit(ctx, *args, **kw)

    def reconcile_not_on_second_run(repo, report, rel, blob, data, hooks_dir):   # 第二版：no-change 提早返回、不收尾
        cur["reconciles"] = cur.get("reconciles", 0) + 1
        if cur["reconciles"] > 1:
            return False, "（突變體：不收尾）"
        return real_reconcile(repo, report, rel, blob, data, hooks_dir)

    real_sanitize = gl["sanitize"]

    def sanitize_after_cut(text, limit=300):                        # 先截短再遮蔽（Codex r4-F1 原病）
        return real_sanitize(str(text)[:120], limit)

    import inspect
    _src = inspect.getsource(gl["_restore_tracked"])
    _guarded = """        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(old)
        except OSError as e:"""
    assert _guarded in _src, "突變體生成失敗：找不到暫存檔寫入的防護段（程式改了就要同步改這裡）"
    _src = _src.replace(_guarded, """        if True:
            with os.fdopen(fd, "wb") as fh:
                fh.write(old)
        if False:""", 1).replace("def _restore_tracked(", "def restore_write_unguarded(", 1)
    _ns = {}
    exec(compile(_src, "<mutant restore_write_unguarded>", "exec"), gl, _ns)
    restore_write_unguarded = _ns["restore_write_unguarded"]

    def reconcile_hides_attention(repo, report, rel, blob, data, hooks_dir):   # 收尾停下了卻照樣回報沒事（Fable r7-F1 原病）
        return False, real_reconcile(repo, report, rel, blob, data, hooks_dir)[1]

    def restore_by_moving(repo, report, rel, mode, oid, data, hooks_dir):   # 第三版初版：已追蹤的也直接搬走（Codex r4-F2 原病）
        return _move_aside(repo, report, rel, data, hooks_dir)

    teeth = [
        ("拿掉秘密掃描", {"secret_hits": lambda data: False}, "秘密形狀（sk-ant-oat01／AIza／DB_PASSWORD）⇒ 不推"),
        ("改回在 hq 的 repo 裡組 commit／推送、且不關 replace（第二版）",
         {"_make_pub_repo": make_in_user_repo, "_clean_env": env_with_replace, "_safe_opts": opts_with_replace},
         "hq repo 的 refs/replace 換掉基準 ⇒ 不夾帶（Codex F1）"),
        ("改回在 hq 的 repo 裡組 commit／推送（第二版）", {"_make_pub_repo": make_in_user_repo},
         "hq repo 的 pushurl／insteadOf／followTags／filter ⇒ 全不影響"),
        ("不檢查目的地改寫設定", {"_pgit": pgit_no_dest_check}, "global 的 pushInsteadOf／remote.<網址>.pushurl ⇒ 拒"),
        ("拿掉推送前的再檢查", {"_pgit": pgit_check_once}, "抓取期間設定被改 ⇒ 推送前再檢查擋下"),
        ("不蓋 hooksPath", {"_safe_opts": opts_without_hooks_override}, "hq repo 的 hooks＋global hooksPath ⇒ 一個都不跑（Codex F2）"),
        ("不清 GIT_* 環境變數", {"_clean_env": lambda extra=None: dict(os.environ, **(extra or {}))}, "GIT_CONFIG_* 環境注入 ⇒ 不吃、照推到 hq"),
        ("讀週報時不擋硬連結", {"_read_report": lambda path: open(path, "rb").read()}, "硬連結 ⇒ 拒"),
        ("不遮蔽原因", {"sanitize": lambda text, limit=300: str(text)}, "拒推／失敗原因不帶帳密（Codex F5）"),
        ("no-change 不收尾（第二版的提早返回）", {"_reconcile_local": reconcile_not_on_second_run}, "同上但沒有忽略規則 ⇒ no-change 也收尾移開"),
        ("拿掉 push 的 --no-signed", {"_pgit": pgit_signed_push}, "常見全域設定（lfs filter／簽章／範本／sha256／沒有身分）不擋推送"),
        ("先截短再遮蔽（Codex r4-F1 原病）", {"sanitize": sanitize_after_cut}, "每一步的 git 錯誤訊息都先遮蔽完整字串再截短（Codex r4-F1）"),
        ("已追蹤別的版本也直接搬走（Codex r4-F2 原病）", {"_restore_tracked": restore_by_moving}, "同上，pull --rebase 也不卡（Codex r4-F2）"),
        ("成功分支不看工作樹當下內容（Codex r8-F1 原病）", {"_current_matches": lambda report, data: True},
         "index 已是同一份但推送期間工作樹被改 ⇒ no-change-attention、改的內容留著（Codex r8-F1）"),
        ("成功分支不看工作樹當下內容（Codex r8-F1 原病，被忽略分支）", {"_current_matches": lambda report, data: True},
         "未追蹤被忽略的週報推送期間被改 ⇒ ok-attention、改的內容留著（Codex r8-F1 兄弟分支）"),
        ("暫存檔寫入失敗不攔（Codex r8-F2 原病）", {"_restore_tracked": restore_write_unguarded},
         "還原寫暫存檔時磁碟滿 ⇒ 不拋例外、心跳 ok-attention、工作樹原樣（Codex r8-F2）"),
        ("收尾不設防、錯誤直接逸出（Codex r8-F2 根因）", {"_reconcile_guarded": lambda repo, report, rel, blob, data, hooks_dir: _reconcile_local(repo, report, rel, blob, data, hooks_dir)},
         "收尾途中沒預料到的錯誤 ⇒ 不逸出、推送結果照實寫進心跳（Codex r8-F2 根因）"),
        ("收尾停下仍回報 ok（Fable r7-F1 原病：收件匣看不到）", {"_reconcile_local": reconcile_hides_attention},
         "還原途中有人寫入工作樹 ⇒ 不蓋掉、不弄丟（Codex r5-F1）"),
        ("先比對、隔一段才覆蓋（Codex r5-F1 原病）", {"_restore_tracked": _restore_tracked_check_then_replace},
         "還原途中有人寫入工作樹 ⇒ 不蓋掉、不弄丟（Codex r5-F1）"),
        ("固定暫存檔名、失敗時無條件刪除（Codex r5-F2 原病）", {"_restore_tracked": _restore_tracked_check_then_replace},
         "別人的暫存檔一個都不動、自己的不留下（Codex r5-F2）"),
    ]
    for label, patch, cname in teeth:
        fn, ign = by_name[cname]

        def wrapped(fx, fn=fn):
            cur.clear(); cur["repo"] = fx["repo"]
            return fn(fx)
        saved = {k: gl[k] for k in patch}
        gl.update(patch)
        try:
            ok, _ = run(wrapped, ign)
        finally:
            gl.update(saved)
        if ok:
            print(f"  ✗ {label}：{cname} 沒變紅 ⇒ 假測試"); failed += 1
        else:
            print(f"  ✓ {label}：{cname} 變紅"); passed += 1
    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--self-test"]:
        return self_test()
    if len(argv) != 3 or argv[1] != "--sha256":
        print(__doc__)
        return 4
    st, d = publish_report(HQ_ROOT, argv[0], expected_sha256=argv[2])
    print(f"[週報推送] {st}：{d}")
    return 0 if st in ("ok", "no-change", "skipped") else 2


if __name__ == "__main__":
    raise SystemExit(main())
