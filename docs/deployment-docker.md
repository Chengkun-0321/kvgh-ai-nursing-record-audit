# Docker Compose 部署

## 背景

本專案由 FastAPI 後端與 Next.js 16 前端組成。容器化將 Python 3.12、Node 22 與應用程式依賴固定在映像內，讓 Linux 主機不必重建本機 venv／Node 開發環境。後端使用現有 `requirements.txt`，前端使用 `package-lock.json` 與 `npm ci`，不新增應用程式依賴。

這份 Compose 配置使用 SQLite、每日自動稽核排程、手動稽核與現有的模型設定功能；網頁登入為 demo 固定帳密（[ADR 0015](adr/0015-demo-login.md)），後端 API 不需登入（[ADR 0016](adr/0016-api-without-login.md)）。

## 架構與資料

Compose 有 `nginx`、`frontend`、`backend` 三個服務，只有 nginx 發布主機連接埠。瀏覽器 → nginx → frontend／backend；Server Component 則直接透過內部網路呼叫 backend。

| 呼叫端／資料 | 目的地 | 說明 |
|---|---|---|
| 瀏覽器 → nginx | `http://localhost:<FRONTEND_PORT>` | 唯一對外入口，預設 3000；nginx 容器監聽 8080 |
| nginx → 後端 | `http://backend:8000/api/v1/...` | `/api/` 保留完整路徑轉送，後端不發布主機連接埠 |
| nginx → 前端 | `http://frontend:3000` | 其餘路徑轉送 Next.js，前端不發布主機連接埠 |
| Server Component → 後端 | `http://backend:8000/api/v1/...` | 前端容器執行時的 `API_BASE_URL`；`backend` 是 Compose 服務名稱 |
| 主機 `./backend/data` | 後端 `/app/data` | 可寫 bind mount，含 `app.db`、SQLite 附屬檔、`chatgpt/` 憑證與 `logs/` |
| 主機 `./data` | 後端 `/hospital-data` | 院方去識別化 JSON，唯讀 bind mount |

瀏覽器使用相對路徑 `/api/v1/...`，不需知道容器名稱或後端位址。Compose 將前端 build arg `NEXT_PUBLIC_API_BASE_URL` 明確設為空字串；Dockerfile 的 `ARG` 預設也為空字串，`ENV` 直接展開，沒有 URL 備援值。Docker 的 `ARG X=default` 只在建置時未傳值才使用預設；明確傳入空字串會保留空字串。Compose 的 `${VAR:-default}` 則會把空值也換成預設，`${VAR-default}` 才只處理未設定；此處使用字面空字串避開插值。依據：[Dockerfile ARG](https://docs.docker.com/reference/dockerfile/#default-values)、[Compose 插值](https://docs.docker.com/reference/compose-file/interpolation/)。改主機 IP、網域或入口連接埠都不需重建前端。本機 `npm run dev` 仍沿用 `frontend/.env.local` 的後端位址。

nginx 使用 `nginxinc/nginx-unprivileged:1.28-alpine`，以非 root 身分監聽 8080。[上游說明](https://github.com/nginx/docker-nginx-unprivileged)列出此映像的非 root 與 8080 預設。`deploy/nginx/default.conf` 唯讀掛載至 `/etc/nginx/conf.d/default.conf`，避免為單一設定檔另建映像，也讓容器無法改寫主機設定。部署時須一併帶入此檔，且執行帳號須可讀取；修改後執行 `docker compose exec nginx nginx -t && docker compose restart nginx` 套用。設定關閉版本資訊、一般請求本文限制 10m（`/api/v1/client-errors` 為 4k、每個來源每秒 2 筆，允許突發 20 筆、不延遲，超額回 429）、讀寫逾時各 600 秒、保留 Host（含入口 port）與轉送標頭，支援 WebSocket 並停用回應緩衝以提供串流。`proxy_pass` 使用變數且不附 URI，因此原樣轉送請求路徑、保留 `/api/v1` 前綴，見 [nginx 代理文件](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_pass)。

Compose 以 `environment` 覆寫 `backend/.env` 的 `DATA_DIR=/app/data`、`DATABASE_URL=sqlite+aiosqlite:////app/data/app.db`、`CHATGPT_TOKEN_DIR=/app/data/chatgpt`、`HOSPITAL_DATA_DIR=/hospital-data` 及 `CORS_ORIGINS`。本配置固定使用 SQLite，不會沿用 `.env` 的 PostgreSQL 或主機路徑。

`CORS_ORIGINS` 預設為 `[]`。`backend/app/core/config.py` 的 `list[str]` 接受空清單，`backend/app/main.py` 直接交給 `CORSMiddleware`，沒有非空限制。middleware 對不帶 `Origin` 的請求直接放行；一般請求即使帶同源 `Origin` 仍會交給路由，只是不加跨來源授權標頭，瀏覽器同源請求不需要這些標頭。特殊跨來源情境才在根目錄設定 `CORS_ALLOWED_ORIGINS` JSON 陣列，精確列出協定、主機與連接埠，不得使用 `*`；只改 `backend/.env` 的 CORS 不會生效，因為 Compose 的 `environment` 優先。

後端由 `python -m app.preflight` 驗證設定、匯入應用並執行 migration，成功後才以單一 worker 啟動 uvicorn。健康檢查使用映像內 Python GET `/openapi.json`：不需登入、不依賴院方資料或外部 LLM，且 nginx 只轉送 `/api/`，此路徑不對外；成功後前端才啟動，nginx 等待後端健康與前端程序啟動。這只證明後端 HTTP 服務可回應，不代表 DB 查詢、院方資料或模型連線都正常；前端未就緒時入口可能短暫回 502。`depends_on` 的條件用於啟動，不會在後端日後變成 unhealthy 時自動停止其他服務。nginx 以 Docker 內建 DNS（`resolver 127.0.0.11 valid=10s`）在請求時解析 `backend`／`frontend`，單獨重建前端或後端容器、內網 IP 改變後，最多 10 秒內自動連到新容器，不必重啟 nginx。

三個容器的執行程序都不是 root。後端 builder 產生 wheel 並安裝到暫存前綴，runtime 只複製已安裝套件、程式、prompt 與 migration；編譯工具不進 runtime。runtime 安裝系統 `tzdata`，提供稽核使用的 Asia/Taipei 時區。前端只帶 standalone、`.next/static` 與 `public`，保留 3D 模型等本地資源。

## 每日自動稽核排程

後端啟動後會在背景每 60 秒檢查一次是否有該稽核的日子（[ADR 0017](adr/0017-audit-schedule.md)）。**排程預設關閉**：部署後需登入網頁，到「設定 → 批次排程」開啟並確認執行時間（預設 02:00，台北時間）；設定存在資料庫，重啟後保留。排程使用「設定 → LLM 模型」中使用中的那組模型，沒有使用中的模型時批次會失敗。

資料庫新增 `audit_schedules`、`audit_batch_runs` 兩張表，由啟動時 preflight 的 migration 建立。下列環境變數皆有預設值，通常不需設定（寫在 `backend/.env`，範例見 `backend/.env.example`）：

| 變數 | 預設 | 說明 |
|---|---|---|
| `AUDIT_SCHEDULER_POLL_SECONDS` | 60 | 背景工作每幾秒檢查一次 |
| `AUDIT_SCHEDULE_LOOKBACK_DAYS` | 3 | 往回核對幾天；超過的日子不自動補跑 |
| `AUDIT_SCHEDULE_MAX_ATTEMPTS` | 3 | 同一稽核日最多執行幾次（含第 1 次） |
| `AUDIT_SCHEDULE_RETRY_MINUTES` | 30 | 批次有失敗時，距上次結束滿幾分鐘才重試 |

批次的同時呼叫數沿用 `LLM_MAX_CONCURRENCY`。

## Linux 主機首次部署

1. 先自行安裝 Docker Engine 與 Docker Compose plugin，讓部署帳號可執行下列指令。本專案不提供主機安裝腳本，也不在主機安裝全域 npm／pip 套件。

   ```bash
   docker --version && docker compose version
   ```

2. 將同一版本專案放到 Linux 主機，以下指令皆在專案根目錄執行。初次複製設定時保留已存在的檔案：

   ```bash
   umask 077
   test -e .env || cp .env.example .env
   test -e backend/.env || cp backend/.env.example backend/.env
   id -u && id -g
   mkdir -p backend/data data
   ```

   編輯根目錄 `.env`，將 `APP_UID`／`APP_GID` 設為上面 Linux 部署帳號的 UID／GID（預設都是 1000）。若改 `BACKEND_DATA_DIR` 或 `HOSPITAL_DATA_HOST_DIR`，請預先建立對應的主機目錄並放入資料；相對路徑以專案根目錄為準。不要讓 Docker 代建資料目錄，否則目錄可能屬於 root。

   院方資料須另行放入 `data/<YYYYMMDD>/<病房>/`；空目錄不會提供病患資料。部署帳號與後端 UID 必須能讀取院方檔案並穿越各層目錄。Compose 不使用 `frontend/.env.local`。

   **啟動前必須完成下節「部署前預建 nginx log 資料夾」的步驟。**

3. 依實際需求設定根目錄 `.env` 的 `FRONTEND_PORT`（範例為 25300），CORS 通常留空。先拉取 nginx 並建置前後端映像。這一步需要取得基底映像及 npm／pip／Debian 套件的網路存取；不會啟動應用程式或執行 migration。

   ```bash
   docker compose pull nginx
   APP_VERSION=$(git rev-parse --short HEAD) docker compose build
   ```

4. **全新資料庫**才需要產生新的 Fernet 金鑰。使用已建好的後端映像，不需在主機安裝 Python；這個指令覆寫 entrypoint，不會執行 migration：

   ```bash
   docker compose run --rm --no-deps --entrypoint python backend -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
   ```

   將結果填入 `backend/.env` 的 `LLM_KEY_ENCRYPTION_KEY`。此檔經 `env_file` 注入後端，不會 COPY 進映像。若搬移既有 DB，必須沿用原金鑰；換新金鑰會使已儲存的 API key 無法解密。不要把金鑰貼入 issue 或提交版控。

   同一檔案還要設定 demo 登入帳密（[ADR 0015](adr/0015-demo-login.md)），兩者必填，缺少時後端無法啟動：

   ```dotenv
   DEMO_LOGIN_USERNAME=<帳號>
   DEMO_LOGIN_PASSWORD=<密碼>
   ```

   帳密只放在主機的 `backend/.env`，不要寫進文件或程式碼。改帳密後執行 `docker compose up -d backend`（重建容器以重新讀取 `env_file`）；已登入的使用者在 cookie 到期（預設 12 小時）前仍維持登入。

5. **啟動會執行 migration 並可能更新 DB schema；使用既有資料前先停止寫入並備份。** 檢查與啟動：

   ```bash
   docker compose config --quiet
   docker compose up -d
   docker compose ps
   docker compose logs --tail=100 nginx backend frontend
   ```

   若沿用根目錄範例，在 Linux 主機瀏覽 `http://localhost:25300`；若未設定 `FRONTEND_PORT` 則為 3000。從其他電腦連線見後文。另檢查首頁、病患資料、模型設定與串流對話；確認瀏覽器的 API 請求都是同源 `/api/v1/...`，`docker compose ps` 只有 nginx 發布主機連接埠（前後端可能顯示容器內部埠，應無主機映射）。健康檢查通過不等於完整功能驗證。避免分享可能含敏感內容的 log；不要貼出完整 `docker compose config`，其展開結果可能含後端機密。

   持續追蹤 log（Ctrl+C 只結束追蹤）：

   ```bash
   docker compose logs -f --tail=100 nginx backend frontend
   ```

   停止並移除容器與專案網路：

   ```bash
   docker compose down
   ```

   bind mount 目錄、SQLite 與 token 不會因 `down` 被刪除。三個服務都設定 `restart: unless-stopped`；主動停止後須自行重新啟動。

## 改對外入口連接埠

例如修改根目錄 `.env`：

```dotenv
FRONTEND_PORT=25300
CORS_ALLOWED_ORIGINS=
```

```bash
docker compose up -d
```

入口變成 `http://localhost:25300`；路由器轉送與主機防火牆只需開放這個主機連接埠。nginx 容器固定 8080、前端固定 3000、後端固定 8000；後兩者沒有發布主機連接埠。不需重新 build 前端，也不需設定 CORS。Compose 會重建設定有變的 nginx 容器；`restart` 不會套用新的 port 映射。

## 從其他電腦以 IP／網域連線

根目錄 `.env` 設定 `FRONTEND_PORT=25300` 後執行 `docker compose up -d`，使用者開啟 `http://<部署主機位址>:25300`，或可解析到部署主機的 `http://audit.example.org:25300`。若經路由器轉送，瀏覽器使用路由器的外部位址與轉送埠，規則的目的埠指向主機的 `FRONTEND_PORT`；只需轉送這一個入口。

瀏覽器的 `/api/v1/...` 會經同一入口送往後端；Server Component 仍呼叫 `http://backend:8000/api/v1/...`。更換部署主機 IP、網域或入口 port 不需重新 build 前端，不需設定 CORS，也不需在使用者電腦開放 8000 或前端內部的 3000。

本 Compose 提供 HTTP 反向代理，沒有 TLS。若前方另有 HTTPS 終止代理，前端相對 API 路徑會沿用瀏覽器的 HTTPS 來源；目前 nginx 以 `$scheme` 傳送它收到的連線協定，不會自動信任外部傳入的協定標頭，須依受信任代理拓樸另外評估。

## 網域與 HTTPS（主機已有 nginx 與網域憑證時）

若部署主機已用系統 nginx 以網域憑證提供其他 HTTPS 服務，可再加一個 HTTPS 入口轉給本系統，不必在容器內處理憑證：

```
瀏覽器 https://<網域>:<PUBLIC_PORT>
  → 路由器轉送到主機同號連接埠
  → 主機 nginx（TLS 終止，/etc/nginx/conf.d/kvgh-audit-https.conf）
  → http://127.0.0.1:<FRONTEND_PORT>（nginx 容器，只綁本機）
  → frontend／backend 容器
```

1. 根目錄 `.env` 改為只綁本機，並換一個未被占用、外部也不需要連到的連接埠（`PUBLIC_PORT` 要留給主機 nginx）：

   ```dotenv
   FRONTEND_PORT=25301
   FRONTEND_BIND_ADDRESS=127.0.0.1
   ```

   ```bash
   docker compose up -d
   ```

   之後外部直接連 `http://<主機>:<PUBLIC_PORT>` 不再有回應，直到下一步完成；`docker compose ps` 的 PORTS 應顯示 `127.0.0.1:25301->8080/tcp`。不需重建映像。

2. 由範本產生主機 nginx 設定，替換佔位字後複製到 `/etc/nginx/conf.d/`（需 sudo），先檢查語法再重新載入：

   ```bash
   sudo cp kvgh-audit-https.conf /etc/nginx/conf.d/kvgh-audit-https.conf
   ```

   ```bash
   sudo nginx -t && sudo systemctl reload nginx
   ```

   範本為 [deploy/host-nginx/kvgh-audit-https.conf.example](../deploy/host-nginx/kvgh-audit-https.conf.example)。主機 nginx 通常同時服務其他系統：**`nginx -t` 未通過時不要 reload**；`reload` 不中斷既有連線，語法錯誤時舊設定會繼續運作。

3. 驗證：

   ```bash
   curl -sI https://<網域>:<PUBLIC_PORT>/ | head -3
   ```

   瀏覽器開啟 `https://<網域>:<PUBLIC_PORT>`，首頁與病患頁可載入；`http://` 連到同一連接埠會被導向 `https://`。

憑證到期由主機既有的憑證續期流程負責，本專案不處理。若憑證檔換了路徑，須同步修改此設定並 reload。復原方式：刪除 `/etc/nginx/conf.d/kvgh-audit-https.conf` 並 reload，再把 `.env` 改回 `FRONTEND_BIND_ADDRESS=0.0.0.0`、`FRONTEND_PORT=<PUBLIC_PORT>` 後 `docker compose up -d`。

## 從另一台主機搬移既有 SQLite 與憑證

搬移資料前，目的主機應使用與來源資料庫相容的專案版本。不要讓兩個後端同時操作同一份 SQLite；不要只複製正在寫入的 `app.db`，否則可能漏掉 WAL 內資料。

**先選對資料庫檔。** 容器固定使用 `/app/data/app.db`。本機開發可能有多個 DB 檔（例如 `npm run start:main` 使用 `backend/data/main.db`），停在其他分支 migration 的 DB 帶到部署版本，後端會因 `Can't locate revision` 停止。打包前先在來源主機確認版本（於 `backend/`，`DATABASE_URL` 指向要搬的檔案後執行 `.venv/bin/python -m alembic current`），並在目的主機解壓後把要用的檔案改名為 `app.db`（例：`mv backend/data/main.db backend/data/app.db`，原 `app.db` 先改名備份）。

1. 在來源主機的專案根目錄停止既有服務（若由其他方式啟動，須另行停止該後端），再打包整個資料目錄：

   ```bash
   npm stop
   umask 077
   tar -czf "$HOME/kvgh-backend-data.tgz" -C backend data
   scp "$HOME/kvgh-backend-data.tgz" deploy@linux-host:/home/deploy/
   scp backend/.env deploy@linux-host:/home/deploy/kvgh-backend.env
   ```

   封存檔包含 DB、SQLite 附屬檔及可能存在的 ChatGPT 登入憑證；另傳的 `.env` 含原 Fernet 金鑰。使用受控帳號與加密傳輸，勿提交或公開分享這些檔案。此操作不含根目錄院方 `data/`，該目錄須另行搬移。

2. 以下以目的主機使用預設 `BACKEND_DATA_DIR=./backend/data`、已依首次部署建立目錄為例。**還原會替換部署使用的資料及機密設定；先停服務並保留原內容。** 在目的主機的專案根目錄執行：

   ```bash
   docker compose down
   umask 077
   mv backend/data "backend/data.before-import-$(date +%Y%m%d-%H%M%S)"
   cp backend/.env "backend/.env.before-import-$(date +%Y%m%d-%H%M%S)"
   tar --no-same-owner --no-same-permissions -xzf /home/deploy/kvgh-backend-data.tgz -C backend
   cp /home/deploy/kvgh-backend.env backend/.env
   ```

   若使用自訂資料路徑，請對應調整備份與解壓位置。備份 `.env` 的檔名同樣被 `.gitignore` 與 `.dockerignore` 排除。保留原 `LLM_KEY_ENCRYPTION_KEY`，不要重新產生；來源 `.env` 中的絕對路徑會由 Compose 覆寫。檢查模型設定內儲存的位址：來源主機的 `localhost`／區網 IP 可能需要在網頁設定頁更新。

3. 確認資料歸屬與容器 UID/GID 一致（見下節），重新執行「部署前預建 nginx log 資料夾」（還原或遞迴 chown 可能改變 nginx 目錄歸屬），再啟動：

   ```bash
   docker compose up -d
   docker compose logs --tail=100 backend
   ```

   後端會按目前程式的 migration 升級帶入的 DB；若版本不相容或出現找不到 revision，先停止並核對程式版本與備份，勿自行修改既有 migration 或直接覆蓋 DB。確認既有稽核紀錄、模型設定與解密正常後，再依主機資料保護流程處理傳輸封存檔與暫存 `.env`。

## UID/GID 與權限排解

Linux bind mount 保留主機的數字 UID/GID，映像內的目錄擁有者不會覆蓋掛載目錄的權限。後端 `APP_UID`／`APP_GID` 預設 1000，前端使用 `node` 帳號且沒有主機資料掛載。

遇到 `Permission denied` 或 `unable to open database file`，先查看：

```bash
id -u && id -g
ls -ld backend/data backend/data/chatgpt data
docker compose run --rm --no-deps --entrypoint id backend
```

`chatgpt/` 尚未建立時 `ls` 可能回報不存在，可在後端成功啟動後再檢查。資料目錄必須可寫，SQLite 才能建立 journal／WAL；院方目錄只需可讀與可穿越。

優先讓根目錄 `.env` 的 `APP_UID`／`APP_GID` 對齊資料擁有者，修改後重新建置：

```bash
APP_VERSION=$(git rev-parse --short HEAD) docker compose build backend && docker compose up -d
```

若必須更改既有資料歸屬，**遞迴 chown 會變更目錄內所有檔案擁有者；先確認路徑與備份，僅處理專案資料目錄。** 以下由有權限的管理者執行，`1000:1000` 必須換成實際 `APP_UID:APP_GID`；不要對整個專案、院方共享目錄或系統目錄執行：

```bash
chown -R 1000:1000 backend/data
```

遞迴 chown 後，須重新套用下節 nginx log 子目錄的 UID 101、群組與 2770 權限。

不要使用 `chmod 777` 或讓後端改以 root 執行來繞過問題。後端會把 ChatGPT 目錄限制為 0700、既有憑證檔為 0600，entrypoint 的 `umask 077` 也限制新檔權限；若 token 目錄不屬於執行 UID，啟動時的權限設定可能失敗。啟用 SELinux 的主機還須由管理者確認 bind mount 標籤政策，本配置未加入 `:z`／`:Z` 自動重標記。

## 部署前預建 nginx log 資料夾

**以下 chown／chmod 會變更指定子目錄的擁有者與權限。先確認路徑及 APP_GID，只對 nginx log 子目錄執行，不要遞迴處理整個資料目錄。** 由有 sudo 權限的管理者執行；以下變數須填入根目錄 `.env` 的實際值（未設定時用範例預設），不要用 `source .env` 執行設定檔：

```bash
BACKEND_DATA_DIR=./backend/data
APP_GID=1000
mkdir -p "$BACKEND_DATA_DIR/logs/nginx"
sudo chown "101:${APP_GID}" "$BACKEND_DATA_DIR/logs/nginx"
sudo chmod 2770 "$BACKEND_DATA_DIR/logs/nginx"
```

nginx-unprivileged 使用 UID 101，Compose 以 `group_add` 加入 `APP_GID`。2770 的 setgid 讓新檔沿用共用群組，後端得以刪除舊檔（刪除需要目錄寫入權限）；只放寬 nginx 子目錄，後端其他 log 與 token 仍受 `umask 077` 保護。nginx 將此子目錄掛載至 `/var/log/kvgh`，後端從 `/app/data/logs/nginx` 維護它。

## 到醫院取 log

主要方式是複製 `<BACKEND_DATA_DIR>/logs/`，預設為 `backend/data/logs/`。**只複製 logs/，不要複製整個 backend/data/；後者還有 DB 與 ChatGPT token。** 複製者須與後端 `APP_UID`（預設 1000）相同，否則需管理者以 sudo 複製。依院方核准的帶出流程保存副本；log 含去識別化資料產生的模型輸入輸出全文。

以下目的地須為新建的受控目錄；變數改為實際資料與帶出路徑：

```bash
BACKEND_DATA_DIR=./backend/data
EXPORT_DIR=/受控目的地/本次取件
umask 077
mkdir -p "$EXPORT_DIR"
cp -R "$BACKEND_DATA_DIR/logs" "$EXPORT_DIR/"
```

若需 sudo，由管理者執行同一複製操作，並依帶出帳號設定副本權限。後端每天一個台北日期子目錄，`app.jsonl` 為事件、`llm.jsonl` 為模型全文，前一天封存為 `.jsonl.gz`。當天仍在寫入，副本最後一行可能不完整，分析時略過該行。預設保留 30 天、總量上限 10 GB；到訪間隔太久或達容量限制時，較舊檔案可能已刪除。

在已取得的副本上查詢（Linux 的 `zcat`；macOS 可改 `gzip -cd`）：

```bash
zcat logs/2026-12-06/app.jsonl.gz | jq 'select(.event == "audit.run" and .business_date == "2026-12-05")'
zcat logs/2026-12-06/llm.jsonl.gz | jq 'select(.audit_id == "要查的稽核追蹤碼")'
jq 'select(.event == "app.startup_failed" or .level == "ERROR")' logs/2026-12-07/app.jsonl
```

第三個例子若遇當天最後一行殘缺，jq 會回報解析錯誤；確認是尾行後，先排除該行再查詢。

nginx 的文字 access log 在 `logs/nginx/access-YYYY-MM-DD.log`，依序記時間、method、不含 query 的 URI、狀態碼、秒數耗時、upstream 狀態、request_id（最後一欄，與後端 log 的 `request_id` 相同，可用來對照同一筆請求），不記 IP、Referer、User-Agent。容器以 `TZ=CST-8` 指定台北時間。含變數的檔案路徑使用既有 `/tmp` 作 root，停用寫入 buffer 並快取開啟檔案。nginx error log 仍送 stderr，由 Docker 保存，可能包含來源 IP 與原始請求行（含 query）；不在可直接帶走的 logs/ 中。後端的 `client_aborted` 只反映串流回應；一般請求若用戶端中途斷線，nginx 記 499，後端仍可能照常完成（例如稽核仍會存檔）。

三個服務的 Docker log 使用 `json-file`，每檔上限 50m、最多 5 檔；合計約 750 MB，不包含 logs/。容器重建後 Docker log 不保留；Next.js SSR 錯誤與 preflight 之前的啟動失敗仍只能從 Docker log 查。後端正常停止有 30 秒寬限排空 log 佇列，強制終止仍可能遺失最後幾秒。

後端版本於建置時帶入（離線主機直接載入事先建好的映像）：

```bash
APP_VERSION=$(git rev-parse --short HEAD) docker compose build
```

`APP_VERSION` build arg 會保存在 runtime 環境，供 `app.start` 記錄；省略時為 `unknown`。只改啟動主機環境變數不會改變既有映像版本，需重新建置。

### 選用診斷腳本

需要容器狀態、DB 摘要與磁碟用量時，在專案根目錄執行：

```bash
bash scripts/collect-diagnostics.sh
```

腳本使用 Compose 解析後端 `/app/data` bind mount，因而沿用 `.env`／環境的 `BACKEND_DATA_DIR`（預設 `./backend/data`）。每項收集預設逾時 30 秒（可設 `COLLECT_TIMEOUT_SECONDS`），打包逾時 60 秒；無 `timeout` 指令時由 Bash 監看並終止命令樹。單項失敗寫入 `MISSING.txt`，其餘繼續；Docker 或後端映像不可用而無法打包時以失敗結束。後端在跑時使用 exec 取得 `python -m app.diagnostics` 摘要，未執行時使用覆寫 entrypoint 的 run，不執行 migration。

診斷包為專案根目錄的 `diagnostics-YYYYMMDD-HHMM.zip`（台北時間、0600），同分鐘既有檔案不覆蓋。使用後端映像 Python zipfile 打包，不需主機 Python、zip 或新增套件。打包容器以主機 UID/GID 讀取唯讀暫存掛載。只收 Compose ps、白名單 inspect（映像 ID、建立時間、狀態、重啟次數、健康狀態與檢查時間／退出碼）、DB 摘要與 df／du；不含 Config.Env、健康檢查原始訊息、.env、DB 檔、token 或 logs/。暫存項目失敗時不保留其部分輸出，stderr 不收入封存，以免洩漏連線機密。

### 上線前容器驗收

本次部署 log 變更尚未在 Docker 主機實跑；既有部署成功紀錄不代表以下功能已驗證：

- `docker compose exec nginx nginx -t`，nginx 跨台北午夜的檔名與時間、`TZ=CST-8` 是否生效。
- `logs/nginx/` 的 UID／GID／2770 權限，nginx 寫入及後端刪除 nginx 舊檔。
- 錯誤回報 4k 限制回 413、限流超額回 429；正常 API、前端與串流維持運作。
- 診斷腳本在後端執行／停止、個別命令失敗／逾時及無 timeout 時實跑，檢查 zip 可解開、0600、不含機密。
- APP_VERSION、Docker log 輪替與後端 30 秒停止寬限確實套用，依本文取 log 步驟可完成。

## 已知限制與維運邊界

- 登入只有 demo 等級（[ADR 0015](adr/0015-demo-login.md)）：單一共用帳號、無錯誤次數鎖定、無權限分級；未登入時頁面導向登入頁，但**後端 API 不需登入**（[ADR 0016](adr/0016-api-without-login.md)）：nginx 轉送的 `/api/` 對任何能連到入口的人開放，包括模型設定與 system prompt 的修改。部署在可從外部連線的位置（例如上文的對外 HTTPS 入口）時，須另以網路層限制。正式上線前須依[資安與隱私規範](conventions/security-privacy.md)建立正式登入與權限。CORS 不能取代登入或網路存取限制。
- SQLite 固定單 worker，不支援藉由增加後端副本擴展；執行中的稽核／登入狀態也在單一程序記憶體內。不要在稽核中任意重新建立後端容器。
- ChatGPT token 明文留在 bind mount，主機管理者與可讀取備份的人仍能取得；掛載持久化不等於加密。接真實資料或共用主機前的評估見資安規範與 [ADR 0002](adr/0002-llm-phi-policy.md)、[ADR 0006](adr/0006-llm-config-settings.md)。
- 院方資料以唯讀掛載，沒有新增寫回病歷的途徑；映像建置 context 的 `.dockerignore` 排除所有 `.env*`、資料目錄、DB、憑證與開發產物，後端亦只 COPY 明列的程式路徑。不要自行把敏感檔案放進程式碼或前端 `public/`。
- `backend/.env` 透過容器環境提供機密，擁有 Docker 管理權限者仍可查看；此配置未提供 Docker secrets、磁碟加密、自動備份、容器內 TLS（HTTPS 由主機 nginx 處理，見「網域與 HTTPS」）或監控告警。
- 原先存在 DB 的 Ollama／OpenAI 相容服務位址可能是 `localhost`；容器內 `localhost` 指自己，須改成容器可達的主機／院內服務位址。Linux 上不假設 `host.docker.internal` 自動可用。
- 基底映像使用版本系列標籤，未鎖定 digest；重建可能取得新版系統套件或間接依賴。正式環境應保留已驗證映像與資料備份，以便回復。
- 驗證範圍：既有容器化版本曾在 Linux 主機以 Docker Compose 部署並運作；本次 log、限流與診斷新增功能僅完成靜態及模擬驗證，須完成上節容器驗收。院內無網路 VM 的離線部署（映像以 `docker save`／`docker load` 搬移）步驟見 [deployment-offline.md](deployment-offline.md)，尚未在真正的離線 VM 上驗證。
