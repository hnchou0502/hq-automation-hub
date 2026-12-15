# -*- coding: utf-8 -*-
"""dashboard 回歸測試（Codex 流程 B）。跑法：python dashboard/test_scan.py

F1：commit 訊息帶 </script>/HTML/引號 → 內嵌 JSON 後不得逃出 script 區塊，且可無損還原。
F2：無 upstream 的 repo → has_upstream 必須是 False（UI 據此不宣稱「與 remote 一致」）。
R2-F1：parse_portfolio 對固定 fixture 與現行 PORTFOLIO.md 的解析＋main() 端到端產物。
"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scan  # noqa: E402

NASTY = "</script><img src=x onerror=alert(1)> \"q\" 'q' & <b>bold</b>"

PORTFOLIO_FIXTURE = """# 事業總覽 PORTFOLIO（最後更新：2026-01-02）

## 🎯 當期唯一重點（每次複盤重定）

🎯 **測試重點：只做 X，其餘不開工。**

## 🚦 燈號定義

- 🟢 照計劃走

## 總表

| 專案 | 燈號 | 一句現況 | 下一步 | 役期定位 | 來源 commit |
|------|:--:|----------|--------|----------|-------------|
| proj-a | 🔴 | **粗體現況**～附註 | ~~舊的~~新的下一步 | 主軸 | abc1234(01-01) |
| proj-b | ⏸️ | 凍結中 | 無 | 冷凍 | def5678(01-01) |

## 📅 節奏
"""


def _today_ts():
    """測試用的合法時間戳＝今天（R5-F1 後未來日期會被排除，不能再用 2999-01-01）。"""
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%dT12:00:00")

def test_parse_portfolio():
    p = scan.parse_portfolio(PORTFOLIO_FIXTURE)
    assert p["date"] == "2026-01-02", p
    assert p["focus"] == ["測試重點：只做 X，其餘不開工。"], p
    assert set(p["rows"]) == {"proj-a", "proj-b"}, p
    a = p["rows"]["proj-a"]
    assert a["light"] == "🔴" and a["role"] == "主軸" and a["source"] == "abc1234(01-01)", a
    assert a["status"] == "粗體現況～附註", a          # ** 要剝掉
    assert a["next"] == "舊的新的下一步", a            # ~~ 要剝掉

def test_parse_live_portfolio():
    """現行 PORTFOLIO.md 格式漂移的哨兵：graph.json 裡每個有 repo 的專案節點
    （hq 自己除外）都必須在總表解析得到一列，否則儀表板會靜默失去燈號。"""
    md = (scan.HQ_ROOT / "PORTFOLIO.md").read_text(encoding="utf-8", errors="replace")
    p = scan.parse_portfolio(md)
    assert p["date"], "PORTFOLIO 開頭必須有最後更新日期"
    graph = json.loads((scan.HERE / "graph.json").read_text(encoding="utf-8"))
    expect = {n["id"] for n in graph["nodes"] if n.get("repo") and n["id"] != "hq"}
    missing = expect - set(p["rows"])
    assert not missing, f"PORTFOLIO 總表解析不到這些專案（格式漂移？）：{sorted(missing)}"
    for name, row in p["rows"].items():
        assert row["light"], f"{name} 沒解析到燈號"

# pytest 相容層：本檔原設計是「當腳本跑」（main() 直接傳 repo 進去），
# 但 pytest 收集時看到 `repo` 參數會找不到 fixture 而報 error（3 passed, 1 error）。
# 補一個同名 fixture 讓兩種跑法都通；pytest 沒裝時整段略過，不影響腳本模式。
try:
    import pytest as _pytest

    @_pytest.fixture(name="repo")
    def _repo_fixture(tmp_path):
        r = tmp_path / "r"
        r.mkdir()
        def g(*a):
            subprocess.run(["git", "-C", str(r), *a], check=True,
                           capture_output=True, text=True, encoding="utf-8")
        g("init", "-q")
        g("-c", "user.email=t@t", "-c", "user.name=t",
          "commit", "--allow-empty", "-q", "-m", NASTY)
        return r
except ImportError:      # 沒裝 pytest＝只跑腳本模式，不需要 fixture
    pass


def test_status_error_not_clean(repo: Path):
    """R3-F1：git log 成功但 git status 失敗 → 必須標 status_error，不得默認 dirty=0。"""
    orig = scan.run_git
    def fake(r, *a):
        if a[:2] == ("status", "--porcelain"):
            return None          # 模擬 status 被鎖/失敗
        return orig(r, *a)
    scan.run_git = fake
    try:
        info = scan.scan_repo(repo)
    finally:
        scan.run_git = orig
    assert info["git_ok"], info
    assert info.get("status_error") is True, info
    assert "dirty" not in info, f"status 失敗不准給 dirty 值：{info}"

def test_parse_budget():
    """G2：預算欄解析。看不懂＝None（不判超標），凍結/停＝0，數字取第一個整數。"""
    f = scan._parse_budget
    assert f("8") == 8 and f("gate 8 次/週") == 8
    assert f("0（冷凍觀察）") == 0
    assert f("凍結") == 0 and f("GRE 前全停") == 0
    for blank in ("", "   ", None, "—", "未設"):
        assert f(blank) is None, blank
    assert f("待定") is None            # 看不懂就別亂猜成 0

def test_attribute_longest_prefix():
    """G1：cwd 歸戶取最長前綴；子目錄算該 repo；不在任何 repo 下＝None。"""
    idx = [(scan._norm_path(r"C:\ws\proj"), "proj"),
           (scan._norm_path(r"C:\ws\proj\sub"), "sub")]
    assert scan._attribute(r"C:\ws\proj", idx) == "proj"
    assert scan._attribute(r"C:\ws\proj\a\b", idx) == "proj"
    assert scan._attribute(r"C:\ws\proj\sub\x", idx) == "sub"   # 最長前綴優先
    assert scan._attribute(r"C:\Users\me", idx) is None         # 歸不到＝None，不硬塞
    assert scan._attribute(r"C:\ws\project-other", idx) is None # 前綴相似但非子目錄

def test_scan_gate_records(tmp_path):
    """G1②/G3：正常解析、目錄不存在、JSON 損壞三種情況都不得拋例外。"""
    empty = scan.scan_gate_records(tmp_path / "nope")
    assert empty["available"] is False and empty["total"] == 0

    d = tmp_path / ".codex-packets" / "records"
    d.mkdir(parents=True)
    (d / "a.json").write_text(json.dumps({"record": {
        "REVIEW_ID": "abcdef12-x", "FLOW": "A", "RISK_TIER": "high",
        "VERDICT": "APPROVE", "FINDINGS_COUNT": 0,
        "TIMESTAMP": _today_ts()}}), encoding="utf-8")
    (d / "b.json").write_text("{ this is not json", encoding="utf-8")   # 壞檔
    (d / "c.events.json").write_text("{}", encoding="utf-8")            # 應被排除
    # 流程 B F1（2026-08-11 實證會炸）：合法 JSON 但非物件／缺 record／record 非物件
    (d / "arr.json").write_text("[1,2,3]", encoding="utf-8")
    (d / "scalar.json").write_text('"just a string"', encoding="utf-8")
    (d / "num.json").write_text("42", encoding="utf-8")
    (d / "norec.json").write_text('{"output": {}}', encoding="utf-8")
    (d / "badrec.json").write_text('{"record": [1,2]}', encoding="utf-8")
    r = scan.scan_gate_records(tmp_path)
    assert r["available"] and r["total"] == 1, r      # 壞檔/events/非物件一律不算
    assert r["by_verdict"] == {"APPROVE": 1}, r
    assert r["recent"][0]["id"] == "abcdef12", r      # 取前 8 碼
    assert r["windows"]["7"] == 1, r                  # 今天的紀錄落在 7 天窗內

def test_incomplete_records_excluded(tmp_path):
    """流程 B R3-F1：不完整的 record 不得被當成一筆有效審查計進治理統計。

    只擋統計依賴的兩欄（TIMESTAMP 決定窗與排序、VERDICT 決定 by_verdict）；
    純顯示欄缺失要能退化，不得誤殺合法紀錄。
    """
    d = tmp_path / ".codex-packets" / "records"
    d.mkdir(parents=True)
    for name, body in [
        ("empty.json", {"record": {}}),
        ("nots.json", {"record": {"VERDICT": "APPROVE"}}),                    # 缺 TIMESTAMP
        ("nov.json", {"record": {"TIMESTAMP": _today_ts()}}),       # 缺 VERDICT
        ("badts.json", {"record": {"TIMESTAMP": "not-a-date", "VERDICT": "APPROVE"}}),
        # R4-F1：形狀對但不是真實日曆日——只驗正則會放行並灌爆近 7 天窗
        ("badmon.json", {"record": {"TIMESTAMP": "2026-13-01T00:00:00", "VERDICT": "APPROVE"}}),
        ("badday.json", {"record": {"TIMESTAMP": "2026-02-30T00:00:00", "VERDICT": "APPROVE"}}),
        ("all9.json", {"record": {"TIMESTAMP": "9999-99-99T00:00:00", "VERDICT": "APPROVE"}}),
        ("blankv.json", {"record": {"TIMESTAMP": _today_ts(), "VERDICT": "   "}}),
        ("numts.json", {"record": {"TIMESTAMP": 20260811, "VERDICT": "APPROVE"}}),
    ]:
        (d / name).write_text(json.dumps(body), encoding="utf-8")
    r = scan.scan_gate_records(tmp_path)
    assert r["total"] == 0, f"不完整 record 全都不該計入：{r}"
    assert r["by_verdict"] == {}, r

    # 只有兩個必要欄位、其餘全缺 → 仍應計入（顯示欄退化，不誤殺）
    (d / "minimal.json").write_text(json.dumps({"record": {
        "TIMESTAMP": _today_ts(), "VERDICT": "APPROVE"}}), encoding="utf-8")
    r = scan.scan_gate_records(tmp_path)
    assert r["total"] == 1 and r["by_verdict"] == {"APPROVE": 1}, r
    row = r["recent"][0]
    assert row["flow"] is None and row["risk"] is None and row["findings"] is None, row
    assert row["id"] == "minimal", row      # REVIEW_ID 缺 → 退化成檔名

def test_future_timestamps_excluded(tmp_path):
    """流程 B R5-F1：未來時戳不得計入「近 N 天」窗。

    窗的語義是「過去 N 天」；字串比較下未來日期大於任何 cutoff，會落進**每一個**窗，
    一筆時鐘偏差或壞資料就能灌爆週統計。
    """
    from datetime import datetime, timedelta
    d = tmp_path / ".codex-packets" / "records"
    d.mkdir(parents=True)
    future = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT12:00:00")
    (d / "future.json").write_text(json.dumps({"record": {
        "TIMESTAMP": future, "VERDICT": "APPROVE"}}), encoding="utf-8")
    (d / "far.json").write_text(json.dumps({"record": {
        "TIMESTAMP": "2999-01-01T00:00:00", "VERDICT": "APPROVE"}}), encoding="utf-8")
    r = scan.scan_gate_records(tmp_path)
    assert r["total"] == 0, f"未來日期一律不計入：{r}"
    assert r["windows"]["7"] == 0 and r["windows"]["30"] == 0, r

    # 今天與昨天要正常計入（確認沒有把邊界砍過頭）
    y = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%dT12:00:00")
    (d / "today.json").write_text(json.dumps({"record": {
        "TIMESTAMP": _today_ts(), "VERDICT": "APPROVE"}}), encoding="utf-8")
    (d / "yday.json").write_text(json.dumps({"record": {
        "TIMESTAMP": y, "VERDICT": "CHANGES_REQUIRED"}}), encoding="utf-8")
    r = scan.scan_gate_records(tmp_path)
    assert r["total"] == 2 and r["windows"]["7"] == 2, r

def test_gate_fields_are_type_safe(tmp_path):
    """流程 B R2-F1：`findings` 是顯示層唯一沒經 esc() 的欄位，故**資料層**必須限型別。

    分工說明（別把兩層職責搞混）：
      資料層＝型別安全（findings 只收 int）＋長度上限，**不負責消毒 HTML**；
      顯示層＝`esc()` 負責消毒，見 test_template_escapes_gate_fields。
    """
    d = tmp_path / ".codex-packets" / "records"
    d.mkdir(parents=True)
    XSS = "<img src=x onerror=alert(1)>"
    (d / "evil.json").write_text(json.dumps({"record": {
        "REVIEW_ID": XSS, "FLOW": XSS, "RISK_TIER": XSS,
        "VERDICT": XSS, "FINDINGS_COUNT": XSS,
        "TIMESTAMP": _today_ts()}}), encoding="utf-8")
    row = scan.scan_gate_records(tmp_path)["recent"][0]
    assert row["findings"] is None, f"字串型 FINDINGS_COUNT 必須被丟掉：{row}"
    for k in ("id", "flow", "risk", "verdict"):      # 長度上限有生效
        assert len(str(row[k])) <= 32, f"{k} 未套長度上限：{row}"
    # 布林是 int 的子型別——不可被當成筆數
    (d / "evil.json").write_text(json.dumps({"record": {
        "REVIEW_ID": "x", "VERDICT": "APPROVE", "FINDINGS_COUNT": True,
        "TIMESTAMP": _today_ts()}}), encoding="utf-8")
    assert scan.scan_gate_records(tmp_path)["recent"][0]["findings"] is None
    # 正常整數要留著
    (d / "evil.json").write_text(json.dumps({"record": {
        "REVIEW_ID": "x", "VERDICT": "APPROVE", "FINDINGS_COUNT": 3,
        "TIMESTAMP": _today_ts()}}), encoding="utf-8")
    assert scan.scan_gate_records(tmp_path)["recent"][0]["findings"] == 3

def test_template_escapes_gate_fields():
    """顯示層的實際防線：審查軌跡那行的每個插值都必須經過 esc()。

    直接驗 template.html 原始碼——這是 R2-F1 的根本修法（資料層只是縱深），
    漏掉任何一個欄位就等於把該欄位原樣送進 innerHTML。
    """
    tpl = (scan.HERE / "template_graph.html").read_text(encoding="utf-8")
    i = tpl.find("ga.recent.forEach")
    assert i > 0, "找不到審查軌跡的 render 區塊（template 結構變了？）"
    block = tpl[i:i + 700]
    for field in ("r.ts", "r.flow", "r.risk", "r.verdict", "r.findings"):
        assert f"esc(" in block, "區塊裡完全沒有 esc()"
        # 該欄位必須出現在某個 esc(...) 的引數位置內
        assert re.search(r"esc\([^)]*" + re.escape(field), block), \
            f"{field} 沒有經過 esc()，會原樣進 innerHTML"

def test_governance_summary_no_data():
    """G3：沒有任何 records 時要回 n/a，不得除以零或假裝 100%。"""
    g = scan.governance_summary([{"gate": {"by_verdict": {}}}], {"available": False, "days": 30})
    assert g["total_reviews"] == 0 and g["approve_rate"] is None, g

def test_guard_log_missing(monkeypatch=None):
    """G3：guard log 不存在＝標明無資料，不報錯。"""
    orig = scan.GUARD_LOG
    scan.GUARD_LOG = Path("Z:/definitely/not/here.jsonl")
    try:
        g = scan.scan_guard_log()
    finally:
        scan.GUARD_LOG = orig
    assert g["available"] is False and g["total"] == 0, g

def test_guard_log_malformed(tmp_path):
    """流程 B R1-F1：guard log 混入合法但非物件的 JSON 行，不得拋例外、不得誤計數。"""
    gl = tmp_path / "g.jsonl"
    gl.write_text('[1,2]\n"str"\n42\nnot json at all\n\n'
                  '{"ts":"%s","decision":"ask","rule":"R1"}\n' % _today_ts(),
                  encoding="utf-8")
    orig = scan.GUARD_LOG
    scan.GUARD_LOG = gl
    try:
        g = scan.scan_guard_log()
    finally:
        scan.GUARD_LOG = orig
    assert g["available"] is True, g
    assert g["total"] == 1, f"只有那一筆合法物件該被計入：{g}"
    assert g["by_decision"] == {"ask": 1}, g

def test_guard_log_time_discipline(tmp_path):
    """流程 B R6-F1：guard log 必須與 gate 紀錄套用**同一套**時間戳紀律。

    先前只修了 gate 側、漏了這裡（而且舊測試還把 2999 年當有效資料）——
    典型的「修一邊漏一邊」，本測試就是防它再犯。
    """
    tmp_path.mkdir(parents=True, exist_ok=True)   # 腳本模式下目錄不會預先存在
    from datetime import datetime, timedelta
    gl = tmp_path / "g.jsonl"
    future = (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%dT12:00:00")
    yday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%dT12:00:00")
    gl.write_text("\n".join([
        json.dumps({"ts": "2999-01-01T00:00:00", "decision": "deny", "rule": "R9"}),  # 未來
        json.dumps({"ts": future, "decision": "deny", "rule": "R9"}),                 # 未來
        json.dumps({"ts": "2026-02-30T00:00:00", "decision": "deny", "rule": "R9"}),  # 非真日期
        json.dumps({"ts": 20260811, "decision": "deny", "rule": "R9"}),               # 非字串
        json.dumps({"ts": _today_ts(), "decision": "ask", "rule": "R1"}),             # 有效
        json.dumps({"ts": yday, "decision": "deny", "rule": "R2"}),                   # 有效
    ]) + "\n", encoding="utf-8")
    orig = scan.GUARD_LOG
    scan.GUARD_LOG = gl
    try:
        g = scan.scan_guard_log()
    finally:
        scan.GUARD_LOG = orig
    assert g["total"] == 2, f"未來與無效日期一律排除，只留今天與昨天：{g}"
    assert g["by_decision"] == {"ask": 1, "deny": 1}, g
    assert g["by_rule"] == {"R1": 1, "R2": 1}, g

def test_zero_findings_is_rendered(tmp_path):
    """流程 B R8-F1：0 findings 是合法值（APPROVE 常常就是 0），必須顯示得出來。

    JS 裡 `0` 是 falsy，用真值判斷會讓「0 筆」跟「沒資料」長得一樣。
    這裡驗兩件事：①資料層要保留 0（不能被當空值丟掉）②模板要用 null 判斷而非真值判斷。
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    d = tmp_path / ".codex-packets" / "records"
    d.mkdir(parents=True)
    (d / "zero.json").write_text(json.dumps({"record": {
        "REVIEW_ID": "zero1234", "VERDICT": "APPROVE", "FINDINGS_COUNT": 0,
        "TIMESTAMP": _today_ts()}}), encoding="utf-8")
    row = scan.scan_gate_records(tmp_path)["recent"][0]
    assert row["findings"] == 0, f"0 必須被保留，不能變 None：{row}"

    tpl = (scan.HERE / "template_graph.html").read_text(encoding="utf-8")
    i = tpl.find("ga.recent.forEach")
    block = tpl[i:i + 900]
    assert "r.findings!=null" in block.replace(" ", ""), \
        "模板必須用 null 判斷（r.findings!=null），不可用真值判斷否則 0 不會顯示"

def test_time_discipline_is_shared(tmp_path):
    """三處掃描（gate／guard／transcript 活動）必須共用同一支時間戳驗證。

    直接驗 scan.py 原始碼：`_valid_past_day` 是唯一入口，
    漏掉任何一處就會重演 R6-F1 那種「修一邊漏一邊」。
    """
    tmp_path.mkdir(parents=True, exist_ok=True)   # 腳本模式下目錄不會預先存在
    src = (scan.HERE / "scan.py").read_text(encoding="utf-8")
    assert src.count("_valid_past_day(") >= 4, \
        "應有 1 處定義＋3 處呼叫（gate／guard／activity）"
    from datetime import datetime, timedelta
    now = datetime.now()
    f = scan._valid_past_day
    assert f((now - timedelta(days=1)).strftime("%Y-%m-%dT00:00:00"), now) is not None
    assert f((now + timedelta(days=1)).strftime("%Y-%m-%dT00:00:00"), now) is None
    assert f("2026-02-30T00:00:00", now) is None
    assert f(20260811, now) is None
    assert f(None, now) is None

CARD_FIXTURE = """# T1-001 測試卡標題

<!-- APPROVAL: pending -->

```card-meta
id: T1-001
machine: windows
autonomy: draft-only
budget: rounds=3; minutes=45
claim: none
type: maintain
```

## 目標
測試
"""


def test_parse_card_display(tmp_path):
    """佇列卡顯示用解析：好卡取得欄位；壞卡（無圍籬/欄位缺）退化成 None 欄位不拋例外。"""
    tmp_path.mkdir(parents=True, exist_ok=True)
    good = tmp_path / "T1-001.md"
    good.write_text(CARD_FIXTURE, encoding="utf-8")
    c = scan._parse_card_display(good)
    assert c["title"] == "T1-001 測試卡標題", c
    assert c["approval"] == "pending" and c["machine"] == "windows", c
    assert c["claim"] == "none" and c["type"] == "maintain", c
    # 壞卡：沒有圍籬、沒有戳記——欄位全 None，但 file/title 還在（儀表板照樣能列出來）
    bad = tmp_path / "BAD-1.md"
    bad.write_text("# BAD-1 只有標題", encoding="utf-8")
    b = scan._parse_card_display(bad)
    assert b["machine"] is None and b["approval"] is None, b
    assert b["title"] == "BAD-1 只有標題", b
    # 圍籬內重複欄位＝取第一個（與顯示層「不重算判定」一致，queue_gate 會擋真格式錯）
    dup = tmp_path / "DUP-1.md"
    dup.write_text(CARD_FIXTURE.replace("type: maintain", "type: maintain" + chr(10) + "machine: mac"),
                   encoding="utf-8")
    d = scan._parse_card_display(dup)
    assert d["machine"] == "windows", d


def test_scan_queue_missing_and_live(tmp_path):
    """queue/ 不存在＝available False 不報錯；假佇列＝各狀態計數正確＋HALT 旗標可見。"""
    orig = scan.QUEUE_DIR
    scan.QUEUE_DIR = tmp_path / "no-such-queue"
    try:
        q = scan.scan_queue()
    finally:
        scan.QUEUE_DIR = orig
    assert q["available"] is False and q["states"] == {}, q

    qroot = tmp_path / "queue"
    for d in ("backlog", "running", "review", "done"):
        (qroot / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (qroot / "ready" / m).mkdir(parents=True)
    (qroot / "backlog" / "T1-001.md").write_text(CARD_FIXTURE, encoding="utf-8")
    (qroot / "ready" / "windows" / "T1-002.md").write_text(
        CARD_FIXTURE.replace("T1-001", "T1-002"), encoding="utf-8")
    # 大寫 .MD 也是合法卡（queue_gate 兩者都收；Mac 大小寫敏感下 glob 會漏——R3-F2）
    (qroot / "ready" / "windows" / "T1-003.MD").write_text(
        CARD_FIXTURE.replace("T1-001", "T1-003"), encoding="utf-8")
    (qroot / "HALT").write_text("stop", encoding="utf-8")
    scan.QUEUE_DIR = qroot
    try:
        q = scan.scan_queue()
    finally:
        scan.QUEUE_DIR = orig
    assert q["available"] and q["halt"] is True, q
    # cancelled/ 是 2026-09-01 新增的獨立終點（撤案≠完成），計數必須分開出現且為 0
    assert q["counts"] == {"backlog": 1, "ready": 2, "running": 0, "review": 0,
                           "done": 0, "cancelled": 0}, q
    files = {c["file"] for c in q["states"]["ready"]["windows"]}
    assert files == {"T1-002.md", "T1-003.MD"}, q


def test_scan_sessions(tmp_path):
    """v1.5 session 動態：事件檔不存在＝available False；假事件檔＝三種狀態分類正確、按 cwd 歸戶、
    壞行／未來時戳／過舊 session 略過、hooks_seen 以觀測為準、輸出不含 tool_input/prompt 欄位。"""
    import json as _json
    tmp_path.mkdir(parents=True, exist_ok=True)
    idx = [(scan._norm_path(str(tmp_path / "ws" / "hq")), "hq"),
           (scan._norm_path(str(tmp_path / "ws" / "stock-bot")), "stock-bot")]
    r = scan.scan_sessions(idx, now=1000000.0, path=tmp_path / "no-such.jsonl")
    assert r["available"] is False and r["sessions"] == [] and r["counts"] == {"live": 0, "waiting": 0, "idle": 0}, r

    now = 1000000.0
    hq = str(tmp_path / "ws" / "hq" / "dashboard"); sb = str(tmp_path / "ws" / "stock-bot")
    ev = [
        {"ts": now - 400, "ev": "PreToolUse", "sid": "A-live", "cwd": hq, "tool": "Read"},
        {"ts": now - 60,  "ev": "PreToolUse", "sid": "A-live", "cwd": hq, "tool": "Bash"},
        {"ts": now - 900, "ev": "PreToolUse", "sid": "B-wait", "cwd": sb, "tool": "Edit"},
        {"ts": now - 300, "ev": "Notification", "sid": "B-wait", "cwd": sb,
         "ntype": "permission_prompt", "msg": "Claude needs your permission"},
        {"ts": now - 3000, "ev": "PreToolUse", "sid": "C-idle", "cwd": "/somewhere/else", "tool": "Read"},
        {"ts": now - 5 * 3600, "ev": "PreToolUse", "sid": "D-old", "cwd": hq, "tool": "Read"},
        {"ts": now + 3600, "ev": "PreToolUse", "sid": "E-future", "cwd": hq, "tool": "Read"},
        {"ts": now - 100, "ev": "Stop", "sid": "F-stop", "cwd": sb},
    ]
    f = tmp_path / "ev.jsonl"
    f.write_text("\n".join(_json.dumps(e) for e in ev) + "\n{not json\n" + '"a string"\n', encoding="utf-8")
    r = scan.scan_sessions(idx, now=now, path=f)
    assert r["available"] is True, r
    by = {x["sid"]: x for x in r["sessions"]}
    assert set(by) == {"A-live", "B-wait", "C-idle", "F-stop"}, by      # D 過舊、E 未來時戳皆略過
    assert by["A-live"]["state"] == "live" and by["A-live"]["project"] == "hq" \
        and by["A-live"]["tool"] == "Bash" and by["A-live"]["events"] == 2, by["A-live"]
    assert by["B-wait"]["state"] == "waiting" and by["B-wait"]["why"] == "等你按允許" \
        and by["B-wait"]["project"] == "stock-bot" and by["B-wait"]["msg"], by["B-wait"]
    assert by["C-idle"]["state"] == "idle" and by["C-idle"]["project"] is None, by["C-idle"]
    assert by["F-stop"]["state"] == "idle" and by["F-stop"]["why"] == "回合結束", by["F-stop"]
    assert [x["state"] for x in r["sessions"]] == ["waiting", "live", "idle", "idle"], r["sessions"]  # 等你優先
    assert r["counts"] == {"live": 1, "waiting": 1, "idle": 2}, r["counts"]
    assert r["by_node"]["hq"] == {"live": 1, "waiting": 0, "idle": 0, "ago_min": 1}, r["by_node"]
    assert r["by_node"]["stock-bot"]["waiting"] == 1 and r["by_node"]["stock-bot"]["idle"] == 1, r["by_node"]
    assert r["hooks_seen"] == {"PreToolUse": True, "Notification": True, "Stop": True}, r["hooks_seen"]
    dumped = _json.dumps(r, ensure_ascii=False)
    assert "tool_input" not in dumped and "prompt" not in dumped, "輸出不得含內容欄位"


def test_scan_targets_stamp(tmp_path):
    """targets 分類委派權威判定器（R3-F1）：權威拒絕的 future/duplicate/錯位戳記不得顯示成
    approved；判定器缺席＝全部 unknown（不退化成土法判定）。"""
    import shutil
    from datetime import datetime, timedelta
    orig = scan.TARGETS_DIR
    troot = tmp_path / "targets"
    troot.mkdir(parents=True)
    shutil.copy(scan.HQ_ROOT / "targets" / "check_approval.py", troot / "check_approval.py")
    (troot / "proj-a.md").write_text(
        "# a" + chr(10) + chr(10) + "<!-- APPROVAL: approved (2026-08-16) -->" + chr(10),
        encoding="utf-8")
    (troot / "proj-b.md").write_text(
        "# b" + chr(10) + chr(10) + "<!-- APPROVAL: pending -->" + chr(10), encoding="utf-8")
    # 戳記寫在第 5 行＝權威判 missing（防說明文字裡的範例字串）
    (troot / "proj-c.md").write_text(
        "# c" + chr(10) + chr(10) + "x" + chr(10) + chr(10)
        + "<!-- APPROVAL: approved (2026-08-16) -->" + chr(10), encoding="utf-8")
    # 未來日期＝權威判 malformed（R3 實跑反例：舊弱解析把它顯示成 approved）
    future = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
    (troot / "proj-d.md").write_text(
        "# d" + chr(10) + chr(10) + f"<!-- APPROVAL: approved ({future}) -->" + chr(10),
        encoding="utf-8")
    # 重複戳記＝權威判 duplicate
    (troot / "proj-e.md").write_text(
        "# e" + chr(10) + chr(10) + "<!-- APPROVAL: approved (2026-08-16) -->" + chr(10)
        + "<!-- APPROVAL: approved (2026-08-16) -->" + chr(10), encoding="utf-8")
    (troot / "README.md").write_text("# readme", encoding="utf-8")
    scan.TARGETS_DIR = troot
    try:
        t = scan.scan_targets()
    finally:
        scan.TARGETS_DIR = orig
    assert t["authority"] is True, t
    assert t["total"] == 5 and t["approved"] == 1, t
    assert t["files"]["proj-a"]["state"] == "approved", t
    assert t["files"]["proj-b"]["state"] == "pending", t
    assert t["files"]["proj-c"]["state"] == "missing", t
    assert t["files"]["proj-d"]["state"] == "malformed", t
    assert t["files"]["proj-e"]["state"] == "duplicate", t
    # 判定器缺席 → 全 unknown、authority=False、approved=0
    (troot / "check_approval.py").unlink()
    scan.TARGETS_DIR = troot
    try:
        t2 = scan.scan_targets()
    finally:
        scan.TARGETS_DIR = orig
    assert t2["authority"] is False and t2["approved"] == 0, t2
    assert all(v["state"] == "unknown" for v in t2["files"].values()), t2


def test_scan_books_missing_and_live(tmp_path):
    """books/ 不存在＝available False；有書＝計數與迭代紀錄尾行正確。"""
    orig = scan.BOOKS_DIR
    scan.BOOKS_DIR = tmp_path / "no-books"
    try:
        b = scan.scan_books()
    finally:
        scan.BOOKS_DIR = orig
    assert b["available"] is False, b

    broot = tmp_path / "books"
    (broot / "健檢").mkdir(parents=True)
    (broot / "健檢" / "健檢-2026-08-01.md").write_text("# x", encoding="utf-8")
    (broot / "迭代紀錄.md").write_text(
        "# 迭代" + chr(10) + "- 2026-08-27【規劃】教訓一" + chr(10), encoding="utf-8")
    scan.BOOKS_DIR = broot
    try:
        b = scan.scan_books()
    finally:
        scan.BOOKS_DIR = orig
    assert b["available"] and b["kinds"]["健檢"]["count"] == 1, b
    assert b["kinds"]["執行檢討"]["count"] == 0, b        # 目錄缺＝0，不報錯
    assert b["iteration_log"]["entries"] == 1, b
    assert "教訓一" in b["iteration_log"]["last"], b


def _no_deadline_here(tmp_path):
    """健檢測試的 graph.json 隔離：期限清單空的 HERE。原本讀真 graph.json，期限一過（2026-12-01 GRE 11-29 過期）
    「正常方向零產出」就永遠紅——測試結果不該隨日曆漂移。期限規則本身由 test_deadline_boundaries 驗。"""
    here = tmp_path / "here-no-deadline"
    here.mkdir(parents=True, exist_ok=True)
    (here / "graph.json").write_text('{"deadlines": []}', encoding="utf-8")
    return here


def test_healthcheck_stale_and_clean(tmp_path):
    """健檢兩方向：注入 stale running 卡→產健檢書且指對卡；清掉→零產出。"""
    import os
    from datetime import datetime, timedelta
    qroot = tmp_path / "queue"
    broot = tmp_path / "books"
    for d in ("backlog", "running", "review", "done"):
        (qroot / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (qroot / "ready" / m).mkdir(parents=True)
    stale = qroot / "running" / "T9-001.md"
    stale.write_text(CARD_FIXTURE.replace("T1-001", "T9-001"), encoding="utf-8")
    old = (datetime.now() - timedelta(days=3)).timestamp()
    os.utime(stale, (old, old))
    oq, ob, oc, oh = scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME, scan.HERE
    scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME = qroot, broot, tmp_path / "claude-home"   # 健檢也看執行器狀態：隔離本機 ~/.claude
    scan.HERE = _no_deadline_here(tmp_path)   # 2026-12-01：真 graph.json 的 GRE 期限（11-29）過了＝每天都有異常，正常方向永遠紅
    try:
        rc = scan.run_healthcheck()
        book = broot / "健檢" / f"健檢-{datetime.now().strftime('%Y-%m-%d')}.md"
        assert rc == 2, rc
        assert book.is_file(), "異常時必須產健檢書"
        assert "T9-001" in book.read_text(encoding="utf-8"), "健檢書要指對卡"
        # 清掉 stale 卡 → 正常方向：零產出（先移除同日書再驗）
        stale.unlink()
        book.unlink()
        rc = scan.run_healthcheck()
        assert rc == 0, rc
        assert not book.exists(), "正常日不得產書"
    finally:
        scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME, scan.HERE = oq, ob, oc, oh


def test_healthcheck_active_cap(tmp_path):
    """流程 B R2-F1：全佇列 active（ready＋running）超過上限必須進健檢書；等於上限不叫。"""
    from datetime import datetime
    qroot, broot = tmp_path / "queue", tmp_path / "books"
    for d in ("backlog", "running", "review", "done"):
        (qroot / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (qroot / "ready" / m).mkdir(parents=True)
    for i in range(scan.HEALTH_ACTIVE_CAP + 1):          # cap+1 張今天的 ready 卡（不觸發 stale）
        (qroot / "ready" / "windows" / f"T8-{i:03d}.md").write_text(
            CARD_FIXTURE.replace("T1-001", f"T8-{i:03d}"), encoding="utf-8")
    oq, ob, oc, oh = scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME, scan.HERE
    scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME = qroot, broot, tmp_path / "claude-home"   # 健檢也看執行器狀態：隔離本機 ~/.claude
    scan.HERE = _no_deadline_here(tmp_path)   # 同上：不讓真 graph.json 的期限干擾「等於上限不叫」
    try:
        rc = scan.run_healthcheck()
        book = broot / "健檢" / f"健檢-{datetime.now().strftime('%Y-%m-%d')}.md"
        assert rc == 2 and book.is_file(), rc
        assert "佇列超限" in book.read_text(encoding="utf-8"), "健檢書要指出超限"
        # 降到剛好等於上限 → 不叫
        (qroot / "ready" / "windows" / f"T8-{scan.HEALTH_ACTIVE_CAP:03d}.md").unlink()
        book.unlink()
        rc = scan.run_healthcheck()
        assert rc == 0 and not book.exists(), rc
    finally:
        scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME, scan.HERE = oq, ob, oc, oh


def test_healthcheck_bad_graph_failsoft(tmp_path):
    """R3-F3：graph.json 是合法 JSON 但非物件（如陣列）→ healthcheck 必須 fail-soft 跳過期限檢查，
    不得 AttributeError 崩潰（排程日日跑，崩了＝健檢靜默失效）。"""
    qroot, broot = tmp_path / "queue", tmp_path / "books"
    for d in ("backlog", "running", "review", "done"):
        (qroot / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (qroot / "ready" / m).mkdir(parents=True)
    ohere, oq, ob, oc = scan.HERE, scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME
    here2 = tmp_path / "here"
    here2.mkdir()
    (here2 / "graph.json").write_text("[1, 2, 3]", encoding="utf-8")
    scan.HERE, scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME = here2, qroot, broot, tmp_path / "claude-home"
    try:
        rc = scan.run_healthcheck()          # 崩潰＝測試炸；fail-soft＝正常 exit 0
    finally:
        scan.HERE, scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME = ohere, oq, ob, oc
    assert rc == 0, rc


def test_deadline_boundaries():
    """流程 B R1-F2：當天到期必須算「剩 0 天」進 issues，不得被帶時刻的相減弄成 -1 誤判已過。"""
    from datetime import datetime, timedelta
    now = datetime.now().replace(hour=23, minute=59)   # 用一天的尾端最容易暴露 off-by-one
    day = lambda n: (now + timedelta(days=n)).strftime("%Y-%m-%d")
    dls = [{"label": "今天", "date": day(0)}, {"label": "明天", "date": day(1)},
           {"label": "太遠", "date": day(scan.HEALTH_DEADLINE_DAYS + 1)},
           {"label": "昨天", "date": day(-1)}, {"label": "壞資料", "date": "not-a-date"},
           {"label": "缺日期"}]
    issues, notices = scan._deadline_issues(dls, now)
    text = " ".join(issues)
    assert "今天 剩 0 天" in text, issues
    assert "明天 剩 1 天" in text, issues
    assert "太遠" not in text, issues
    assert any("昨天" in i for i in issues), issues            # 過期＝異常進書（R4-F1），不是附註
    assert len(issues) == 3, issues
    assert not any("壞資料" in x or "缺日期" in x for x in issues + notices)


def test_publish_atomic(tmp: Path):
    """R1-F1（non-atomic-publication）：publish 必須完整替換內容且不留 .tmp 殘檔。
    R2-F1（並行寫）：每次呼叫的暫存檔名必須唯一——換回固定 `<name>.tmp` ＝此處紅。"""
    tmp.mkdir(parents=True)
    f = tmp / "a.json"
    f.write_text("old", encoding="utf-8")
    seen = []
    real_mkstemp = scan.tempfile.mkstemp
    def recording_mkstemp(**kw):
        fd, p = real_mkstemp(**kw)
        seen.append(p)
        return fd, p
    scan.tempfile.mkstemp = recording_mkstemp
    try:
        scan.publish(f, "new-content")
        scan.publish(f, "newer-content")
    finally:
        scan.tempfile.mkstemp = real_mkstemp
    assert f.read_text(encoding="utf-8") == "newer-content"
    assert not list(tmp.glob("*.tmp")), "暫存檔必須被 os.replace 消耗掉"
    assert len(seen) == 2 and len(set(seen)) == 2, \
        f"兩次發佈必須用兩個不同的暫存檔（並行安全，R2-F1）：{seen}"


def test_graph_live_reload_present():
    """R2-F2：關係圖頁必須有 live 更新機制（資料變了才 reload）——刪掉該段＝此處紅。"""
    tpl = (scan.HERE / "template_graph.html").read_text(encoding="utf-8")
    assert "location.reload()" in tpl and "generated_at" in tpl and "data.json" in tpl, \
        "template_graph.html 缺 live 模式的資料更新段（Codex R2-F2）"


def test_main_end_to_end():
    """main() 實跑：data.json 可載入、hq.html 內嵌成功且標記被替換。
    F1 牙齒：三個公開產物必須經 os.replace 原子發佈——換回 write_text 直寫＝此處紅。"""
    calls = []
    real_replace = scan.os.replace
    scan.os.replace = lambda a, b: (calls.append(str(b)), real_replace(a, b))[1]
    try:
        assert scan.main() == 0
    finally:
        scan.os.replace = real_replace
    for artifact in ("data.json", "hq.html", "hq-graph.html"):
        assert any(c.endswith(artifact) for c in calls), \
            f"{artifact} 沒有走 publish() 原子發佈（Codex F1）"
    assert not list(scan.HERE.glob("*.tmp")), "發佈後不得殘留 .tmp"
    data = json.loads((scan.HERE / "data.json").read_text(encoding="utf-8"))
    assert len(data["nodes"]) == len(json.loads(
        (scan.HERE / "graph.json").read_text(encoding="utf-8"))["nodes"])
    with_status = [n for n in data["nodes"] if n.get("portfolio")]
    # 展示版：原本寫死「≥10」＝真實環境的專案數；改成「graph.json 每個有 repo 的專案節點（hq 除外）都要拿到狀態」，語意相同、不綁專案數
    graph_nodes = json.loads((scan.HERE / "graph.json").read_text(encoding="utf-8"))["nodes"]
    expect_n = sum(1 for n in graph_nodes if n.get("repo") and n["id"] != "hq")
    assert expect_n and len(with_status) >= expect_n, f"只有 {len(with_status)}/{expect_n} 個節點拿到 PORTFOLIO 狀態"
    html = (scan.HERE / "hq.html").read_text(encoding="utf-8")
    assert "/*__DATA__*/null" not in html, "資料沒有內嵌進 hq.html"
    assert '"generated_at"' in html
    # v3 雙模板：關係圖第二頁也要生成且完成內嵌（刪掉 main() 的 graph 渲染段＝此處紅）
    ghtml = (scan.HERE / "hq-graph.html").read_text(encoding="utf-8")
    assert "/*__DATA__*/null" not in ghtml, "資料沒有內嵌進 hq-graph.html"


# ───────────── 🔔 收件匣（舊缺口①，2026-10-03 用戶指示：要你處理的事全放 hq UI）─────────────

INBOX_FIXTURE = """# 🔔 需要你處理

## 待處理

- [授權] 要不要推 claude-harness——A 推／B 先不推；建議 A
- [品味] 週報版面要哪一版——看附檔
（目前沒有）

## 已處理

- 2026-10-01 [裁決] 舊事——不該出現
"""


def test_inbox_manual(tmp_path):
    """hq/inbox.md：只收「## 待處理」節的 `- ` 條目；「已處理」與說明文字不收；檔不存在＝空。"""
    tmp_path.mkdir(parents=True, exist_ok=True)
    f = tmp_path / "inbox.md"
    assert scan._inbox_manual(f) == [], "檔不存在要回空清單"
    f.write_text(INBOX_FIXTURE, encoding="utf-8")
    items = scan._inbox_manual(f)
    assert [i["title"] for i in items] == ["[授權] 要不要推 claude-harness", "[品味] 週報版面要哪一版"], items
    assert items[0]["how"] == "A 推／B 先不推；建議 A" and all(i["sev"] == "decide" for i in items), items


def test_inbox_runner_states(tmp_path):
    """執行器狀態：心跳過期／停止旗標／信任根漂移／基準之後的一級告警都要進收件匣；健康時零件；成功跑過之後的舊告警不算。"""
    from datetime import datetime, timedelta
    home, hq, q = tmp_path / "claude", tmp_path / "hq", tmp_path / "hq" / "queue"
    (q / ".audit").mkdir(parents=True); home.mkdir(parents=True)
    (hq / "queue" / "x.py").write_bytes(b"v1\n")    # 位元組寫死：write_text 在 Windows 會寫成 CRLF，雜湊永遠不符（2026-12-01 24/7 主機首跑踩到）
    now = datetime(2026, 10, 3, 20, 0, 0)
    oc, oh, oq = scan.CLAUDE_HOME, scan.HQ_ROOT, scan.QUEUE_DIR
    scan.CLAUDE_HOME, scan.HQ_ROOT, scan.QUEUE_DIR = home, hq, q
    try:
        import hashlib
        good = hashlib.sha256(b"v1\n").hexdigest()
        (home / ".queue-runner-trust.json").write_text(json.dumps({"roots": {"queue/x.py": good}}), encoding="utf-8")
        (home / ".queue-runner-last").write_text(json.dumps({"outcome": "ok", "last_success_at": (now - timedelta(hours=2)).isoformat()}), encoding="utf-8")
        (q / ".audit" / "alerts.jsonl").write_text(
            json.dumps({"at": (now - timedelta(days=4)).isoformat(), "kind": "runner-ancient", "message": "太舊"}) + "\n"
            + json.dumps({"at": (now - timedelta(hours=5)).isoformat(), "kind": "runner-old", "message": "已過去"}) + "\n", encoding="utf-8")
        healthy = scan._inbox_runner(now)
        # 健康：沒有任何「系統停了」；成功之前（但 3 天內）的告警降成「要你看一下」而不是丟掉（紅隊預審 2026-10-04）
        assert [i["sev"] for i in healthy] == ["decide"] and "runner-old" in healthy[0]["title"] and "已恢復" in healthy[0]["title"], healthy
        # 一個一個弄壞
        (home / ".queue-runner-last").write_text(json.dumps({"outcome": "refused", "last_success_at": (now - timedelta(hours=40)).isoformat()}), encoding="utf-8")
        (home / ".queue-runner-stop.trust-pending").write_text("x", encoding="utf-8")
        (hq / "queue" / "x.py").write_bytes(b"v2\n")
        with open(q / ".audit" / "alerts.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": (now - timedelta(hours=1)).isoformat(), "kind": "runner-frozen-verify-red", "message": "凍結清單轉紅"}) + "\n")
        items = scan._inbox_runner(now)
        titles = " | ".join(i["title"] for i in items)
        assert all(i["sev"] == "stop" for i in items), items
        for want in ("信任根檢查未完成", "沒有成功跑完一輪", "信任根與釘選基準不符", "runner-frozen-verify-red"):
            assert want in titles, (want, titles)
        assert "runner-old" in titles, "最後一次成功在它之前（40 小時前）＝這則告警還沒過去，要列"
        assert "runner-ancient" not in titles, "超過 INBOX_ALERT_DAYS 天的告警不列"
    finally:
        scan.CLAUDE_HOME, scan.HQ_ROOT, scan.QUEUE_DIR = oc, oh, oq


def test_inbox_frozen(tmp_path):
    """凍結清單：verify 綠＝零件；紅＝一件 stop、帶出紅的條目；跑不起來＝一件 stop（判定不了＝異常，Codex 2026-10-04 F5；不崩）；
    **沒裝 runner 的機器不檢查**（Windows 的 CRLF 工作樹必紅＝假紅燈，紅隊預審 2026-10-04）。"""
    import subprocess as sp
    q = tmp_path / "queue"; q.mkdir(parents=True)
    (q / "frozen.py").write_text("# stub\n", encoding="utf-8")
    home = tmp_path / "claude"; home.mkdir()
    oq, oc = scan.QUEUE_DIR, scan.CLAUDE_HOME
    scan.QUEUE_DIR, scan.CLAUDE_HOME = q, home
    try:
        red0 = lambda *a, **k: sp.CompletedProcess(a, 2, "  🚨 x  y\n", "")                  # noqa: E731
        assert scan._inbox_frozen(red0) == [], "沒裝 runner（沒有心跳、沒有信任根基準）＝不檢查"
        (home / ".queue-runner-last").write_text("{}", encoding="utf-8")
        ok = lambda *a, **k: sp.CompletedProcess(a, 0, "26 條，0 條有問題\n", "")          # noqa: E731
        red = lambda *a, **k: sp.CompletedProcess(a, 2, "  🚨 sb-lint  內容雜湊對不上\n\n26 條，1 條有問題\n", "")  # noqa: E731
        def boom(*a, **k):
            raise OSError("no python")
        assert scan._inbox_frozen(ok) == []
        r = scan._inbox_frozen(red)
        assert len(r) == 1 and r[0]["sev"] == "stop" and "sb-lint" in r[0]["how"] and "pin --replace" in r[0]["how"], r
        b = scan._inbox_frozen(boom)
        assert len(b) == 1 and b[0]["sev"] == "stop" and "判定不了" in b[0]["title"], b
        def slow(*a, **k):
            raise sp.TimeoutExpired(a, 60)
        t = scan._inbox_frozen(slow)
        assert len(t) == 1 and t[0]["sev"] == "stop" and "TimeoutExpired" in t[0]["title"], t
        seen = {}
        scan._inbox_frozen(lambda argv, **k: seen.update(argv=argv) or sp.CompletedProcess(argv, 0, "", ""))
        assert "-I" in seen["argv"], "要用隔離模式跑 frozen.py（-I）"
    finally:
        scan.QUEUE_DIR, scan.CLAUDE_HOME = oq, oc


def test_inbox_queue_items(tmp_path):
    """review 卡＝等你驗收合併；backlog 卡＝等你核可（附機械核可的理由）；已被機械核可（status=auto）的不列。"""
    q = tmp_path / "queue"
    for d in ("backlog", "running", "review", "done", ".audit"):
        (q / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (q / "ready" / m).mkdir(parents=True)
    (q / "review" / "R1-001.md").write_text(CARD_FIXTURE.replace("T1-001", "R1-001"), encoding="utf-8")
    (q / "backlog" / "B1-001.md").write_text(CARD_FIXTURE.replace("T1-001", "B1-001"), encoding="utf-8")
    (q / "backlog" / "B1-002.md").write_text(CARD_FIXTURE.replace("T1-001", "B1-002"), encoding="utf-8")
    (q / ".audit" / "runner.jsonl").write_text(
        json.dumps({"event": "auto-approve", "card_id": "B1-001", "status": "pending", "reasons": ["a: type='build' 不是 maintain"]}) + "\n"
        + json.dumps({"event": "auto-approve", "card_id": "B1-002", "status": "auto", "reasons": []}) + "\n", encoding="utf-8")
    oq = scan.QUEUE_DIR
    scan.QUEUE_DIR = q
    try:
        items = scan._inbox_queue(scan.scan_queue())
    finally:
        scan.QUEUE_DIR = oq
    titles = [i["title"] for i in items]
    assert any("R1-001" in t and "驗收" in t for t in titles), titles
    b1 = [i for i in items if "B1-001" in i["title"]]
    assert b1 and "type='build'" in b1[0]["how"], items
    assert not any("B1-002" in t for t in titles), "已機械核可的卡不該要你核可"


def test_scan_inbox_failsoft_and_sorted(tmp_path):
    """一段壞掉只少那一段（另加一條「讀不到」提醒），其他照列；嚴重度排序 stop → decide → info；等你的 session 也算。"""
    tmp_path.mkdir(parents=True, exist_ok=True)
    saved = (scan._inbox_manual, scan._inbox_frozen, scan._inbox_runner, scan._inbox_queue, scan._inbox_sync, scan._inbox_books)
    try:
        scan._inbox_manual = lambda: [scan._inbox_item("decide", "手寫", "", "x")]
        scan._inbox_frozen = lambda: [scan._inbox_item("stop", "凍結紅", "", "x")]
        def boom(now=None):
            raise RuntimeError("壞了")
        scan._inbox_runner = boom
        scan._inbox_queue = lambda q: []
        scan._inbox_sync = lambda ws: [scan._inbox_item("info", "同步", "", "x")]
        scan._inbox_books = lambda: []
        ib = scan.scan_inbox(tmp_path, {}, {"counts": {"waiting": 2}})
    finally:
        (scan._inbox_manual, scan._inbox_frozen, scan._inbox_runner, scan._inbox_queue, scan._inbox_sync, scan._inbox_books) = saved
    sevs = [i["sev"] for i in ib["items"]]
    assert sevs == sorted(sevs, key=lambda s: scan.INBOX_SEV_ORDER[s]), sevs
    # 2026-12-01：收件匣（items／total）只放 stop＋decide；info 改放 routed（交給各院，不擺在用戶面前）
    assert set(sevs) <= {"stop", "decide"}, sevs
    titles = " | ".join(i["title"] for i in ib["items"])
    routed = " | ".join(i["title"] for i in ib["routed"])
    assert "凍結紅" in titles and "手寫" in titles and "2 個 session" in titles, titles
    assert "同步" in routed and "同步" not in titles, (titles, routed)
    assert "執行器" in routed and "讀不到" in routed, "壞掉的那段要明講（交給各院那邊）"
    assert ib["total"] == len(ib["items"]) == 3 and ib["counts"]["stop"] == 1, ib


def test_inbox_weekly_age(tmp_path):
    """週檢的「需你決定」：新的週檢（≤ 8 天）照搬；太舊的不搬，只提醒「週報沒回來」（舊缺口②上線前 Mac 只看得到舊週報）。"""
    from datetime import datetime, timedelta
    b = tmp_path / "books"; (b / "分析").mkdir(parents=True)
    body = "# 週檢\n\n## 需你決定\n\n- 要不要解凍 X——建議等 GRE 後\n\n## 資料新鮮度\n\n- 無\n"
    ob = scan.BOOKS_DIR
    scan.BOOKS_DIR = b
    try:
        old = b / "分析" / f"週檢-{(datetime.now() - timedelta(days=20)).strftime('%Y-%m-%d')}.md"
        old.write_text(body, encoding="utf-8")
        items = scan._inbox_books()
        assert len(items) == 1 and items[0]["sev"] == "info" and "20 天前" in items[0]["title"], items
        new = b / "分析" / f"週檢-{datetime.now().strftime('%Y-%m-%d')}.md"
        new.write_text(body, encoding="utf-8")
        items = scan._inbox_books()
        assert [i["title"] for i in items] == ["要不要解凍 X——建議等 GRE 後"] and items[0]["sev"] == "decide", items
    finally:
        scan.BOOKS_DIR = ob


def test_inbox_redteam_regressions(tmp_path):
    """紅隊預審 2026-10-04 的三條：①alerts.jsonl 混一行「合法 JSON 但不是物件」不得吞掉整段（停止旗標照樣列）
    ②backlog 檔名不像卡號 ⇒ 不提供可直接貼上執行的指令 ③memory 心跳太舊 ⇒ 列提醒。"""
    from datetime import datetime, timedelta
    home, q = tmp_path / "claude", tmp_path / "queue"
    for d in ("backlog", "running", "review", "done", ".audit"):
        (q / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (q / "ready" / m).mkdir(parents=True)
    home.mkdir()
    (home / ".queue-runner-stop").write_text("x", encoding="utf-8")
    (q / ".audit" / "alerts.jsonl").write_text("[]\n" + json.dumps({"at": datetime.now().isoformat(), "kind": "runner-x", "message": "m"}) + "\n", encoding="utf-8")
    (q / "backlog" / "evil$(touch x).md").write_text(CARD_FIXTURE, encoding="utf-8")
    (home / ".memory-sync-last").write_text((datetime.now() - timedelta(hours=40)).isoformat(timespec="seconds") + " ok 無變更\n", encoding="utf-8")
    oc, oq = scan.CLAUDE_HOME, scan.QUEUE_DIR
    scan.CLAUDE_HOME, scan.QUEUE_DIR = home, q
    try:
        r = scan._inbox_runner()
        titles = " | ".join(i["title"] for i in r)
        assert "停止旗標" in titles and "runner-x" in titles, titles
        items = scan._inbox_queue(scan.scan_queue())
        assert items and all("approve" not in i["how"] for i in items) and any("不像卡號" in i["title"] for i in items), items
        sync = scan._inbox_sync(tmp_path)
        assert any("沒有新的心跳" in i["title"] for i in sync), sync
    finally:
        scan.CLAUDE_HOME, scan.QUEUE_DIR = oc, oq

def test_inbox_codex_r2_regressions(tmp_path):
    """Codex 流程 B（2026-10-04）三條：F3 心跳／告警裡的帳密與秘密形狀不得進收件匣與 hq.html；
    F5 裝了 runner 卻讀不懂心跳／信任根基準＝異常（收件匣 stop、健檢 rc=2），不是「沒資料」；
    F7 runner.jsonl 混入非物件行或怪欄位型別，不得讓 review／backlog 卡消失。"""
    import subprocess as sp
    from datetime import datetime
    home, q, broot = tmp_path / "claude", tmp_path / "queue", tmp_path / "books"
    for d in ("backlog", "running", "review", "done", ".audit"):
        (q / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (q / "ready" / m).mkdir(parents=True)
    home.mkdir()
    oc, oq, ob, ofz = scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.BOOKS_DIR, scan._inbox_frozen
    scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.BOOKS_DIR = home, q, broot
    try:
        # F3
        secret_url, token = "https://bob:SECRETPW9@example.invalid/x.git", "sk-ant-oat01-" + "Z" * 40
        (home / ".weekly-publish-last").write_text(
            f"{datetime.now().isoformat(timespec='seconds')} blocked 抓不到 {secret_url} key={token}\n", encoding="utf-8")
        (q / ".audit" / "alerts.jsonl").write_text(
            json.dumps({"at": datetime.now().isoformat(), "kind": "runner-x", "message": f"失敗 {secret_url}"}) + "\n", encoding="utf-8")
        ib = scan.scan_inbox(tmp_path, {}, {})
        blob = json.dumps(ib, ensure_ascii=False)
        html = scan.render_html({"inbox": ib}, "/*__DATA__*/null")
        assert "週報自動推送卡住" in blob and "runner-x" in blob, blob
        for leak in ("SECRETPW9", token):
            assert leak not in blob and leak not in html, leak
        assert "***@" in blob, "帳密遮蔽後仍要看得出是哪個網址"
        # F5：心跳／基準檔存在卻讀不懂
        (home / ".queue-runner-last").write_text("{壞掉", encoding="utf-8")
        (home / ".queue-runner-trust.json").write_text(json.dumps(["not", "a", "dict"]), encoding="utf-8")
        titles = " | ".join(i["title"] for i in scan._inbox_runner() if i["sev"] == "stop")
        assert "心跳檔讀不懂" in titles and "基準檔讀不懂" in titles, titles
        (q / "frozen.py").write_text("# stub\n", encoding="utf-8")       # 真的 _inbox_frozen 要看到腳本存在才會去跑
        scan._inbox_frozen = lambda run=None: ofz(lambda *a, **k: (_ for _ in ()).throw(sp.TimeoutExpired(a, 60)))
        rc = scan.run_healthcheck()
        book = (broot / "健檢" / f"健檢-{datetime.now().strftime('%Y-%m-%d')}.md").read_text(encoding="utf-8")
        assert rc == 2 and "心跳檔讀不懂" in book and "凍結清單檢查跑不起來" in book, (rc, book)
        # F7
        (q / "review" / "R9-001.md").write_text(CARD_FIXTURE.replace("T1-001", "R9-001"), encoding="utf-8")
        (q / "backlog" / "B9-001.md").write_text(CARD_FIXTURE.replace("T1-001", "B9-001"), encoding="utf-8")
        (q / "backlog" / "B9-002.md").write_text(CARD_FIXTURE.replace("T1-001", "B9-002"), encoding="utf-8")
        (q / ".audit" / "runner.jsonl").write_text(
            "[]\n\"str\"\n" + json.dumps({"event": "auto-approve", "card_id": ["B9-002"], "status": "auto"}) + "\n"
            + json.dumps({"event": "auto-approve", "card_id": "B9-001", "status": "pending", "reasons": ["a: 不是 maintain"]}) + "\n"
            + json.dumps({"event": "auto-approve", "card_id": "B9-002", "status": "pending", "reasons": 5}) + "\n", encoding="utf-8")
        items = scan._inbox_queue(scan.scan_queue())
        titles = " | ".join(i["title"] for i in items)
        assert "R9-001" in titles and "B9-001" in titles and "B9-002" in titles, titles
        b1 = next(i for i in items if "B9-001" in i["title"])
        assert "不是 maintain" in b1["how"], b1
    finally:
        scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.BOOKS_DIR, scan._inbox_frozen = oc, oq, ob, ofz


def test_inbox_scrub_before_clip(tmp_path):
    """Codex 流程 B r4-F1：收件匣**先遮蔽完整字串、再截短**。每一個外部來源（手寫 inbox.md、週報推送心跳、memory 心跳、
    執行器告警、週檢「需你決定」、機械核可理由）都餵一個約 900 字的網址密碼、而且放在最前面——截點落在 30～900 之間任何位置
    都會切在密碼中間（第一版測試墊了 150 字，剛好避開「截在 150」的突變體，實測沒抓到；改成不墊）——data 與 hq.html 裡都不得出現密碼的任何一段。"""
    from datetime import datetime
    secret = "Q7x-" * 225                                        # 每 4 字一個「-」：不被「長串英數」規則順手蓋掉，只有網址帳密規則認得出
    url = f"https://bob:{secret}@example.invalid/x.git"
    home, q, b = tmp_path / "claude", tmp_path / "queue", tmp_path / "books"
    for d in ("backlog", "running", "review", "done", ".audit"):
        (q / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (q / "ready" / m).mkdir(parents=True)
    (b / "分析").mkdir(parents=True); home.mkdir()
    now = datetime.now()
    pad = ""                                                     # 不墊：密碼從最前面開始，任何截點都落在它中間
    inbox = tmp_path / "inbox.md"
    inbox.write_text(f"## 待處理\n\n- {pad}{url}——{pad}{url}\n", encoding="utf-8")
    (home / ".weekly-publish-last").write_text(f"{now.isoformat(timespec='seconds')} blocked {pad}{url}\n", encoding="utf-8")
    (home / ".memory-sync-last").write_text(f"{now.isoformat(timespec='seconds')} blocked {pad}{url}\n", encoding="utf-8")
    (q / ".audit" / "alerts.jsonl").write_text(json.dumps({"at": now.isoformat(), "kind": "runner-x", "message": pad + url}) + "\n", encoding="utf-8")
    (b / "分析" / f"週檢-{now.strftime('%Y-%m-%d')}.md").write_text(f"# 週檢\n\n## 需你決定\n\n- {pad}{url}\n", encoding="utf-8")
    (q / "backlog" / "B8-001.md").write_text(CARD_FIXTURE.replace("T1-001", "B8-001"), encoding="utf-8")
    (q / ".audit" / "runner.jsonl").write_text(
        json.dumps({"event": "auto-approve", "card_id": "B8-001", "status": "pending", "reasons": [pad + url]}) + "\n", encoding="utf-8")
    oc, oq, ob, oi = scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.BOOKS_DIR, scan.INBOX_FILE
    scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.BOOKS_DIR, scan.INBOX_FILE = home, q, b, inbox
    try:
        ib = scan.scan_inbox(tmp_path, scan.scan_queue(), {})
    finally:
        scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.BOOKS_DIR, scan.INBOX_FILE = oc, oq, ob, oi
    blob = json.dumps(ib, ensure_ascii=False)
    html = scan.render_html({"inbox": ib}, "/*__DATA__*/null")
    srcs = " ".join(i["source"] for i in ib["items"] + ib.get("routed", []))   # 12-01 起 info 在 routed（blob 仍含兩者）
    for want in ("hq/inbox.md", ".weekly-publish-last", ".memory-sync-last", "RUNNER-ALERT", "週檢-", "backlog/B8-001"):
        assert want in srcs, (want, srcs)                         # 六個來源都真的進了收件匣（不是因為漏列才沒洩漏）
    for frag in ("Q7x-Q7x-Q7x-", "-Q7x-Q7x-Q7x"):
        assert frag not in blob and frag not in html, f"密碼片段外洩：{frag}"


def test_inbox_no_silent_cap(tmp_path):
    """Codex 流程 B r5-F3：收件匣不在資料層截斷。9 張 review 卡全列；12 張 backlog 卡裡**中間** 3 張已機械核可 ⇒ 其餘 9 張**全列**
    （原本先截 8 張再排除——不管清單從哪一頭排，截 8 張都會切掉至少一張真正待決的卡）；10 種一級告警、10 本未處置健檢書、週檢 20 條「需你決定」也全列；total＝實際件數。"""
    from datetime import datetime, timedelta
    home, q, b = tmp_path / "claude", tmp_path / "queue", tmp_path / "books"
    for d in ("backlog", "running", "review", "done", ".audit"):
        (q / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (q / "ready" / m).mkdir(parents=True)
    (b / "健檢").mkdir(parents=True); (b / "分析").mkdir(parents=True); home.mkdir()
    now = datetime.now()
    for i in range(1, 10):
        (q / "review" / f"R7-{i:03d}.md").write_text(CARD_FIXTURE.replace("T1-001", f"R7-{i:03d}"), encoding="utf-8")
    audit = []
    for i in range(1, 13):
        cid = f"B7-{i:03d}"
        (q / "backlog" / f"{cid}.md").write_text(CARD_FIXTURE.replace("T1-001", cid), encoding="utf-8")
        audit.append(json.dumps({"event": "auto-approve", "card_id": cid, "status": "auto" if 5 <= i <= 7 else "pending", "reasons": ["r"]}))
    (q / ".audit" / "runner.jsonl").write_text("\n".join(audit) + "\n", encoding="utf-8")
    (q / ".audit" / "alerts.jsonl").write_text("".join(
        json.dumps({"at": (now - timedelta(minutes=i)).isoformat(), "kind": f"runner-k{i}", "message": "m"}) + "\n" for i in range(10)), encoding="utf-8")
    for i in range(10):
        (b / "健檢" / f"健檢-2026-09-{i + 1:02d}.md").write_text("x\n", encoding="utf-8")
    (b / "分析" / f"週檢-{now.strftime('%Y-%m-%d')}.md").write_text(
        "# 週檢\n\n## 需你決定\n\n" + "".join(f"- 決定第 {i} 件\n" for i in range(20)), encoding="utf-8")
    oc, oq, ob = scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.BOOKS_DIR
    scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.BOOKS_DIR = home, q, b
    try:
        qd = scan.scan_queue()
        items = scan._inbox_queue(qd)
        runner = scan._inbox_runner(now)
        books = scan._inbox_books()
        ib = scan.scan_inbox(tmp_path, qd, {})
    finally:
        scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.BOOKS_DIR = oc, oq, ob
    reviews = [i for i in items if "驗收" in i["title"]]
    decides = [i for i in items if "等你決定" in i["title"]]
    assert len(reviews) == 9 and any("R7-009" in i["title"] for i in reviews), [i["title"] for i in reviews]
    want = {f"B7-{i:03d}" for i in range(1, 13) if not 5 <= i <= 7}
    got = {t for i in decides for t in want if t in i["title"]}
    assert got == want and len(decides) == 9 and not any("B7-006" in i["title"] for i in decides), [i["title"] for i in decides]
    assert sum(1 for i in runner if "runner-k" in i["title"]) == 10, [i["title"] for i in runner]
    assert sum(1 for i in books if i["title"].startswith("健檢書")) == 10 and sum(1 for i in books if i["title"].startswith("決定第")) == 20, \
        [i["title"] for i in books]
    # 12-01 起 10 本未處置健檢書（info）改放 routed：用戶的收件匣不算它們，但一本都不能漏
    assert ib["total"] == len(ib["items"]) >= 9 + 9 + 10 + 20, ib["total"]
    assert sum(1 for i in ib["routed"] if "健檢書" in i["title"]) == 10, ib["routed"]


def test_inbox_weekly_statuses_and_alert_window(tmp_path):
    """Fable 代審 r7：①F1——週報推送心跳的每一種狀態，收件匣都認得對：weekly/publish.py 的 STATUSES_NEEDING_HUMAN（含收尾停下的
    ok-attention／no-change-attention）各恰好一條、其餘（ok、no-change、skipped）零條；兩個子系統的狀態清單必須一致。
    ②F3——一級告警先按日期過濾、再依 kind 合併，不在過濾前切固定行數：罕見 kind 後面接 300 行同一個吵的 kind ⇒ 罕見的照樣列、
    吵的只列一條並註明次數；250 種不同 kind 全列；檔案大到被截時明列一條。"""
    import importlib.util
    from datetime import datetime, timedelta
    spec = importlib.util.spec_from_file_location("hq_weekly_publish_t", str(scan.HQ_ROOT / "weekly" / "publish.py"))
    pub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pub)
    assert set(pub.STATUSES_NEEDING_HUMAN) == {"blocked", "refused"} | set(scan.INBOX_WEEKLY_ATTENTION_STATUSES), pub.STATUSES_NEEDING_HUMAN
    home, q = tmp_path / "claude", tmp_path / "queue"
    (q / ".audit").mkdir(parents=True); home.mkdir()
    oc, oq, omax = scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.INBOX_ALERT_MAX_BYTES
    scan.CLAUDE_HOME, scan.QUEUE_DIR = home, q
    now = datetime.now()
    try:
        for st in pub.STATUSES:
            (home / ".weekly-publish-last").write_text(f"{now.isoformat(timespec='seconds')} {st} 細節——pull 前要人處理\n", encoding="utf-8")
            n = sum(1 for i in scan._inbox_sync(tmp_path) if "weekly-publish-last" in i["source"])
            assert n == (1 if st in pub.STATUSES_NEEDING_HUMAN else 0), (st, n)
        rows = [json.dumps({"at": (now - timedelta(hours=40)).isoformat(), "kind": "protected-path-written", "message": "罕見"})]
        rows += [json.dumps({"at": (now - timedelta(minutes=300 - i)).isoformat(), "kind": "budget-over", "message": "吵"}) for i in range(300)]
        (q / ".audit" / "alerts.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")
        titles = [i["title"] for i in scan._inbox_runner(now)]
        assert any("protected-path-written" in t for t in titles), titles
        noisy = [t for t in titles if "budget-over" in t]
        assert len(noisy) == 1 and "300 次" in noisy[0], noisy
        (q / ".audit" / "alerts.jsonl").write_text("".join(
            json.dumps({"at": (now - timedelta(minutes=i)).isoformat(), "kind": f"k{i:03d}", "message": "m"}) + "\n" for i in range(250)), encoding="utf-8")
        assert sum(1 for t in (i["title"] for i in scan._inbox_runner(now)) if "一級告警" in t) == 250
        scan.INBOX_ALERT_MAX_BYTES = 2000
        clipped = [i for i in scan._inbox_runner(now) if "只看了最後這一段" in i["title"]]
        assert len(clipped) == 1, "告警檔被截時要明列一條"
        # 機械核可紀錄：不再只讀最後 3000 行——最早那張卡的判定在 3500 行之前也要讀得到；檔案被截時明列一條
        scan.INBOX_ALERT_MAX_BYTES = omax
        for d in ("backlog", "running", "review", "done"):
            (q / d).mkdir(parents=True, exist_ok=True)
        for m in ("mac", "windows", "cloud", "any"):
            (q / "ready" / m).mkdir(parents=True, exist_ok=True)
        (q / "backlog" / "B6-001.md").write_text(CARD_FIXTURE.replace("T1-001", "B6-001"), encoding="utf-8")
        audit = [json.dumps({"event": "auto-approve", "card_id": "B6-001", "status": "pending", "reasons": ["很早的理由"]})]
        audit += [json.dumps({"event": "tick", "n": i}) for i in range(3500)]
        (q / ".audit" / "runner.jsonl").write_text("\n".join(audit) + "\n", encoding="utf-8")
        b6 = [i for i in scan._inbox_queue(scan.scan_queue()) if "B6-001" in i["title"]]
        assert b6 and "很早的理由" in b6[0]["how"], b6
        scan.INBOX_ALERT_MAX_BYTES = 2000
        assert any("機械核可紀錄檔超過" in i["title"] for i in scan._inbox_queue(scan.scan_queue())), "紀錄檔被截時要明列一條"
    finally:
        scan.CLAUDE_HOME, scan.QUEUE_DIR, scan.INBOX_ALERT_MAX_BYTES = oc, oq, omax


def test_template_has_inbox():
    """畫面：頂端 🔔 標籤＋總院面板「要你處理」節＋獨立的收件匣面板，三者都在 template 裡。"""
    t = (scan.HERE / "template.html").read_text(encoding="utf-8")
    for needle in ('id="inboxchip"', 'kind==="inbox"', "要你處理", "inboxData()"):
        assert needle in t, needle


def test_healthcheck_reports_frozen_red(tmp_path):
    """舊缺口①：凍結清單轉紅要進健檢書（健檢在 24/7 主機每日跑），不是只寫在沒人看的 RUNNER-ALERT.md。"""
    import subprocess as sp
    from datetime import datetime
    qroot, broot = tmp_path / "queue", tmp_path / "books"
    for d in ("backlog", "running", "review", "done"):
        (qroot / d).mkdir(parents=True)
    for m in ("mac", "windows", "cloud", "any"):
        (qroot / "ready" / m).mkdir(parents=True)
    oq, ob, oc, ofz = scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME, scan._inbox_frozen
    scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME = qroot, broot, tmp_path / "claude-home"
    scan._inbox_frozen = lambda run=None: [scan._inbox_item("stop", "凍結清單轉紅 ⇒ 執行器每一輪都會拒跑", "處置…", "x")]
    try:
        rc = scan.run_healthcheck()
        book = broot / "健檢" / f"健檢-{datetime.now().strftime('%Y-%m-%d')}.md"
        assert rc == 2 and book.is_file() and "凍結清單轉紅" in book.read_text(encoding="utf-8"), rc
    finally:
        scan.QUEUE_DIR, scan.BOOKS_DIR, scan.CLAUDE_HOME, scan._inbox_frozen = oq, ob, oc, ofz


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td) / "r"
        repo.mkdir()
        def g(*a):
            subprocess.run(["git", "-C", str(repo), *a], check=True,
                           capture_output=True, text=True, encoding="utf-8")
        g("init", "-q")
        g("-c", "user.email=t@t", "-c", "user.name=t",
          "commit", "--allow-empty", "-q", "-m", NASTY)

        info = scan.scan_repo(repo)
        assert info["git_ok"], f"scan_repo failed: {info}"
        # F2：沒有 upstream 就要說沒有
        assert info["has_upstream"] is False, info
        assert "ahead" not in info and "behind" not in info, info
        # 髒字串要原樣留在資料層（顯示層才逸出）
        assert "</script>" in info["head"]["msg"], info["head"]

        # F1：內嵌後 script 區塊裡不得出現任何原始 HTML 標記，且 JSON 可無損還原
        data = {"msg": info["head"]["msg"]}
        html = scan.render_html(data, "/*__DATA__*/null")
        assert "</script" not in html and "<img" not in html and "<b>" not in html, html
        assert json.loads(html) == data, "escaped payload must round-trip"

        test_status_error_not_clean(repo)
        test_scan_gate_records(Path(td) / "gate")
        test_gate_fields_are_type_safe(Path(td) / "gate2")
        test_incomplete_records_excluded(Path(td) / "gate3")
        test_future_timestamps_excluded(Path(td) / "gate4")

    test_parse_portfolio()
    test_parse_live_portfolio()
    test_parse_budget()
    test_attribute_longest_prefix()
    test_template_escapes_gate_fields()
    test_governance_summary_no_data()
    test_guard_log_missing()
    with tempfile.TemporaryDirectory() as td2:
        test_guard_log_malformed(Path(td2))
        # 用仍存活的 td2（外層 td 的 context 已結束、目錄已被清理，
        # 在它底下建檔會留下沒人清的殘留——R7-F1）
        test_guard_log_time_discipline(Path(td2) / "gl")
        test_time_discipline_is_shared(Path(td2) / "td")
        test_zero_findings_is_rendered(Path(td2) / "zero")
    with tempfile.TemporaryDirectory() as td3:
        test_parse_card_display(Path(td3) / "cards")
        test_scan_queue_missing_and_live(Path(td3) / "q")
        test_scan_sessions(Path(td3) / "s")
        test_scan_targets_stamp(Path(td3) / "t")
        test_scan_books_missing_and_live(Path(td3) / "b")
        test_healthcheck_stale_and_clean(Path(td3) / "h")
        test_healthcheck_active_cap(Path(td3) / "cap")
        test_healthcheck_bad_graph_failsoft(Path(td3) / "bg")
    with tempfile.TemporaryDirectory() as td4:
        test_scan_repo_files(Path(td4) / "rf")
        test_publish_atomic(Path(td4) / "pub")
    with tempfile.TemporaryDirectory() as td5:
        test_inbox_manual(Path(td5) / "im")
        test_inbox_runner_states(Path(td5) / "ir")
        test_inbox_frozen(Path(td5) / "if")
        test_inbox_queue_items(Path(td5) / "iq")
        test_scan_inbox_failsoft_and_sorted(Path(td5) / "is")
        test_healthcheck_reports_frozen_red(Path(td5) / "ih")
        test_inbox_weekly_age(Path(td5) / "iw")
        test_inbox_redteam_regressions(Path(td5) / "irt")
        test_inbox_codex_r2_regressions(Path(td5) / "icx")
        test_inbox_scrub_before_clip(Path(td5) / "isc")
        test_inbox_no_silent_cap(Path(td5) / "inc")
        test_inbox_weekly_statuses_and_alert_window(Path(td5) / "iwa")
    test_template_has_inbox()
    test_graph_live_reload_present()
    test_deadline_boundaries()
    test_main_end_to_end()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print("[test_scan] OK: sessions(v1.5) + F1 script-escape + F2 upstream flag "
          "+ R3F1 status-error + parse_portfolio(fixture/live) + main() e2e")
    return 0

def test_scan_repo_files(tmp: Path):
    """辦公室視圖 ⑤ 的資料源：檔案樹要照規則建（隱藏/雜訊目錄跳過、cap 截斷有標記），
    非 git 目錄 → changed 必須是空清單而不是例外（fail-soft）。"""
    tmp.mkdir(parents=True)
    (tmp / "src").mkdir(); (tmp / "src" / "a.py").write_text("x", encoding="utf-8")
    (tmp / ".git").mkdir(); (tmp / "__pycache__").mkdir()   # 兩者都不得出現在樹裡
    (tmp / "README.md").write_text("x", encoding="utf-8")
    out = scan.scan_repo_files(tmp)
    names = [t["n"] for t in out["tree"]]
    assert "src/" in names and "README.md" in names, names
    assert ".git/" not in names and "__pycache__/" not in names, names
    src = next(t for t in out["tree"] if t["n"] == "src/")
    assert src["k"] == ["a.py"], src
    assert out["changed"] == [], "非 git 目錄要回空 changed，不是炸掉"
    assert out["truncated"] is False, out
    # cap：塞超過上限的頂層檔案 → 必須標 truncated
    many = tmp / "many"; many.mkdir(parents=True)
    for i in range(scan.FILE_TREE_CAP + 5):
        (many / f"f{i:02d}.txt").write_text("x", encoding="utf-8")
    out2 = scan.scan_repo_files(many)
    assert len(out2["tree"]) == scan.FILE_TREE_CAP and out2["truncated"] is True, \
        (len(out2["tree"]), out2["truncated"])


if __name__ == "__main__":
    raise SystemExit(main())
