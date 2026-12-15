#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 v1.5 session 動態的兩條掛鉤（Notification、Stop）加進 ~/.claude/settings.json。

⚠️ **由用戶親自執行**——settings.json 是 🔴 檔，AI 不得代跑。
   這支只是 docs/一鍵全允_安裝說明.md §七 那段條文的可執行形式，不是新的授權。

做的事（只加不減，不動任何既有掛鉤）：
  1. "Notification" 沒有就新增一組，指到 dashboard/event_hook.py
  2. "Stop" 既有那組保留，尾端多加一條 event_hook.py（沒有 Stop 就新增）
  已經有的就跳過（重跑無害）。先備份成 settings.json.bak-<時間>，寫檔前驗證 JSON 可解析。

用法：python3 install_event_hooks.py [settings.json 路徑]   （不給路徑＝live 的 ~/.claude/settings.json）
回滾：把 .bak 檔複製回去。
"""
import json
import os
import sys
import time

HOOK_CMD = 'python3 "$HOME/Claude Project/hq/dashboard/event_hook.py"'
TARGET = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.expanduser("~"), ".claude", "settings.json")


def has_hook(groups):
    return any(h.get("command") == HOOK_CMD for g in (groups or []) for h in (g.get("hooks") or []))


def main() -> int:
    raw = open(TARGET, encoding="utf-8").read()
    cfg = json.loads(raw)
    hooks = cfg.setdefault("hooks", {})
    changed = []
    if not has_hook(hooks.get("Notification")):
        hooks.setdefault("Notification", []).append({"hooks": [{"type": "command", "command": HOOK_CMD}]})
        changed.append("Notification：新增")
    if not has_hook(hooks.get("Stop")):
        stop = hooks.setdefault("Stop", [])
        if stop and isinstance(stop[0].get("hooks"), list):
            stop[0]["hooks"].append({"type": "command", "command": HOOK_CMD})
        else:
            stop.append({"hooks": [{"type": "command", "command": HOOK_CMD}]})
        changed.append("Stop：尾端加一條")
    if not changed:
        print("⏭  兩條掛鉤都已經在了，沒改任何東西")
        return 0
    out = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    json.loads(out)                                             # 解析失敗＝不寫檔
    bak = TARGET + ".bak-" + time.strftime("%Y%m%d-%H%M%S")
    with open(bak, "w", encoding="utf-8") as fh:
        fh.write(raw)
    tmp = TARGET + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(out)
    os.replace(tmp, TARGET)
    print("✅ 已寫入 %s（%s）\n   備份＝%s" % (TARGET, "；".join(changed), bak))
    print("   生效：不用重開 Claude Code（實測會在 session 中途重讀 settings.json）；"
          "儀表板總院面板「已觀測到的掛鉤」那行會在下一次通知／回合結束後變 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
