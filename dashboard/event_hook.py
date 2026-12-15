#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HQ session 動態掛鉤：把 Claude Code 的 hook 事件寫成一行 jsonl，給儀表板做「即時」。

（UI 改版規格 v1.5：hook 寫事件檔 → HQ 面板 session feed＋正在編輯即時閃黃）

它記什麼（**只記形狀，不記內容**——這個檔會被儀表板讀、儀表板在區網看得到）：
    ts        事件時間（epoch 秒）
    ev        hook 事件名：PreToolUse / Notification / Stop / SessionStart / UserPromptSubmit …
    sid       session_id（去重與分組用）
    cwd       工作目錄（儀表板用它歸戶到專案）
    tool      PreToolUse 才有：工具名（Bash／Edit／Read…），**不記 tool_input**
    ntype     Notification 才有：permission_prompt／idle_prompt／…（＝「在等你」的依據）
    msg       Notification 才有：通知文字前 160 字（那是 Claude Code 自己的提示句，不是對話內容）
    src       SessionStart 才有：startup／resume／clear／compact
⛔ 絕不記 tool_input、prompt、transcript 內容。

它怎麼掛：
    PreToolUse  → 已由 allow_hook.py 順手呼叫（那個掛鉤本來就每次工具呼叫都會跑，不必再加一條）
    Notification／Stop／SessionStart／UserPromptSubmit
                → 要在 ~/.claude/settings.json 各加一條指到本檔（🔴 檔，由用戶親手貼；
                  條文在 docs/一鍵全允_安裝說明.md 第七節）。沒貼也沒關係——
                  只有 PreToolUse 時儀表板照樣看得到「哪個專案有 session 在動」，
                  只是看不到「正在等你按允許」這一種狀態。

安全邊界：
    - 永遠 exit 0、永遠不印任何東西到 stdout（印了會被 Claude Code 當成 hook 決定）。
    - 任何例外一律吞掉：這支掛鉤掛在每一次工具呼叫前面，它壞掉不可以連累工作。
    - 檔案 ~/.claude/hq-events.jsonl 超過 ROTATE_BYTES 就 os.replace 成 .old（原子），
      不會無限長大；.old 只留一份。

自測：python3 event_hook.py --self-test
"""
import json
import os
import sys
import time

EVENTS = os.path.join(os.path.expanduser("~"), ".claude", "hq-events.jsonl")
ROTATE_BYTES = 2 * 1024 * 1024
MSG_CAP = 160
KEEP_EVENTS = ("PreToolUse", "PostToolUse", "Notification", "Stop", "SubagentStop",
               "SessionStart", "SessionEnd", "UserPromptSubmit", "PreCompact")


def shape(payload: dict) -> dict:
    """從 hook 的 stdin JSON 只挑出「形狀」欄位。多餘的一律丟掉。"""
    ev = str(payload.get("hook_event_name") or "")
    row = {"ts": round(time.time(), 1), "ev": ev,
           "sid": str(payload.get("session_id") or "")[:64],
           "cwd": str(payload.get("cwd") or "")[:300]}
    if ev in ("PreToolUse", "PostToolUse"):
        row["tool"] = str(payload.get("tool_name") or "")[:40]
    elif ev == "Notification":
        row["ntype"] = str(payload.get("notification_type") or "")[:40]
        row["msg"] = str(payload.get("message") or "")[:MSG_CAP]
    elif ev == "SessionStart":
        row["src"] = str(payload.get("source") or "")[:20]
    return row


def log_event(payload: dict, path: str = EVENTS) -> bool:
    """寫一行；成功回 True。**永不拋例外**。"""
    try:
        if not isinstance(payload, dict):
            return False
        row = shape(payload)
        if row["ev"] not in KEEP_EVENTS or not row["sid"]:
            return False
        line = json.dumps(row, ensure_ascii=False) + "\n"
        try:
            if os.path.getsize(path) > ROTATE_BYTES:
                os.replace(path, path + ".old")       # 原子換名；其他寫入者手上的 fd 照寫到舊檔，無害
        except OSError:
            pass
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:  # O_APPEND：小於 PIPE_BUF 的單次寫入是原子的
            fh.write(line)
        return True
    except Exception:
        return False


def read_stdin_payload() -> dict:
    try:
        raw = sys.stdin.read()
    except Exception:
        return {}
    try:
        obj = json.loads(raw or "{}")
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def main() -> int:
    if "--self-test" in sys.argv[1:]:
        return self_test()
    log_event(read_stdin_payload())
    return 0                                  # 永遠 0、永遠不印


# ── 自測 ────────────────────────────────────────────────────────────────────
def self_test() -> int:
    import tempfile
    ok = True

    def check(cond, name):
        nonlocal ok
        print(("  ✅ " if cond else "  ❌ ") + name)
        ok = ok and cond

    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "ev.jsonl")
        # 1) PreToolUse 只留 tool 名，不留 tool_input（夾具放一個絕不可外洩的假字串）
        check(log_event({"hook_event_name": "PreToolUse", "session_id": "s1", "cwd": "/x",
                         "tool_name": "Bash",
                         "tool_input": {"command": "echo LEAK_CANARY_7f3a"}}, p),
              "PreToolUse 寫入")
        body = open(p, encoding="utf-8").read()
        row = json.loads(body.splitlines()[-1])
        check(row["tool"] == "Bash" and "tool_input" not in row and "LEAK_CANARY" not in body,
              "不記 tool_input（內容零外洩）")
        # 2) Notification 留 ntype 與截斷後的 msg
        log_event({"hook_event_name": "Notification", "session_id": "s1", "cwd": "/x",
                   "notification_type": "permission_prompt", "message": "m" * 500}, p)
        row = json.loads(open(p, encoding="utf-8").read().splitlines()[-1])
        check(row["ntype"] == "permission_prompt" and len(row["msg"]) == MSG_CAP, "Notification 形狀＋截斷")
        # 3) UserPromptSubmit 不記 prompt
        log_event({"hook_event_name": "UserPromptSubmit", "session_id": "s1", "cwd": "/x",
                   "prompt": "PROMPT_CANARY_9c1e"}, p)
        check("PROMPT_CANARY" not in open(p, encoding="utf-8").read(), "不記 prompt 內容")
        # 4) 沒有 session_id／未知事件／非 dict → 不寫、不炸
        n0 = len(open(p, encoding="utf-8").read().splitlines())
        check(log_event({"hook_event_name": "PreToolUse", "cwd": "/x"}, p) is False, "缺 sid 不寫")
        check(log_event({"hook_event_name": "Weird", "session_id": "s"}, p) is False, "未知事件不寫")
        check(log_event("garbage", p) is False, "非 dict 不炸")
        check(len(open(p, encoding="utf-8").read().splitlines()) == n0, "上面三種都沒寫入")
        # 5) 輪替：超過上限就換名成 .old，主檔重新開始
        with open(p, "ab") as fh:
            fh.write(b"x" * (ROTATE_BYTES + 1))
        log_event({"hook_event_name": "Stop", "session_id": "s1", "cwd": "/x"}, p)
        check(os.path.exists(p + ".old") and os.path.getsize(p) < 200, "超過 2MB 自動輪替")
        # 6) 寫不進去（目錄不存在且建不了）也回 False 不炸
        check(log_event({"hook_event_name": "Stop", "session_id": "s1"}, "/dev/null/nope/ev.jsonl") is False,
              "寫不進去回 False 不炸")
        # 7) stdin 壞 JSON → 空 dict
        import io
        old = sys.stdin
        try:
            sys.stdin = io.StringIO("{not json")
            check(read_stdin_payload() == {}, "壞 JSON stdin 回空")
        finally:
            sys.stdin = old
    print("event_hook self-test：" + ("全綠" if ok else "有紅"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
