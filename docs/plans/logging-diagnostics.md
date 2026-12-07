# 計畫：離線環境的執行紀錄（log）

- 狀態：**草稿 v4。功能面的決定已由使用者確認；部署條件（磁碟、NTP、帶出流程）待院方提供。** v1、v3 各經 Codex 中立審查（15＋15 條），意見已回原始碼核對並採納，見文末「審查紀錄」；v4 尚未再審。
- 日期：2026-12-07

## 背景與問題

系統將部署到醫院內**完全沒有網路**的 VM，上線目標 100 病房、每病房約 50 床。部署後：

- 開發者無法連進去看系統當下的狀況，只能定期到醫院現場取資料。
- 夜間排程（[ADR 0017](../adr/0017-audit-schedule.md)）在沒有人的時候跑，失敗了也沒有人當場看到。
- 事後多半無法重現當下的狀況（院方閘道當時逾時、某天資料晚到…），只能靠當時留下的紀錄。

要回答的問題：**到現場複製一個資料夾，能不能看出這段期間系統發生了什麼事？**

### 現有做法為何不夠（已查證）

| 想知道的 | 現在 | 不夠的地方 |
|---|---|---|
| 每個請求 | uvicorn 預設 access log，印到 stdout | 沒有耗時、沒有 request ID；記完整網址（含 query） |
| 錯誤 | 36 處 `logger.*`；`main.py` `_handle_unexpected_error` 只記例外類型與程式位置 | uvicorn 另外印出完整 traceback 與例外訊息（見「現存問題」）；`audit/service.py`、`scheduler.py`、`batch_queue.py`、`chat_stream.py` 自行接住的例外只記類型、沒有位置 |
| 模型呼叫 | `structured.py` 記總嘗試次數、格式不符、截斷、失敗類型；DB `audit_runs` 存最終結果 | log 沒有持久保存；沒有每次嘗試的耗時與內容；批次並行時無法對應到是哪一項稽核；失敗的輸出直接丟掉（`runs.py` `needs_review_run`） |
| log 保存 | stdout／stderr，由 Docker 保存（compose 未指定 driver 與上限） | 重建容器時刪除；沒有大小上限 |
| 後端起不來 | entrypoint 執行 alembic CLI，失敗時完整 traceback 印到 stdout | 不在任何可帶走的檔案裡，且可能含例外訊息 |
| 瀏覽器端錯誤 | 沒有 | 後端完全不知道畫面壞了 |

已確認沒問題：後端映像已安裝 `tzdata`（`backend/Dockerfile`）；正式環境為單一 worker（`--workers 1`）。

### 現存問題（與本計畫無關也該修）

1. 發生未預期錯誤時，Starlette 呼叫完 500 handler 後仍**重新拋出例外**（`starlette/middleware/errors.py:183`），uvicorn 再以 `exc_info` 印出**完整 traceback 與例外訊息**（`uvicorn/protocols/http/h11_impl.py:414`），繞過 `main.py` 刻意不記訊息的設計。
2. LiteLLM 在 `LiteLLM`、`LiteLLM Router`、`LiteLLM Proxy` 三個 logger 上**自行安裝 handler**（`litellm/_logging.py:600–603`），只壓低等級無法讓它們遵守本專案的格式。

本計畫一併處理。

## 一句話

後端把每個請求、每次模型呼叫（含完整輸入輸出）、每次稽核、每個錯誤寫成一行 JSON，存進掛載出來的 `logs/` 資料夾（每天一個子資料夾、系統事件與模型全文分兩個檔、保留 30 天）；後端起不來的錯誤、nginx、瀏覽器端錯誤也寫進同一個資料夾。**到醫院時只要複製 `logs/`。**

## 為什麼不用監控平台

| 方案 | 適合嗎 | 理由 |
|---|---|---|
| **A. 結構化 log 檔**（本計畫） | 是 | 不新增服務與套件；離線可用；到現場複製一個資料夾帶走 |
| B. 院內自架 Grafana＋Loki＋Prometheus | 暫不 | 多 3～4 個容器要搬映像與維護；院內沒人看面板就沒有用 |
| C. 自架 Sentry | 否 | 自架版需二十多個容器，對單台 VM 太重 |
| D. OpenTelemetry | 暫不 | 只有一個後端，自己的追蹤碼已足以串起關係 |

**切換條件**：院方資訊室願意在院內看面板，或擴到多台 VM 時，改評估 B。A 的 JSON Lines 可直接被 Loki 讀取。

## 運作方式

```
容器啟動 ─▶ python -m app.preflight：驗證設定 → 匯入 app → DB migration
              └ 任一步失敗 ─▶ app.startup_failed（寫進 app.jsonl）後以非 0 結束
           ─▶ uvicorn 啟動 ─▶ 清除所有第三方 logger 自帶的 handler，一律交給本專案的 handler

HTTP 請求 ─▶ 最外層 middleware：request_id（存在 request.state 與 contextvar）
              ├─ 單項稽核：執行「前」產生 audit_id ─▶ 每次模型呼叫 llm.attempt／llm.io 帶 audit_id
              │                                     └▶ 結果寫入 audit_runs（id 沿用 audit_id）
              ▼
           回應結束（串流則到串流結束）─▶ http.request
夜間排程 ─▶ batch_id，建立工作者「之前」設定，工作者自動繼承；每項稽核同樣有 audit_id
瀏覽器 ─▶ POST /api/v1/client-errors ─▶ frontend.error

呼叫端（event loop）：套白名單、產生安全例外摘要，做成不可變的 dict ─▶ 放進佇列（不寫檔）
   佇列 A（系統事件）─▶ 寫檔執行緒 A ─▶ stdout ＋ logs/<台北日期>/app.jsonl
   佇列 B（llm.io）  ─▶ 寫檔執行緒 B ─▶ logs/<台北日期>/llm.jsonl（不送 stdout）
維護執行緒（每 10 分鐘）─▶ 封存前一天（壓縮）、依天數與容量刪除、檢查磁碟剩餘空間
nginx ─▶ 安全格式 access log ─▶ logs/nginx/

到醫院：複製 logs/ 整個資料夾（主要方式）；需要容器狀態時另跑選用的診斷腳本
```

三層追蹤碼：`request_id`（一次 HTTP 請求）、`batch_id`（一次夜間批次）、`audit_id`（一次單項稽核，含其下所有模型呼叫）。

## 要記錄的事件

每一行都有：`ts`（台北時間，ISO 8601 帶時區，例：`2026-12-07T02:05:12.345+08:00`）、`level`、`event`、`logger`，以及有的話的 `request_id`／`batch_id`／`audit_id`。

| event | 檔案 | 何時 | 欄位 |
|---|---|---|---|
| `app.start` | app | 後端啟動完成 | 程式版本（git commit）、DB migration 版本、使用中模型的設定名稱與模型名（不含 key）、主要設定值（不含機密） |
| `app.stop` | app | 後端正常關閉 | 被丟棄的 log 筆數（依佇列分列） |
| `app.startup_failed` | app | preflight 任一步失敗（後端不會啟動） | 失敗步驟（`settings`／`import`／`migration`）、目前與目標的 migration 版本（有的話）、例外類型鏈與位置 |
| `http.request` | app | 每個 `/api/` 請求結束 | method、路由樣板（不記 query；無對應路由記 `unmatched`）、status、duration_ms（一般請求到回應送完；串流到串流結束）、patient_key（路徑有的話）、`client_aborted`、串流另記 `stream_outcome`（`ok`／`error`／`aborted`） |
| `llm.attempt` | app | 每一次應用層嘗試（第 1 次＋格式重試） | audit_id、rule、prompt_version、system_prompt_version、provider、model、attempt（第幾次／上限）、outcome（`ok`／`format_invalid`／`truncated`／`error`）、error_type、`error_status`、queue_ms（排隊等並行上限與 ChatGPT 互斥的時間）、duration_ms（只含實際呼叫模型）、prompt_tokens、completion_tokens、finish_reason、格式錯誤的欄位位置與錯誤類型 |
| `llm.stream_error` | app | 測試對話串流途中失敗（HTTP 已回 200） | config_id、error_type、error_status、已收到的字數 |
| `llm.io` | llm | 每一次應用層嘗試 | audit_id、attempt、system_prompt_version、送出的 messages（**不含** system 訊息全文）、模型的完整原始輸出（含失敗的）；受 `LOG_LLM_CONTENT` 控制 |
| `llm.system_prompt` | llm | 某版 system prompt 在該檔第一次出現時，由寫檔執行緒自動寫在 `llm.io` 之前 | system_prompt_version、全文 |
| `audit.run` | app | 每次單項稽核結束 | audit_id、patient_key、rule、business_date、status、verdict、duration_ms、來源（`api`／`batch`） |
| `batch.*` | app | 批次開始、結束、中斷 | batch_id、business_date、attempt、病患數、執行數、失敗數 |
| `frontend.error` | app | 瀏覽器端錯誤 | 錯誤名稱、訊息（遮蔽後、UTF-8 上限 1 KB）、頁面路由（去 query／hash）、Next.js `digest`、堆疊前 5 層（檔名去 query、行號）、`source`（`boundary`／`global`／`window`） |
| `frontend.error_dropped` | app | 每分鐘一次（有丟棄時） | 被限流或過大而丟棄的回報數 |
| `log.dropped` | app | 每分鐘一次（有丟棄時）、`app.stop` | 各佇列丟棄筆數、因容量或磁碟不足暫停 `llm.io` 的時間 |
| `log.maintenance` | app | 封存、刪除、磁碟不足時 | 動作、資料夾日期、檔案大小、目前總量、磁碟剩餘 |
| `error` | app | 任何被接住或未預期的例外 | 例外類型鏈與程式位置（檔名、行號、函式），**不記訊息**；所有攔截點共用同一個描述函式 |

### 欄位的限制說明

- **`error_status` 不一定是閘道真正回的 HTTP 狀態碼**：LiteLLM 會自行設定（`APIConnectionError` 一律 500、`Timeout` 預設 408）。要和 `error_type` 一起看。
- **`llm.attempt` 記應用層嘗試，不是實際 HTTP 次數**：LiteLLM 內部另有網路重試（`LLM_STRUCTURED_NUM_RETRIES`）；`duration_ms` 只含取得同時數上限後的模型呼叫（含 LiteLLM 內部重試），排隊時間在 `queue_ms`。
- **來源只分 `api`／`batch`**：「一鍵稽核」在前端是並行呼叫多次單項 API（`useAuditRuns.ts` `createRunAll`），後端分不出來。
- **正式環境的 Server Component 錯誤**，瀏覽器只拿得到通用訊息與 `digest`，沒有原始堆疊；用 `digest` 對照伺服器端的 Docker log。

### 模型輸入輸出全文（使用者 2026-12-07 決定記錄並帶出）

- **前提**：院方提供的資料已去識別化（使用者 2026-11-10 確認，見 [security-privacy.md](../conventions/security-privacy.md)；根目錄 `data/` 已進版控）。模型的輸入與輸出都由這份資料產生，帶出醫院不會比 repo 本身多暴露什麼。
- **開關**：`LOG_LLM_CONTENT`，預設開；關閉時 `llm.io`、`llm.system_prompt` 都不寫。
- **切換條件**：院方改為提供未去識別化的資料時，**先關掉 `LOG_LLM_CONTENT`**，再依 [ADR 0002](../adr/0002-llm-phi-policy.md) 重新評估；已寫出的 log 依院方規定處理。
- 這與現行規範衝突（`security-privacy.md`「禁止記錄紀錄全文」、`llm.md`「log 只記版本號，不記內容」「log 只記截斷時的輸出 token 數，不記內容」），以 ADR 0018 記錄並同步修改兩份規範。
- **system prompt 只靠 log 資料夾就能還原**：`llm.io` 在佇列中帶著 system prompt 字串的參照（Python 字串共用，不多佔記憶體），寫檔執行緒 B 在每個 `llm.jsonl` 檔第一次遇到某版本時，先寫一筆 `llm.system_prompt` 全文，再寫 `llm.io`（其中不重複全文）。兩筆由同一個執行緒依序寫，不會只丟其中一筆。

### 不記錄

- 姓名、病歷號、身分證字號、HHISNUM（去識別化資料本來就沒有；HHISNUM 只在檔名，不進 log）。
- API key、密碼、session token、ChatGPT token：系統機密，**全文記錄也不包含**。`llm.io` 只記 messages 與輸出，不記呼叫參數（`api_key`、`api_base` 等）。
- 後端的例外訊息本身（可能夾帶 API key 或連線資訊）；只記類型、位置與可列舉的欄位。
- 網址的 query string（後端路由、前端頁面路由、前端堆疊的檔名都去掉）。

做法是**白名單**：每個 event 只輸出上表列出的欄位，其他一律丟棄。適用於**所有 logger**：啟動完成時清除所有已存在 logger 自帶的 handler（包含 LiteLLM、uvicorn、asyncio、SQLAlchemy），全部改為往上傳到本專案的 handler；非本專案的 logger 只輸出 `ts`、`level`、`logger`、`event=third_party`、訊息範本的固定字串（不代入參數）、例外類型與位置。

## 例子（輸入 → 步驟 → 輸出）

情境：12/7 02:00 排程稽核 12/6 的 W63，院方閘道 02:05 起回報不可用。

1. 02:00 排程開始批次 → `batch.start`，batch_id=`b1…`
2. 某病患 R02（audit_id=`a7…`）第 1 次嘗試，3.1 秒後失敗 → `llm.attempt` outcome=`error`；`llm.io` 記下送出的 messages（輸出為空）
3. 該項記為執行失敗 → `audit.run` audit_id=`a7…`、status=`FAILED`
4. 批次結束 → `batch.finish` 失敗數 41

帶回來的 `logs/2026-12-07/app.jsonl`（節錄）：

```json
{"ts":"2026-12-07T02:05:12.345+08:00","level":"WARNING","event":"llm.attempt","batch_id":"b1…","audit_id":"a7…","rule":"R02","provider":"local","model":"…","attempt":"1/3","outcome":"error","error_type":"ServiceUnavailableError","error_status":503,"duration_ms":3104}
```

看的人可以得出：「02:05 起，41 項稽核都在模型呼叫這一步失敗，上游回報不可用；先查院方閘道當時的狀態。」若是格式錯誤，再用 `audit_id` 到 `llm.jsonl` 看模型實際寫了什麼。

## 到醫院取 log

### 主要方式：複製 log 資料夾（使用者 2026-12-07 決定）

在 VM 主機複製 `<BACKEND_DATA_DIR>/logs/`（預設 `backend/data/logs/`）整個資料夾。注意事項寫進部署文件：

- **權限**：entrypoint 設了 `umask 077`，後端寫的檔案只有容器執行帳號讀得到。複製的人要與 `APP_UID`（預設 1000）同一個 UID，否則需 `sudo`。
- **當天的檔案還在寫入**：最後一行可能只寫一半，分析時略過；之前的日子已封存為 `.gz`。
- **只複製 `logs/`**，不要整個 `backend/data/`：那裡還有 DB、ChatGPT token 等機密。

### nginx log

- `access_log` 以自訂格式寫入 `logs/nginx/access-<日期>.log`：只記時間、method、不含 query 的路徑（`$uri`）、狀態碼、耗時、upstream 狀態；不記 IP、Referer、User-Agent。路徑含變數，因此設 `root`、不用 `buffer`，並設 `open_log_file_cache`。
- **時區**：nginx 容器設 `TZ=CST-8`（POSIX 時區字串，Alpine 的 musl 不需 tzdata 即可解析），檔名日期與時間為台北時間。**待容器驗收**。
- **權限**：部署時在主機預建 `logs/nginx/`，擁有者 UID 101（nginx-unprivileged）、群組 `APP_GID`、權限 `2770`；nginx 容器以 compose `group_add: [APP_GID]` 加入同群組。這樣只有這個子資料夾放寬給 nginx，後端其他檔案仍是 `umask 077`；後端可刪除 nginx 的舊檔（刪除只需資料夾的寫入權限）。部署腳本或文件寫明預建步驟。
- **驗收不過時**：不視為完成；回報使用者決定（退回 Docker log 會失去「只複製資料夾」的效果）。
- **`error_log`** 路徑不能用變數，維持送 stderr（Docker 保存，不在 `logs/` 內）。nginx 的錯誤訊息格式固定含**來源位址與原始請求行（可能含 query）**，無法改格式；因此「不記 IP、不記 query」的範圍是 `logs/` 資料夾，不含 Docker 裡的 nginx 錯誤 log。

### 選用：診斷腳本

`scripts/collect-diagnostics.sh`，只在需要 log 資料夾以外的資訊時才跑，產出 `diagnostics-<YYYYMMDD-HHMM>.zip`：

| 內容 | 來源 | 安全處理 |
|---|---|---|
| 容器狀態 | `docker compose ps`、`docker inspect --format`（只取映像 ID、建立時間、狀態、重啟次數、健康檢查結果） | 不輸出完整 inspect：它含 `Config.Env`，裡面有機密 |
| DB 摘要 | `python -m app.diagnostics`（查詢經 `crud` 層）；後端沒在跑時用 `docker compose run --rm --no-deps --entrypoint python backend -m app.diagnostics`，唯讀開 DB | 只輸出統計；不含 key |
| 磁碟用量 | `df`、`du` | — |
| `MISSING.txt` | 腳本產生 | 每項各自設逾時，收不到的列出原因 |

用後端映像內的 Python `zipfile` 打包；產出檔權限 0600；`.gitignore` 加入 `diagnostics-*.zip`。

## 寫檔、封存與容量

### 目錄結構

```
backend/data/logs/
├── 2026-12-07/          ← 今天（台北日期），寫入中
│   ├── app.jsonl
│   └── llm.jsonl
├── 2026-12-06/
│   ├── app.jsonl.gz     ← 封存後
│   └── llm.jsonl.gz
├── …
└── nginx/
    ├── access-2026-12-07.log
    └── …
```

- 資料夾日期是**事件寫入時的台北日期**，不是稽核日（12/6 的資料在 12/7 02:00 稽核，log 在 `2026-12-07/`；找某稽核日用 `business_date` 篩選）。
- 格式為 JSON Lines（一行一筆、UTF-8、`ensure_ascii=False`）；可用 `zcat`、`jq`、`grep`，或在自己的電腦匯入 DuckDB／SQLite。

### 佇列與寫檔執行緒

- **兩條佇列、兩個寫檔執行緒**，各自擁有自己的檔案（A 寫 `app.jsonl`、B 寫 `llm.jsonl`），互不阻塞。
- **放入佇列前**（呼叫端）就套白名單、產生安全例外摘要，做成不可變的 dict；不使用標準 `QueueHandler.prepare()`（它會先格式化並清掉 `exc_info`，例外資訊在消費端已拿不到）。
- **容量**：A 預設 10,000 筆（每筆約 0.3 KB，約 3 MB）；B 預設 200 筆（每筆約 30 KB，約 6 MB，含 Python 物件額外開銷估計 20 MB 內）。佇列滿時不等待，直接丟棄並計數；B 滿時只丟 `llm.io`，A 不受影響。
- **寫入時依當下的台北日期決定資料夾**；日期改變時，寫檔執行緒關閉舊檔、開新檔。只有寫檔執行緒碰「今天」的檔案。
- **重啟不覆蓋**：檔案一律以附加模式（`a`）開啟，重啟後接在同一天的檔案後面寫。上次若是異常結束（最後一行只寫一半、沒有換行），開檔時先補一個換行，避免新的第一筆和殘缺的那一行黏在一起。
- **關閉順序**：停止接收 → 各佇列放入停止記號（佇列滿時先丟棄一筆最舊的再放）→ 等寫檔執行緒寫完（各最多 10 秒）→ 寫 `app.stop`。compose 為後端設 `stop_grace_period: 30s`（預設 10 秒不夠）。

### 封存（壓縮）

- 由**維護執行緒**每 10 分鐘檢查一次；只封存「日期早於今天、且寫檔執行緒已關閉」的檔案（寫檔執行緒換日時會發出「某日已關閉」的通知；啟動時，非今天的 `.jsonl` 都視為已關閉）。
- 換日後才寫進來、但時間屬於前一天的事件（佇列尚未消化完的），一律寫進**今天**的檔案，`ts` 仍是原時間；不再打開已關閉的舊檔，避免和壓縮競爭。
- 壓縮以串流方式（每次讀 1 MB）寫到 `app.jsonl.gz.tmp`，完成後 `os.replace` 成 `.gz`，再刪除原檔。中途中斷時，下次檢查刪除殘留的 `.tmp` 並重新壓縮。
- 壓縮不在寫檔執行緒內做（100 病房時單檔可達 0.6 GB，估計壓縮數十秒）。

### 保留與容量上限

- **天數**：保留 `LOG_RETENTION_DAYS`（30）天的資料夾與 nginx 檔。
- **總容量**：`LOG_MAX_TOTAL_GB`（暫定 10）計入 `logs/` 下所有檔案（含 nginx、`.tmp`）。每 10 分鐘檢查；超過時從最舊的日期刪起，**不刪今天的檔案**。
- **只剩今天仍超過上限，或磁碟剩餘低於 `LOG_MIN_FREE_GB`（暫定 2）時**：暫停寫入 `llm.io`（丟棄並計數），系統事件照寫；條件解除後自動恢復。理由：DB 與 log 在同一個磁碟，log 不能把 DB 擠到寫不進去。
- 所有封存、刪除、暫停都記 `log.maintenance`。

### 寫不進去時

- 不使用標準 `Handler.handleError`：它會把例外訊息與原始 `record.msg`、參數印到 stderr，繞過白名單。改為自訂：只印「log 寫入失敗：handler=…、error=<類型>」到 stderr，同一種錯誤每分鐘最多印一次，並計入 `log.dropped`。
- log 失敗**不中斷服務**。

### 開發模式

`scripts/dev.sh` 的 uvicorn 也加 `--no-access-log`；`--reload` 時每次重載是新的子行程，handler 與執行緒隨子行程重建。實作時驗證不會重複建立。

## 瀏覽器端錯誤回報

### 前端

- 修改既有的 `frontend/src/app/error.tsx`：保留 Next.js 16.3.6 的 `retry`，`useEffect` 中回報。
- 新增 `global-error.tsx`：自行提供 `<html>`、`<body>` 與基本樣式（root layout 已被取代，不能依賴 Providers）。
- 新增 `frontend/src/instrumentation-client.ts`：在 hydration 前註冊 `window` 的 `error`／`unhandledrejection`，避免漏掉元件掛載前的錯誤。
- 同一個錯誤（名稱＋訊息＋路由）10 秒內只回報一次；回報用 `fetch(..., { keepalive: true })`，失敗時不重試、不再回報，避免遞迴。
- 訊息與堆疊在送出前先去掉 URL 的 query 與 hash。

### 後端 `POST /api/v1/client-errors`

API 不需登入（[ADR 0016](../adr/0016-api-without-login.md)），任何連得到的人都能呼叫，所以內容視為**不可信輸入**：

| 防護 | 做法 |
|---|---|
| 本文大小 | nginx 對這個 location 設 `client_max_body_size 4k`；後端在解析前以串流讀取，超過 4 KB 立即回 413（不依賴 `Content-Length`，涵蓋 chunked） |
| 頻率 | nginx `limit_req`（每秒 2 筆、突發 20）；後端另有全域額度每分鐘 60 筆（固定時間窗），超過回 429 |
| 超額時的紀錄 | 被拒的請求不寫 `frontend.error`、也不寫逐筆 `http.request`，只累計到每分鐘一筆的 `frontend.error_dropped` |
| 內容 | Pydantic 驗證欄位；字串以 **UTF-8 位元組**截斷；再遮蔽 `token=`、`key=`、`password=`、`Bearer …`、URL 內嵌帳密等樣式 |
| 回應 | 一律 204，不回傳內容 |

## 實作範圍

| # | 檔案 | 改動 |
|---|---|---|
| 1 | `backend/app/core/logging.py` | 白名單 dict 事件、安全例外摘要、兩條佇列與寫檔執行緒、依台北日期分資料夾的檔案寫入、維護執行緒（封存、刪除、容量、磁碟）、自訂寫入失敗處理、清除第三方 handler |
| 2 | `backend/app/core/errors.py`（新增） | 共用的安全例外描述函式；`main.py`、`audit/service.py`、`scheduler.py`、`batch_queue.py`、`chat_stream.py` 的攔截點都改用它 |
| 3 | `backend/app/core/config.py`、`backend/.env.example` | `LOG_DIR`、`LOG_RETENTION_DAYS`（30）、`LOG_MAX_TOTAL_GB`（10）、`LOG_MIN_FREE_GB`（2）、`LOG_QUEUE_SIZE`（10000）、`LOG_LLM_QUEUE_SIZE`（200）、`LOG_LLM_CONTENT`（true）、`CLIENT_ERROR_MAX_PER_MINUTE`（60） |
| 4 | `backend/app/main.py` | 最外層 request middleware；`app.start`、`app.stop`；啟動完成後清除第三方 handler；關閉時排空佇列 |
| 5 | `backend/app/preflight.py`（新增）、`backend/docker/entrypoint.sh`、`backend/alembic/env.py` | preflight：驗證設定 → 匯入 app → 以 Alembic Python API 升級；`env.py` 在 `config.attributes["configure_logger"]` 為 False 時不呼叫 `fileConfig`（Alembic 文件的作法），命令列直接跑 `alembic` 時行為不變；失敗時寫 `app.startup_failed`、排空佇列後以非 0 結束 |
| 6 | `backend/app/services/audit/service.py`、`batch.py`、`batch_queue.py` | 執行前產生 audit_id 並沿用為 `audit_runs.id`（UUID 主鍵可指定，不需 migration）；batch_id／audit_id 的 contextvar 在 `finally` reset；`audit.run`、`batch.*` 改為結構化 |
| 7 | `backend/app/services/llm/structured.py`、`gateway.py`、`chat_stream.py` | `llm.attempt`、`llm.io`；`llm.stream_error` 與 `stream_outcome` |
| 8 | `backend/app/api/v1/endpoints/client_errors.py`、`schemas/client_error.py`（新增）、`api/v1/router.py` | 錯誤回報 API 與註冊 |
| 9 | `backend/app/diagnostics.py`、`backend/app/crud/diagnostics.py`（新增） | 選用腳本的 DB 摘要；查詢放 crud 層 |
| 10 | `frontend/src/app/error.tsx`、`global-error.tsx`（新增）、`frontend/src/instrumentation-client.ts`（新增）、`frontend/src/lib/api/clientErrors.ts`（新增）、`frontend/src/types/api.ts`（`npm run gen:api` 重新產生） | 瀏覽器端錯誤回報 |
| 11 | `backend/Dockerfile`、`docker-compose.yml`、`scripts/dev.sh` | 版本 build arg；`--no-access-log`；三個容器加 json-file `max-size: 50m`／`max-file: 5`；後端 `stop_grace_period: 30s`；nginx 掛載 `logs/nginx/`、`group_add`、`TZ=CST-8` |
| 12 | `deploy/nginx/default.conf` | 安全 log 格式依日期寫檔；`client-errors` 的大小與頻率限制 |
| 13 | `scripts/collect-diagnostics.sh`（新增）、`.gitignore` | 選用診斷腳本 |
| 14 | 測試 | 見下表 |
| 15 | 文件 | ADR 0018；`security-privacy.md`（白名單、模型全文的前提與開關、nginx error log 的例外）；`llm.md`（第 53、95 行的「log 不記內容」改寫）；`deployment-docker.md`（取 log 步驟、權限、預建 `logs/nginx/`）；`glossary.md`（request ID、audit ID） |

不新增依賴：後端只用標準函式庫（`logging`、`queue`、`threading`、`contextvars`、`json`、`gzip`、`zipfile`、`zoneinfo`）；前端用 Next.js 內建機制。

### 測試

| 測試 | 確認什麼 |
|---|---|
| 白名單 | 非白名單欄位被丟棄；帶 `exc_info` 時只有類型與位置、沒有訊息 |
| 第三方 logger | 直接觸發 `uvicorn.error`（含 exc_info）、`LiteLLM`、`asyncio` 的 log，所有輸出（stdout、檔案）都不含訊息參數與例外訊息 |
| 寫入失敗 | formatter 例外、檔案不可寫、佇列滿時，stderr 只有安全訊息且限頻 |
| middleware | 路由樣板、不記 query；404／405／500 各一筆；500 時讀得到 request_id；串流正常／途中錯誤／客戶端中斷三種 `stream_outcome` |
| 追蹤碼 | 批次中多個工作者並行時，每筆 `llm.attempt` 的 audit_id 對應正確的 `audit_runs.id`；contextvar 在結束後清除 |
| `llm.attempt`／`llm.io` | 四種 outcome；開關關閉時完全不寫；任何情況都不含 `api_key`、`api_base` |
| system prompt 還原 | 只讀 `logs/` 資料夾就能還原每筆 `llm.io` 的完整 system prompt，包含換日與重啟後 |
| 寫檔與封存 | 台北 00:00 前後寫到不同資料夾；換日後的晚到事件寫進今天；封存中斷後可恢復；不刪今天的檔案 |
| 容量 | 超過總量刪最舊；只剩今天仍超過或磁碟不足時暫停 `llm.io`、系統事件照寫、條件解除後恢復 |
| 佇列 | B 滿時 A 照寫；關閉時兩條佇列都排空 |
| 重啟 | 重啟後附加在同一天的檔案後面、不覆蓋；上次最後一行殘缺時，新的第一筆仍是完整的一行 |
| preflight | 設定錯誤、匯入錯誤、migration 失敗各寫一筆 `app.startup_failed`（不含訊息）且以非 0 結束；`env.py` 不再重設 logging |
| `client-errors` | 正常寫入；超過 4 KB（含 chunked、無 Content-Length）回 413；超過頻率回 429 且只計入 `frontend.error_dropped`；位元組截斷與遮蔽 |
| 前端 | 錯誤邊界、`global-error`、window 事件都會回報；同一錯誤 10 秒內只回報一次；回報失敗不影響畫面也不遞迴 |
| 診斷摘要 | 輸出不含 key；DB 不存在或被鎖時回報錯誤而不是崩潰 |
| 容器驗收（手動） | nginx 依台北日期寫檔、`logs/nginx/` 權限、後端可刪除 nginx 舊檔、取 log 步驟可照文件完成 |

## 量的估計（推論，未實測）

假設：100 病房 × 50 床 ＝ 5,000 位病患（使用者 2026-12-07 告知，以滿床估）；每人每晚 3 項每日規則；平均每項 1.2 次模型呼叫；`llm.io` 每次輸入 10～30 KB、輸出 2～5 KB；系統事件每行約 300 bytes。

佐證（Codex 以現有 W63 兩日資料量測）：124 份輸入平均 11.05 KB、最大 24.53 KB；gzip 後約為原體積 15%。未含輸出、system prompt 與格式重試的歷史。

| 項目 | W63（41 位） | 100 病房（5,000 位） |
|---|---|---|
| 每晚稽核項數 | 約 123 | 約 15,000 |
| 每晚模型呼叫 | 約 150 | 約 18,000 |
| `llm.jsonl` 每天（未壓縮） | 2～6 MB | 0.2～0.6 GB |
| `app.jsonl` 每天（未壓縮） | 3～6 MB | 0.1～0.3 GB（見下方情境） |
| 30 天合計（29 天壓縮＋今天未壓縮） | 約 0.1 GB | **約 1～5 GB** |
| 第一次打開排程（補 3 天） | — | 單晚約 3 倍 |

- **白天請求量情境**：100 個頁面持續輪詢、每 3 秒一支 API、8 小時、每行 300 bytes ≈ 0.29 GB（`useWardRunningPoll.ts`；只在有稽核執行中時輪詢，每次刷新可能呼叫多支 API）。使用人數未知，是最不準的一項。
- **其他磁碟用量**：nginx access log（量級同 `http.request`）、Docker log 上限（3 容器 × 50 MB × 5 ≈ 0.75 GB）、壓縮暫存檔（最大約一天份）。
- **記憶體**：兩條佇列滿載約 25 MB 內；壓縮以 1 MB 為單位串流讀寫。
- **寫入速度**：一天 0.6 GB，平均約 0.007 MB/s；集中在 5 小時也約 0.03 MB/s。平均頻寬不是問題，但尖峰與磁碟延遲未實測。
- 10 GB 上限約為估計上限的 2 倍，**不是已驗證的餘裕**；以院方給的磁碟空間為準，上線後依實際大小調整。

### 比 log 更大的問題（不在本計畫範圍，記錄供上線規劃）

- **一晚跑不完**：15,000 項 × 每項約 20 秒 ÷ 同時 3 個 ≈ 28 小時；5 小時內跑完需同時約 17 個以上，取決於院方 LLM 閘道。**後果**：排程只補最近 3 天（`schedule_policy.py`），長期落後時，超過 3 天還沒跑完的日子會**永遠不再自動稽核**。
- **SQLite 資料量**：每晚新增約 15,000 筆稽核結果與 Evidence；已達 ADR 0017「改用 PostgreSQL」的條件。

## 決定紀錄

### 使用者已決定（2026-12-07）

| # | 問題 | 決定 |
|---|---|---|
| 1 | 保留天數 | 30 天；總容量上限暫定 10 GB |
| 2 | 模型原始輸入輸出 | 完整記錄並帶出醫院（院方資料已去識別化）；以 `LOG_LLM_CONTENT` 控制 |
| 3 | 帶出整個 DB | 本次不做 |
| 4 | 來源 IP | 不記（範圍是 `logs/`；Docker 裡的 nginx 錯誤 log 格式固定含 IP） |
| 5 | heartbeat | 不做；以 `app.start`／`app.stop` 判斷異常結束 |
| 6 | 取 log 方式 | 直接複製 `logs/`；診斷腳本選用 |
| 7 | 瀏覽器端錯誤 | 本次一起做 |
| 8 | log 時間 | 帶時區的台北時間 |

### 待院方提供（不影響開工，影響上線設定）

- VM 磁碟空間（決定 `LOG_MAX_TOTAL_GB`、`LOG_MIN_FREE_GB`）。
- 院內 NTP 校時伺服器。
- log 帶出醫院的流程：誰核准、要不要加密、帶出後保存多久。
- 院方資料檔在 VM 上保留多久（影響能否在現場重現當時的稽核）。

## 不在本次範圍

- LiteLLM 內部網路重試的逐次紀錄。
- 區分「一鍵稽核」與「單項稽核」。
- 監控面板、告警通知。
- 帶出整個 DB。
- 院內查看 log 的網頁畫面。

## 已知限制

- 到醫院取檔的間隔超過 30 天，或觸及總容量上限時，最舊的 log 會被刪掉。
- 異常結束（當機、斷電、`kill -9`）時，佇列中還沒寫進檔案的 log 會遺失（通常是最後幾秒）；正常停止時會先排空。`app.start` 前沒有 `app.stop`，就代表發生過這種情況。
- VM 時鐘若不準（無網路校時），log 時間跟著不準。
- log 與 DB 在同一個磁碟；已用「磁碟不足時暫停 `llm.io`」降低風險，但無法完全避免。
- 沒有 heartbeat：一段時間沒有 log，無法區分是沒人使用、後端停了，還是卡住。
- Next.js 伺服器端（SSR）的錯誤只進 Docker log；SSR 連不上後端（連線被拒）時，後端也不會有 `http.request`。容器重建後，前端與 nginx 的 Docker log 會消失。
- 瀏覽器端錯誤只在瀏覽器還連得到後端時送得出去；整個網頁連不上時只能看 nginx log。
- 在 preflight 之前就失敗的錯誤（例如容器內 Python 本身起不來）只會出現在 Docker log。
- nginx 的錯誤 log（Docker 內）含來源位址與原始請求行。

## 審查紀錄

### v1（Codex gpt-6.1-sol，high）：15 條，全部採納

| 意見 | 核對結果 | 處理 |
|---|---|---|
| uvicorn 會另印完整 traceback 與訊息 | 屬實（`starlette/middleware/errors.py:183`、`uvicorn/protocols/http/h11_impl.py:414`） | 列為現存問題；接管 uvicorn logger |
| 診斷包的 nginx log、`docker inspect` 未過濾 | 屬實 | 自訂 nginx 格式；inspect 只取指定欄位 |
| `llm.attempt` 無法對應到單項稽核 | 屬實（`audit_runs.id` 在寫入時才產生） | 新增 audit_id，執行前產生 |
| 後端起不來時收不到資料 | 屬實（`entrypoint.sh` migration 失敗即結束） | v4 改為 preflight 寫進 `logs/` |
| 沒涵蓋 LiteLLM 內部重試 | 屬實 | 明定記應用層嘗試 |
| 狀態碼不一定是真實 HTTP 回應 | 屬實（`APIConnectionError` 固定 500） | 改名 `error_status` |
| middleware 的 500／串流語義 | 採納 | 存在 `request.state`；定義各狀況 |
| 背景攔截點只記類型 | 屬實 | 共用描述函式 |
| 後端分不出一鍵稽核 | 屬實 | 只分 `api`／`batch` |
| 來源 IP 拿不到護理站 | 採納 | 不記 |
| 輪替命名、保留語義 | 採納 | v4 改為自寫，明定封存流程 |
| 同步寫檔會卡 event loop | 採納 | 佇列＋寫檔執行緒 |
| 收集器寫死路徑、離線 zip、權限 | 採納 | 讀 compose 設定、Python 打包、0600 |
| 外帶政策應由院方決定 | 採納 | 列入待院方提供 |
| 例子時間換算錯 | 屬實 | 已修正 |

### v3（Codex gpt-6.1-sol，high）：15 條，全部採納

| 意見 | 核對結果 | 處理 |
|---|---|---|
| Alembic 的 `fileConfig` 會重設 logging | 屬實（`alembic/env.py:18–19`） | preflight 設 `configure_logger=False`，`env.py` 依此略過 |
| 標準 `handleError` 會印出訊息與參數 | 採納（Codex 以 Python 3.12 實測） | 自訂安全、限頻的寫入失敗處理 |
| LiteLLM 自帶 handler | 屬實（`litellm/_logging.py:600–603`） | 啟動完成時清除所有第三方 handler；測試直接觸發 |
| 換日與壓縮的競態 | 採納 | 只封存已關閉的檔；晚到事件寫進今天；`.tmp`＋`os.replace`；啟動時補做 |
| 10 GB 只在換日檢查 | 採納 | 每 10 分鐘檢查、計入 nginx 與暫存、不刪今天、磁碟不足時暫停 `llm.io` |
| `client-errors` 仍可灌爆 log | 採納 | nginx 限大小與頻率；後端解析前限位元組；超額只計數 |
| 佇列消費與關閉契約不完整 | 採納 | 兩個寫檔執行緒；放入前做安全快照；關閉順序；`stop_grace_period` |
| system prompt 去重可能無法還原 | 採納 | 由寫檔執行緒 B 在同一檔內先寫全文；測試只靠 `logs/` 還原 |
| nginx 權限沒有可落地配置 | 採納 | 預建 `logs/nginx/`、UID 101＋`APP_GID`、`2770`、`group_add`；`TZ=CST-8` |
| nginx `error_log` 含 IP 與 query | 採納 | 明定「不記」的範圍是 `logs/`；列入已知限制 |
| Next.js 覆蓋範圍 | 屬實（`error.tsx` 已存在且使用 `retry`） | 改既有檔、`global-error` 自帶 html、`instrumentation-client.ts` |
| 前端錯誤是不可信輸入 | 採納 | 去 query、遮蔽、UTF-8 位元組上限 |
| 啟動前錯誤與串流錯誤 | 屬實（`chat_stream.py` 出錯仍回 200） | preflight 涵蓋設定與匯入；`stream_outcome`、`llm.stream_error` |
| 漏列接線與規範同步 | 屬實（`llm.md` 第 53、95 行） | 補 router、`gen:api`、`llm.md`、crud |
| 「待決已全部確認」與正文不一致 | 屬實 | 分成「使用者已決定」與「待院方提供」 |
