# hq — 24 小時無人值守的自動化工作中樞

> 作者：鄒昊寧（Hao Ning Chou）｜長庚大學電子工程學系 學士（2026）
> 這是我個人「hq」系統的**公開展示版**：只收錄程式與說明，私人資料已移除，專案清單換成虛構的範例資料。

**一句話**：把 AI 代理要做的工作，變成一條有核可、有鎖、有緊急停止、可追溯的「任務生產線」，在一台 24 小時開機的主機上依排程自動執行。

*English summary: a personal job-orchestration hub that runs AI-agent work as a queue with an explicit state machine, approval gates, a cross-machine lease lock, a kill switch and per-run receipts, scheduled on an always-on Windows host, plus a live dashboard. Written mostly in Python; comments are in Traditional Chinese.*

---

## 1. 五院接力：工作怎麼流動

工作由五個分工單位（「院」）接力完成，各院是排程啟動的 AI 工作者，各自只做自己那一段：

```mermaid
flowchart LR
    P[規劃院<br/>把問題寫成任務卡] --> E[執行院<br/>依排程領卡、在隔離副本裡施工]
    E --> V[驗證院<br/>獨立審查成果、跑檢查]
    V --> H[健檢院<br/>每日巡檢各專案與系統狀態]
    H --> A[分析院<br/>每週比對目標與現況、產週報]
    A --> P
    U((人)) -. 只處理 AI 不能決定的事 .-> P
```

- 任何 AI 無法自己決定的事（花錢、對外發送、方向取捨）不會自己做，而是寫成「A／B＋建議」丟給人決定。
- 工作者的指示書正本在 [`ops/workers/`](ops/workers/)。

## 2. 任務佇列：一張卡的生命週期

每項工作是一張「任務卡」（Markdown 檔），在資料夾之間移動，資料夾就是狀態：

```mermaid
stateDiagram-v2
    [*] --> backlog: 規劃院開卡
    backlog --> ready: 核可（人或低風險自動核可）
    backlog --> cancelled: 撤案（必填理由）
    ready --> running: 執行院領卡（先取得租約鎖）
    running --> review: 收工，成果待人審查合併
    running --> done: 收工，直接完成
    done --> [*]
```

收工時帳本記一筆「已消費」，同一張卡不能重跑第二次（防重放）。

唯一的判定器是 [`queue/queue_gate.py`](queue/queue_gate.py)：卡片格式、核可帳本、緊急停止、領卡，全部由它判斷，**判斷不了就拒絕（fail-closed）**。

## 3. 安全設計（跟實驗室儀器自動化同一類問題）

| 問題 | 做法 | 程式 |
|---|---|---|
| 兩個程式同時搶同一件事 | 跨機器**租約鎖**：同一任務同時只准一台機器執行；租約有期限，逾期要由人在終端機上接手，不會被程式默默搶走 | [`queue/lease.py`](queue/lease.py) |
| 沒人看著時做了不該做的事 | **核可閘**：卡片沒核可就不跑；低風險卡要通過十一條政策才能自動核可，任一條不過就留給人 | [`queue/queue_gate.py`](queue/queue_gate.py)、[`targets/check_approval.py`](targets/check_approval.py) |
| 出事時要能立刻停 | **緊急停止開關**：放一個 `queue/HALT` 檔，下一輪就全部停止 | [`queue/README.md`](queue/README.md) |
| 驗證用的腳本被偷偷改掉 | **凍結清單**：執行驗證腳本前比對它的雜湊值（檔案指紋），對不上就拒跑 | [`queue/frozen.py`](queue/frozen.py) |
| 事後查不出發生什麼 | 每次核可留**收據**（進版本控制、可追溯）；儀表板只輸出工具名與安全摘要，不輸出秘密 | [`queue/queue_gate.py`](queue/queue_gate.py)、[`dashboard/live.py`](dashboard/live.py) |

這些對應到實驗室裡的：儀器不能被兩支程式同時操作、未確認的流程不能啟動、要有急停、執行紀錄要能追溯。

## 4. 週檢與儀表板

- [`weekly/weekly.py`](weekly/weekly.py)：每週日自動比對「目標」與「現況」，產生週報，並把差距開成草稿任務卡（有去重與數量上限，不會把佇列塞爆）。
- [`dashboard/`](dashboard/)：本機網頁儀表板。中央是總部、五院各一座島，**島上的小人＝此刻真的在跑的 AI 工作**，點一下可看它最近在做什麼。

```bash
python dashboard/scan.py            # 產生儀表板（data.json、hq.html；這兩個檔含本機資訊，已列入 .gitignore）
python dashboard/serve.py           # 開本機網頁伺服器；網址加 ?demo=1 會顯示假的小人示範
```

## 5. 部署：Windows 常開主機

[`ops/windows-host/`](ops/windows-host/) 是在 24 小時主機上安裝與驗收排程服務的腳本（儀表板、每日健檢、每週週檢），以 Windows 工作排程器執行，並用 `run_hidden.vbs` 避免跳出終端機視窗。

## 6. 測試

```bash
python queue/queue_gate.py --self-test   # 判定案＋「換回舊實作必須變紅」的牙齒證明
python dashboard/test_live.py
python dashboard/test_scan.py
```

在 Windows（Python 3.14）實跑結果，2026-12-15：

- `dashboard/test_live.py`、`dashboard/test_scan.py`：全部通過。
- `queue_gate.py --self-test`：判定案 109／110 通過。唯一失敗的 t87 需要建立符號連結，Windows 一般帳號沒有這個權限（WinError 1314）；私人原始版本在同一台機器上結果相同，不是展示版改動造成的。

## 7. 誠實邊界

- 本系統以 AI 輔助開發（Claude、Codex）。系統架構、安全規則、驗收標準由我決定；重要改動都經過獨立審查與測試才上線。
- 「執行院」的領卡程式（runner）與防誤操作的 hook 在另一個私人 repo，沒有收錄；這裡只有佇列、判定器與介面。
- 展示版的 `PORTFOLIO.md` 與 `dashboard/graph.json` 是虛構的範例資料；`test_scan.py` 有一處原本寫死「真實專案數 ≥10」，改成「每個範例專案都要拿到狀態」，語意不變。
- 原始註解提到的部分內部文件（審查紀錄、規格書）沒有收錄。

## 相關

- 自走車專題（STM32＋ROS 2）：https://github.com/hnchou0502/ackermann-slam-robot
