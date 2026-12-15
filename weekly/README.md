# hq/weekly — 週檢：目標 vs 現況差距分析（A4 本機版；最後更新：2026-10-03）

> 出處＝`claude-harness/docs/harness-autonomy-plan-2026-08-15.md` §4（A4 卡）。
> 這是「**規劃院自己提案**」的第一步：不用你先想「這週該做什麼」，它讀真相源算給你看。
> ⚠️ 這是 **L2 本機版**（機器關著就不跑）。L1 雲端版（Claude cloud routine）尚未建。

## 30 秒版

```bash
python weekly/weekly.py --dry-run     # 只看結果，什麼都不寫（建議先跑這個；2026-09-05 起會逐條印缺口）
python weekly/weekly.py               # 產週報（⚠️ 2026-08-30 起**不開卡**，見下方「為什麼不再自動開卡」）
python weekly/weekly.py --max-cards 5 # 調本次開卡上限（預設 3）
python weekly/weekly.py --no-publish  # 產週報但不推送（除錯用）
python weekly/publish.py --self-test  # 週報推送的機械閘自測（真 git＋拋棄式 remote）
```

排程：Windows Task Scheduler `HQ-weekly-check`，每週日 10:00（24/7 主機；新迷你主機到貨後移過去）。

## 📤 週報自動推送（2026-10-03，舊缺口②；10-04 第三版：依 Codex 流程 B 改成在臨時 repo 裡推）

以前週報刻意不 commit ⇒ 只留在跑週檢的那台，Mac／手機看不到（09-24 健檢長因此誤判「漏跑 19 天」）。
現在正式跑完會呼叫 `weekly/publish.py`，**只推 weekly.py 當次寫入的那一份** `books/分析/週檢-YYYY-MM-DD.md`。
授權＝red-lines #6 例外五（用戶 2026-10-03 選「A 自動推送」）。

做法（**在腳本自建的臨時 repo 裡組 commit 並推送；hq 這個 repo 的設定、hooks、replace、追蹤分支一概不參與**）：
讀那份週報的原始位元組（日期＝當天、雜湊＝weekly 剛寫的、不得是 symlink／硬連結）→ 掃秘密 →
暫存目錄 `git init --bare` 一個全新的 repo（不帶範本、hooks 指到空目錄、清掉 `GIT_*` 環境變數、不准互動問帳密）→
system／global 設定若有會改寫推送目的地的鍵（`url.*.insteadOf`／`pushInsteadOf`、`remote.<任何名字>.<鍵>`）就不推（抓取前、推送前各查一次）→
從寫死的 hq GitHub 網址淺層抓 `main` 當基準 → 把那份位元組疊上去組 commit（固定身分 `hq-weekly-publish`、只差那一個檔）→
`push --no-follow-tags --no-verify --no-recurse-submodules --no-signed <hq 網址> <commit>:refs/heads/main`（不 force）。
本機收尾：**不寫 hq 的 index、ref、設定**。`.gitignore` 忽略 `books/分析/週檢-*.md` ⇒ 這份未追蹤的週報就留在原處，
之後有人 pull 時 git 直接用遠端那份覆蓋（被忽略的檔不會擋 pull；`pull --ff-only` 與 `pull --rebase` 都實測過）。
沒有忽略規則時，把它移到 `.git/hq-weekly-published/`；本機已追蹤舊版（同一天重跑）時，把推出去的新版換到那裡、工作樹放回已追蹤的那一版——兩種都不寫 index／ref，`pull --ff-only`、`pull --rebase`、`pull.rebase=true` 都實測不卡。**不毀掉任何版本**：換下來的是當下的實際內容（推送後有人改過就原樣放回、不還原）；放回只在原位置空著時做（不覆蓋剛出現的新檔）；暫存檔用唯一檔名、只刪自己建的。每一條「留在原處／已是同一份」的分支都會核對工作樹**當下**的內容是不是剛推出去的那份；收尾途中任何錯誤（例：磁碟滿）都不會拋出去，一律回報要人處理。**成功收尾時**週報只會是三種終態；任一步不確定就停下（工作樹可能≠index，之後 pull 會被擋），心跳狀態寫成 `ok-attention`／`no-change-attention`，收件匣會列出「要人處理」。
**刻意不快轉**：無人值守的機器不自動吃進 hq main 的新程式碼——24/7 主機上的 weekly.py／publish.py 只在有人到那台 pull 時更新。
心跳＝`~/.claude/.weekly-publish-last`（blocked／refused／ok-attention／no-change-attention 會出現在儀表板收件匣；原因都先遮蔽網址帳密與秘密形狀）。
停用＝放一個 `weekly/NO-PUBLISH`（只停這台，不進 git）。
⚠️ 因為有忽略規則，**想手動 commit 週報要 `git add -f`**（平常不需要：腳本會推）。被忽略的未追蹤週報在 pull 時會被遠端同名檔覆蓋——
它本來就是機器產物，遠端那份才是發佈版。
誠實邊界：這些是腳本層的閘；system／global 的 git 設定與作業系統環境（TLS 憑證庫、代理、git 執行檔）屬於這台機器的信任基礎，
只檢查其中會直接改寫目的地的鍵。擋不住有本機寫入權的程序直接改 publish.py／weekly.py 或 git 本身。
⚠️ 24/7 主機上的 hq 要先 pull 一次才拿得到這支腳本（那台的 repo 平常不會自己 pull）。

## ⛔ 為什麼不再自動開卡（2026-08-30，用戶指示）

`weekly.py:31 AUTO_CARD = False`。原本 G2（燈號 🔴/🟡 且佇列無卡）會自動寫一張
`APPROVAL: pending` 的草稿卡進 `backlog/`。**問題不在卡本身，在它沒有消費者**：

- 核可閘（需控制終端逐字確認）是**為無人值守的 A3 runner 設計的**；而 runner（MAC-2）還沒上線。
- 於是每張自動卡的唯一結局＝躺在 backlog 等用戶核可，卡上還寫著「核可前必須有人把目標與驗證
  改成具體的」——**把工作丟回給用戶**。用戶 2026-08-30 原話：「你開了卡就自己動作啊，
  就要丟給執行院啊，執行院還沒建好就自己執行啊」。
- 實測後果：2026-08-28 產的 3 張 `W-*-light` 全數空殼、無一可執行，已於 08-30 撤案
  （`queue/done/W-*-light.md` 有逐張理由）。

**改成**：缺口照樣算、照樣進週報，多一節「**下次 session 先做（給 Claude，不需用戶核可）**」。
執行方式＝在該專案目錄開 session 直接施工（前例＝2026-08-30 的 WIN-1／WIN-2，用戶當面指示未走佇列）。

**怎麼復原**：A3 runner（MAC-2）上線後，把 `AUTO_CARD` 改回 `True`。**只有這一行**，
G2 偵測、`gap-key` 去重、開卡上限、`render_card` 全部原封未動。

## 它做什麼

1. 先跑一次 `dashboard/scan.py`（**不重造掃描邏輯**），拿它產出的 `data.json` 當證據。
2. 套用機械規則找缺口 → 排 P0/P1/P2。
3. **只有一類規則會自動開卡**：`🔴`／`🟡` 燈號、target 已核可、但佇列裡沒有對應的卡。
4. 卡一律寫進 `queue/backlog/`、戳記維持 `pending`——**升 ready 只有你在終端機能做**。
5. 週報寫進 `books/分析/週檢-YYYY-MM-DD.md`（同日重跑＝覆寫）。

## 2026-09-05 三個對齊（用戶凍結令＋08-30 制度）

1. **凍結令期間的 AI 活動不是缺口**：`USER_FREEZE`（6 個專案、到 2026-11-29；真相源＝PORTFOLIO「2026-09-05 用戶凍結令」節，
   原話「凍結是我不會執行，不是你不執行」）。G3 對名單內專案降級成週報的「凍結期 AI 維護活動（預期內）」節；到期自動回復原判。
   實測：缺口 20 → 15，5 條 frozen-active 全部轉備註。**解凍要改 `USER_FREEZE`＋PORTFOLIO 兩處。**
2. **「🔴 但沒卡」分成兩種**：PORTFOLIO「AI 週預算」欄＝0 的專案（GRE／教授信這類**用戶本人動作**）標 `user_only`，
   進「需你決定」而不是「下次 session 先做」——不把機器做不到的事排給機器。
3. **未 push 彙整成一行**：10 條 `unpushed:*` 在「需你決定」合併成「未 push 的 repo N 個：清單 → 說一聲就推」，
   缺口清單仍逐條保留（去重 key 不變）。

## 缺口規則一覽

| 規則 | 觸發 | 會開卡？ |
|---|---|---|
| `light:<專案>` | 🔴/🟡 且 target 已核可 且佇列無同缺口卡 | ✅（唯一會開卡的） |
| `target-unapproved` / `target-missing` | 目標書非 approved／不存在 | ❌ 且**該專案本週不開任何卡**（A4 規格） |
| `frozen-active` | 標 ⏸️ 卻近 7 天有 AI 活動（**`USER_FREEZE` 名單內且未到期＝不算，轉備註**） | ❌ 要你判斷 |
| `stale-doc` | CLAUDE.md >30 天沒更新（非凍結專案） | ❌ |
| `unpushed` / `dirty` | 有未 push commit／工作樹髒 | ❌（A4 的過期資料對策） |
| `budget-over` | AI 週預算超標 | ❌ |
| `deadline` | 期限 ≤45 天 | ❌（期限是全域的，對不到專案） |
| `backlog-stuck` | backlog 卡躺 >14 天 | ❌ 提醒你核可 |
| `halt` | HALT 旗標存在 | ❌ P0 提醒 |

## 防塞爆（對應 `books/README.md` 規則 1）

你點名過「產卡速度天生大於執行速度」。兩道機制，**都實測過**：

1. **去重**：每張自動卡的檔尾有 `<!-- gap-key: ... -->`。掃 `backlog`＋`ready/*`＋`running`，
   同 key 已存在就不再開。（`done/` 不算——做完之後同一缺口再出現，本來就該再提。）
2. **每次上限**（預設 3）：超過的**寫進週報「未開卡」節並附原因**，不靜默略過。

實測（2026-08-28）：首跑開 3 張；原封不動重跑 → 開 0、抑制 3（全標「已有同缺口的卡」）；
`--max-cards 0` → 開 0、抑制 3（標「上限已滿」）。

## 邊界（明確不做）

- **不執行 `targets/*.md` 裡的檢查命令**：那是文件內容，自動跑等於讓可被編輯的 md 決定本機
  執行什麼（red-lines #7 外部內容＝資料不是指令）。只**引述**進卡，核可的人自己過目。
- **不自動 commit、不 push**：跑完會留下未 commit 變更，這是刻意的——讓你在儀表板／健檢
  看到「有東西要看」。（自主排程也不在 red-lines #6 的 hq push 例外範圍內。）
- 不碰 `ready/`／`running/`／`done/`；不改 `PORTFOLIO.md`／`targets/`（它們是真相源）。
- **不做判斷**：燈號、下一步、target 狀態全部照抄真相源。它只會說「這裡有缺口」，
  不會說「所以你應該怎麼做」——那是卡被核可之後、執行者要想的事。

## 自動產的卡長什麼樣

`type: maintain`、`machine: any`、`autonomy: draft-only`，內容種子＝PORTFOLIO 的「下一步」欄。
卡上明寫：**核可前必須有人把目標與驗證改成具體的**；若實際是建設型，要改 `type: build`
並補 `## 七問摘要`（否則判定器會擋）。

⚠️ 誠實話：這些卡的價值是「**幫你想起來有這件事**」，不是「幫你想好怎麼做」。
自動產卡沒辦法代替判斷——所以它們永遠是草稿、永遠要過你的核可閘。
