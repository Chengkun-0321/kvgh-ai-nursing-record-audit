# VM 部署紀錄

- 狀態：進行中（2026-12-23 開始）。
- 用途：記錄測試 VM 從全新狀態到系統可用，實際做了哪些事、裝了哪些套件，供之後在高榮部署時對照。
- 讀者：負責在高榮安裝系統的人。
- 規則：只記實際執行過的步驟，計畫中的步驟標「未執行」。不寫密碼、金鑰、token、IP。

## 測試 VM 與高榮 VM 的差別

| 項目 | 測試 VM（`gpu-76`） | 高榮 VM |
|---|---|---|
| 網路 | 有 | 無外網 |
| 取得程式 | 從實驗室 GitLab `git clone` | 複製離線版本資料夾 |
| 安裝方式 | [deployment-docker.md](deployment-docker.md) | [deployment-offline.md](deployment-offline.md) |
| `apt install` | 可用 | 連不到外部套件庫；需院方預先安裝，或另備離線安裝檔 |

因此這份紀錄不能在高榮逐條照做；每一步是否適用，看下表「高榮是否需要」欄。

## 環境

| 項目 | 測試 VM | 高榮 VM |
|---|---|---|
| 部署帳號 | `desktop-76` | 待確認 |
| 專案位置 | `/home/desktop-76/kvgh-ai-nursing-record-audit` | 待確認 |
| 作業系統版本 | Ubuntu 24.04.5 LTS | 待確認 |
| CPU 架構 | x86_64 | 待確認 |
| UID／GID | 1000／1000（在 `sudo` 群組） | 待確認 |
| 磁碟剩餘空間 | 212 GB（共 234 GB，安裝前） | 待確認 |
| Docker／Compose 版本 | Docker 29.1.3、Compose 2.40.3、buildx 0.30.1 | 待確認 |

## 安裝的套件

| 套件 | 版本 | 用途 | 狀態 | 高榮是否需要 |
|---|---|---|---|---|
| git | 2.43.0 | 下載程式碼 | 已安裝（2026-12-23） | 否，離線安裝不使用 git |
| Docker Engine（`docker.io`） | 29.1.3-0ubuntu3~24.04.2 | 執行系統的四個容器 | 已安裝，可執行（2026-12-23） | **是，且離線包不含 Docker** |
| Docker Compose 外掛（`docker-compose-v2`） | 2.40.3+ds1-0ubuntu1~24.04.1 | 一次管理四個容器 | 已安裝（2026-12-23） | **是，且離線包不含此外掛** |
| Docker buildx（`docker-buildx`） | 0.30.1-0ubuntu1~24.04.1 | 建置映像 | 已安裝（2026-12-23） | 否，映像在實驗室先建好 |

## 操作紀錄

| # | 日期 | 做了什麼 | 結果 | 高榮是否需要 |
|---|---|---|---|---|
| 1 | 2026-12-23 | 執行 `git clone`（兩次） | 失敗：VM 沒有 git | 否 |
| 2 | 2026-12-23 | 記錄安裝前狀態，存成 VM 上的 `~/vm-before.txt`、`~/packages-before.txt` | 完成；確認沒有 git 與 Docker | 是，安裝前先確認架構、UID／GID、磁碟與 Docker |
| 3 | 2026-12-23 | 執行 `sudo apt install` 安裝 git 與 Docker | 未輸入密碼而結束（`a password is required`），尚未安裝 | 是，安裝 Docker 需要管理者權限 |
| 4 | 2026-12-23 | 執行 `sudo -v` 並輸入帳號密碼 | 成功，帳號有 sudo 權限 | 是，先確認部署帳號有沒有 sudo 權限 |
| 5 | 2026-12-23 | 安裝 git、Docker、Compose 外掛、buildx，並把帳號加入 `docker` 群組後，以 `desktop-76` 執行 `docker run --rm hello-world` | 成功，顯示 `Hello from Docker!`；不需 sudo，且能從 Docker Hub 下載映像 | 是，但高榮無外網，不能下載 `hello-world`；改用 `docker info` 確認 |
| 6 | 2026-12-23 | 建立 `.env`、`backend/.env`（權限 600）與 `backend/data/logs/nginx`（權限 2770，不用 sudo） | 使用者回報已執行，輸出未確認；nginx 能否寫入待啟動後驗證 | 否，`deploy.sh` 會自動處理 |
| 7 | — | 取得含 PostgreSQL 的新版程式後，執行 `./deploy.sh`（訂登入帳密、產生密碼與金鑰、建置、啟動、檢查） | **未執行** | 是，但執行離線版本資料夾裡的 `deploy.sh` |

## 遇到的問題

| 問題 | 原因 | 處理 | 高榮會不會遇到 |
|---|---|---|---|
| `Command 'git' not found` | 全新 VM 沒有內建 git | 以 `apt` 安裝，已解決 | 不會，離線安裝不使用 git |
| clone 網址打成 `nckuedu.tw` | 少一個點，正確是 `ncku.edu.tw` | 改用正確網址（未執行） | 不會，離線安裝不 clone |
| `Command 'docker' not found` | 全新 VM 沒有內建 Docker | 已安裝，`hello-world` 執行成功 | **可能會**，且無法從外網安裝，需事先準備 |
| 無法使用 `sudo` 安裝套件 | 密碼提示時沒有輸入密碼，並非沒有權限 | 輸入部署帳號的登入密碼（畫面不顯示字元）；`sudo -v` 無訊息即成功 | **可能會**，需事先請院方安裝 Docker，並把部署帳號加入 `docker` 群組 |
