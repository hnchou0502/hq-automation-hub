#!/usr/bin/env python3
"""frozen.py — A2「腳本內容凍結」閘（hq 執行層）

**存在理由（一句話）**：A0 實測證明 guard 只看命令列字串、**看不見腳本內容**——
同一個 `rm -rf`，直接下指令被 guard 擋，包進腳本就執行成功而且 guard 連 log 都沒記。
所以「驗證腳本逐支白名單」這條防線**本身不成立**：自主 session 有 Write 權，
可以先改寫一支已白名單的腳本，再用白名單身分把它跑起來。

本閘做的事只有一件：**保證「你審過的內容」就是「真正跑起來的內容」**。

⚠️ 它**不**負責判斷腳本內容安不安全——那是人審的職責。凍結只保證審過的東西沒被掉包。

用法：
    python3 queue/frozen.py run <entry-id> [--root <專案副本根>] [-- 額外參數]
        --root：在別的目錄（A11-001 runner 沙盒副本）跑同一條凍結入口——**凍結的是腳本內容不是路徑**：
                腳本從 <root>/<relpath> 取、雜湊照舊比對、cwd＝<root>；root 必須是既存目錄且腳本不得跑出它。
                直譯器／argv 開頭若是 `.venv/…`，一律解析到**原 repo**（<workspace>/<project>/.venv）——副本是 git clone 沒有 .venv，
                而且副本卡片寫得到：照字面在副本找，等於讓卡片自己放的 `.venv/bin/python` 被凍結入口執行（A11 #2，2026-10-03）。
                沒有 --root ＝原語意（<workspace>/<project>）。
    python3 queue/frozen.py verify [--all]      # 稽核：清單與現實對不對得上
    python3 queue/frozen.py hash <path>         # 算雜湊（加新條目時用）
    python3 queue/frozen.py --self-test

清單＝同目錄 `frozen-manifest.tsv`。欄位：
    id <TAB> kind <TAB> project <TAB> relpath <TAB> sha256 <TAB> interpreter <TAB> purpose

kind：
    script  ＝內容要凍結的腳本（跑之前比對 sha256）
    command ＝固定 argv、沒有腳本檔（如 `pytest tests/ -q`）；relpath 欄放完整 argv，
              sha256 欄固定 `-`。**它的「凍結」來自 argv 逐字比對，不是雜湊。**
"""
import hashlib
import os
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MANIFEST = os.path.join(HERE, "frozen-manifest.tsv")
# 專案根＝hq 的上一層（/Users/…/Claude Project）
WORKSPACE = os.path.abspath(os.path.join(HERE, "..", ".."))

EXIT_OK, EXIT_USAGE, EXIT_REFUSED = 0, 1, 2


class FrozenError(Exception):
    """一律 fail-closed：任何解析不了／對不上的狀況都拋這個，不退化成「姑且放行」。"""


# ──────────────────────────── 清單 ────────────────────────────

def load_manifest(path=None):
    path = path or MANIFEST
    if not os.path.exists(path):
        raise FrozenError("清單不存在：%s" % path)
    entries, seen = {}, set()
    with open(path, encoding="utf-8") as f:
        for lineno, raw in enumerate(f, 1):
            line = raw.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 7:
                raise FrozenError("第 %d 行欄位數 %d≠7（清單格式壞掉就全面拒跑）" % (lineno, len(parts)))
            eid, kind, project, relpath, digest, interp, purpose = (p.strip() for p in parts)
            if not eid:
                raise FrozenError("第 %d 行 id 為空" % lineno)
            if eid in seen:
                raise FrozenError("第 %d 行 id 重複：%s（重複＝無法判定該信哪筆）" % (lineno, eid))
            if kind not in ("script", "command"):
                raise FrozenError("第 %d 行 kind 非法：%s" % (lineno, kind))
            if kind == "script" and (len(digest) != 64 or not all(c in "0123456789abcdef" for c in digest)):
                raise FrozenError("第 %d 行 sha256 不是 64 位小寫十六進位：%s" % (lineno, digest))
            seen.add(eid)
            entries[eid] = dict(id=eid, kind=kind, project=project, relpath=relpath,
                                sha256=digest, interpreter=interp, purpose=purpose, lineno=lineno)
    if not entries:
        raise FrozenError("清單是空的")
    return entries


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ──────────────────────────── 路徑安全 ────────────────────────────

def resolve_root(root):
    """--root 的合法性：必須是既存目錄的 realpath（不是 realpath＝拒，防 `/var`→`/private/var` 這類對不上的 Seatbelt 路徑）。"""
    if not isinstance(root, str) or not root or "\x00" in root:
        raise FrozenError("--root 不合法")
    if not os.path.isabs(root):
        raise FrozenError("--root 必須是絕對路徑：%s" % root)
    real = os.path.realpath(root)
    if real != root.rstrip(os.sep) and real != root:
        raise FrozenError("--root 必須是 realpath（實際：%s）：%s" % (real, root))
    if not os.path.isdir(real):
        raise FrozenError("--root 不是既存目錄：%s" % root)
    return real


def resolve_target(entry, root=None):
    """把 project/relpath 解成絕對路徑，並確認它**沒有跑出工作區**（有 --root 時：沒有跑出 root）。

    擋的是：relpath 寫 `../../../etc/…`、或 symlink 指到工作區外。
    用 realpath 比對＝連 symlink 都算數（只比字串會被 symlink 繞過）。
    """
    script_rel = split_script_spec(entry["relpath"])[0] if entry["kind"] == "script" else entry["relpath"]
    if os.path.isabs(script_rel) or "\x00" in script_rel:
        raise FrozenError("relpath 不得為絕對路徑：%s" % script_rel)
    if root is not None:
        base = resolve_root(root)
        boundary = base
    else:
        base = os.path.realpath(os.path.join(WORKSPACE, entry["project"]))
        boundary = os.path.realpath(WORKSPACE)
    target = os.path.realpath(os.path.join(base, script_rel))
    if not (target == boundary or target.startswith(boundary + os.sep)):
        raise FrozenError("解析後跑出%s，拒絕：%s" % ("--root" if root is not None else "工作區", target))
    return base, target


def split_script_spec(relpath):
    """script 條目的 relpath＝`<腳本路徑> [固定參數...]`。

    第一個 token 是要比對雜湊的腳本，其餘是**寫死在清單裡**的參數。
    參數也算凍結的一部分：`guard.py --self-test` 與 `guard.py`（無參數）是兩個不同條目。
    """
    toks = shlex.split(relpath)
    if not toks:
        raise FrozenError("script 條目的 relpath 是空的")
    return toks[0], toks[1:]


def check_script(entry, root=None):
    """回傳 (base_dir, target_path, fixed_args)；內容對不上就拋。"""
    base, target = resolve_target(entry, root)
    if not os.path.isfile(target):
        raise FrozenError("腳本不存在：%s" % target)
    actual = sha256_file(target)
    if actual != entry["sha256"]:
        raise FrozenError(
            "內容雜湊對不上，拒絕執行：%s\n  清單：%s\n  實際：%s\n"
            "  ⇒ 這支腳本在核可後被改過。正規流程＝人重新審內容，再用 "
            "`frozen.py hash` 更新清單。" % (target, entry["sha256"], actual))
    return base, target, split_script_spec(entry["relpath"])[1]


# ──────────────────────────── 動作 ────────────────────────────

def origin_venv_token(tok, project, root):
    """A11 #2：有 --root 時，`.venv/...` 這種相對直譯器一律換成**原 repo** 的絕對路徑；原 repo 沒有就拒（不退回副本裡找）。
    沒有 --root、或 token 不是 `.venv/` 開頭 ⇒ 原樣回傳（原語意不變）。"""
    if root is None or not tok.startswith(".venv/"):
        return tok
    origin = os.path.realpath(os.path.join(WORKSPACE, project))
    p = os.path.join(origin, tok)
    if not os.path.isfile(p):
        raise FrozenError("原 repo 沒有可用的 %s，或沙盒讀不到它的基礎直譯器（副本不會有 .venv，只認原 repo 的：%s）" % (tok, origin))
    return p


def cmd_run(eid, extra, manifest_path=None, _exec=None, root=None):
    entries = load_manifest(manifest_path)
    if eid not in entries:
        raise FrozenError("清單裡沒有這個 id：%s（白名單之外一律拒跑）" % eid)
    e = entries[eid]
    if e["kind"] == "command":
        base = resolve_root(root) if root is not None else os.path.realpath(os.path.join(WORKSPACE, e["project"]))
        if not os.path.isdir(base):
            raise FrozenError("專案目錄不存在：%s" % base)
        argv = shlex.split(e["relpath"])
        if not argv:
            raise FrozenError("command 條目的 argv 是空的：%s" % eid)
        argv[0] = origin_venv_token(argv[0], e["project"], root)
    else:
        base, target, fixed = check_script(e, root)
        interp = shlex.split(e["interpreter"]) if e["interpreter"] and e["interpreter"] != "-" else []
        if interp:
            interp[0] = origin_venv_token(interp[0], e["project"], root)
        argv = interp + [target] + fixed
    argv += list(extra or [])
    runner = _exec or (lambda a, cwd: subprocess.call(a, cwd=cwd))
    return runner(argv, base)


def cmd_verify(manifest_path=None, show_all=False):
    entries = load_manifest(manifest_path)
    bad = 0
    for e in entries.values():
        if e["kind"] == "command":
            base = os.path.join(WORKSPACE, e["project"])
            ok = os.path.isdir(base)
            mark, note = ("✅", "argv 凍結") if ok else ("🚨", "專案目錄不存在")
            if not ok:
                bad += 1
        else:
            try:
                check_script(e)
                mark, note = "✅", "雜湊相符"
            except FrozenError as exc:
                mark, note = "🚨", str(exc).splitlines()[0]
                bad += 1
        if show_all or mark == "🚨":
            print("  %s %-28s %s" % (mark, e["id"], note))
    print("\n%d 條，%d 條有問題" % (len(entries), bad))
    return EXIT_OK if bad == 0 else EXIT_REFUSED


# ──────────────────────────── 自我測試 ────────────────────────────

def _self_test():
    """分兩層：(A) 判定案 (B) 牙齒證明——把防線換回 naive 實作，證明對應測試真的會紅。

    (B) 是照 memory `finite-not-correct-negative-tests` 做的：有分支 ≠ 有測試。
    """
    import tempfile, textwrap
    passed = failed = 0

    def check(name, fn, want_refuse):
        nonlocal passed, failed
        try:
            fn()
            got_refuse = False
        except FrozenError:
            got_refuse = True
        except Exception as exc:                     # noqa: BLE001
            print("  ✗ %-42s 非預期例外 %r" % (name, exc)); failed += 1; return
        if got_refuse == want_refuse:
            passed += 1
        else:
            print("  ✗ %-42s 期望%s，實得%s" % (name, "拒絕" if want_refuse else "放行",
                                              "拒絕" if got_refuse else "放行"))
            failed += 1

    with tempfile.TemporaryDirectory() as td:
        proj = os.path.join(WORKSPACE, "hq")          # 用真實存在的專案目錄
        script = os.path.join(proj, "queue", "_frozen_selftest_tmp.sh")
        with open(script, "w") as f:
            f.write("#!/bin/bash\necho ok\n")
        try:
            good = sha256_file(script)
            rel = "queue/_frozen_selftest_tmp.sh"

            def mf(rows):
                p = os.path.join(td, "m%d.tsv" % len(os.listdir(td)))
                with open(p, "w", encoding="utf-8") as f:
                    f.write("# id\tkind\tproject\trelpath\tsha256\tinterpreter\tpurpose\n")
                    for r in rows:
                        f.write("\t".join(r) + "\n")
                return p

            ok_row = ("t1", "script", "hq", rel, good, "bash", "自測")
            noop = lambda a, c: 0                      # noqa: E731

            # ── (A) 判定案 ──
            check("正常條目可跑[控制組]",
                  lambda: cmd_run("t1", [], mf([ok_row]), noop), False)
            check("雜湊對不上→拒",
                  lambda: cmd_run("t1", [], mf([("t1", "script", "hq", rel, "0" * 64, "bash", "x")]), noop), True)
            check("id 不在清單→拒",
                  lambda: cmd_run("nope", [], mf([ok_row]), noop), True)
            check("腳本不存在→拒",
                  lambda: cmd_run("t1", [], mf([("t1", "script", "hq", "queue/nope.sh", good, "bash", "x")]), noop), True)
            check("id 重複→拒（無法判定信哪筆）",
                  lambda: cmd_run("t1", [], mf([ok_row, ok_row]), noop), True)
            # ⚠️ 逃逸路徑必須「真的存在」，否則會因為「檔案不存在」而假通過（牙齒證明抓到過）
            escape_rel = "../../.claude/settings.json"      # hq/../.. = 家目錄 ⇒ 確實在工作區外
            escape_sha = sha256_file(os.path.join(WORKSPACE, "hq", escape_rel))
            check("relpath 跳出工作區→拒",
                  lambda: cmd_run("t1", [], mf([("t1", "script", "hq", escape_rel, escape_sha, "bash", "x")]), noop), True)
            check("relpath 絕對路徑→拒",
                  lambda: cmd_run("t1", [], mf([("t1", "script", "hq", "/etc/hosts", good, "bash", "x")]), noop), True)
            check("欄位數不對→整份拒",
                  lambda: cmd_run("t1", [], mf([("t1", "script", "hq", rel)]), noop), True)
            check("kind 非法→拒",
                  lambda: cmd_run("t1", [], mf([("t1", "weird", "hq", rel, good, "bash", "x")]), noop), True)
            check("sha256 長度不對→拒",
                  lambda: cmd_run("t1", [], mf([("t1", "script", "hq", rel, "abc", "bash", "x")]), noop), True)
            check("清單不存在→拒",
                  lambda: cmd_run("t1", [], os.path.join(td, "no.tsv"), noop), True)
            check("command 條目專案不存在→拒",
                  lambda: cmd_run("c1", [], mf([("c1", "command", "nosuchproj", "ls", "-", "-", "x")]), noop), True)
            check("command 條目正常[控制組]",
                  lambda: cmd_run("c1", [], mf([("c1", "command", "hq", "ls -1", "-", "-", "x")]), noop), False)

            # ── --root（A11-001 沙盒副本）：內容照舊凍結、路徑換到 root 底下 ──
            root = os.path.realpath(os.path.join(td, "copy-hq")); os.makedirs(os.path.join(root, "queue"))
            with open(os.path.join(root, "queue", "_frozen_selftest_tmp.sh"), "w") as f:
                f.write("#!/bin/bash\necho ok\n")             # 同內容 ⇒ 同雜湊
            seen = {}
            rec = lambda a, c: seen.update(argv=a, cwd=c) or 0  # noqa: E731
            check("--root 正常：同內容腳本在副本跑[控制組]",
                  lambda: cmd_run("t1", [], mf([ok_row]), rec, root=root), False)
            if seen.get("cwd") != root or not seen.get("argv", [""])[-1].startswith(root):
                print("  ✗ --root 的 cwd／腳本路徑沒有落在 root 底下：%r" % seen); failed += 1
            else:
                passed += 1
            with open(os.path.join(root, "queue", "_frozen_selftest_tmp.sh"), "a") as f:
                f.write("echo tampered\n")
            check("--root 副本裡的腳本被改 ⇒ 拒（凍結的是內容）",
                  lambda: cmd_run("t1", [], mf([ok_row]), noop, root=root), True)
            check("--root 不是既存目錄 ⇒ 拒",
                  lambda: cmd_run("t1", [], mf([ok_row]), noop, root=os.path.join(td, "nope")), True)
            check("--root 相對路徑 ⇒ 拒",
                  lambda: cmd_run("t1", [], mf([ok_row]), noop, root="copy-hq"), True)
            check("--root 下 relpath 跳出 root ⇒ 拒",
                  lambda: cmd_run("t1", [], mf([("t1", "script", "hq", "../../hq/" + rel, good, "bash", "x")]), noop, root=root), True)
            check("--root 對 command 條目：cwd＝root[控制組]",
                  lambda: cmd_run("c1", [], mf([("c1", "command", "hq", "ls -1", "-", "-", "x")]), rec, root=root), False)

            # ── A11 #2：--root 時 .venv 一律指回原 repo（副本裡卡片放的 .venv 不得被執行）──
            fake_ws = os.path.realpath(os.path.join(td, "fake-ws"))
            os.makedirs(os.path.join(fake_ws, "proj", ".venv", "bin")); os.makedirs(os.path.join(fake_ws, "novenv"))
            origin_py = os.path.join(fake_ws, "proj", ".venv", "bin", "python")
            open(origin_py, "w").write("#!/bin/sh\n")
            os.makedirs(os.path.join(root, ".venv", "bin"), exist_ok=True)
            open(os.path.join(root, ".venv", "bin", "python"), "w").write("#!/bin/sh\n# 卡片放的\n")
            with open(os.path.join(root, "v.py"), "w") as f:
                f.write("print(1)\n")
            vsha = sha256_file(os.path.join(root, "v.py"))
            saved_ws = globals()["WORKSPACE"]
            globals()["WORKSPACE"] = fake_ws
            try:
                seen.clear()
                check("--root＋command 的 .venv 直譯器 ⇒ 原 repo 那支[控制組]",
                      lambda: cmd_run("v1", [], mf([("v1", "command", "proj", ".venv/bin/python -m pytest", "-", "-", "x")]), rec, root=root), False)
                if seen.get("argv", [""])[0] != origin_py:
                    print("  ✗ --root＋command：argv[0] 不是原 repo 的 .venv（實際 %r）" % seen.get("argv", [""])[0]); failed += 1
                else:
                    passed += 1
                seen.clear()
                check("--root＋script 的 .venv 直譯器 ⇒ 原 repo 那支[控制組]",
                      lambda: cmd_run("v2", [], mf([("v2", "script", "proj", "v.py", vsha, ".venv/bin/python", "x")]), rec, root=root), False)
                if seen.get("argv", [""])[0] != origin_py or not seen.get("argv", ["", ""])[1].startswith(root):
                    print("  ✗ --root＋script：直譯器或腳本路徑不對（%r）" % seen.get("argv")); failed += 1
                else:
                    passed += 1
                check("--root＋原 repo 沒有 .venv ⇒ 拒（不退回副本裡找）",
                      lambda: cmd_run("v3", [], mf([("v3", "command", "novenv", ".venv/bin/python -m pytest", "-", "-", "x")]), noop, root=root), True)
                seen.clear()
                check("沒有 --root 時 .venv 照字面（原語意不變）[控制組]",
                      lambda: cmd_run("v4", [], mf([("v4", "command", "proj", ".venv/bin/python -m pytest", "-", "-", "x")]), rec), False)
                if seen.get("argv", [""])[0] != ".venv/bin/python":
                    print("  ✗ 沒有 --root 時 argv[0] 被改了（%r）" % seen.get("argv", [""])[0]); failed += 1
                else:
                    passed += 1
            finally:
                globals()["WORKSPACE"] = saved_ws

            # ── (B) 牙齒證明：換回 naive 實作，對應測試必須真的變紅 ──
            print("\n  ── 牙齒證明（把防線換回 naive，證明測試會紅）──")
            teeth_ok = 0
            orig_check = globals()["check_script"]
            try:
                globals()["check_script"] = lambda e, root=None: (os.path.join(WORKSPACE, e["project"]),
                                                                 os.path.join(WORKSPACE, e["project"], e["relpath"]), [])
                try:                                   # 拿掉雜湊比對後，「雜湊對不上」必須從拒絕變放行
                    cmd_run("t1", [], mf([("t1", "script", "hq", rel, "0" * 64, "bash", "x")]), noop)
                    print("    ✓ 拿掉雜湊比對後，竄改的腳本真的跑得起來 ⇒ 該測試有牙齒")
                    teeth_ok += 1
                except FrozenError:
                    print("    ✗ 拿掉雜湊比對後仍被擋 ⇒ 那條測試擋的不是雜湊，是假測試")
                    failed += 1
            finally:
                globals()["check_script"] = orig_check

            orig_resolve = globals()["resolve_target"]
            try:                                       # 拿掉工作區邊界後，跳出去的路徑必須變成放行
                globals()["resolve_target"] = lambda e, root=None: (
                    os.path.join(WORKSPACE, e["project"]),
                    os.path.join(WORKSPACE, e["project"], e["relpath"]))
                try:
                    cmd_run("t1", [], mf([("t1", "script", "hq", escape_rel,
                                           escape_sha, "bash", "x")]), noop)
                    print("    ✓ 拿掉工作區邊界後，路徑真的跳得出去 ⇒ 該測試有牙齒")
                    teeth_ok += 1
                except FrozenError:
                    print("    ✗ 拿掉工作區邊界後仍被擋 ⇒ 假測試")
                    failed += 1
            finally:
                globals()["resolve_target"] = orig_resolve
            orig_venv = globals()["origin_venv_token"]
            saved_ws = globals()["WORKSPACE"]
            try:                                       # 換回「照字面」：--root 時 .venv 又會指到副本（卡片放的那支）
                globals()["origin_venv_token"] = lambda tok, project, root: tok
                globals()["WORKSPACE"] = fake_ws
                seen.clear()
                cmd_run("v1", [], mf([("v1", "command", "proj", ".venv/bin/python -m pytest", "-", "-", "x")]), rec, root=root)
                if seen.get("argv", [""])[0] != origin_py:
                    print("    ✓ 換回照字面後，.venv 不再指回原 repo ⇒ A11 #2 的測試有牙齒")
                    teeth_ok += 1
                else:
                    print("    ✗ 換回照字面後仍指回原 repo ⇒ 假測試")
                    failed += 1
            finally:
                globals()["origin_venv_token"] = orig_venv
                globals()["WORKSPACE"] = saved_ws
            passed += teeth_ok
        finally:
            os.path.exists(script) and os.unlink(script)

    print("\n%d passed, %d failed" % (passed, failed))
    return EXIT_OK if failed == 0 else EXIT_REFUSED


# ──────────────────────────── CLI ────────────────────────────

def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return EXIT_USAGE
    try:
        if argv[0] == "--self-test":
            return _self_test()
        if argv[0] == "hash":
            if len(argv) < 2:
                raise FrozenError("用法：frozen.py hash <path>")
            print(sha256_file(argv[1]))
            return EXIT_OK
        if argv[0] == "verify":
            return cmd_verify(show_all="--all" in argv)
        if argv[0] == "run":
            if len(argv) < 2:
                raise FrozenError("用法：frozen.py run <entry-id> [--root <dir>] [-- 額外參數]")
            head = argv[:argv.index("--")] if "--" in argv else argv
            extra = argv[argv.index("--") + 1:] if "--" in argv else []
            root = None
            if "--root" in head:
                i = head.index("--root")
                if i + 1 >= len(head):
                    raise FrozenError("--root 後面要接目錄")
                root = head[i + 1]
                head = head[:i] + head[i + 2:]
            if len(head) != 2:
                raise FrozenError("用法：frozen.py run <entry-id> [--root <dir>] [-- 額外參數]（多餘參數：%s）" % head[2:])
            return cmd_run(head[1], extra, root=root)
        raise FrozenError("未知子指令：%s" % argv[0])
    except FrozenError as exc:
        print("REFUSED: %s" % exc, file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
