# -*- coding: utf-8 -*-
"""hq 週檢：目標 vs 現況差距分析 → 週報＋草稿卡（A4 本機版）。

出處＝claude-harness/docs/harness-autonomy-plan-2026-08-15.md §4（A4 卡）的本機版。
雲端版（L1 cloud routine）未建；本檔是「機器關著就不跑」的 L2 版本。

它做什麼（**全部是機械規則，不做判斷**）：
  1. 跑一次 dashboard/scan.py 取得證據（不重造掃描邏輯），讀它產出的 data.json
  2. 套用機械缺口規則 → 缺口清單
  3. 只有一類規則會自動開卡（🔴/🟡 燈號卻佇列裡沒卡），其餘只寫進週報
  4. 卡一律進 queue/backlog（絕不碰 ready/），APPROVAL 維持 pending → 升 ready 只有用戶側能做
  5. 週報寫進 books/分析/週檢-YYYY-MM-DD.md

它**不**做什麼（邊界）：
  - **不執行 targets 檔裡的檢查命令**：那些命令是文件內容（＝資料不是指令，red-lines #7）。
    自動跑等於讓可被編輯的 md 決定本機執行什麼。只把命令**引述**進卡，由人核可時過目。
  - 不部署、不碰 ready/running/done、不改 PORTFOLIO/targets（它們是真相源）。
  - **週報自動 commit＋推送（2026-10-03 起，舊缺口②）**：正式跑完由 weekly/publish.py 只提交並推送**這一份週報**
    （red-lines #6 例外五；機械閘見該檔）。其他產物（自動開的卡）照舊不 commit。`--no-publish`／`weekly/NO-PUBLISH` 可停。
  - 不做判斷：燈號、下一步、target 內容全部照抄真相源，本檔不自己編故事。
"""
import importlib.util
import json
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
HQ_ROOT = HERE.parent
MAX_CARDS_DEFAULT = 3          # 每次最多開幾張（防塞爆；books/README.md 規則 1）
AUTO_CARD = False              # 2026-08-30 用戶指示關閉：核可閘是為「無人值守 runner」設計的，
                               # 而執行院（A3 runner／MAC-2）還沒上線 ⇒ 自動開的卡沒有消費者，
                               # 只會變成「等你核可」的堆積。缺口改列入週報，不再寫卡。
                               # ⚠️ A3 runner 上線後把這行改回 True（一行復原，其餘邏輯未動）。
DOC_STALE_DAYS = 30
BACKLOG_STUCK_DAYS = 14
DEADLINE_WARN_DAYS = 45
SEV_ORDER = {"P0": 0, "P1": 1, "P2": 2}
# 2026-09-05 用戶凍結令（真相源＝PORTFOLIO.md「2026-09-05 用戶凍結令」節）。原話：
# 「凍結是我不會執行，不是你不執行，該紀錄的要紀錄，該維護的要維護」
# ⇒ 凍結期內這些專案有 AI 活動是**預期中的維護**，不是「凍結名實不符」；G3 對它們降級成備註。
# 到期（含當天）後本表自動失效，G3 回復原判。解凍要改這裡＋PORTFOLIO 兩處，不要只改一邊。
USER_FREEZE = {
    "until": "2026-11-29",
    "projects": ("trading-bot", "stock-bot", "ai-accounting", "ai-accounting-for-general",
                 "personal-finance", "ai-video"),
    "source": "PORTFOLIO.md §2026-09-05 用戶凍結令",
}


def _in_user_freeze(pid, today):
    try:
        until = datetime.strptime(USER_FREEZE["until"], "%Y-%m-%d").date()
    except ValueError:
        return False
    return pid in USER_FREEZE["projects"] and today.date() <= until


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Gap:
    """一個缺口。key＝穩定識別碼（用來跟已存在的卡去重），card=True 才會開卡。"""

    def __init__(self, key, sev, project, headline, evidence, card=False, user_only=False):
        self.key, self.sev, self.project = key, sev, project
        self.headline, self.evidence, self.card = headline, evidence, card
        self.user_only = user_only      # True＝只有用戶本人做得到（AI 只能備草稿），不進「下次 session 先做」

    def __repr__(self):
        return "<%s %s>" % (self.sev, self.key)


def _light(node):
    p = node.get("portfolio") or {}
    for k in ("🔴", "🟡", "🟢", "⏸️"):
        if k in (p.get("light") or ""):
            return k
    return None


def find_gaps(data, today):
    """機械規則。每條都只讀 data.json 已有的欄位——不猜、不外求。
    回傳 gaps（缺口）。凍結期的預期活動另走 find_notes()（備註，不算缺口）。"""
    gaps = []
    targets = data.get("targets") or {}
    tfiles = targets.get("files") or {}
    authority = targets.get("authority")

    for n in data.get("nodes", []):
        pid = n["id"]
        label = n.get("label", pid)
        p = n.get("portfolio") or {}
        if not p:
            continue                       # 不在 PORTFOLIO 總表裡（如 hq 自己）＝不管
        light = _light(n)
        t = tfiles.get(pid)

        # G1 target 未核可 → 該專案本週不產卡（A4 §4 規格），只報告
        target_ok = bool(t and t.get("state") == "approved")
        if authority and t and not target_ok:
            gaps.append(Gap("target-unapproved:" + pid, "P1", label,
                            "目標書未核可（判定＝%s）→ 本週不為它開任何卡" % t.get("state"),
                            "targets/%s.md 第 3 行戳記：%s" % (pid, t.get("stamp"))))
        if authority and not t:
            gaps.append(Gap("target-missing:" + pid, "P2", label,
                            "沒有目標書 → 無從做差距分析",
                            "targets/ 下找不到 %s.md" % pid))

        # G2 燈號亮但佇列裡沒卡 → 開卡（唯一會自動開卡的規則）
        if light in ("🔴", "🟡") and target_ok:
            sev = "P0" if light == "🔴" else "P1"
            # AI 週預算 0＝PORTFOLIO 明寫「用戶本人動作、AI 只能備草稿」（如 GRE／教授信）
            # ⇒ 不是「下次 session 先做」能做掉的事，標 user_only 放進「需你決定」
            uo = ((n.get("budget_check") or {}).get("budget") == 0)
            gaps.append(Gap("light:" + pid, sev, label,
                            "%s 但佇列裡沒有對應的卡：%s%s" % (
                                light, (p.get("next") or "")[:70],
                                "（用戶本人動作，AI 只能備草稿）" if uo else ""),
                            "PORTFOLIO（%s）下一步欄" % data.get("portfolio_date"),
                            card=not uo, user_only=uo))

        # G3 已凍結卻還在動 → 要人判斷，不開卡。
        #    例外：用戶凍結令期間（USER_FREEZE）的活動＝預期中的 AI 維護 → 進 find_notes()，不算缺口
        act7 = ((n.get("ai_activity") or {}).get("7") or {}).get("msgs", 0)
        if light == "⏸️" and act7 > 0 and not _in_user_freeze(pid, today):
            gaps.append(Gap("frozen-active:" + pid, "P1", label,
                            "已標凍結，近 7 天卻有 %d 則 AI 活動 → 凍結名實不符" % act7,
                            "ai_activity proxy（非計費數字）"))

        # G4 文件發霉
        age = n.get("doc_age_days")
        if light != "⏸️" and isinstance(age, int) and age > DOC_STALE_DAYS:
            gaps.append(Gap("stale-doc:" + pid, "P2", label,
                            "CLAUDE.md 已 %d 天沒更新" % age,
                            "最後更新 %s" % n.get("claude_md_date")))

        # G5 staleness：本機未 push／工作樹髒（A4 §4 明列的過期資料對策）
        g = n.get("git") or {}
        if g.get("git_ok"):
            if g.get("ahead"):
                gaps.append(Gap("unpushed:" + pid, "P2", label,
                                "有 %d 個 commit 沒 push → 另一台看到的是舊的" % g["ahead"],
                                "本次分析基於本機狀態，不是 remote"))
            if g.get("dirty"):
                gaps.append(Gap("dirty:" + pid, "P2", label,
                                "工作樹有 %d 個未 commit 變更" % g["dirty"], "git status"))

        # G6 AI 週預算超標
        bc = n.get("budget_check") or {}
        if bc.get("over"):
            gaps.append(Gap("budget-over:" + pid, "P2", label,
                            "AI 週預算超標 %s/%s（%s）" % (bc["burn"], bc["budget"], bc.get("unit")),
                            "正確讀法＝這週做多了，不是預算訂太低（用戶 2026-08-11 裁決）"))

    # G7 期限逼近（graph.json 的期限是全域的，對不到專案 → 只報告不開卡）
    for d in data.get("deadlines", []):
        try:
            left = (datetime.strptime(d["date"], "%Y-%m-%d").date() - today.date()).days
        except (KeyError, TypeError, ValueError):
            continue
        if 0 <= left <= DEADLINE_WARN_DAYS:
            gaps.append(Gap("deadline:%s" % d.get("label"), "P1", "（全域）",
                            "%s 剩 %d 天（%s）" % (d.get("label"), left, d["date"]), "graph.json"))

    # G8 backlog 卡滯留。⚠️ 2026-08-30 改：訊息**收件人是 Claude 不是用戶**
    #     （原本寫「等你核可」＝把滯留這件事又轉成一件要用戶動手的事）
    q = data.get("queue") or {}
    for c in (q.get("states") or {}).get("backlog", []):
        mt = c.get("mtime")
        if not mt:
            continue
        try:
            days = (today.date() - datetime.strptime(mt, "%Y-%m-%d").date()).days
        except ValueError:
            continue
        if days > BACKLOG_STUCK_DAYS:
            gaps.append(Gap("backlog-stuck:%s" % c["file"], "P1", "（佇列）",
                            "%s 在 backlog 躺了 %d 天 → 下次 session 直接做掉或撤案"
                            % (c["file"], days),
                            "執行院未上線；別把滯留卡再變成要用戶核可的事"))
    if q.get("halt"):
        gaps.append(Gap("halt", "P0", "（佇列）", "HALT 旗標存在 → 佇列已停",
                        "確認是不是忘了解除"))
    return gaps


def find_notes(data, today):
    """備註（不是缺口）：凍結令期間各凍結專案的 AI 維護活動，列出來讓人看得到但不當異常。"""
    notes = []
    for n in data.get("nodes", []):
        pid = n["id"]
        if not _in_user_freeze(pid, today):
            continue
        act7 = ((n.get("ai_activity") or {}).get("7") or {}).get("msgs", 0)
        if act7 > 0:
            notes.append("%s：近 7 天 %d 則 AI 活動（凍結令＝用戶不執行、AI 照舊維護；到期 %s）"
                         % (n.get("label", pid), act7, USER_FREEZE["until"]))
    return notes


def render_card(gap, node, data):
    """把缺口寫成一張合規的卡。**內容全部來自真相源**（PORTFOLIO 下一步／targets），
    本函式不自己編步驟；步驟只寫「怎麼把它變成可驗證的卡」這種程序性內容。"""
    pid = gap.key.split(":", 1)[1]
    p = node.get("portfolio") or {}
    label = node.get("label", pid)
    nxt = (p.get("next") or "").strip()
    dirty = (node.get("git") or {}).get("dirty")
    repo_state = ("工作樹乾淨" if not dirty
                  else "有 %d 個未 commit 變更，先處理" % dirty)
    cid = "W-%s-light" % pid
    body = """# {cid} 推進 {label}：{short}

<!-- APPROVAL: pending -->

```card-meta
id: {cid}
machine: any
autonomy: draft-only
budget: turns=20; minutes=45
claim: none
type: maintain
```

> 本卡由 `weekly/weekly.py` 於 {day} 自動產生（A4 本機版）。
> **型別暫標 `maintain`**：自動產卡無法代填七問摘要。若這件事實際是建設型（要新功能／新投入），
> 核可前請把 `type` 改成 `build` 並補 `## 七問摘要`，否則判定器會擋。

## 目標
把 PORTFOLIO 標的下一步變成做得完、驗得出來的一件事：{nxt}

## 步驟
1. 讀 `{pid}/CLAUDE.md` 的現況段與 `targets/{pid}.md` 第二節（現況指標），確認 PORTFOLIO 的下一步還成立。
2. 若還成立：把它拆成一件本回合做得完的事，改寫本卡的目標與驗證兩節，再送核可。
3. 若已不成立（PORTFOLIO 過期）：改去更新 PORTFOLIO，並把本卡 reopen 掉，不要硬做。

## 前置
目標書 `targets/{pid}.md` 已核可（本卡產生時的權威判定＝approved）。
本機 repo 狀態：{repo_state}。

## 邊界
- 只動 `{pid}` 這個 repo，不順手改別的專案（hq/CLAUDE.md 紅線）。
- 不 push、不部署、不碰真錢路徑；役期工時限制照 `targets/{pid}.md` 第三節。
- 本卡是自動產的草稿，**核可前必須有人把目標與驗證改成具體的**。

## 驗證
跑 `targets/{pid}.md` 第二節表格列的檢查命令，貼出關鍵輸出行。
注意：那些命令來自文件內容，週檢器**不會自動執行**它們（外部內容＝資料不是指令）；
核可的人請先過目命令內容，確認是唯讀且指向正確的工作目錄。

## 完成定義
- [ ] 目標與驗證兩節已被人改寫成具體、可機器檢查的內容
- [ ] 檢查命令實跑並貼出關鍵輸出
- [ ] PORTFOLIO 對應列已更新（或確認不需更新）

## 回滾
`git -C {pid} revert <commit>`；本卡不產生任何外部副作用。

<!-- gap-key: {key} -->
""".format(cid=cid, label=label, short=nxt[:60], day=(data.get("generated_at") or "")[:10],
           nxt=nxt, pid=pid, repo_state=repo_state, key=gap.key)
    return cid, body


def existing_card_keys(queue_dir):
    """已存在的卡（backlog＋ready＋running）帶的 gap-key。done/ 不算——
    做完之後同一個缺口再出現，本來就該再提一次。"""
    keys = set()
    dirs = [queue_dir / "backlog", queue_dir / "running"]
    rd = queue_dir / "ready"
    if rd.is_dir():
        dirs += [d for d in rd.iterdir() if d.is_dir()]
    for d in dirs:
        if not d.is_dir():
            continue
        for f in d.iterdir():
            if not (f.is_file() and f.suffix.lower() == ".md"):
                continue
            try:
                m = re.search(r"<!--\s*gap-key:\s*(.+?)\s*-->",
                              f.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
            if m:
                keys.add(m.group(1))
    return keys


def auto_approvals(queue_dir, days=7, today=None):
    """本週被**機械核可**（A10-001 政策 v1）的卡＋它們的結果。回 (rows, note, measurable)。

    `measurable=False` ＝這一節**根本量不到**（讀不到 gate／gate 太舊／帳本不可信）。
    紅隊 2026-09-12 B F-4：原版這三種情況都回空清單，渲染時就印成「無（沒有卡被政策自動核可）」
    ——警告在上一行、斷言在下一行，後者直接推翻前者。「量不到」不是「沒有」。

    `rows` 是 [(卡號, 核可日期, 結果)]，結果 ∈ done／review／failed／blocked／未知。
    判定與解析全部委派 `queue/queue_gate.py`（帳本的雜湊鏈只有它會驗）——這裡**不自己解析帳本**，
    否則報表會變成第二套判定邏輯，兩邊遲早漂移。gate 太舊或帳本有問題就如實回一句 note，
    不假裝「本週沒有」（那是把「量不到」講成「沒事」）。"""
    today = (today or datetime.now()).date()
    try:
        gate = _load("hq_queue_gate", Path(queue_dir) / "queue_gate.py")
    except Exception as e:                                  # noqa: BLE001
        return [], "讀不到 queue_gate.py（%s）⇒ 本節無法產生" % type(e).__name__, False
    if not hasattr(gate, "auto_ledger_entries"):
        return [], "queue_gate.py 還沒有機械核可（A10-001）⇒ 本節不適用", False
    machine = gate.local_machine()
    entries, err = gate.load_ledger(gate.ledger_path(str(queue_dir), machine), machine)
    if err:
        return [], "核可帳本不可信（%s）⇒ 本節不出數字，請先看帳本" % err, False
    audit_rows, anote = _audit_rows(queue_dir)
    rows = []
    for e in gate.auto_ledger_entries(entries):
        try:
            d = gate.parse_iso(e.get("at", "")).date()
        except (ValueError, TypeError):
            d = None
        if d is None or (today - d).days > days:
            continue
        rows.append((e.get("card_id", "?"), d.isoformat(),
                     gate.card_result_from_audit(audit_rows, e.get("card_id")) or "未知"))
    return sorted(rows), anote, True


def _audit_rows(queue_dir):
    """讀 runner 的 audit（結果欄位的來源）。壞行只跳過並回報，報表不因此中斷。"""
    p = Path(queue_dir) / ".audit" / "runner.jsonl"
    if not p.exists():
        return [], "runner 還沒跑過（沒有 .audit/runner.jsonl）"
    rows, bad = [], 0
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                bad += 1
    except OSError as e:
        return [], "audit 讀不到（%s）⇒ 結果欄位會顯示未知" % type(e).__name__
    return rows, ("audit 有 %d 行壞掉（已跳過）" % bad) if bad else ""


def render_auto_approvals(rows, note, measurable=True, days=7):
    """把機械核可清單渲染成一節（週報與 hq 健檢長報表共用同一份輸出）。

    `measurable=False` 時**不准印「無」**——那會把「量不到」講成「本週沒有」（紅隊 B F-4）。"""
    lines = ["", "## 機械核可的卡（近 %d 天）" % days, ""]
    if note:
        lines.append("- ⚠️ %s" % note)
    if not measurable:
        lines.append("- ⚠️ **本節無法量測，不代表本週沒有機械核可**——先處理上面那一行再看這一節。")
        return lines
    if not rows:
        lines.append("- 無（沒有卡被政策自動核可）")
        return lines
    lines.append("| 卡號 | 核可日 | 結果 |")
    lines.append("|---|---|---|")
    lines += ["| %s | %s | %s |" % r for r in rows]
    bad = [r for r in rows if r[2] in ("failed", "blocked")]
    if bad:
        lines.append("")
        lines.append("- ⚠️ 其中 %d 張失敗／受阻：%s。兩張就會觸發熔斷（機械核可自動停止，"
                     "旗標＝`~/.claude/.queue-runner-auto-suspended`；恢復＝人看過後先寫重設時間再移除旗標，"
                     "見 queue/README.md「機械核可」節——只移除旗標會被下一輪建回來）。"
                     % (len(bad), "、".join(r[0] for r in bad)))
    return lines


def build_report(gaps, created, suppressed, data, stamp, dry, notes=None):
    notes = notes or []
    p0 = [g for g in gaps if g.sev == "P0"]
    lines = ["# 週檢：%s（產出者：weekly/weekly.py，A4 本機版）" % stamp, "", "## 總結論", ""]
    lines.append("- 缺口 %d 條（P0 %d、P1 %d、P2 %d）"
                 % (len(gaps), len(p0), len([g for g in gaps if g.sev == "P1"]),
                    len([g for g in gaps if g.sev == "P2"])))
    lines.append("- 本次開卡 %d 張%s，抑制 %d 張"
                 % (len(created), "（乾跑，未實際寫入）" if dry else "", len(suppressed)))
    if AUTO_CARD:
        lines.append("- 卡全部進 `backlog/` 且戳記 pending——**要你在終端機 approve 才會動**")
    else:
        lines.append("- **本週不開卡**（`AUTO_CARD=False`，執行院未上線）"
                     "——缺口改列在「下次 session 先做」節，不需要你核可任何東西")
    if p0:
        lines.append("- ⚠️ 最該看的：%s" % p0[0].headline)
    lines += ["", "## 缺口清單", ""]
    for g in gaps:
        lines.append("- **%s**｜%s｜%s" % (g.sev, g.project, g.headline))
        lines.append("  <br>證據：%s" % g.evidence)
    lines += ["", "## 本次開卡", ""]
    lines += (["- `%s.md` ← %s" % (cid, g.headline) for g, cid in created] or ["- 無"])
    lines += ["", "## 未開卡（含原因，不靜默略過）", ""]
    lines += (["- %s：%s" % (g.project, r) for g, r in suppressed] or ["- 無"])
    if not AUTO_CARD:
        lines += ["", "## 下次 session 先做（給 Claude，不需用戶核可）", ""]
        _tip = "（用戶 2026-08-30 常設指示：互動 session 不走佇列，直接施工）"
        lines += ([("- **%s**：%s" % (g.project, g.headline))
                   for g in gaps if g.card and not g.user_only] or ["- 無"])
        lines.append("  <br>做法＝在該專案目錄開 session 直接做" + _tip)
    if notes:
        lines += ["", "## 凍結期 AI 維護活動（預期內，不算缺口）", ""]
        lines += ["- " + x for x in notes]
    # A10-001：機械核可的卡一律上報表——人不再是核可迴路裡的一站，但必須看得到發生了什麼。
    _rows, _note, _ok = auto_approvals(HQ_ROOT / "queue")
    lines += render_auto_approvals(_rows, _note, _ok)
    lines += ["", "## 需你決定", ""]
    for g in gaps:
        if g.user_only:
            lines.append("- **%s**：%s" % (g.project, g.headline))
    unpushed = [g for g in gaps if g.key.startswith("unpushed:")]
    if unpushed:
        lines.append("- **未 push 的 repo %d 個**：%s → 你說一聲「推」就推（red-lines #6）"
                     % (len(unpushed), "、".join("%s(%s)" % (g.project, g.headline.split(" 個")[0].replace("有 ", ""))
                                                for g in unpushed)))
    # 2026-12-01：這一節會被儀表板搬進用戶的收件匣（用戶：「我只有要看做不出決定的那些」）——只放真的要他拍板的事，
    # 不再附固定的說明文字（舊版兩行「見上方清單」「自動開卡已關閉」被當成兩件決定）
    if not any(g.user_only for g in gaps) and not unpushed:
        lines.append("- 無")
    if AUTO_CARD:
        lines.append("- backlog 的卡要不要升 ready（需實體終端機）")
    lines += ["",
              "## 資料新鮮度", "",
              "- 本報告基於**本機**狀態（掃描於 %s），不是 remote；" % data.get("generated_at"),
              "  上面標「沒 push」的專案，另一台機器看到的比這份還舊。", ""]
    return "\n".join(lines) + "\n"


def self_test():
    """機械核可那一節的判定案。本檔原本完全沒有自測（紅隊 2026-09-12 B F-4 順帶指出），
    所以 packet 的「刪掉這行 ⇒ 哪顆測試紅」表對報表是空的。這裡只釘住**會說謊的那一半**。"""
    cases = []

    def case(name, got, want):
        cases.append((name, got == want, got))

    hard = render_auto_approvals([], "帳本不可信", False)
    case("量不到時不准印「無」", any("無（沒有卡" in x for x in hard), False)
    case("量不到時要明說不代表沒有", any("不代表本週沒有" in x for x in hard), True)
    ok_empty = render_auto_approvals([], "", True)
    case("量得到且真的沒有 ⇒ 印無", any("無（沒有卡" in x for x in ok_empty), True)
    rows = render_auto_approvals([("M1-001", "2026-09-12", "failed"),
                                  ("M1-002", "2026-09-12", "done")], "", True)
    case("有失敗要提醒熔斷門檻", any("熔斷" in x for x in rows), True)
    case("表格列出每張卡", sum(1 for x in rows if x.startswith("| M1-")), 2)
    bad = 0
    for name, ok, got in cases:
        print("  %s %s%s" % ("✅" if ok else "❌", name, "" if ok else "  ← got=%r" % (got,)))
        bad += 0 if ok else 1
    print("weekly self-test：%s" % ("全綠" if bad == 0 else "%d 案失敗" % bad))
    return 0 if bad == 0 else 1


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--self-test" in argv:
        return self_test()
    dry = "--dry-run" in argv
    max_cards = MAX_CARDS_DEFAULT
    if "--max-cards" in argv:
        try:
            max_cards = int(argv[argv.index("--max-cards") + 1])
        except (IndexError, ValueError):
            print("--max-cards 需要一個整數")
            return 4

    scan = _load("hq_scan", HQ_ROOT / "dashboard" / "scan.py")
    if scan.main() != 0:                  # 重掃一次＝週報用的是當下事實，不是舊 data.json
        print("[週檢] scan.py 失敗，中止")
        return 4
    data = json.loads((HQ_ROOT / "dashboard" / "data.json").read_text(encoding="utf-8"))

    today = datetime.now()
    gaps = sorted(find_gaps(data, today), key=lambda g: (SEV_ORDER.get(g.sev, 9), g.key))
    notes = find_notes(data, today)
    nodes = {n["id"]: n for n in data.get("nodes", [])}
    queue_dir = HQ_ROOT / "queue"
    have = existing_card_keys(queue_dir)

    created, suppressed = [], []
    for g in [x for x in gaps if x.card]:
        pid = g.key.split(":", 1)[1]
        if not AUTO_CARD:
            suppressed.append((g, "自動開卡已關閉（執行院未上線）→ 改列入週報「下次 session 先做」"))
            continue
        if g.key in have:
            suppressed.append((g, "佇列裡已有同缺口的卡"))
            continue
        if len(created) >= max_cards:
            suppressed.append((g, "本次開卡上限 %d 張已滿" % max_cards))
            continue
        cid, body = render_card(g, nodes.get(pid, {}), data)
        dest = queue_dir / "backlog" / (cid + ".md")
        if dest.exists():
            suppressed.append((g, "%s.md 已存在" % cid))
            continue
        if not dry:
            dest.write_text(body, encoding="utf-8")
        created.append((g, cid))

    stamp = today.strftime("%Y-%m-%d")
    report = HQ_ROOT / "books" / "分析" / ("週檢-%s.md" % stamp)
    report_bytes = b""
    if not dry:
        report.parent.mkdir(parents=True, exist_ok=True)
        # 寫原始位元組（不做換行轉換）：publish.py 只推「內容雜湊＝這份位元組」的週報（舊缺口②；紅隊預審 2026-10-04）
        report_bytes = build_report(gaps, created, suppressed, data, stamp, dry, notes).encode("utf-8")
        report.write_bytes(report_bytes)

    print("[週檢] %s：缺口 %d 條、開卡 %d、抑制 %d、凍結期備註 %d%s"
          % (stamp, len(gaps), len(created), len(suppressed), len(notes),
             "（乾跑）" if dry else " -> %s" % report))
    if dry:
        for g in gaps:
            print("      %s | %-38s | %s" % (g.sev, g.key, g.headline[:80]))
    for g, cid in created:
        print("      + %s" % cid)
    for g in [x for x in gaps if x.sev == "P0"]:
        print("      P0 %s" % g.headline)
    primary = Path.home() / ".hq" / "primary-host"
    if not dry and "--no-publish" not in argv and not primary.is_file():
        # 2026-12-01 換班保險：24/7 主機改成 prodesk。同一時間只准一台推週報；舊主機（Victus）若之後 pull 到這支程式、
        # 排程又補跑，沒有這個標記檔就只寫本機、不推。標記由 ops/windows-host/install-hq-services.ps1 在主機上建立。
        print("[週檢] 週報推送：skipped——這台不是 24/7 主機（%s 不在），週報只寫在本機" % primary)
    elif not dry and "--no-publish" not in argv:
        # 舊缺口②（2026-10-03）：週報 commit＋推送，讓別台（Mac／手機）看得到；只推這一份週報（red-lines #6 例外五）
        import hashlib
        pub = _load("hq_weekly_publish", HERE / "publish.py")
        st, detail = pub.publish_report(HQ_ROOT, report, expected_sha256=hashlib.sha256(report_bytes).hexdigest(),
                                        expected_date=stamp)
        print("[週檢] 週報推送：%s——%s" % (st, detail))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
