# ADR 0018：離線環境的執行紀錄（結構化 log 檔，複製資料夾帶走）

- 狀態：採用
- 日期：2026-12-07
- 規劃紀錄：[docs/plans/logging-diagnostics.md](../plans/logging-diagnostics.md)（細節、估算與兩輪審查紀錄）

## 背景

系統將部署到醫院內完全沒有網路的 VM，上線目標 100 病房、每病房約 50 床。開發者無法連進去看狀況，只能定期到現場取資料；夜間排程（[ADR 0017](0017-audit-schedule.md)）在無人時執行，事後也多半無法重現當下狀況。

原本的 log 只印到 stdout、由 Docker 保存：容器重建就消失、沒有大小上限、沒有 request ID 與耗時、模型呼叫無法對應到單項稽核；而 uvicorn 會另外印出完整 traceback 與例外訊息，LiteLLM 也自帶 handler，兩者都繞過 `main.py` 不記例外訊息的設計。

## 決策

1. **結構化 log 檔，不建監控平台。** 每件事寫成一行 JSON（JSON Lines），存到主機掛載的 `<DATA_DIR>/logs/`。不新增服務與套件。院方願意在院內看面板或擴到多台 VM 時，再評估 Grafana＋Loki。
2. **到醫院時直接複製 `logs/` 資料夾。** 後端起不來的錯誤（`python -m app.preflight`）、瀏覽器端錯誤（`POST /api/v1/client-errors`）、nginx 請求（`logs/nginx/access-<日期>.log`，文字格式）都寫進這個資料夾。診斷腳本只是選用。
3. **每天一個資料夾，依台北日期；分兩個檔。** `app.jsonl` 放系統事件（請求、稽核、批次、錯誤、啟動／關閉、瀏覽器錯誤），`llm.jsonl` 放模型呼叫全文。時間欄位為帶時區的台北時間（`+08:00`）。
4. **模型輸入輸出全文要記錄，並隨 log 帶出醫院。** 前提是院方提供的資料已去識別化（使用者 2026-11-10 確認）。以 `LOG_LLM_CONTENT`（預設開）控制。**院方改為提供未去識別化的資料時，先關掉此開關**，再依 [ADR 0002](0002-llm-phi-policy.md) 重新評估。system prompt 每個檔案每版只記一次全文。
5. **機密一律不記**：API key、密碼、session token、ChatGPT token、呼叫參數（`api_key`、`api_base`）；後端的例外訊息也不記，只記類型與程式位置。每種事件只輸出白名單欄位；所有 logger（含 uvicorn、LiteLLM）都改走本專案的 handler。
6. **寫檔不阻塞稽核。** 呼叫端只把過濾後的資料放進記憶體佇列；兩條佇列（系統事件、模型全文）各有一個寫檔執行緒。佇列滿時丟棄並計數，模型全文的佇列滿了不影響系統事件。
7. **保留 30 天，總容量上限 10 GB（暫定）。** 前一天的檔案由維護執行緒壓縮成 `.gz`；超過天數或容量時從最舊的刪起，不刪今天；只剩今天仍超量或磁碟剩不到 2 GB 時，暫停寫模型全文、系統事件照寫。
8. **重啟不覆蓋**：附加模式寫入；正常停止時先寫完佇列並記 `app.stop`。不做 heartbeat：`app.start` 前沒有 `app.stop` 即代表上次異常結束。
9. **追蹤碼**：`request_id`（一次 HTTP 請求；nginx 產生並以 `X-Request-ID` 轉給後端，後端採用格式合法者，也是 nginx access log 的最後一欄，可兩邊對照；無 nginx 或格式不符時由後端自產 uuid4）、`batch_id`（一次夜間批次）、`audit_id`（一次單項稽核，執行前產生並沿用為 `audit_runs.id`）。
10. **不記來源 IP。**

## 影響

- 修改現行規範：[security-privacy.md](../conventions/security-privacy.md) 原「禁止記錄紀錄全文」、[llm.md](../conventions/llm.md) 原「log 只記版本號、不記內容」，依決策 4 改寫。
- 部署：主機需預建 `logs/nginx/`（UID 101、群組 `APP_GID`、權限 2770）；後端容器 `stop_grace_period: 30s`；三個容器的 Docker log 加大小上限。複製 log 的人需與 `APP_UID` 同一個 UID，否則需 `sudo`；只複製 `logs/`，不要複製整個資料目錄。
- 容量（推論，未實測）：100 病房時 30 天約 1～5 GB；以院方給的磁碟空間調整上限。
- 已知限制：
  - 異常結束時，佇列中尚未寫入的最後幾秒會遺失。
  - Next.js 伺服器端錯誤、nginx 錯誤 log 只在 Docker log，容器重建後消失；nginx 錯誤 log 的格式固定含來源位址與原始請求行。
  - 一段時間沒有 log 時，無法區分沒人使用、停機或卡住。
  - VM 無網路校時時，log 時間跟著不準。
- 待院方提供：VM 磁碟空間、院內 NTP、log 帶出醫院的流程、院方資料檔保留多久。

補充：`client_aborted` 只在串流回應可靠。一般回應後端讀完請求本文後不再呼叫 receive()，看不到用戶端中斷；此時 nginx log 會是 499，後端仍可能完成並存檔（例如稽核已儲存、`client_aborted: false`）。
