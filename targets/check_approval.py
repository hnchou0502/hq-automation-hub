#!/usr/bin/env python3
"""hq/targets 核可閘：唯一權威的 APPROVAL 判定器（fail-closed）。

起因：2026-08-15 Codex flow A 首輪 R1-F2（high）——原本宣稱可用
`grep -c 'APPROVAL: approved'` 判定，但每份 pending 檔的**說明文字裡**就寫著
`APPROVAL: approved (YYYY-MM-DD)`，實跑十份 pending 檔全部回傳 ≥1
＝**未核可的目標會被判成已核可（fail-open）**。

修法：判定只認**第 3 行的完整匹配**，不做全檔搜尋；其餘任何位置出現
approved 字樣一律不影響判定。任何解析不出來的情況（缺欄、行號不對、
格式錯、重複欄位）一律回 pending，**絕不 fail-open**。

2026-08-15 第 2 輪 gate R2-F5 再補三個洞：①重複欄位偵測原本只認行首零縮排，
Markdown 合法縮排/引言前綴可繞過 ②日期只驗字形，`2026-99-99` 會過 ③未來日期會過。

**能力邊界（誠實條款）**：本判定器只驗**語法**，**不能證明核可者身分**——
它證明的是「第 3 行寫了合法的已核可標記」，不是「用戶真的看過並同意」。
而且它與被判定物在同一個 repo、同一個寫入權限下，**改判定器本身可以繞過它**
（codex-collab §10c：凡依賴 Claude 有寫入權之狀態的自我約束皆可被繞過）。
定位＝防「無心誤放行」，不防惡意。

**機械核可（A10-001，2026-09-12）**：新增第三種戳記 `auto`——`type: maintain` 且通過
機械政策 v1 的卡，由 runner（純 Python，不經終端機）蓋上。語法與人工核可一樣只認第 3 行
完整匹配，日期真偽與未來日期檢查完全共用。**預設仍不可消費**：`consumable()` 只有在
呼叫端明確帶 `allow_auto=True` 時才認 auto（唯一該帶的是 `hq/queue/queue_gate.py`；
本檔的 CLI 與儀表板一律不認——紅隊 R-9：一個新狀態外溢到所有消費端就是新的 fail-open 面）。

用法：
    python3 check_approval.py                 # 檢查本目錄所有 *.md
    python3 check_approval.py --self-test     # fail-closed 案（含三輪 gate 與 A10 auto 的回歸案）
退出碼：0＝全部可消費(approved)  2＝有檔案未核可  1＝內部錯誤
"""
import datetime
import os
import re
import sys

# 唯一合法語法：檔案第 3 行，完整匹配（前後不得有其他字元）
LINE_NO = 3
PENDING_RE = re.compile(r"^<!-- APPROVAL: pending -->$")
APPROVED_RE = re.compile(r"^<!-- APPROVAL: approved \((\d{4}-\d{2}-\d{2})\) -->$")
# A10-001 機械核可：`<!-- APPROVAL: auto (YYYY-MM-DD; policy=v1) -->`。
# policy 版本是**白名單**不是萬用字元——日後把政策放寬成 v2 時，舊 runner 讀到 v2 會判 malformed
# 而不是默默照舊消費（版本是給人看的稽核欄位，也是給機器的相容閘）。
AUTO_RE = re.compile(r"^<!-- APPROVAL: auto \((\d{4}-\d{2}-\d{2}); policy=([a-z0-9.]+)\) -->$")
KNOWN_POLICIES = frozenset({"v1"})
# 偵測「其他位置也出現可被誤解析的欄位」——出現即視為格式污染。
# gate R2-F5：原版只認行首零縮排 → 補上縮排與 > - * + 前綴。
# gate R3-F3：列舉式前綴仍會漏（有序清單 `1. `、表格 `| `）→ **改為不列舉**：
#   只要一行裡出現 `<!-- APPROVAL:` 就算一個欄位，不管前面是什麼。
#   白名單式列舉在這裡必輸——合法的 Markdown 前綴組合是開放集合，只有黑名單無關的
#   「出現即計數」才封得住。
ANYWHERE_RE = re.compile(r"<!-- APPROVAL:")


def _valid_date(s, today=None):
    """真實日期驗證（gate R2-F5：原版只驗字形，2026-99-99 會過）。
    回傳 (ok, detail)。未來日期一律拒絕——核可不可能發生在未來。"""
    try:
        d = datetime.date.fromisoformat(s)
    except ValueError:
        return False, f"不是合法日期：{s}"
    today = today or datetime.date.today()
    if d > today:
        return False, f"核可日期在未來：{s} > {today.isoformat()}"
    return True, s


def classify(text, today=None):
    """回傳 (status, detail)。status ∈ {approved, auto, pending, malformed, missing, duplicate}。
    只有 approved（與明確允許時的 auto）可被消費；其餘一律不可消費（fail-closed）。"""
    lines = text.split("\n")
    if len(lines) < LINE_NO:
        return "missing", f"檔案不足 {LINE_NO} 行"
    if len(ANYWHERE_RE.findall(text)) > 1:
        return "duplicate", "檔內有多於一個 APPROVAL 欄位＝格式污染（含縮排/引言內的）"
    line = lines[LINE_NO - 1].strip()
    if PENDING_RE.match(line):
        return "pending", "待用戶核可"
    m = APPROVED_RE.match(line)
    if m:
        ok, detail = _valid_date(m.group(1), today)
        return ("approved", detail) if ok else ("malformed", detail)
    m = AUTO_RE.match(line)
    if m:
        ok, detail = _valid_date(m.group(1), today)
        if not ok:
            return "malformed", detail
        if m.group(2) not in KNOWN_POLICIES:
            return "malformed", (f"機械核可政策版本不認得：{m.group(2)}"
                                 f"（本判定器認得 {sorted(KNOWN_POLICIES)}）")
        return "auto", f"{detail}（機械核可，policy={m.group(2)}）"
    if line.startswith("<!-- APPROVAL:"):
        return "malformed", f"第 {LINE_NO} 行格式不合法：{line!r}"
    return "missing", f"第 {LINE_NO} 行不是 APPROVAL 欄位：{line!r}"


def consumable(status, *, allow_auto=False):
    """A4 與任何自主流程唯一該問的問題。除 approved 外一律 False。

    `allow_auto=True` 才額外認 `auto`——**關鍵字專用、預設關**（紅隊 R-9）：新狀態如果
    無條件對所有消費端生效，等於一次放寬了每一條路徑（本檔 CLI、儀表板、任何日後的讀者）。
    唯一該帶它的是 `hq/queue/queue_gate.py` 的消費判定，因為機械核可的授權紀錄
    （帳本 entry、政策版本、gate 雜湊）只有它驗得到。"""
    if status == "approved":
        return True
    return bool(allow_auto) and status == "auto"


def scan(dirpath):
    rows = []
    for fn in sorted(f for f in os.listdir(dirpath) if f.endswith(".md")):
        with open(os.path.join(dirpath, fn), encoding="utf-8") as fh:
            status, detail = classify(fh.read())
        rows.append((fn, status, detail))
    return rows


def self_test():
    """每種情況都必須 fail-closed。含 R1-F2 的原始反例作為回歸案。

    每案有**兩個**可消費期望值：預設（`consumable(status)`）與機械核可路徑
    （`consumable(status, allow_auto=True)`）。分兩欄的理由＝A10 加的 auto 狀態只該對
    queue_gate 一條路徑生效，「預設仍拒」必須是被測到的性質，不是註解裡的承諾。"""
    hdr = "# t\n\n"
    cases = [
        ("pending", hdr + "<!-- APPROVAL: pending -->\n", "pending", False, False),
        ("approved", hdr + "<!-- APPROVAL: approved (2026-08-15) -->\n", "approved", True, True),
        ("missing", hdr + "> 沒有欄位\n", "missing", False, False),
        ("malformed", hdr + "<!-- APPROVAL: approved -->\n", "malformed", False, False),
        ("duplicate", hdr + "<!-- APPROVAL: pending -->\n<!-- APPROVAL: approved (2026-08-16) -->\n",
         "duplicate", False, False),
        # ← R1-F2 的原始反例：正文提到 approved 樣板，判定不得被污染
        ("f2-regression",
         hdr + "<!-- APPROVAL: pending -->\n> 核可後改為 APPROVAL: approved (YYYY-MM-DD)\n",
         "pending", False, False),
        # 行號錨定：欄位跑到第 4 行就不算數
        ("wrong-line", "# t\n\n> x\n<!-- APPROVAL: approved (2026-08-16) -->\n", "missing", False, False),
        # ↓ gate R2-F5 的三個反例（原版全部 fail-open）
        ("indented-duplicate",
         hdr + "<!-- APPROVAL: approved (2026-08-15) -->\n  <!-- APPROVAL: pending -->\n",
         "duplicate", False, False),
        ("quoted-duplicate",
         hdr + "<!-- APPROVAL: approved (2026-08-15) -->\n> <!-- APPROVAL: pending -->\n",
         "duplicate", False, False),
        ("invalid-date", hdr + "<!-- APPROVAL: approved (2026-99-99) -->\n", "malformed", False, False),
        ("future-date", hdr + "<!-- APPROVAL: approved (2099-01-01) -->\n", "malformed", False, False),
        # ↓ gate R3-F3 的兩個反例（R2 的列舉式前綴 regex 全部 fail-open）
        ("ordered-list-duplicate",
         hdr + "<!-- APPROVAL: approved (2026-08-15) -->\n1. <!-- APPROVAL: pending -->\n",
         "duplicate", False, False),
        ("table-cell-duplicate",
         hdr + "<!-- APPROVAL: approved (2026-08-15) -->\n| x | <!-- APPROVAL: pending --> |\n",
         "duplicate", False, False),
        # ↓ A10-001 機械核可（auto）：語法、日期、政策版本、與人工戳記並存
        ("auto-ok", hdr + "<!-- APPROVAL: auto (2026-08-15; policy=v1) -->\n", "auto", False, True),
        ("auto-invalid-date", hdr + "<!-- APPROVAL: auto (2026-99-99; policy=v1) -->\n",
         "malformed", False, False),
        ("auto-future-date", hdr + "<!-- APPROVAL: auto (2099-01-01; policy=v1) -->\n",
         "malformed", False, False),
        ("auto-missing-policy", hdr + "<!-- APPROVAL: auto (2026-08-15) -->\n",
         "malformed", False, False),
        ("auto-unknown-policy", hdr + "<!-- APPROVAL: auto (2026-08-15; policy=v9) -->\n",
         "malformed", False, False),
        ("auto-empty-policy", hdr + "<!-- APPROVAL: auto (2026-08-15; policy=) -->\n",
         "malformed", False, False),
        ("auto-trailing-junk", hdr + "<!-- APPROVAL: auto (2026-08-15; policy=v1) --> x\n",
         "malformed", False, False),
        ("auto-plus-approved-is-duplicate",
         hdr + "<!-- APPROVAL: auto (2026-08-15; policy=v1) -->\n"
               "<!-- APPROVAL: approved (2026-08-15) -->\n", "duplicate", False, False),
        ("approved-plus-auto-is-duplicate",
         hdr + "<!-- APPROVAL: approved (2026-08-15) -->\n"
               "<!-- APPROVAL: auto (2026-08-15; policy=v1) -->\n", "duplicate", False, False),
    ]
    failed = 0
    for name, text, want_status, want_plain, want_auto in cases:
        got, detail = classify(text, today=datetime.date(2026, 8, 15))
        plain, auto = consumable(got), consumable(got, allow_auto=True)
        ok = (got == want_status) and (plain == want_plain) and (auto == want_auto)
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: got={got} consumable={plain} "
              f"allow_auto={auto} (want {want_status}/{want_plain}/{want_auto}) {detail}")
        if not ok:
            failed += 1
    print(f"\n{len(cases) - failed}/{len(cases)} passed")
    return 0 if failed == 0 else 1


def main(argv):
    if "--self-test" in argv:
        return self_test()
    here = os.path.dirname(os.path.abspath(__file__))
    rows = scan(here)
    blocked = [r for r in rows if not consumable(r[1])]
    for fn, status, detail in rows:
        mark = "✅ 可消費" if consumable(status) else "⛔ 不可消費"
        print(f"{mark}  {fn:34} {status:10} {detail}")
    print(f"\n可消費 {len(rows) - len(blocked)}/{len(rows)}；"
          f"其餘一律 fail-closed（A4 讀到非 approved 必須拒絕消費該檔）")
    return 2 if blocked else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
