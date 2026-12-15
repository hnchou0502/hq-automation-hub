# -*- coding: utf-8 -*-
"""ops/workers/repo_survey.py — 健檢長／分析官用的**唯讀** repo 巡檢表（一支固定腳本，給排程白名單用）。

**為什麼要有這支**：Claude App 排程是無人值守的，任何沒登記在白名單的 Bash 指令都會跳權限視窗、
整場卡住，還會擋掉之後每一天（memory `scheduled-tasks-no-adhoc-bash`、`mac-scheduled-task-silent-miss`）。
與其讓健檢長對每個 repo 臨時組 `git -C <路徑> status` 指令，不如做成一支固定腳本，白名單只登記這一條。

它做什麼（全部唯讀）：workspace（預設＝hq 的上一層）底下每個 git repo，最多 12 個：
  - `git --no-optional-locks status --porcelain=v1 -b`：分支／上游、ahead／behind（**以上次 fetch 為準，不 fetch**）、
    未提交與未追蹤的檔案**數量**（不印檔名、不印內容）
  - `git log -1 --format=%cs`：最後一次 commit 的日期
  - CLAUDE.md 開頭 4KB 裡的「最後更新：YYYY-MM-DD」與距今天數
順序＝hq、claude-harness、targets/ 有目標書的專案、其他 repo（字母序）；超過上限的列在「略過」。

它**不**做：fetch／pull／commit／寫任何檔；`--no-optional-locks` 連 index 的 stat 快取都不回寫。
用法：
    python ops/workers/repo_survey.py            # 表格（給人和 Claude 讀）
    python ops/workers/repo_survey.py --json     # 機器可讀
    python ops/workers/repo_survey.py --workspace D:/other --max 12
結束碼：0＝有產出（個別 repo 失敗會寫在那一列）、2＝用法錯。stdlib only。
"""
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent          # .../hq/ops/workers
HQ_ROOT = HERE.parent.parent                     # .../hq
MAX_REPOS = 12
GIT_TIMEOUT = 20                                 # 秒／每個 git 呼叫
UPDATED_RE = re.compile(r"最後更新[：:]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})")
BRANCH_RE = re.compile(r"^## (?P<head>.+?)(?:\.\.\.(?P<up>\S+))?(?: \[(?P<track>[^\]]+)\])?$")


def _git(repo: Path, *args):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"})
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(repo), *args],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=GIT_TIMEOUT, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        return None, type(e).__name__
    if r.returncode != 0:
        return None, (r.stderr.strip().splitlines() or ["git 失敗"])[0][:120]
    return r.stdout, None


def ordered_repos(workspace: Path, limit: int):
    """回 (要看的 repo 清單, 略過的名字)。"""
    try:
        found = sorted(p.name for p in workspace.iterdir() if p.is_dir() and (p / ".git").exists())
    except OSError:
        return [], []
    targets = sorted(p.stem for p in (HQ_ROOT / "targets").glob("*.md") if p.stem.lower() != "readme")
    order = []
    for name in ["hq", "claude-harness", *targets, *found]:
        if name in found and name not in order:
            order.append(name)
    return [workspace / n for n in order[:limit]], order[limit:]


def survey_repo(repo: Path, today: date) -> dict:
    row = {"repo": repo.name, "branch": None, "upstream": None, "ahead": 0, "behind": 0,
           "changed": None, "untracked": None, "last_commit": None,
           "claude_md_updated": None, "claude_md_age_days": None, "error": None}
    out, err = _git(repo, "status", "--porcelain=v1", "-b", "--untracked-files=normal")
    if out is None:
        row["error"] = f"status：{err}"
    else:
        lines = out.splitlines()
        if lines and lines[0].startswith("## "):
            m = BRANCH_RE.match(lines[0])
            if m:
                row["branch"], row["upstream"] = m.group("head"), m.group("up")
                for part in (m.group("track") or "").split(","):
                    part = part.strip()
                    if part.startswith("ahead "):
                        row["ahead"] = int(part[6:] or 0)
                    elif part.startswith("behind "):
                        row["behind"] = int(part[7:] or 0)
                    elif part == "gone":
                        row["upstream"] = (row["upstream"] or "") + "（上游已不存在）"
            lines = lines[1:]
        row["untracked"] = sum(1 for ln in lines if ln.startswith("??"))
        row["changed"] = sum(1 for ln in lines if ln and not ln.startswith("??") and not ln.startswith("!!"))
    out, err = _git(repo, "log", "-1", "--format=%cs")
    if out is not None and out.strip():
        row["last_commit"] = out.strip()
    elif err and not row["error"]:
        row["error"] = f"log：{err}"
    try:
        with open(repo / "CLAUDE.md", "r", encoding="utf-8", errors="replace") as f:
            head = f.read(4096)
        m = UPDATED_RE.search(head)
        if m:
            row["claude_md_updated"] = m.group(1)
            try:
                row["claude_md_age_days"] = (today - date.fromisoformat(m.group(1))).days
            except ValueError:
                pass
        else:
            row["claude_md_updated"] = "（找不到「最後更新」）"
    except FileNotFoundError:
        row["claude_md_updated"] = "（沒有 CLAUDE.md）"
    except OSError as e:
        row["claude_md_updated"] = f"（讀不到：{type(e).__name__}）"
    return row


def render_table(rows, skipped, workspace, started, elapsed, limit=MAX_REPOS) -> str:
    out = [f"# repo 巡檢（唯讀；不 fetch；ahead/behind＝上次 fetch 時的追蹤分支）{started}",
           f"workspace：{workspace}", "",
           "| repo | 分支 → 上游 | ahead | behind | 未提交 | 未追蹤 | 最後 commit | CLAUDE.md 最後更新（天前） | 錯誤 |",
           "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        br = f"{r['branch'] or '?'} → {r['upstream'] or '（無上游）'}"
        upd = r["claude_md_updated"] or "—"
        if r["claude_md_age_days"] is not None:
            upd += f"（{r['claude_md_age_days']}）"
        out.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            r["repo"], br, r["ahead"], r["behind"],
            "—" if r["changed"] is None else r["changed"], "—" if r["untracked"] is None else r["untracked"],
            r["last_commit"] or "—", upd, r["error"] or ""))
    if not rows:
        out.append("| （workspace 不存在或底下沒有 git repo——這本身就是異常） |  |  |  |  |  |  |  |  |")
    out.append("")
    out.append(f"略過（超過上限 {limit}）：{'、'.join(skipped)}" if skipped else "略過：無")
    out.append(f"耗時 {elapsed:.1f} 秒")
    return "\n".join(out)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")    # Windows 主控台 cp950 防呆
        except Exception:
            pass
    args = list(sys.argv[1:] if argv is None else argv)
    workspace, limit, as_json = HQ_ROOT.parent, MAX_REPOS, False
    try:
        while args:
            a = args.pop(0)
            if a == "--json":
                as_json = True
            elif a == "--workspace":
                workspace = Path(args.pop(0))
            elif a == "--max":
                limit = int(args.pop(0))
                if not 1 <= limit <= 30:
                    raise ValueError
            else:
                raise ValueError
    except (IndexError, ValueError):
        print("用法：repo_survey.py [--json] [--workspace <目錄>] [--max <1-30>]", file=sys.stderr)
        return 2
    t0 = time.monotonic()
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    repos, skipped = ordered_repos(workspace, limit)
    today = date.today()
    rows = [survey_repo(r, today) for r in repos]
    elapsed = time.monotonic() - t0
    if as_json:
        print(json.dumps({"generated_at": started, "workspace": str(workspace), "repos": rows,
                          "skipped": skipped, "elapsed_sec": round(elapsed, 1)}, ensure_ascii=False, indent=1))
    else:
        print(render_table(rows, skipped, workspace, started, elapsed, limit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
