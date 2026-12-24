# 高榮 AI 護理紀錄稽核系統

用大型語言模型（LLM）檢查高雄榮總病房護理紀錄的完整性與一致性。系統只提醒、不修改病歷。LLM 提出的每筆判定依據（Evidence：來源、紀錄時間、欄位、原文片段）都由程式回原始紀錄核對；找不到依據的「警示」會降為「需人工確認」。結果由護理師、護理長確認。

## 目前狀態

| 項目 | 狀態 |
|---|---|
| 稽核規則 | R01–R04、R06 可執行；R05、R07 預留（院方尚未提供所需資料，回「院方尚未提供資料」）。規則內容見 [audit-rules.md](docs/conventions/audit-rules.md) |
| 觸發方式 | 每天依設定時間（預設 02:00，預設關閉，在「設定 → 批次排程」開啟）自動稽核前一天，近 3 天內沒跑完的自動補；也可在病患頁手動執行（單項或一鍵） |
| 院方資料 | 讀根目錄 `data/<YYYYMMDD>/<病房>/` 的去識別化 JSON，不入庫；目前有 W63 病房 2026-11-04、11-05 兩天 |
| LLM | 經 LiteLLM 呼叫，模型在網頁「設定」頁設定。院內選「本地模型」類型接院內 LLM 閘道（系統自動判斷伺服器類型） |
| 登入 | 網頁畫面需要 demo 固定帳密；後端 API 不需登入，供院方護理系統直接呼叫（[ADR 0016](docs/adr/0016-api-without-login.md)） |

## 架構

Docker 部署時的請求路徑（本機開發時瀏覽器直接連前端 3000、後端 8000，沒有 nginx）：

```
瀏覽器 ──▶ nginx（唯一入口）──┬─ /api/* ──▶ 後端 FastAPI ──┬─ data/（院方 JSON，唯讀）
                              │                            ├─ 資料庫（稽核結果、模型設定；本機 SQLite、部署 PostgreSQL）
                              └─ 其他   ──▶ 前端 Next.js    └─ LiteLLM ──▶ LLM 服務
```

- 後端：FastAPI、SQLAlchemy 2.x（async）、Alembic、Pydantic v2。領域運算都在後端，前端只渲染（[ADR 0009](docs/adr/0009-backend-owns-computation.md)）。
- 前端：Next.js（App Router）、React、TypeScript、Tailwind CSS；3D 病房用 three.js 與 React Three Fiber。
- 詳細分層見 [architecture.md](docs/conventions/architecture.md)、[system-architecture.md](docs/system-architecture.md)。

## 院方系統串接

院方護理系統呼叫 3 支 GET API 顯示稽核結果：病床總覽、病房清單、單一病患稽核結果。說明在網頁的「API 說明」分頁（`/api-docs`），包含參數、呼叫範例與回傳範例。

## 本機開發

需要 Python 3.12、Node.js 22；一鍵啟動腳本另需 `lsof`（檢查連接埠）。套件只裝在專案內（`backend/.venv`、`frontend/node_modules`），不做全域安裝。

1. 後端（於 `backend/`）：

   ```bash
   python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt
   ```

   複製 `backend/.env.example` 為 `backend/.env`，填入 `LLM_KEY_ENCRYPTION_KEY`（產生方式寫在檔案內）與 `DEMO_LOGIN_USERNAME`、`DEMO_LOGIN_PASSWORD`。

2. 前端（於 `frontend/`）：

   ```bash
   npm install
   ```

   複製 `frontend/.env.example` 為 `frontend/.env.local`。

3. 一鍵啟動／關閉（於專案根目錄；`scripts/dev.sh` 需要 macOS 或 Linux）：

   ```bash
   npm start
   ```

   ```bash
   npm stop
   ```

   前端 `http://localhost:3000`，後端 `http://localhost:8000`。

檢查指令：後端 `ruff check . && ruff format --check . && mypy app && pytest`；前端 `npm run lint && npm run typecheck && npm test`。

## 部署

以 Docker Compose 部署（nginx、前端、後端、PostgreSQL 四個容器，只有 nginx 對外開放 `FRONTEND_PORT`），步驟見 [deployment-docker.md](docs/deployment-docker.md)。主機有網路時，clone 後在專案根目錄執行 `./deploy.sh` 完成第一次部署；之後 `git pull` 再執行 `./update.sh` 更新。

院內 VM 沒有網路時，在外部用 `scripts/package-offline.sh` 打包成版本資料夾，帶進 VM 後執行其中的 `deploy.sh`（更新用 `update.sh`、退版用 `rollback.sh`），步驟見 [deployment-offline.md](docs/deployment-offline.md)；這個流程尚未在真正的離線 VM 上驗證。

院內 VM 無法遠端查看，排查時到現場複製 log 資料夾（`<BACKEND_DATA_DIR>/logs/`）帶走，步驟見 [deployment-docker.md](docs/deployment-docker.md)「到醫院取 log」、設計見 [ADR 0018](docs/adr/0018-offline-logging.md)。

## 文件

| 文件 | 內容 |
|---|---|
| [CLAUDE.md](CLAUDE.md) | 開發規範、目錄、待決事項（AI 開發工具也讀這份） |
| [backend/CLAUDE.md](backend/CLAUDE.md)、[frontend/CLAUDE.md](frontend/CLAUDE.md) | 前後端各自的規範與核准依賴 |
| [docs/conventions/](docs/conventions/) | 架構、稽核規則、LLM、資料、安全與隱私、測試、UI、git |
| [docs/adr/](docs/adr/README.md) | 架構決策紀錄 |
| [docs/glossary.md](docs/glossary.md) | 領域詞彙中英對照 |

## 已知限制

- 後端 API 不需登入：能連到入口的人都能讀取稽核資料，也能修改模型設定。只應部署在院內網路，或在網路層限制來源（[ADR 0016](docs/adr/0016-api-without-login.md)）。
- 「Codex・ChatGPT 訂閱」模型類型要連到 openai.com，院內無網路環境不能使用；只供開發與展示。
- 院方資料目前沒有姓名、性別、年齡，相關欄位固定為空；病床圖片因此使用預設的性別與年齡層，病患詳情不顯示示意近景（`Sex`、`AgeGroup` 欄位與圖片素材為院方日後提供資料時預留）。
- 同一位病人若在不同日期出現在不同病房，系統只會找到病房代碼排序最前面的那個病房。
- 待決事項（Verdict 分級、正式登入與權限、R06 追蹤天數、R05／R07 所需資料等）見 [CLAUDE.md](CLAUDE.md)「待決事項」。
