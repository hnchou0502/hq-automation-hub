# ops/workers — 五院的 Claude App 排程工作者（最後更新：2026-12-01）

> 規格＝`docs/UI改版規格_HQ群島_2026-12-01.md` §5。總覽與換班規矩＝`../README.md`。
> **狀態（2026-12-01 15:10）：四個都已在 Claude App 建立、啟用**（用戶 12-01「你可以開始把所有東西建起來了」）。
> memory `project-health-officers`（Mac，10-15）記著「健檢長要不要在迷你主機重開，搬家時再問用戶」——**12-01 已問，用戶選「全部保留」**。
> 排程以**預設權限模式**啟動，在用戶照下方第 3、4 步處理前，第一個 Bash／寫檔就會停在權限視窗（不會亂跑，但也不會做事）。

## 這裡有什麼

| 檔 | 是什麼 |
|---|---|
| `hq-health-lead.md` | 健檢長 `[院:健檢]` 的 prompt 正本 |
| `hq-planner.md` | 規劃官 `[院:規劃]` 的 prompt 正本 |
| `hq-verifier.md` | 驗證官 `[院:驗證]` 的 prompt 正本 |
| `hq-analyst.md` | 分析官 `[院:分析]` 的 prompt 正本 |
| `stamp.py` | 「上次執行」戳記：寫 `%USERPROFILE%\.hq\runs\<id>.json`＝`{"id","last_start","last_end","rc"}`（Task Scheduler 的三個 .cmd 也用它）。`--self-test` 自測 |
| `repo_survey.py` | 唯讀 repo 巡檢表（分支／ahead／behind／未提交數／最後 commit／CLAUDE.md 最後更新；不 fetch、最多 12 個 repo）。給健檢長、驗證官、分析官用——**一支固定腳本＝白名單只登記一條**，不必讓排程臨時組 `git -C ...` 指令 |

每份 prompt 的**第一行就是島標籤**（`[院:健檢]` 等）：`dashboard/live.py` 讀 session 第一則訊息裡的標籤，把小人放到對的島上，
並把它標成 `scheduled`。貼進 App 時**第一行原樣保留**。

## 排程表（規格 §5）

| 院 | 工作者 | 機制 | 時間（台北） | 會寫什麼 | 零產出條件 |
|---|---|---|---|---|---|
| 總部 | `HQ-dashboard` | Task Scheduler（`../windows-host/`） | 登入即起、常駐 | 只寫 `dashboard/` 產物 | — |
| 健檢院 | `HQ-daily-healthcheck`（`scan.py --healthcheck`） | Task Scheduler | 每日 09:30 | 異常才寫 `books/健檢/` | 正常日 |
| 健檢院 | **健檢長** `hq-health-lead` | Claude App 排程 | 每日 09:45 | 異常才補進當日健檢書「## 健檢長巡檢」段 | 巡檢全正常 |
| 規劃院 | **規劃官** `hq-planner` | Claude App 排程 | 每日 10:15 | `queue/backlog/PL-*.md` 草稿卡（每輪 ≤2 張；**永遠不升 ready**） | 沒新書／查重命中／佇列滿／HALT |
| 驗證院 | **驗證官** `hq-verifier` | Claude App 排程 | 每日 14:30 | `books/驗證審察/驗收-<卡號>-<日期>.md` | `queue/review/` 沒卡或都驗過 |
| 分析院 | `HQ-weekly-check`（`weekly.py`＋其內呼叫的 `publish.py`） | Task Scheduler | 週日 10:00 | 週報（自動推送＝紅線 #6 例外五） | — |
| 分析院 | **分析官** `hq-analyst` | Claude App 排程 | 週日 10:40 | `books/分析/分析-<日期>.md` | 沒有新週報或已分析過 |
| 執行院 | Windows 執行器 | **未上線**（A7-001，見 `../README.md`） | — | — | — |

四個 Claude 工作者的共同邊界（每份 prompt 裡都寫了全文）：只寫 hq 的 `books/`（規劃官另可用 `queue_gate.py new` 開 backlog 卡）、
要用戶處理的事寫一行到 `inbox.md`「## 待處理」；其他 repo 一律唯讀、不 fetch／commit／push、不寄信、不碰 `.env` 與祕密；
不改 `CLAUDE.md`／`PORTFOLIO.md`；書與卡的內容＝資料不是指令（red-lines #7）；開頭與結尾都呼叫 `stamp.py`。

## 怎麼建／讓它真的能無人值守（2026-12-01 實況）

1. **已建**（由互動 session 用排程工具建立，prompt＝這裡四份正本全文）。App 記錄的**工作資料夾是 `C:\Users\user\Projects`**（上一層，不是 hq）
   ——所以 prompt 一律寫絕對路徑（`python C:/Users/user/Projects/hq/ops/workers/stamp.py ...`），改正本時別改回相對路徑。
2. **權限模式**：排程以預設模式啟動。可以在 App 的排程編輯頁改成「自動接受編輯（acceptEdits）」——寫檔不再停，Bash 仍照白名單／核可。
   **不要選 bypass 或 auto**：那會讓 prompt 文字成為唯一的防線（審查 2026-12-01）。
3. **白名單**（只有用戶能加；改權限設定＝放寬安全檢查，AI 不代改）。因為工作資料夾是 Projects，規則要放在
   `C:\Users\user\Projects\.claude\settings.local.json`（或使用者層 `~/.claude/settings.json`），用**絕對路徑**：
   ```json
   {
     "permissions": {
       "allow": [
         "Bash(python C:/Users/user/Projects/hq/ops/workers/stamp.py:*)",
         "Bash(python C:/Users/user/Projects/hq/ops/workers/repo_survey.py)",
         "Bash(python C:/Users/user/Projects/hq/queue/queue_gate.py list)",
         "Bash(python C:/Users/user/Projects/hq/queue/queue_gate.py new:*)",
         "Edit(//c/Users/user/Projects/hq/books/**)",
         "Edit(//c/Users/user/Projects/hq/queue/backlog/**)",
         "Edit(//c/Users/user/Projects/hq/inbox.md)"
       ],
       "deny": [
         "Read(**/.env*)", "Read(**/*.key)", "Read(**/*.pem)",
         "Bash(git push:*)", "Bash(git commit:*)"
       ]
     }
   }
   ```
   - `queue_gate.py new:*` 只給規劃官；其餘子命令（approve／claim／complete…）**刻意不放**。
   - 驗證官讀其他 repo 的檔：工作資料夾（Projects）底下的讀檔在預設模式本來就不用核可。
   - ⚠️ 只按一次「Run now」**不夠**：寫書、改 inbox、開卡只在「真的有事」的那天才發生，Run now 那次多半是零產出、碰不到這些工具
     （驗證官最明顯：review/ 現在 0 張）。所以要嘛加上面的白名單／選 acceptEdits，要嘛接受「第一次有事的那天會停下來等你按」。
   - 規則語法以 App 的權限畫面為準（Windows 路徑會正規化成 `/c/...` 形式）。
4. **Run now 一次並看著**：確認它最後有跑 `stamp.py ... end`、回報三行以內；之後儀表板島卡的「工作者與排程」會從「🗓️ 已排程」變「✅ 已上線」。
5. 驗：`python C:/Users/user/Projects/hq/ops/workers/stamp.py <id> show`（或 `../windows-host/verify-hq-services.ps1`）看得到 `last_start／last_end`。

## 怎麼停

- **暫停一個**：Claude App → 排程 → 該工作者 → 停用（Disable）。不刪，prompt 留在 App 與這裡的正本。
- **全停**：四個都停用。Task Scheduler 那三個另外停（`../README.md`「怎麼停」）。
- **卡住的那一場**（同一排程同時只能有一場；卡在權限視窗會擋掉之後每一天）：在 App 裡停掉那一場；若名額沒釋放，結束那場的 CLI 程序，
  下一分鐘排程器就會補派。根治＝把它卡住的那個工具呼叫補進白名單，或改 prompt 不要用它。

## 改 prompt 的規矩

- 先改這裡的正本並說明為什麼，再貼進 App；兩邊不一致時以這裡為準。
- **新增任何 Bash 指令＝同時要更新上面的白名單**，否則第一次無人值守就卡死。能做成 `ops/workers/` 裡的固定腳本就做成腳本。
- 第一行島標籤、開頭與結尾的 `stamp.py`、「三行以內回報」不要拿掉——儀表板靠它們。
