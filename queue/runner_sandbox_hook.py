#!/usr/bin/env python3
"""runner 沙盒 hook（A11-001）：卡片 session 裡 **Bash 的唯一放行來源**。

設計（hq/.codex-packets/2026-09-09-a11-001-runner-sandbox，流程 A 7 輪；2026-09-10 切片實證）：
- profile 對 Bash **零 allow**。default 模式下未列名指令＝ask＝headless 自動拒。本 hook 回 `permissionDecision=allow` 才會跑。
  ⇒ hook 缺席／逾時／崩潰／輸出無效 ⇒ 沒有 allow ⇒ 拒（09-09 三組探針實證）。fail-closed 由權限系統保證，不靠本檔成功。
- 檔案／網路邊界**不在這裡**：整個 CLI 行程已由 runner 以 Seatbelt 包住（寫只到副本＋卡 tmp、讀白名單、網路只到本機白名單代理）。
  macOS 不允許巢狀 Seatbelt（切片實測 `sandbox_apply: Operation not permitted`），所以本 hook **不改寫指令**。
- 本檔做三件事：①環境變數（副本根、卡 tmp）缺失或不合法 ⇒ deny（防被拿到別的情境跑）②主機控制／憑證類指令字面 ⇒ deny（摩擦；真牆是 Seatbelt）
  ③其餘 ⇒ allow。非 Bash 工具不輸出（交回 default 模式）。
- 本檔在 runner 的信任根（每輪驗 bytes）＋ PROTECTED ＋ profile 的 Write deny ＋ Seatbelt 不允許寫主樹 ⇒ 卡片 session 改不了它。

自測：`python3 runner_sandbox_hook.py --self-test`
"""
import json
import os
import re
import sys

# 卡片 session 不該碰的主機控制／憑證指令（字面比對；Seatbelt 另有 exec deny 的才是牆）
HOST_CONTROL_RE = re.compile(
    r"(^|[\s;&|(`])(security|launchctl|osascript|open|sudo|su|dscl|defaults|pmset|systemsetup|networksetup|diskutil|csrutil|spctl|tccutil)(\s|$)")
REQUIRED_ENV = ("HQ_QUEUE_RUNNER", "HQ_RUNNER_SANDBOX_ROOT", "HQ_RUNNER_TMP")


def _bad_dir(p):
    if not p or not isinstance(p, str):
        return "缺值"
    if any(c in p for c in '")\n\r'):
        return "含不合法字元"
    if not os.path.isabs(p):
        return "不是絕對路徑"
    if os.path.realpath(p) != p:
        return "不是 realpath"
    if not os.path.isdir(p):
        return "不是既存目錄"
    return None


def decide(payload, env):
    """純函式：回 (decision, reason) 或 (None, None)＝不表態。"""
    if payload.get("tool_name") != "Bash":
        return None, None
    if env.get("HQ_QUEUE_RUNNER") != "1":
        return "deny", "不是 runner 卡片 session（缺 HQ_QUEUE_RUNNER=1）"
    for k in ("HQ_RUNNER_SANDBOX_ROOT", "HQ_RUNNER_TMP"):
        why = _bad_dir(env.get(k))
        if why:
            return "deny", f"沙盒環境不合法（{k}：{why}）——fail-closed"
    cmd = (payload.get("tool_input") or {}).get("command", "")
    if not isinstance(cmd, str) or not cmd.strip():
        return "deny", "空指令"
    if HOST_CONTROL_RE.search(cmd):
        return "deny", "hq runner：主機控制／憑證類指令不屬於卡片 session（security／launchctl／osascript／open／sudo…）"
    return "allow", "hq runner：行程級 Seatbelt 已包住本 session（寫只到副本、無直接網路）"


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:            # noqa: BLE001 — 讀不到 payload 就不表態（＝拒，因為沒有 allow）
        return 0
    decision, reason = decide(payload, os.environ)
    if decision is None:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                             "permissionDecisionReason": reason}}, ensure_ascii=False))
    return 0


def _self_test():
    import tempfile
    root = os.path.realpath(tempfile.mkdtemp(prefix="sbx-root-")); tmp = os.path.realpath(tempfile.mkdtemp(prefix="sbx-tmp-"))
    good_env = {"HQ_QUEUE_RUNNER": "1", "HQ_RUNNER_SANDBOX_ROOT": root, "HQ_RUNNER_TMP": tmp}
    bash = lambda c: {"tool_name": "Bash", "tool_input": {"command": c}}
    cases = [
        ("非 Bash 不表態", {"tool_name": "Write", "tool_input": {}}, good_env, (None, None)),
        ("正常指令 allow", bash("python3 -m pytest -q"), good_env, ("allow", None)),
        ("git commit allow", bash("git add -A && git commit -q -m x"), good_env, ("allow", None)),
        ("security deny", bash('security find-generic-password -s "Claude Code-credentials"'), good_env, ("deny", None)),
        ("launchctl 在管線中 deny", bash("echo x | launchctl load foo.plist"), good_env, ("deny", None)),
        ("open deny", bash("open https://example.com"), good_env, ("deny", None)),
        ("字面像但不是指令：opened_files 放行", bash("ls opened_files"), good_env, ("allow", None)),
        ("缺 HQ_QUEUE_RUNNER deny", bash("ls"), {k: v for k, v in good_env.items() if k != "HQ_QUEUE_RUNNER"}, ("deny", None)),
        ("副本根不存在 deny", bash("ls"), dict(good_env, HQ_RUNNER_SANDBOX_ROOT=root + "/nope"), ("deny", None)),
        ("副本根非 realpath deny", bash("ls"), dict(good_env, HQ_RUNNER_SANDBOX_ROOT=root + "/."), ("deny", None)),
        ("副本根含引號 deny", bash("ls"), dict(good_env, HQ_RUNNER_SANDBOX_ROOT=root + '"x'), ("deny", None)),
        ("空指令 deny", bash("   "), good_env, ("deny", None)),
    ]
    bad = 0
    for name, payload, env, (want, _) in cases:
        got, reason = decide(payload, env)
        ok = got == want
        bad += 0 if ok else 1
        print(f"  {'✅' if ok else '❌'} {name} → {got} {('（' + reason + '）') if reason and not ok else ''}")
    # 牙齒：把 HOST_CONTROL_RE 換成永不匹配 ⇒ security 案變 allow
    global HOST_CONTROL_RE
    saved = HOST_CONTROL_RE; HOST_CONTROL_RE = re.compile(r"(?!x)x")
    tooth = decide(bash("security dump-keychain"), good_env)[0] == "allow"
    HOST_CONTROL_RE = saved
    print(f"  {'✅' if tooth else '❌'} 牙齒：拿掉字面黑名單 ⇒ security 變 allow（測試會紅）")
    os.rmdir(root); os.rmdir(tmp)
    print(f"runner_sandbox_hook self-test：{len(cases) - bad}/{len(cases)} 判定案，牙齒{'有牙' if tooth else '沒牙'}")
    return 0 if (bad == 0 and tooth) else 1


if __name__ == "__main__":
    sys.exit(_self_test() if "--self-test" in sys.argv[1:] else main())
