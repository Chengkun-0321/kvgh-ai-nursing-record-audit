# 資安與隱私規範

## 資料分級

| 資料 | 處理方式 |
|---|---|
| 院方假資料 | 視同敏感資料：只放 `backend/data/`，不進版控、不外傳 |
| 真實病患資料 | 目前未取得；取得前須先完成 [ADR 0002](../adr/0002-llm-phi-policy.md) 的重新評估 |
| 測試 fixture | 必須完全虛構，可進版控 |
| 院方去識別化資料（根目錄 `data/`） | 使用者 2026-11-10 確認院方已移除個人資料，可進版控；未去識別化的院方資料仍不得放此處。`patient_key` 使用 HCASENO；HHISNUM 欄位不讀入，但病人檔名含有它，檔名只供後端開檔，不得出現在 API 回應、網址或 log |

## 機密管理

- 機密只放 `.env`（不進版控）；`.env.example` 列出所有變數與說明（不含真值）
- 程式一律經 `Settings` 讀取，不直接讀 `os.environ`
- LLM API key 加密存 DB、只回傳遮罩值，細節見 [llm.md](llm.md)
- ChatGPT 訂閱登入的 token 以明文存在 `backend/data/chatgpt/`（不進版控；目錄 0700、檔案 0600）；部署到共用主機或接真實資料前須重新評估（見 [ADR 0006](../adr/0006-llm-config-settings.md)）
- 設定頁的測試對話會把輸入內容送往所選服務：畫面提示勿輸入病患資料，後端不保存、不記錄對話內容

## Log 與錯誤訊息

log 機制見 [ADR 0018](../adr/0018-offline-logging.md)：結構化 log 存在 `<DATA_DIR>/logs/`，到醫院時複製整個資料夾帶走。

- 每種事件只輸出白名單欄位（`app/core/logging.py`）；所有 logger（含 uvicorn、LiteLLM）都改走本專案的 handler，第三方 logger 只輸出訊息範本、不代入參數
- 識別病患只用 `patient_key`（內部匿名鍵）；可記 `record_id`、規則代碼、`request_id`、`batch_id`、`audit_id`
- 禁止記錄：姓名、病歷號、身分證字號、HHISNUM、生日、電話、地址
- **機密一律不記**：API key、密碼、session token、ChatGPT token、LLM 呼叫參數（`api_key`、`api_base`）
- 後端例外只記類型與程式位置（檔名、行號、函式），不記例外訊息；API 錯誤回應同樣不帶例外訊息；前端不顯示 stack trace
- 瀏覽器端錯誤（`frontend.error`）視為不可信輸入：去 query／hash、遮蔽 token 等樣式、以 UTF-8 位元組截斷
- **模型輸入輸出全文例外**：`llm.io` 會記下送出的訊息（含護理紀錄）與模型原始輸出，並隨 log 帶出醫院。前提是院方資料已去識別化（使用者 2026-11-10 確認）；以 `LOG_LLM_CONTENT` 控制。**院方改為提供未去識別化的資料時，先關掉 `LOG_LLM_CONTENT`**，再依 [ADR 0002](../adr/0002-llm-phi-policy.md) 重新評估
- 「不記來源 IP、不記 query」的範圍是 `logs/` 資料夾；Docker 保存的 nginx 錯誤 log 格式固定含來源位址與原始請求行
- 複製 log 時只複製 `logs/`，不要複製整個資料目錄（內有 DB 與 ChatGPT token）

## PHI 外送 LLM

- 目前（假資料階段）不限制，決策見 [ADR 0002](../adr/0002-llm-phi-policy.md)
- gateway 保留 `preprocess` hook，未來可插入去識別化
- **接真實資料前必須重新評估並新增 ADR**

## API

- CORS 只允許 `Settings.CORS_ORIGINS` 內的來源，禁止 `*`
- 所有輸入經 Pydantic 驗證；路徑參數（如日期）驗證格式，防止 path traversal
- SQL 一律經 SQLAlchemy 或 bound parameters，禁止字串拼接

## 身分驗證與操作紀錄

- 目前為 demo 固定帳密登入（[ADR 0015](../adr/0015-demo-login.md)）：帳密只放 `backend/.env`（`DEMO_LOGIN_USERNAME`、`DEMO_LOGIN_PASSWORD`），不得寫進程式碼或文件；登入只保護網頁畫面，後端 API 不需登入（[ADR 0016](../adr/0016-api-without-login.md)），能連到後端的人都能呼叫，包括修改類 API
- 正式的使用者登入與權限**待決**；demo 登入沒有權限分級，正式上線前 LLM 設定頁與修改類 API 必須有權限控管
- log 不得輸出密碼或 session token
- LLM 設定變更寫入 `setting_change_logs`：時間、操作者、變更欄位（不含 key 值）

## 依賴

- 只使用 backend／frontend CLAUDE.md 的核准清單；新增需說明理由並取得同意
- 版本精確鎖定（`==`、`--save-exact`），套件只裝在專案內
