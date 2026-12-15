# -*- coding: utf-8 -*-
"""ops/workers/stamp.py — 五院工作者的「上次執行」戳記（規格＝docs/UI改版規格_HQ群島_2026-12-01.md §5）。

**為什麼**：Task Scheduler 經 run_hidden.vbs 跑的程式沒有主控台、Claude App 排程是全新 session，
兩種都沒有地方讓儀表板看到「上次什麼時候跑、結果如何」。每個工作者開頭與結尾各呼叫一次本檔，
儀表板（與 verify-hq-services.ps1）讀 `%USERPROFILE%\\.hq\\runs\\<worker-id>.json` 就知道。

檔案格式（固定四個鍵，不加別的）：
    {"id": "HQ-daily-healthcheck", "last_start": "2026-12-01T09:30:01+08:00",
     "last_end": "2026-12-01T09:30:07+08:00", "rc": 0}
  - 時間＝ISO 8601、含時區、到秒。
  - `start` 只更新 last_start，**保留上一輪的 last_end／rc**（跑到一半也看得到上次結果）。
    ⇒ 「正在跑」＝ last_end 為 null，或 last_end 早於 last_start。
  - `end` 更新 last_end 與 rc（rc 必填，整數；Windows 的負數結束碼照收）。
  - 原子寫入：同目錄暫存檔 → fsync → os.replace（讀的人只會看到舊的或新的完整檔）。
    Windows 上讀者剛好開著檔時 replace 會被拒，重試 10 次（共約 0.5 秒）。

用法：
    python ops/workers/stamp.py <worker-id> start
    python ops/workers/stamp.py <worker-id> end <rc>
    python ops/workers/stamp.py <worker-id> show        # 唯讀：印出那份 JSON（沒有就印 null）
    python ops/workers/stamp.py --self-test
位置覆寫（測試用）：參數 `--state-dir <目錄>` ＞ 環境變數 `HQ_STATE_DIR` ＞ 預設 `~/.hq`。
（.cmd 包裝也認 HQ_STATE_DIR，兩邊才會寫到同一處。）

邊界：只寫 `<state-dir>/runs/` 底下一個檔；不碰 repo、不碰 ~/.claude。stdlib only。
結束碼：0＝成功、1＝寫不進去、2＝用法錯。戳記失敗不該拖垮工作者——呼叫端照樣做自己的事。
"""
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

KEYS = ("id", "last_start", "last_end", "rc")
WORKER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")   # 不收 . / \ 與空白：檔名＝id，防路徑穿越
RC_RE = re.compile(r"^-?[0-9]{1,10}$")
USAGE = ("用法：stamp.py <worker-id> start | end <rc> | show   [--state-dir <目錄>]\n"
         "      stamp.py --self-test")


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def state_dir(override=None) -> Path:
    if override:
        return Path(override)
    env = os.environ.get("HQ_STATE_DIR", "").strip()
    return Path(env) if env else Path.home() / ".hq"


def runs_path(worker_id: str, base: Path) -> Path:
    return base / "runs" / f"{worker_id}.json"


def read_record(path: Path, worker_id: str) -> dict:
    """讀現有戳記；不存在或壞掉＝從空白開始（壞檔會被下一次寫入蓋掉，並在 stderr 說一聲）。"""
    blank = {"id": worker_id, "last_start": None, "last_end": None, "rc": None}
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return blank
    except OSError as e:
        print(f"[stamp] ⚠️ 讀不到舊戳記（{type(e).__name__}），從空白開始", file=sys.stderr)
        return blank
    try:
        old = json.loads(raw)
        if not isinstance(old, dict):
            raise ValueError("不是 JSON 物件")
    except ValueError as e:
        print(f"[stamp] ⚠️ 舊戳記格式壞了（{e}），從空白開始", file=sys.stderr)
        return blank
    rec = dict(blank)
    for k in ("last_start", "last_end"):
        if isinstance(old.get(k), str):
            rec[k] = old[k]
    if isinstance(old.get("rc"), int) and not isinstance(old.get("rc"), bool):
        rec["rc"] = old["rc"]
    return rec


def atomic_write(path: Path, rec: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps({k: rec[k] for k in KEYS}, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(10):
            try:
                os.replace(tmp, str(path))
                return
            except PermissionError:          # Windows：讀者正開著目標檔
                if attempt == 9:
                    raise
                time.sleep(0.05)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def stamp(worker_id: str, action: str, rc=None, base=None) -> dict:
    path = runs_path(worker_id, state_dir(base))
    rec = read_record(path, worker_id)
    if action == "start":
        rec["last_start"] = now_iso()
    elif action == "end":
        rec["last_end"] = now_iso()
        rec["rc"] = int(rc)
    else:
        raise ValueError(action)
    atomic_write(path, rec)
    return rec


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")    # Windows 主控台 cp950 防呆；輸出常被導進 log
        except Exception:
            pass
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--self-test"]:
        return self_test()
    base = None
    if "--state-dir" in args:
        i = args.index("--state-dir")
        if i + 1 >= len(args):
            print(USAGE, file=sys.stderr)
            return 2
        base = args[i + 1]
        del args[i:i + 2]
    if len(args) < 2 or not WORKER_ID_RE.match(args[0]):
        print(USAGE, file=sys.stderr)
        return 2
    wid, action = args[0], args[1]
    if action == "show" and len(args) == 2:
        path = runs_path(wid, state_dir(base))
        rec = read_record(path, wid) if path.exists() else None
        print(json.dumps(rec, ensure_ascii=False))
        return 0
    if action == "start" and len(args) == 2:
        rc = None
    elif action == "end" and len(args) == 3 and RC_RE.match(args[2]):
        rc = args[2]
    else:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        rec = stamp(wid, action, rc, base)
    except OSError as e:
        print(f"[stamp] ⛔ 寫不進戳記：{type(e).__name__}: {e}", file=sys.stderr)
        return 1
    when = rec["last_start"] if action == "start" else rec["last_end"]
    tail = "" if action == "start" else f" rc={rec['rc']}"
    print(f"[{when}] {wid} {action}{tail}")
    return 0


def self_test() -> int:
    cases = []

    def case(name, ok):
        cases.append((name, bool(ok)))

    iso_re = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$")
    with tempfile.TemporaryDirectory(prefix="hq-stamp-test-") as td:
        p = runs_path("t-1", Path(td))
        case("start 回 0", main(["t-1", "start", "--state-dir", td]) == 0)
        rec = json.loads(p.read_text(encoding="utf-8"))
        case("只有四個鍵、順序固定", list(rec) == list(KEYS))
        case("id 正確", rec["id"] == "t-1")
        case("last_start 是含時區的 ISO 8601", bool(iso_re.match(rec["last_start"] or "")))
        case("第一次 start：last_end／rc 為 null", rec["last_end"] is None and rec["rc"] is None)
        case("end 回 0", main(["t-1", "end", "0", "--state-dir", td]) == 0)
        rec = json.loads(p.read_text(encoding="utf-8"))
        case("end 寫入 rc=0（整數）", rec["rc"] == 0 and type(rec["rc"]) is int)
        case("last_end 是含時區的 ISO 8601", bool(iso_re.match(rec["last_end"] or "")))
        first_end = rec["last_end"]
        case("第二次 start 回 0", main(["t-1", "start", "--state-dir", td]) == 0)
        rec = json.loads(p.read_text(encoding="utf-8"))
        case("start 保留上一輪的 last_end 與 rc", rec["last_end"] == first_end and rec["rc"] == 0)
        case("負數結束碼照收", main(["t-1", "end", "-1073741510", "--state-dir", td]) == 0
             and json.loads(p.read_text(encoding="utf-8"))["rc"] == -1073741510)
        case("壞 id（路徑穿越）＝2", main(["../x", "start", "--state-dir", td]) == 2)
        case("壞 id（含點）＝2", main(["a.b", "start", "--state-dir", td]) == 2)
        case("end 沒給 rc＝2", main(["t-1", "end", "--state-dir", td]) == 2)
        case("end 的 rc 不是整數＝2", main(["t-1", "end", "ok", "--state-dir", td]) == 2)
        case("未知動作＝2", main(["t-1", "stop", "--state-dir", td]) == 2)
        p.write_text("{壞掉的 json", encoding="utf-8")
        case("舊檔壞掉也能寫（回 0）", main(["t-1", "start", "--state-dir", td]) == 0)
        rec = json.loads(p.read_text(encoding="utf-8"))
        case("壞檔被換成合法戳記", rec["id"] == "t-1" and rec["rc"] is None)
        case("沒有殘留暫存檔", not list((Path(td) / "runs").glob("*.tmp")))
        old_env = os.environ.get("HQ_STATE_DIR")
        os.environ["HQ_STATE_DIR"] = str(Path(td) / "via-env")
        try:
            case("HQ_STATE_DIR 覆寫生效", main(["t-2", "start"]) == 0
                 and (Path(td) / "via-env" / "runs" / "t-2.json").is_file())
        finally:
            if old_env is None:
                os.environ.pop("HQ_STATE_DIR", None)
            else:
                os.environ["HQ_STATE_DIR"] = old_env
        case("show 不存在的 id 回 0", main(["nobody", "show", "--state-dir", td]) == 0)
    bad = 0
    for name, ok in cases:
        print(f"  {'✅' if ok else '❌'} {name}")
        bad += 0 if ok else 1
    print("stamp self-test：" + ("全綠" if bad == 0 else f"{bad} 案失敗"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
