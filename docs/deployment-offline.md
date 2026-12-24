# 離線部署：把系統裝進院內沒有網路的 VM

- 狀態：**草稿。腳本只在 macOS 上用模擬的 docker 跑過流程（部署、更新、備份失敗、更新失敗後重跑或退版、更新成功後退版、還原失敗），尚未在真正的 Docker、PostgreSQL 與 Linux 上執行。** 第一次照做時，請把卡住或與本文不符的地方回報，修正本文與腳本。
- 讀者：負責打包、把系統帶進醫院、安裝與更新的人。需要會用 Linux 指令。
- 搭配閱讀：[deployment-docker.md](deployment-docker.md)（Docker 部署的完整說明）、[ADR 0018](adr/0018-offline-logging.md)（log 的格式與取 log）。

## 一句話

**在有網路的 Linux 機器執行打包腳本，得到一個版本資料夾；複製到 VM 後，第一次執行裡面的 `deploy.sh`，之後換版執行新版的 `update.sh`，新版有問題時執行 `rollback.sh`。** VM 上不建置、不下載任何東西。

```
【實驗室：有網路的 x86_64 Linux】          【醫院 VM：~/kvgh-ai-nursing-record-audit】
 scripts/package-offline.sh                 releases/kvgh-<版本>/deploy.sh（更新用 update.sh）
          │                                          │
          ▼                                          ▼
 dist/kvgh-<版本>/  ──隨身碟／院內傳輸──▶  複製到 releases/ 底下  ──▶  系統啟動
```

## 前提

| 項目 | 前提 | 不符時 |
|---|---|---|
| VM | 全新、無外網、只給本系統使用 | — |
| Docker | 已安裝 Docker Engine 與 Compose 外掛，部署帳號可使用（在 `docker` 群組） | 腳本停下並說明；需院方安裝 |
| CPU 架構 | x86_64 | 腳本停下；用 `TARGET_PLATFORM` 重新打包 |
| 部署帳號 | VM 的第一個帳號，UID／GID 都是 1000 | 腳本停下；用 `APP_UID`、`APP_GID` 重新打包 |
| 磁碟 | 安裝目錄所在磁碟至少剩 5 GB | 腳本停下 |
| LLM | 院內有 VM 連得到的模型服務 | **系統裝得起來，但呼叫模型的稽核（R01～R04、R06）全部失敗**；需先向院方確認 |
| 連入限制 | 院方防火牆只允許需要使用的院內電腦連到 VM 的對外連接埠（預設 3000） | 後端 API 不需登入（[ADR 0016](adr/0016-api-without-login.md)），院內任何連得到的電腦都能呼叫，包括修改模型設定；「沒有外網」不代表院內其他主機連不到 |
| 資料目錄 | `.env` 的 `BACKEND_DATA_DIR` 維持預設 `./backend/data` | 腳本只在這個位置備份與還原檔案，改了會停下並說明 |

UID 與架構在建置映像時就決定，所以腳本一開始就檢查，不會裝到一半才失敗。

## VM 上的目錄結構

```
~/kvgh-ai-nursing-record-audit/
├── releases/
│   ├── kvgh-<上一版>/          退版用，保留到新版穩定
│   └── kvgh-<目前版本>/        images.tar.gz、deploy.sh、update.sh、rollback.sh…
│       └── source/             這一版的程式碼，僅供查看（腳本自動解開）
├── backups/
│   ├── before-<新版本>-<時間>/      更新前的備份：db.dump、files.tar.gz（不含 log）
│   └── rolled-back-<版本>-<時間>/   退版時另存的資料
├── backend/
│   ├── .env                    機密：加密金鑰、登入帳密
│   └── data/
│       ├── chatgpt/            ChatGPT 登入憑證（有使用時才有）
│       └── logs/               log ← 到醫院只帶走這個資料夾
├── .env                        機密：資料庫密碼；另有連接埠、院方資料路徑、版本
├── .deploy/state               目前版本、上一版、對應的備份（腳本使用，勿手動改）
├── docker-compose.yml          ┐ 目前版本的設定，由腳本從 config.tar.gz 解出
└── deploy/nginx/default.conf   ┘

/srv/hospital-data/             院方資料（例）；放在安裝目錄外，路徑寫在 .env
Docker volume「kvgh_db-data」   PostgreSQL 資料庫檔案，由 Docker 保管
```

與連網主機的結構相同，多了 `releases/`（連網主機的根目錄則是 git clone 下來的程式碼）。

執行的程式在映像裡，修改 `source/` 不影響系統。更新與退版**從不寫入或刪除院方資料夾，也不搬動 `backend/data/logs/`**。

**不可執行 `docker compose down -v` 或 `docker volume rm kvgh_db-data`**，會刪除整個資料庫。`docker compose down`（不加 `-v`）不會。

---

## 第一部分：打包（實驗室的 Linux 機器）

需要：x86_64 Linux、有網路、Docker（含 buildx）、git。

1. 取得要部署的版本，**確認沒有未 commit 的改動**（腳本會檢查，有改動就停止）：

   ```bash
   git switch main && git pull && git status
   ```

2. 打包：

   ```bash
   scripts/package-offline.sh
   ```

   預設建 `linux/amd64`、UID／GID 1000。VM 不同時用環境變數指定，例如 `APP_UID=1001 APP_GID=1001 scripts/package-offline.sh`。

3. 產物在 `dist/kvgh-<版本>/`，整個資料夾帶進醫院：

   | 檔案 | 內容 |
   |---|---|
   | `images.tar.gz` | 後端、前端、nginx、PostgreSQL 四個映像（大小未量測） |
   | `config.tar.gz` | `docker-compose.yml`、nginx 設定、兩個 `.env.example` |
   | `source.tar.gz` | 這一版的程式碼，不含院方資料 `data/` 與 git 歷史 |
   | `deploy.sh`、`update.sh`、`rollback.sh`、`common.sh` | 在 VM 上執行的腳本（`common.sh` 由另外三支使用，不單獨執行） |
   | `BUILD_INFO` | 版本號、架構、UID／GID，腳本用來檢查 |
   | `SHA256SUMS` | 校驗碼，腳本用來確認複製過程沒有損壞 |

版本號是 git commit 的短 hash，每個版本一個資料夾，不會互相覆蓋。

---

## 第二部分：第一次部署（醫院 VM）

1. 建立安裝目錄，把版本資料夾複製到 `releases/` 底下：

   ```bash
   mkdir -p ~/kvgh-ai-nursing-record-audit/releases
   ```

   複製後應為 `~/kvgh-ai-nursing-record-audit/releases/kvgh-<版本>/deploy.sh`。

2. 執行部署：

   ```bash
   ~/kvgh-ai-nursing-record-audit/releases/kvgh-<版本>/deploy.sh
   ```

   腳本會詢問資訊處上傳資料的資料夾（完整路徑）與網頁登入帳密，資料庫密碼與加密金鑰自動產生。中途失敗可以重跑，已輸入的設定不會再問。部署成功後不能再執行，換版或改設定用 `update.sh`。

3. **另外保管 `.env` 與 `backend/.env`**：遺失 `.env` 的 `POSTGRES_PASSWORD` 就連不上既有資料庫；遺失 `backend/.env` 的 `LLM_KEY_ENCRYPTION_KEY`，網頁上已儲存的模型 API key 無法解密，要重新輸入。更新前的備份不含這兩個檔案。

### 改設定

編輯 `.env` 或 `backend/.env` 後，執行**目前版本**的 `update.sh`；版本相同時只重新套用設定，不備份、不換版。

院方改提供未去識別化的資料時，先把 `backend/.env` 的 `LOG_LLM_CONTENT` 改為 `false`，再執行 `update.sh`（見 [ADR 0018](adr/0018-offline-logging.md)）。

---

## 第三部分：驗收

| # | 檢查 | 怎麼看 | 預期 |
|---|---|---|---|
| 1 | 版本正確 | `deploy.sh` 最後一段 | 印出「部署完成，版本 <版本>」；腳本已核對後端回報的版本 |
| 2 | 網頁可登入 | 瀏覽 `http://<VM 位址>:<FRONTEND_PORT>` | 出現登入頁，可用 `backend/.env` 的帳密登入 |
| 3 | 看得到病患 | 首頁病患清單 | 列出院方資料中的病患 |
| 4 | 接上院內模型 | 「設定 → LLM 模型」新增院內模型並設為使用中，用測試對話試一句 | 有回應 |
| 5 | 稽核可執行 | 任選病患手動稽核 R01～R04 或 R06 其中一項（R05、R07 不呼叫模型，不能用來驗收） | 有結果；`backend/data/logs/<今天>/app.jsonl` 有 `llm.attempt` 與 `audit.run` |
| 6 | nginx 寫得進 log | `ls backend/data/logs/nginx/` | 有 `access-<今天>.log` |
| 7 | 容器相關功能 | 依 [deployment-docker.md](deployment-docker.md)「上線前容器驗收」 | 全部通過 |

第 6 項特別要看：nginx log 資料夾的權限改成不需要 `sudo` 的做法（見下方「腳本做了什麼」），這點是依設定推論，**尚未在 Linux 上驗證**。

---

## 更新

1. 在實驗室打包新版本（第一部分）。
2. 把新的版本資料夾複製到 VM 的 `releases/` 底下，**舊版資料夾不要刪**（退版要用）。
3. 執行**新版本**的 `update.sh`：

   ```bash
   ~/kvgh-ai-nursing-record-audit/releases/kvgh-<新版本>/update.sh
   ```

   腳本會：檢查環境與院方資料夾 → 載入新映像 → 停後端 → 備份到 `backups/` → 換設定檔、列出新版多出來的設定項目 → 啟動並確認版本。備份失敗就不更新，並重新啟動原本的後端。

   | 項目 | 更新時會不會變 |
   |---|---|
   | 資料庫 | 保留；新版可能升級資料表結構 |
   | 院方資料夾 | 不變，只檢查能否讀取 |
   | `.env`、`backend/.env` | 保留已填的值；只更新版本號、UID／GID、專案名稱 |
   | `backend/data/`（含 log） | 保留 |
   | `docker-compose.yml`、`deploy/nginx/default.conf` | **覆蓋**成新版，不要直接修改 |

4. 重做驗收第 2、4、5 項。
5. 確認新版穩定後，可刪除**更早**版本的資料夾、較舊的備份與舊映像（`docker image rm kvgh-backend:<版本> kvgh-frontend:<版本>`）。**上一版的資料夾與對應備份要留著**，退版才用得到。

**停機時間**：從停後端到新版啟動完成；載入映像在停機前就完成（實際時間未量測）。避開排程的稽核時間；錯過也會在之後自動補跑近 3 天內的稽核（[ADR 0017](adr/0017-audit-schedule.md)）。

**更新失敗時**：腳本會停下並印出接下來怎麼處理。

| 失敗在哪個階段 | 系統狀態 | 處理 |
|---|---|---|
| 備份完成之前 | 仍是舊版，但後端可能已停止 | 修正後重跑 `update.sh`；或在安裝目錄執行 `docker compose start backend` 恢復舊版 |
| 備份完成之後 | 新舊混合，DB 可能已被新版升級 | 修正後重跑 `update.sh`（沿用同一份更新前備份，不會把升級後的 DB 當成備份）；或執行 `rollback.sh` |

## 退版

新版有問題（或更新做到一半想放棄）時：

```bash
~/kvgh-ai-nursing-record-audit/releases/kvgh-<任一版本>/rollback.sh
```

腳本會詢問確認（輸入 `yes`），然後：停止系統 → 把目前的資料另存到 `backups/rolled-back-<版本>-<時間>/` → 還原更新前的備份 → 啟動上一版。備份先還原到暫時的資料庫，成功後才換上；備份檔有問題時，原本的資料庫不受影響。

| 狀況 | 退回到 | DB 還原為 |
|---|---|---|
| 更新成功後發現問題 | 上一版 | 那次更新前的備份 |
| 更新做到一半失敗 | 更新前的版本 | 這次更新前的備份 |

注意：

- **DB 一定要跟著還原**：新版啟動時會自動升級 DB 結構，舊版程式不一定讀得懂升級後的 DB。代價是**更新後到退版前新增的稽核結果，不會出現在退版後的系統**；它們留在 `backups/rolled-back-*/db.dump`，沒有被刪除。
- **log 不受影響**：新版執行期間的 log 仍在 `backend/data/logs/`，可帶出去分析問題。
- 只能退一版。退版後若要再往前退，需要更早版本的資料夾與備份，目前腳本不支援。

---

## 到醫院取 log

複製 `~/kvgh-ai-nursing-record-audit/backend/data/logs/` 整個資料夾帶走。只帶 `logs/`，不要複製整個 `backend/data/`（裡面可能有 ChatGPT 登入憑證）。

系統會自動刪除舊 log，條件有兩個，先到先刪：超過 30 天（`LOG_RETENTION_DAYS`），或 log 總量超過 10 GB（`LOG_MAX_TOTAL_GB`，從最舊的一天開始刪）。另外磁碟剩餘空間低於 2 GB（`LOG_MIN_FREE_GB`）時，模型全文紀錄會暫停。所以取 log 的間隔要短於 30 天，也要短於 log 長到 10 GB 所需的天數；每天實際產生多少要上線後量測，第一次部署後一週先取一次看大小。查詢方式見 [deployment-docker.md](deployment-docker.md)「到醫院取 log」。

## 腳本做了什麼（給維護者）

| 項目 | 做法 | 理由 |
|---|---|---|
| 判斷連網或離線 | 腳本旁邊有 `BUILD_INFO` 就是離線版本資料夾 | 同一支腳本兩種主機都能用；映像檔遺失時會停在校驗，不會誤以為要連網建置 |
| 映像名稱 | `kvgh-backend:<版本>`、`kvgh-frontend:<版本>`；目前版本寫在 `.env` 的 `APP_VERSION` | 新舊版並存，更新與退版不會拿錯映像 |
| 啟動 | `docker compose up -d --no-build --pull never` | 保證不建置、不下載 |
| 資料庫密碼 | 第一次部署時隨機產生；資料庫已存在但 `.env` 沒有密碼時停下 | PostgreSQL 只在建立時設定密碼，重新產生會連不上 |
| 更新前備份 | `pg_dump` 自訂格式，並讀回目錄確認沒有截斷；`backend/data/` 另外打包，**排除 `logs/`** | 直接複製執行中的資料庫檔案不可靠；log 最大（上限 10 GB），且更新、退版都不動它 |
| 更新進行中的紀錄 | `.deploy/state` 的 `PENDING`、`PENDING_BACKUP` | 更新失敗後重跑或退版，都用同一份「真正的更新前」備份 |
| nginx log 資料夾 | `backend/data/logs/nginx` 屬於部署帳號、群組為 `APP_GID`、權限 `2770` | nginx（UID 101）透過 Compose 的 `group_add` 加入 `APP_GID`，靠群組權限寫入，不需 `sudo chown 101`。**推論，待 Linux 驗證**；不通時改用 [deployment-docker.md](deployment-docker.md)「部署前預建 nginx log 資料夾」的 `sudo` 做法，之後腳本看到擁有者不是部署帳號，就不會再改它的權限 |
| 資料目錄 | 只支援 `BACKEND_DATA_DIR=./backend/data` | 備份、還原都操作這個位置；改到別處會備份到空資料夾 |
| 載入映像 | 每次執行都重新載入該版本的 `images.tar.gz` | nginx 與 PostgreSQL 的 tag 在各版本共用，只看 tag 存在無法確定內容屬於哪一版 |
| Compose 專案 | 腳本一律以 `-p kvgh` 執行，並忽略 shell 裡同名的環境變數 | shell 環境變數優先於 `.env`，可能讓腳本操作到別的專案或資料 |
| `.env` 寫法 | 值請寫實際內容，不要用 `${變數}` | 腳本自行讀 `.env` 做檢查，不支援插值；行尾 `# 註解` 與引號可以 |
| 設定檔解壓 | 以 `umask 022` 解出 | nginx 以 UID 101 執行，需要能讀 `default.conf` |
| `.env` | 以 `umask 077` 建立，只有部署帳號能讀 | 含金鑰與帳密 |
| 同時執行 | `.deploy/lock` 資料夾當鎖 | 避免部署、更新、退版同時進行 |

## 常見問題

| 狀況 | 可能原因 | 處理 |
|---|---|---|
| 「架構不符」 | 映像是在 ARM（例如 Apple Silicon Mac）上建的 | 在 x86_64 機器重新打包，或設 `TARGET_PLATFORM=linux/amd64` |
| 「UID/GID 不符」 | VM 帳號不是 1000 | 用 `APP_UID`、`APP_GID` 重新打包 |
| 「無法使用 Docker」 | Docker 沒啟動，或帳號不在 `docker` 群組 | 請院方處理；加入群組後要重新登入 |
| 「校驗碼不符」 | 複製過程損壞 | 重新複製版本資料夾 |
| 「另一個部署、更新或退版正在執行」 | 上次執行被強制中斷，鎖沒清掉 | 確定沒有在執行後，刪除 `.deploy/lock` |
| 後端沒有變成 healthy | 設定缺漏、DB 問題、權限錯誤 | 腳本會印出後端最後 40 行輸出；再看 `backend/data/logs/<今天>/app.jsonl` 的 `app.startup_failed` |
| 「資料庫已存在，但 .env 沒有它的密碼」 | `.env` 被刪除或重建 | 從另外保管的 `.env` 找回 `POSTGRES_PASSWORD` |
| 稽核全部失敗 | 使用中的模型連不到（例如雲端服務） | 「設定 → LLM 模型」改用院內模型 |
| 網頁打不開 | 防火牆擋住連接埠、`FRONTEND_PORT` 不對 | 在 VM 上 `curl -I http://localhost:<FRONTEND_PORT>` 確認本機可通 |

## 尚未驗證與已知風險

- 腳本只在 macOS 上用模擬的 docker 跑過流程邏輯；**真正的 Docker、Linux 權限、離線環境都還沒測**。第一次到醫院前，應先在一台斷網的 x86_64 Linux 機器上演練安裝、更新、退版。
- nginx log 資料夾不用 `sudo` 的權限做法（見上表）。
- 打包腳本尚未用真正的 Docker 執行過（開發機沒有 Docker）。
- 系統尚未在 PostgreSQL 上執行過；只確認過 migration 能產生 PostgreSQL 的 SQL，未實際執行。
- 備份與系統在同一台 VM，磁碟損壞時會一起遺失；需另外複製到別處。平時沒有自動備份，只有更新前會備份。
- PostgreSQL 固定為 17；升級大版本需另外搬移資料，腳本不支援。
- 模型名稱含 `llama-3`、`llama-2` 時，LiteLLM 可能嘗試從 Hugging Face 下載 tokenizer；失敗後改用內建 tokenizer，不會讓稽核失敗，但可能多等連線逾時。驗收第 5 項請留意稽核耗時。
- 映像檔實際大小未量測。
