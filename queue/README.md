# hq/queue — 任務佇列（A1；最後更新：2026-10-03）

> 🚨 **先讀這條（2026-08-30 用戶常設指示）**：**用戶在場的互動 session 不走佇列，直接施工。**
> 原話：「你開了卡就自己動作啊，就要丟給執行院啊，執行院還沒建好就自己執行啊」。
> 理由＝本檔的核可閘（需控制終端）是**為無人值守的 A3 runner 設計的**；runner（MAC-2）上線前，
> 開卡等核可只是把用戶變成瓶頸。前例＝2026-08-30 的 WIN-1／WIN-2、A1-002 均未走佇列直接施工＋卡上留痕。
> ⚠️ **這不是放寬核可閘**：閘本身一個字沒改，AI 仍**不得**自行 approve 或偽造帳本（那是事故）。
> 改的是「什麼時候該開卡」——runner 不存在時就別開。`weekly.py` 的自動開卡已同步關閉（`AUTO_CARD=False`）。

> 出處＝`claude-harness/docs/harness-autonomy-plan-2026-08-15.md` **A1 卡**（§3 L3、§7）。
> 這裡是自主運行的**單一真相源**：有哪些任務、誰能跑、跑到哪、誰准的。
> **本卡不含 runner**（那是 A3）。這裡只提供一支判定器回答一個問題：**「這張卡現在可不可以被消費？」**

## 30 秒版

```bash
python3 queue/queue_gate.py --self-test      # 106 判定案 + 62 條防線的「換回舊實作必紅」證明 + TTY 控制組
python3 queue/queue_gate.py verify           # 稽核 ready/：只有疑似未授權才告警＋exit=2
python3 queue/queue_gate.py new A1-002 "標題" # AI 開卡（卡號有驗，寫不出 backlog/ 以外）
python3 queue/queue_gate.py approve queue/backlog/A1-002.md   # ← 用戶在**終端機**跑，才會進 ready/
python3 queue/queue_gate.py cancel queue/backlog/X.md "為什麼不做"  # 撤案（≠完成，理由必填）
python3 queue/queue_gate.py halt "先停一下"   # kill switch（⚠️ 只停這台機器）
python3 queue/frozen.py verify               # 凍結清單健檢（卡片 session 的唯一驗證入口；見「凍結清單」節）
```

⚠️ 檔名是 `queue_gate.py` 不是 `queue.py`：後者會遮蔽 Python 標準庫的 `queue`，
A3 runner 只要用到 threads／logging.handlers 就會炸在完全無關的地方。

## 狀態機

```
                    cancel（理由必填）
   ┌──────────────────────────────────▶ cancelled/（撤案：沒核可、沒執行）
   │
backlog/ ──approve（需控制終端＋寫本機帳本＋把 any 綁定到本機）──▶ ready/<machine>/
   ▲                                                                    │
   │                                                            claim（**真的搬檔**）
   └──── reopen（改內容前的正規動作：退回並撤銷核可）                      ▼
                                                                     running/
                                                                        │
                                                        complete --to review|done
                                                                        ▼
                                                  review/ 或 done/（帳本記 consume，不可重放）
```

### 兩個終點的意思相反，不准混用（2026-09-01 修）

| 終點 | 意思 | 帳本 | 缺口還在嗎 |
|---|---|---|---|
| `done/` | 真的跑完了 | 有 consume 紀錄 | 沒了 |
| `cancelled/` | **撤案**：不做了 | 無（從未核可） | **通常還在** |

**踩過的坑**：2026-08-30 清 backlog 時，`weekly.py` 自動產的三張 `W-*-light` 空殼草稿被撤案，
但當時沒有 `cancelled/`，於是全歸進 `done/`（`bf304d6`）。結果 09-01 的健檢長報表把「一步都沒跑」
讀成「已完成」——而其中一張正是 personal-finance 停擺 39 天的那件事。
**終點狀態不分意思，等於用歸檔動作偽造進度**。所以現在 `cancelled/` 是獨立狀態，
`scan.py` 也分開數（儀表板不再把撤案算進 done）。

`cancel` 的三條規矩：
- **只收 `backlog/` 的卡**。已核可的要先 `reopen`（那條路會在帳本補 revoke），否則帳本留著
  approved 而卡消失，同內容重新出現在 `ready/` 就又可消費了。
- **理由必填**（≥4 字，樣板字如 `-`／`TODO`／`待填` 一律拒）——理由是「以後要不要重開」的唯一依據。
- **撤案不是永久封殺**：缺口還在就重新開卡走正規核可。`cancelled/` 不在 `ACTIVE_STATES`，
  不佔卡號唯一性，也**永遠不可消費**（t72 ＋ M41 牙齒證明附 fail-open 探針）。

- `ready/` 按機器分目錄：`mac｜windows｜cloud｜any`。卡片宣告的 `machine` 與所在目錄不一致就拒跑。
- **`running/` 是真的狀態，不是文件上的裝飾**：`claim` 會把卡搬進去，而 running/ 的卡
  **只有持有者本機**能繼續消費（別台的、甚至別台**逾期**的，都拒——逾期的 ready 卡可以被接手，
  逾期的 running 卡不行，因為那代表「有人已經開始做了」，要不要接手是人的決定）。
- `review/` ＝紅線動作的「備妥交回」終點（red-lines #1(a)）：AI 做到這裡就停，執行由用戶。
- **`ready/cloud/` 目前結構上是空的**：雲端容器沒有 TTY、又是全新 clone 沒有本機帳本，
  所以雲端 routine 只能寫 `backlog/`（藍圖 §6 的 draft-PR-only 本來就是這樣）。留著目錄是給 A4 用的。

## 卡片格式（thinking-framework §4 七欄 ＋ 四個新欄位）

位置是有意義的：**第 1 行標題、第 3 行核可戳記、第 5 行 metadata 圍籬**，判定器只認這些位置。

```markdown
# A1-002 一句話目標                    ← 第 1 行（標題不得為空）

<!-- APPROVAL: pending -->            ← 第 3 行，唯一權威（判定委派 targets/check_approval.py）

```card-meta                           ← 第 5 行
id: A1-002                            ← 必須等於檔名
machine: mac | windows | cloud | any
autonomy: full | draft-only           ← draft-only＝只能做到「備妥交回」
budget: turns=30; minutes=45          ← turns＝CLI 回報的 num_turns 上限（**每次工具呼叫或回覆各算一輪**，不是步驟數；
                                           大約「固定 4 輪＋每個步驟 3～4 輪」，一張 4 步的卡約 16 輪）；minutes＝時間上限。
                                           runner 事後比對、超標拒收。上限：turns 1–60、minutes 1–480。
                                           舊名 `rounds=` 是 turns 的**同值別名**，既有卡照收（A1-003，2026-10-02 上線）
claim: none | mac@2026-08-16T12:00:00+08:00   ← 執行機＋時戳，防兩台重複跑
type: build | maintain | research     ← build＝建設型，強制七問
```

## 目標 / ## 前置 / ## 步驟 / ## 邊界 / ## 驗證 / ## 完成定義 / ## 回滾   ← 七欄，缺一不可
## 七問摘要                            ← type: build 必填，每點冒號後至少 8 字
```

**空的不算填**：`TODO`／`待填`／`-`／**整行用括號包住的樣板字**（`（一句話：…）`）一律判不合格。
七欄的內容若寫在程式碼圍籬（``` ```` ```）裡也不算數——章節解析會跳過圍籬內的行。

## 核可閘：機制在哪、不在哪（**最重要的一節，請讀完再用**）

### 沿用 A5 既有的閘，沒有另造一套
戳記**語法**判定 100% 委派 `hq/targets/check_approval.py`（`classify()`／`consumable()`）——
同一套「第 3 行完整匹配」錨定、同一套重複欄位偵測、同一套日期真偽檢查。
它壞了或介面變了，本檔直接爆（`GateError`），**不會退化成自己土法判定**。

### ✅ 真的是機制（有判定器、有測試、有「換回舊實作必紅」的證明）

| 防線 | 擋什麼 |
|---|---|
| **本機核可帳本**（`.approvals/`，**gitignored**） | 從 remote／PR／另一台機器同步進來的 ready 卡：戳記再完美，本機查無記錄＝拒跑 |
| **內容雜湊綁定** | 核可後偷改步驟／邊界／驗證（先送無害的卡過關再換內容） |
| **帳本雜湊鏈＋錨點檔** | 改中間某行（鏈斷）、**砍掉尾行**（錨點的筆數對不上）、把對機帳本複製過來（`ledger_machine` 不符） |
| **前提自驗** | 帳本被 git 追蹤 ⇒ `premise-broken` 全面拒跑；**問不出答案（git 不可用／未知錯誤）也拒跑**，且**不快取**（快取會過時成 fail-open） |
| **HALT** | 檔案存在即拒；每張卡之間重查；**懸空 symlink 也算數**（用 `lexists`）；`--queue-root` 副本繞不過 |
| **帳本交易化** | 所有寫入在跨行程鎖內做「載入→驗證→append→寫錨點」；斷電留下的未完成交易（多一筆、鏈自洽）可辨識並容忍，截斷仍判死 |
| **執行機綁定** | 核可時把 `machine: any` **綁死到核可它的那台**；收據顯示別台已核可過就拒絕本機再核可 |
| **running 持有權** | running/ 的卡只有持有者能繼續跑 |
| **卡號跨目錄唯一** | 兩台各自核可同一張卡、merge 後兩個 ready 目錄並存 ⇒ 兩張都拒 |
| **已消費不得重放** | 跑完的卡被 `git revert`／舊分支合併帶回 ready/ ⇒ 判 `already-consumed` |
| **機器歸屬** | 卡跑錯機器；`--machine` 只能確認身分、不能改身分 |

### 🤖 機械核可：`type: maintain` 的低風險卡可以不經人手（A10-001，2026-09-12）

**人不再是每張卡的必經一站**——但只限一種卡，而且只在沙盒模式。
runner 每輪開跑前走一趟 `backlog/`，把**同時**滿足政策 v1 十一條（a–k）的卡蓋上
`<!-- APPROVAL: auto (YYYY-MM-DD; policy=v1) -->` 並搬進 `ready/`：

| 條件 | 內容 |
|---|---|
| a | `type: maintain`（`build`／`research` 一律留給人） |
| b | 預算 turns ≤ 20 且 minutes ≤ 60（A1-003：單位改成 CLI 的 num_turns；舊的「≤3」是步驟數的寫法，真卡必超標；20 ≈ 4 步卡實測 16 輪＋餘裕） |
| c | `machine` ＝本機（`any` 留給人：兩台各自核可＝同一張卡跑兩次） |
| d | schema 合格——**第二道**：真實路徑上共用的前置閘已經先擋掉壞卡，這條只對「直接呼叫政策」的路徑生效 |
| e | 紅線字面掃描零命中（trading-bot 實盤檔／VPS 位址／`~/.claude` 與 `$HOME/.claude`／`queue/`（含不帶 `hq/` 前綴的寫法）／秘密副檔名／push·ssh·deploy 等動詞／對外發送字樣） |
| f | 本機當日機械核可 ≤ 3 張 |
| g | 熔斷未觸發（近 7 天機械核可的卡有 ≥ 2 張 failed／blocked ⇒ 自動停止） |
| h | `queue/NO-AUTO-APPROVE` 不存在（放一個檔就立刻停，不必重凍；`HALT` 照舊全停）。比照 HALT **兩個 root 都查**（傳入的＋本程式所在的正典佇列），所以指向副本的 `--queue-root` 繞不過去——代價是**開關放著的時候，`queue_gate.py --self-test` 的機械核可案會紅**（訊息會直接寫「h: 開關檔存在」，不是別的毛病） |
| i | 一鍵全允窗口沒開著 |
| j | 卡檔已 commit 且工作樹 bytes ＝ `HEAD:<path>` 的 blob |
| k | `## 邊界` 宣告單一 `project: <repo 目錄名>`，**且全檔沒有第二個不同的宣告**（runner 取的是全檔第一個；兩邊解出不同答案＝卡宣告 A 卻跑 B） |

**任一條不過＝留在 `backlog/` 給人**（不是拒卡、不是撤案），audit 寫得出是哪一條。

- **只在沙盒模式**（A11-001 的行程級隔離 profile）啟用；legacy profile 一律不自動核可。
  另外要 `~/.claude/.queue-runner-auto-enabled` 這個旗標——由 `a10-001-install.sh` 在隔離探針
  通過之後才寫，**沒有備援**（探針不過＝這條路不啟用）。旗標**綁定** `dashboard/allow_hook.py` 與
  `queue/runner-profile.json` 當時的雜湊：之後任何重釘換了這兩個檔，旗標自動作廢、要重跑安裝腳本；
  重跑時腳本一開頭就先撤銷舊的啟用，探針沒過就維持關閉（2026-09-24，Codex 流程 B r2-F1）。
- **熔斷是獨立的消費閘**：每輪開跑前就算，與上面的啟用旗標無關——ready/ 裡既有的 auto 卡在
  熔斷觸發或「熔斷算不出來」時一律不跑（人工核可的卡不受影響）。
- 帳本 entry 沿用既有契約，另帶 `source: auto`／`policy: v1`／`gate_sha256`（當輪執行的政策程式碼雜湊）。
  `list`／`verify` 直接顯示核可來源（human／auto）。
- **誠實邊界**：條件 e 的字面掃描是【摩擦】不是牆（換行、同義詞、編碼都繞得過）。
  真正的牆是 A11-001 的 OS 沙盒（卡片 session 無網路、只能寫自己的工作副本、讀不到秘密）
  與權限包的工具層 deny。掃描負責的是「看起來沾紅線的卡留給人看」。
- **條件 j 證明的不是「人寫的」**：它證明卡＝某個已提交 blob 的原樣、且不是卡片 session 現寫的
  （卡片 session 對 `queue/**` 沒有寫入權）。互動 Claude session 開的卡照樣合格——那正是要的。
- 熔斷旗標＝`~/.claude/.queue-runner-auto-suspended`（卡片 session 寫不到）；觸發時會開一級告警
  （`RUNNER-ALERT.md`），週報也會列出本週機械核可的卡與結果。**恢復要兩步**（人看過失敗的卡之後）：
  先把現在時間寫進 `~/.claude/.queue-runner-auto-breaker-reset`（`date -Iseconds` 的輸出），再刪掉暫停旗標。
  只刪旗標沒用——熔斷每輪用近 7 天歷史重算，旗標會被建回來；重設時間之前的 audit 事件才不再計入
  （runner 與政策條件 g 共用同一條界線）。重設時間寫在未來、沒有時區或看不懂＝不採用（照舊全部計入）。
  （2026-09-19 更正：前一版寫「人刪掉才恢復」，Codex 流程 B r1-F4 實跑證實刪了會被重建。）
- **熔斷的兩半強度不一樣（誠實條款，2026-09-12 紅隊補上）**：「哪些卡是機械核可的」來自**帳本**
  （有雜湊鏈、有錨點）；「那些卡的結果是什麼」來自 `.audit/runner.jsonl`，那份**沒有雜湊鏈**，
  任何以本 uid 執行的程序都能在檔尾追加一行。所以結果那一半是【摩擦】不是牆。
  已做的收窄＝`card_result_from_audit` 改成**單調取壞**（見過 failed／blocked 就是壞的，後面的
  成功不覆蓋）⇒ 追加只能讓結果更壞、不能洗白。**刪掉或改寫既有的整行仍然洗得白**：`read_audit`
  只抓「中段有半行／壞 JSON」，乾淨地刪掉一整行它看不出來（2026-09-17 更正：前一版這句寫成「刪行會被抓到」，講過頭了）。
  對卡片 session 而言這條路在沙盒模式不存在（Seatbelt 對 hq 的 `queue/` 只給讀）；剩下的是本 uid 的其他程序＝自覺。
- **機械核可的卡只在沙盒模式被消費**：已蓋 auto 戳、留在 `ready/` 的卡，若下一輪 profile 退回 legacy
  （那是被支援的操作），runner 會拒絕 spawn 它（audit `auto-card-needs-sandbox`）。
  理由＝條件 e 的正當性建立在「掃描只是摩擦、牆是沙盒」，沒有牆就不該跑。

### ⚠️ 只是摩擦，不是牆
`approve`／`revoke`／`resume` 要求從**控制終端**（`/dev/tty`／`CONIN$`）讀確認字串。
2026-08-16 實測（Mac）：Agent 的 Bash 工具開 `/dev/tty` 得 `OSError [Errno 6]`，
**但同一支探針放進自建 pty 就開得起來**。定位＝把核可動作**擠出自動化管道**
（headless runner／cloud session／hook 一律過不了），防**無心的自動核可**，不防惡意。

### ❌ 擋不住有本機寫入權的 agent（**不要對外宣稱這條有防護**）
帳本的雜湊鏈**沒有金鑰**，演算法就寫在 `queue_gate.py` 裡。2026-08-21 紅隊實測：
**不需要改本檔、20 行標準庫**就能偽造一條合法的鏈，讓一張沒被核可的卡通過判定。
帳本目錄與 AI 同一個 uid、無 ACL。
**A10-001 的機械核可沒有改變這一點**：它多的是一條**程式**可以走的路，不是一把鑰匙。
政策程式碼在凍結清單內（改它要人重凍重釘），這對 runner 與它生出的卡片 session 是機制；
對「有本機寫入權的互動 agent」仍然是自覺——那個 agent 本來就能直接偽造帳本。

→ 所以「AI 只能寫 backlog、升 ready 只有用戶側能做」**是慣例不是機制**。
→ 想要真機制，唯一有效的路徑是**把寫入能力從 AI 身上拿掉**：`guard.py` deny
  `queue/.approvals/` 與 `queue/ready/`。那是 🔴 檔，只有用戶能動。
→ **加 HMAC 金鑰是假修**：金鑰檔與本程式同權限，程式讀得到＝AI 讀得到
  （guard 只看命令列，藏在腳本內部的讀取攔不住——red-lines #1 對 R14 的自述限制）。

### 為什麼不做全檔搜尋
`check_approval.py` 的存在理由是一個真的被抓到的 fail-open（Codex flow A R1-F2）：
原本用 `grep 'APPROVAL: approved'` 判定，結果命中每份 pending 檔**說明文字裡的範例字串**。
同一個病在卡片上會更嚴重（卡片內容是 AI 寫的）。所以戳記只認第 3 行、metadata 只在圍籬內解析。

## 兩台機器怎麼用（帳本不跨機的後果，先講清楚）

**核可帳本是 per-machine 而且不進 git**——這是「remote 卡拒跑」那條機制的來源，代價是：

- **一張卡要在哪台跑，就得在哪台核可。** mac 上不能核可 `machine: windows` 的卡（會被拒絕並告訴你去哪台跑）。
- **`machine: any` 在核可當下就被綁死到核可它的那台**（卡片內容會被改寫成 `machine: mac`）。
  對機之後看到的是 `machine-mismatch`，不會兩邊都跑。
- **同一張卡不准在兩台各自核可**：`approve` 會查 `receipts.jsonl`，發現別台核可過就拒絕，
  並告訴你要嘛在那台 revoke、要嘛拆成兩張卡號。
- **HALT 也不進 git**：`halt` 只停這台。另一台要停，請在那台也跑一次。

### ✅ 殘留風險：跨機重複執行——**已由 A3-001 lease 消除**（2026-09-05；原「移交 A3」節收在最下方供追溯）

**現況**：`hq/queue/lease.py`（正本＝`claude-harness/tools/lease.py`）用 GitHub 的 ref 原子更新做互斥——
runner 跑每張卡之前先 create-only push `refs/queue-lease/<卡號>`（**空樹、無 parent** 的 commit，持有者與到期時間
寫在 message）：**建得起來＝本機持有、被拒＝對方持有 ⇒ 跳過且不算一次嘗試**。收工（含失敗、逾時）在 finally 以 CAS
（`--force-with-lease=<ref>:<自己的 sha>`）刪除。逾期**不自動接手**（D8-①）：對方只會標 `lease-stale`＋一級告警，
接手要人在控制終端跑 `python3 queue/lease.py take-over <卡號>` 並逐字確認。
**沒有任何自動接手，同機也一樣**（Codex 流程 B r1-F1 推翻了紅隊 F3 的「同機 pid 已死可自我復原」）：runner 被 SIGKILL 不代表它
spawn 出去的卡片工作也死了——子行程在獨立 process group，父 pid 消失時可能還在跑，「pid 已死」證明不了「工作已終止」。
所以硬當機殘留的自己租約也只會 held → 到期 stale → 人確認工作組已停才 `take-over`（不變式＝lease t14，有牙齒）。

**證據（2026-09-05 Mac 實跑；數字以實跑輸出為準，本文不寫死）**：
- `python3 queue/lease.py --self-test`：判定案＋牙齒證明全綠（本機 bare repo，不碰 GitHub；含 insteadOf／`GIT_*`
  注入的隔離＋控制組、帶 parent／非空樹／畸形 message 物件拒推、CAS 刪除拒錯 sha、逾期不接手、無終端拒 take-over、
  4 執行緒同搶只有 1 個拿到、PATH shim 不被呼叫、**公開 API 無測試接縫且全程只碰字面 REMOTE_URL**）。
- 對真 GitHub：`acquire A3-TEST` → `ls-remote origin 'refs/queue-lease/*'` 只有一個持有者 → 第二次 acquire 回 `held`（rc=3）
  → 錯的 expect 回 `not-holder` → 正確 expect `released` → ls-remote 為空。
- runner 端：`queue_runner.py --self-test` 全綠（t96–t108：held 跳過且不算嘗試／acquired→done→CAS 釋放／
  stale 告警一次不接手／**error＝本輪不健康、不推進成功心跳**／**lease.py 存在但不在釘選的凍結清單＝整輪拒跑**／卡失敗也釋放／
  驗證之後換掉 manifest＋lease、判定器、凍結閘 ⇒ 一律拒跑）。

**強制力分級（照實寫，不得宣稱超過這裡）**：
- 【機制】互斥本身＝remote 端 ref 更新的原子性；runner **只在 `lease.py` 存在且列在 `frozen-manifest.tsv` 時**使用，
  存在但未凍結＝整輪拒跑；未安裝＝如實記「跨機互斥＝不存在」（t14 回歸哨兵三態）。
- 【機制】`lease.py` 的內容：settings deny（Write/Edit）＋guard R18（Bash 面）＋A2 凍結（雜湊對不上 runner 拒跑）。
  **且 runner 載入信任根不走 Python 的檔案 loader**（紅隊 F1：loader 會直接吃 `__pycache__` 裡 header 對齊的 `.pyc`，
  凍結驗的是原始碼、執行的卻可能是別人放的 bytecode）——改成讀原始碼 bytes→比對**本輪釘選**的 sha→編譯執行；`queue_gate.py`、
  `frozen.py` 同法（Codex 流程 B r3-F2：digest 只從釘選 map 取，不重讀磁碟，驗與跑之間被換檔＝拒跑）。
- 【自覺】**lease.py 無法證明「呼叫者是誰」**——這正是 R17 被撤回的理由；有本機寫入權的人繞過 guard 直接下 push 不在本卡範圍
  （那由 D4 的 push JIT 與 red-lines #6 管）。
- 【尚未】Windows 側：`credential.helper=manager`、`/dev/null` 當 config、`GetConsoleWindow` 皆**未實測**（A7）；
  **lease 在 Windows 實測通過之前，Windows 不掛 runner**。

**安裝**（用戶親自；AI 寫不進 `hq/queue/lease.py`）：`bash "$HOME/Claude Project/claude-harness/docs/a3-001-install.sh"`。

<details><summary>原「⚠️ 殘留風險：A1 內無解，已移交 A3」節（2026-08-23，追溯用）</summary>

**兩個從未同步過的 clone，可以各自核可同一張卡然後都跑一次。** 綁定與收據擋得住「已經
同步過、看得到對方紀錄」的情況，擋不住「兩邊都還沒 pull」——git 是非同步的，沒有線上權威
就沒有原子仲裁。**這在 A1 的範圍內無法消除**（實測確認，非未盡力）。

- **歸屬已修訂**：藍圖 §1-6／§3 L3 原本把「防雙機重複執行」掛在 `claim` 這個 A1 欄位上，
  已於 2026-08-23 修訂為「A1＝標記與事後偵測；**真互斥＝A3 的跨機 lease**」（決策紀錄 D7）。
- **接手的卡**：`queue/backlog/A3-001.md`（用 `git push` 的 ref 更新做原子租約——remote 端
  原子、非 fast-forward 會被拒；需 push 授權，未授權不得開工）。
- **在 A3 lease 上線前的操作緩解**：核可前先 `git pull --rebase`；開卡時就指名具體機器（別留 `any`）。
- **不得宣稱**：claim 欄位可以防止跨機重複執行。

</details>

**`receipts.jsonl`（進 git）只用來分辨告警，不是授權。** 它記「哪台核可過哪份內容」，
讓對機把合法卡顯示成「等本機核可」而不是 🚨。偽造收據只能讓一張卡從 🚨 降級成 🔑，
**永遠不會讓它變成可消費**（有測試與 fail-open 探針證明）。

### verify 的四種狀態（設計成「叫的時候是真的有事」）

| 標記 | 意思 | 會不會寫告警／影響 exit |
|---|---|---|
| ✅ 可消費 | 本機已核可、沒被改、沒人搶 | 否 |
| ➖ 別台的卡 | machine 不是本機 | 否 |
| 🔑 等本機核可 | 有收據，本機還沒核可（兩機同步的正常狀態） | 否 |
| 🚨 疑似未授權 | 帳本查無又沒收據／內容被改／帳本被竄改／卡號重複 | **是，exit=2** |

前三種不叫，是刻意的：正常運行下每張 `any` 卡在對機都會出現一次，如果那也算告警，
真事故就會淹死在噪音裡。

## 改卡片的正規流程（不要手改第 3 行）

核可後改內容 → 內容雜湊對不上 → 判 `content-changed`（會告警）。正確做法：

```bash
python3 queue/queue_gate.py reopen queue/ready/mac/A1-002.md   # 退回 backlog + 帳本撤銷核可
# 改內容
python3 queue/queue_gate.py approve queue/backlog/A1-002.md    # 重新核可
```

`reopen` **不需要終端機**（往安全方向走的動作不設門檻，和 `halt` 同理）。

## claim：偵測，不是互斥

`claim: <machine>@<ISO8601 帶時區>`。逾期＝`budget` 的 minutes ＋ 30 分寬限；
未來時戳超過 5 分鐘時鐘偏移就判 malformed。

**誠實話**：同一台機器上兩個 runner 幾乎同時跑，兩邊都可能拿到可消費判定（`claim` 本身有
compare-and-set 複核，但那不是互斥）。單機真正的單實例保證＝**A3 的 lockfile**，不在本卡範圍。
跨機重複執行由 **A3-001 的 lease** 負責（2026-09-05 起，見上面「殘留風險」節）——
**claim 仍不能拿來宣稱防跨機重複**；沒安裝 lease 的機器，runner 會如實記「跨機互斥＝不存在」。

## 測試：為什麼可以相信這些測試

`--self-test` 分三層：

- **(A) 74 條判定案**——每條是一個具體的 fail-closed 情境。
- **(B) 41 條牙齒證明**（`--prove-teeth`）——把每條防線**換回 naive／前一版的實作**，
  證明對應測試會**真的變紅**。其中 **15 條附 fail-open 探針**：還要證明那個「紅」是因為
  **卡真的變成可消費**，不是因為錯誤訊息字串換了。patch 目標若不存在於模組 → 直接判 FAIL。
- **(C) TTY 正向控制組**（`--prove-tty`）——**自建 pty 實跑一次完整核可**。
  配上 t54（本環境沒有控制終端 → 真的呼叫 `read_tty_line` 必須拋 NoTTY），兩邊合起來才算量到東西。

**跳過不算通過**：安全關鍵測試（git 前提那兩條）若因環境缺 git 而跳過、或本平台沒有 forkpty
導致 TTY 控制組沒跑，總結會印 **UNVERIFIED** 且退出碼非 0——不會出現「56/56 綠」卻其實
沒測到最關鍵那條的情況。

第 (B)(C) 層是照 memory `finite-not-correct-negative-tests` 與 `measurement-not-substitution` 做的。
兩次實測價值：第一版做出來就抓到兩條假測試（規則散在呼叫端，mutant 只拆一半）；
紅隊又抓到第三條（mutant patch 到一個**不存在的函式**，那個紅是假紅）與第四條
（TTY 那條路**從沒被任何測試執行過**，兩個測試都注入自己的替身）。

## 給 A3（runner）的介面契約

```python
import importlib.util, os
spec = importlib.util.spec_from_file_location("queue_gate", os.path.join(QUEUE_DIR, "queue_gate.py"))
gate = importlib.util.module_from_spec(spec); spec.loader.exec_module(gate)

v, halted = gate.next_card(QUEUE_ROOT, gate.local_machine())
if halted: sys.exit(0)          # 靜默停止
if v and v.ok:
    gate.claim_card(QUEUE_ROOT, v.card.path, gate.local_machine())   # 卡會被搬到 running/
    running = os.path.join(QUEUE_ROOT, "running", v.card.card_id + ".md")
    ...                          # 一卡一 session（藍圖 §3 硬約束）
    gate.complete_card(QUEUE_ROOT, running, gate.local_machine(), to="done")
```
或走 CLI：`queue_gate.py next`（exit 0＝有卡、1＝沒卡、3＝HALT、4＝參數被拒）。

**A3 不准自己重新實作判定**——任何「我先看一下第 3 行有沒有 approved」的捷徑都是 R1-F2 重演。
**A3 不准帶 `audit_only=True`**（那個旗標只給 verify 稽核用，會跳過 HALT）。
崩潰後的復原：卡留在 `running/` 且 claim 是自己 → 仍可消費（同一台）；若 `complete` 的帳本
已寫但搬檔失敗，卡會停在原地並標記 `already-consumed`，訊息會直接告訴你跑 `reopen` 重新核可。

## 凍結清單：卡片 session 唯一的驗證入口（A2-002，2026-09-12）

卡片 session 不能自己拼測試指令——清單以外的指令在 default 模式下是 ask，headless 會自動拒。
它能跑的只有 `frozen-manifest.tsv` 列名、且**內容雜湊對得上**的那些：

```bash
python3 queue/frozen.py run <id>            # 一般模式（cwd＝hq，frozen.py 自己找專案路徑）
python3 "$HQ_RUNNER_HQ_DIR/queue/frozen.py" run <id> --root "$PWD"   # 沙盒模式（cwd＝專案副本；A11-001 起）
python3 queue/frozen.py verify              # 稽核：清單與現實對不對得上（0 條有問題才算健康）
```

**26 條（12 條舊的＋A2-002 新增 14 條）**，覆蓋 claude-harness／hq／stock-bot／trading-bot／ai-accounting／
ai-accounting-for-general／gre-flashcards／personal-finance 八個專案；japan-gradschool／ai-video／slam-car **沒有入口**
（前兩者純文件，slam-car 的 pytest 測試本機沒有 pytest 也沒有 .venv）。可用 id 由 runner 在 `CARD_PROMPT` 裡**當場從清單列出**，
不是寫死的（`queue_runner.py` 的 `frozen_entry_ids()`＋自測 t157；清單讀不到就明說「這輪沒有驗證入口」）。

三條規矩：

1. **加條目改 `build_manifest.py` 的 `ROWS`，不要手改 tsv**。加之前要**人看過腳本內容**，加之後要
   `frozen.py run <id>` 實跑一次——**非零退出的不得列入**（runner 拿到永遠紅的入口只會把每張卡判失敗）。
   同理，「只在沙盒裡會紅」的也不列：`tools/review_records_scan.py` 就是這樣被排除的（它是統計報表不是回歸測試，
   唯一的非零路徑是掃不到記錄，而沙盒副本讀不到工作區）。
2. **`frozen-manifest.tsv` 是 runner 的信任根**：改了它，runner 下一輪會因為信任根對不上而整輪拒跑，
   直到人重釘（`queue_runner.py pin --replace`，2026-10-03 起：終端機確認碼＋舊基準自動備份）。所以 AI 只產草稿 `frozen-manifest.v2.tsv`，換正與重釘由人跑
   `claude-harness/docs/a11-001-install.sh`（②＋②b）。
3. **profile 的 Write／Edit deny 不是手寫對照的**（2026-09-16）：runner 的保護清單（`PROTECTED_RELS`＋`targets/dashboard/weekly`）
   派生出必備 deny，`runner-profile.json` 缺任何一條 runner 就拒跑。要保護新路徑＝改 runner 的清單，profile 會被逼著跟上（重釘）。
4. **凍結閘自己不列在清單裡**（`queue/frozen.py --self-test`）：runner 每輪已用釘選的信任根基準驗過它的 bytes 才執行，
   再列一次＝雙來源，換版時兩邊的先後順序還會互相卡住。

⚠️ `hq-dashboard-tests`（`dashboard/test_scan.py`）會**重新產生 dashboard 的 gitignored 產物**（`data.json`／`hq.html`／`hq-graph.html`）——
那是 `serve.py` 每 90 秒本來就在做的事，不是資料寫入，但知道比較好。

## 邊界（本卡明確不做）

- 不含 runner、不含 launchd／Task Scheduler 掛載（A3／A7）
- 不含 audit log 全套與額度熔斷（A3 第一天要帶）
- 沒有動 `targets/` 任何既有內容，沒有動 `~/.claude`
