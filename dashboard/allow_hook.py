#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HQ 一鍵全允：PreToolUse 掛鉤（放行「本來會跳出來問你」的一般權限詢問）。
（2026-09-05 起順手寫 session 動態事件給儀表板，見 event_hook.py；不影響判定）

怎麼運作
    HQ 儀表板把「開到什麼時候」寫進 ~/.claude/hq-allow-state.json；
    這支掛鉤每次工具呼叫時讀它，還在有效期內就回 allow，否則什麼都不輸出（棄權）。

為什麼蓋不掉 guard（實際查過 CLI 本體，不是猜的）
    Claude Code 2.1.177 合併多個 PreToolUse 掛鉤的規則是：
        deny  → 無條件覆蓋
        ask   → 只要沒人 deny 就覆蓋
        allow → 只在「還沒有任何掛鉤表態」時才生效
    guard.py 對紅線回 deny／對要核可的回 ask，兩者都排在 allow 前面，
    所以本掛鉤永遠不可能把 guard 擋下來的東西放行——跟掛載順序也無關。
    本掛鉤只吃得到 guard 沒意見、但 Claude Code 原本會問你的那些一般詢問。

過期就自動關：儀表板一律寫入一個到期時間，忘了關也會自己失效。

runner 卡片 session 一律棄權（A11-001 紅隊 R-7，2026-09-10）
    自主 runner 起的沙盒 session 帶 HQ_QUEUE_RUNNER=1。這種 session 的放行來源只能是 runner 自己釘選的
    沙盒 hook；一鍵全允是給「人在線」的互動 session 用的，窗口開著時剛好有卡在跑，不該把卡片 session 一起放行。
    runner 開跑前也會查窗口（開著＝不 spawn），這裡是第二道：窗口在卡跑到一半才開也放不到。
    自測：python3 allow_hook.py --self-test
"""
import json
import os
import sys
import time

STATE = os.path.join(os.path.expanduser("~"), ".claude", "hq-allow-state.json")


def _log_event(raw: str) -> None:
    """順手把這次工具呼叫記成儀表板的 session 動態（v1.5，見 event_hook.py）。
    本掛鉤本來就每次工具呼叫都會跑，不必在 settings.json 再掛一條。
    任何失敗都吞掉——記錄是附帶的，不可以連累 allow 判定。"""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import event_hook                 # noqa: PLC0415  同目錄
        event_hook.log_event(json.loads(raw or "{}"))
    except Exception:
        pass


def decide(state, env, now=None):
    """純函式：回 allow 的剩餘秒數，或 None＝棄權。
    runner 卡片 session（env HQ_QUEUE_RUNNER=1）一律 None——不看窗口。"""
    if (env or {}).get("HQ_QUEUE_RUNNER") == "1":
        return None
    if not isinstance(state, dict):
        return None
    until = state.get("until")
    now = time.time() if now is None else now
    if not isinstance(until, (int, float)) or isinstance(until, bool) or now >= until:
        return None
    return int(until - now)


def main() -> int:
    raw = ""
    try:                                  # 讀掉 stdin，避免上游拿到 broken pipe
        raw = sys.stdin.read()
    except Exception:
        pass
    _log_event(raw)
    try:
        with open(STATE, "r", encoding="utf-8") as fh:
            st = json.load(fh)
    except Exception:
        return 0                          # 沒檔案／壞檔＝當作沒開，棄權
    left = decide(st, os.environ)
    if left is None:
        return 0                          # 沒開、已過期、或 runner 卡片 session＝棄權
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "allow",
        "permissionDecisionReason": f"HQ 一鍵全允開啟中（還有 {left // 60} 分 {left % 60} 秒）",
    }}, ensure_ascii=False))
    return 0


def _self_test() -> int:
    now = 1_000_000.0
    open_state = {"until": now + 600}
    cases = [
        ("窗口開著＋互動 session ⇒ allow", decide(open_state, {}, now), 600),
        ("窗口開著＋runner 卡片 session ⇒ 棄權", decide(open_state, {"HQ_QUEUE_RUNNER": "1"}, now), None),
        ("HQ_QUEUE_RUNNER 不是 1 ⇒ 照常", decide(open_state, {"HQ_QUEUE_RUNNER": "0"}, now), 600),
        ("窗口過期 ⇒ 棄權", decide({"until": now - 1}, {}, now), None),
        ("until 不是數字 ⇒ 棄權", decide({"until": "soon"}, {}, now), None),
        ("until 是布林 ⇒ 棄權", decide({"until": True}, {}, now), None),
        ("state 不是物件 ⇒ 棄權", decide(["x"], {}, now), None),
    ]
    bad = 0
    for name, got, want in cases:
        ok = got == want
        bad += 0 if ok else 1
        print(f"  {'✅' if ok else '❌'} {name} → {got}")
    # 牙齒：拿掉 runner 棄權那一行 ⇒ runner 案變 allow（測試會紅）
    import re as _re
    src = open(os.path.abspath(__file__), encoding="utf-8").read()
    mutated = _re.sub(r'    if \(env or \{\}\)\.get\("HQ_QUEUE_RUNNER"\) == "1":\n        return None\n', "", src, count=1)
    ns = {}
    exec(compile(mutated, "<mutant>", "exec"), ns)      # noqa: S102 — 自測專用，執行的是本檔自己
    tooth = ns["decide"](open_state, {"HQ_QUEUE_RUNNER": "1"}, now) == 600 and mutated != src
    bad += 0 if tooth else 1
    print(f"  {'✅' if tooth else '❌'} 牙齒：拿掉 runner 棄權 ⇒ runner 案變 allow")
    print(f"allow_hook self-test：{'全綠' if bad == 0 else str(bad) + ' 案失敗'}")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(_self_test() if "--self-test" in sys.argv[1:] else main())
