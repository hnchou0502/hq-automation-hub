#!/usr/bin/env python3
"""產生／更新 frozen-manifest.tsv。

⚠️ 這支是**給人用的工具**，不在 runner 的白名單裡——它會寫清單，而清單是信任根。
每次跑完，人必須自己看過 diff 再 commit（凍結的意義是「人審過的內容」，
自動重算雜湊而不看內容＝把凍結變成橡皮圖章）。

用法：
    python3 queue/build_manifest.py                       # 寫現役 frozen-manifest.tsv（＝換信任根，之後要重釘）
    python3 queue/build_manifest.py --out <草稿路徑>       # 只產草稿（相對路徑以本檔所在目錄為基準）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from frozen import WORKSPACE, sha256_file  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))

# id, kind, project, relpath(+固定參數), interpreter, purpose
ROWS = [
    # ── harness 自身 ──
    ("harness-guard-selftest", "script", "claude-harness",
     "dot-claude/hooks/guard.py --self-test", "python3", "guard 規則自測（唯讀）"),
    ("harness-doctor", "script", "claude-harness",
     "doctor.sh", "bash", "裝機體檢（唯讀）"),
    ("harness-penetration", "script", "claude-harness",
     "tests/penetration_test.py", "python3", "跨平台穿透測試（唯讀）"),
    # ── hq 執行層自身 ──
    ("hq-queue-selftest", "script", "hq",
     "queue/queue_gate.py --self-test", "python3", "佇列判定器自測"),
    ("hq-queue-verify", "script", "hq",
     "queue/queue_gate.py verify", "python3", "稽核 ready/ 是否有未授權卡"),
    ("hq-approval-selftest", "script", "hq",
     "targets/check_approval.py --self-test", "python3", "targets 核可閘自測"),
    # A3-001 跨機租約：runner 只在「存在且凍結相符」時使用；正本＝claude-harness/tools/lease.py，
    # 安裝副本由用戶 cp 到這裡（AI 寫不進：settings deny＋guard R18）。列在這裡＝內容經人審。
    ("hq-lease", "script", "hq",
     "queue/" + "lease.py", "python3", "跨機租約（A3-001；GitHub ref 原子仲裁，D8 例外）"),
    # ── 各專案測試（command＝固定 argv，無腳本內容可凍） ──
    ("stock-bot-pytest", "command", "stock-bot",
     ".venv/bin/python -m pytest tests/ -q", "-", "全套測試（約 5 分 43 秒，A3 budget 要留）"),
    ("trading-bot-pytest", "command", "trading-bot",
     ".venv/bin/python -m pytest tests/ -q", "-", "全套測試（約 1.4 秒）"),
    ("trading-bot-datahealth", "script", "trading-bot",
     "scripts/check_data_health.py", ".venv/bin/python", "資料健康檢查（唯讀本機資料）"),
    ("aafg-unit", "script", "ai-accounting-for-general",
     "apps-script-client/tests/unit.test.js", "node", "GAS 客戶端 39 條純函式測試"),
    ("gre-cache-version", "command", "gre-flashcards",
     "grep -n CACHE sw.js", "-", "PWA 快取版本（唯讀）"),
    # ── A2-002（2026-09-12）：補齊各專案的驗證入口 ──
    # 每條都「人看過內容」再入列（卡 A2-002 步驟 2 記了檔名＋sha 前 8 碼），且逐條實跑過
    # `frozen.py run` 一次 exit 0（步驟 3）。紅的、只會在沙盒紅的、會寫資料檔／抓外部的一律不列。
    ("harness-scan-encoding", "script", "claude-harness",
     "tests/scan_encoding.py --self-test", "python3", "跨機編碼掃描器自身回歸 31 案（唯讀）"),
    ("harness-render-check", "script", "claude-harness",
     "tests/render_check.sh", "bash", "bootstrap 的 settings 跨平台代換（只寫 mktemp）"),
    ("hq-dashboard-tests", "script", "hq",
     "dashboard/test_scan.py", "python3", "儀表板全套回歸（⚠️ 會重產 dashboard 的 gitignored 產物）"),
    ("hq-event-hook-selftest", "script", "hq",
     "dashboard/event_hook.py --self-test", "python3", "session 事件掛鉤自測（全 tempfile）"),
    ("stock-bot-lint-lookahead", "script", "stock-bot",
     "scripts/lint_lookahead.py", ".venv/bin/python", "前視偏差靜態 lint（唯讀；findings>0 即非零）"),
    ("ai-accounting-recon-selftest", "script", "ai-accounting",
     ".claude/skills/ledger-recon/scripts/recon.py --self-test", "python3", "對帳器 fixture 自測 10 案"),
    ("ai-accounting-recon-naive", "script", "ai-accounting",
     ".claude/skills/ledger-recon/scripts/recon.py --self-test --naive", "python3", "對照組：舊邏輯必須誤報 4 組"),
    ("gre-deck-syntax", "command", "gre-flashcards",
     "node --check deck.js", "-", "單字卡資料檔語法檢查（唯讀）"),
    ("pf-shortlist", "script", "personal-finance",
     "pipeline/tests/test_shortlist.py", ".venv/bin/python", "選題單機械排除測試（純記憶體）"),
    ("pf-free-only", "script", "personal-finance",
     "pipeline/tests/test_free_only.py", ".venv/bin/python", "free-only 旗標下秘密零讀取（密封 spy）"),
    ("pf-verifiability", "script", "personal-finance",
     "pipeline/tests/test_verifiability.py", ".venv/bin/python", "V-score 測試（Popen 全 mock，不連外）"),
    ("pf-ig-gate", "script", "personal-finance",
     "automation/ig/tests/test_gate.py", ".venv/bin/python", "IG 發佈安全閘負向矩陣（密封 temp git，不打 API）"),
    ("pf-ig-bundle", "script", "personal-finance",
     "automation/ig/tests/test_bundle.py", ".venv/bin/python", "IG 信任鏈負向矩陣（urlopen 全 mock）"),
    ("pf-ig-insights", "script", "personal-finance",
     "automation/ig/tests/test_insights.py", ".venv/bin/python", "insights 抓取負向測試＋token 消毒"),
]


# 刻意不列（A2-002 步驟 3 的判定；要加回來請先解決括號裡的理由）：
#   claude-harness/tools/review_records_scan.py  統計報表不是回歸測試，唯一的非零路徑是「掃不到記錄」——
#                                                沙盒副本讀不到工作區 ⇒ 必紅，列進去只會誤導卡片 session
#   hq/queue/frozen.py --self-test               本閘自身。runner 每輪已用釘選的信任根基準驗過它的 bytes 再執行；
#                                                再列一次＝雙來源，且換版時（A11-001）清單與檔案的換正順序會互相卡住
#   slam-car ros2_ws/.../test_protocol.py        pytest 風格的裸函式，本機 python3 無 pytest 也無 .venv（2026-09-12 實查）
#   japan-gradschool／ai-video                   無任何機器可驗的入口（純文件）
#   personal-finance test_deploy.py／fetch_*     部署鏈、抓外部；aafg deploy.sh／clasp；trading-bot runner／watchdog／
#                                                shadow_publish／backup／deploy；stock-bot gen_golden／backfill／
#                                                refresh_universe／daily_report／deploy（寫資料檔、抓行情）
#   hq scan.py／serve.py／install_event_hooks    產檔、起服務、改設定
#   gre build2025.py                             會覆寫正式 deck.js


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    dest_arg = None
    if "--out" in argv:                      # 產草稿用：不覆蓋現役清單（現役 tsv 是 runner 的信任根，
        i = argv.index("--out")              # 換掉就得重釘；草稿讓人先 verify、再由 install 腳本換正）
        if i + 1 >= len(argv):
            print("用法：build_manifest.py [--out <path>]", file=sys.stderr)
            return 1
        dest_arg = argv[i + 1]
    out = ["# frozen-manifest.tsv — A2 腳本內容凍結清單",
           "# 出處＝claude-harness/docs/a2-permission-package-2026-08-22.md",
           "# ⚠️ 改這份檔＝改信任根。新增/更新條目必須「人看過腳本內容」再跑 build_manifest.py。",
           "# 欄位：id\tkind\tproject\trelpath(+固定參數)\tsha256\tinterpreter\tpurpose",
           "#" + "-" * 100]
    missing = []
    for eid, kind, project, relpath, interp, purpose in ROWS:
        if kind == "script":
            script_rel = relpath.split()[0]
            path = os.path.join(WORKSPACE, project, script_rel)
            if not os.path.isfile(path):
                missing.append("%s -> %s" % (eid, path))
                continue
            digest = sha256_file(path)
        else:
            digest = "-"
            if not os.path.isdir(os.path.join(WORKSPACE, project)):
                missing.append("%s -> project %s" % (eid, project))
                continue
        out.append("\t".join([eid, kind, project, relpath, digest, interp, purpose]))
    dest = os.path.join(HERE, dest_arg) if dest_arg else os.path.join(HERE, "frozen-manifest.tsv")
    with open(dest, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    print("寫入 %s（%d 條）" % (dest, len(out) - 5))
    if missing:
        print("\n⚠️ 略過（目標不存在）：")
        for m in missing:
            print("   -", m)
    return 0


if __name__ == "__main__":
    sys.exit(main())
