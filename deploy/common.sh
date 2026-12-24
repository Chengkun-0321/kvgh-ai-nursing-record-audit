# deploy.sh、update.sh、rollback.sh 共用的函式；由三者 source，不單獨執行。
# 呼叫端先設定 SCRIPT_DIR（腳本所在目錄）。兩種使用情境：
#   連網：git clone 的專案根目錄，SCRIPT_DIR 就是安裝目錄，映像在主機上建置
#   離線：<安裝目錄>/releases/kvgh-<版本>/，資料夾內有 BUILD_INFO 與映像檔，不連網
# 安裝目錄的結構兩者相同（見 docs/deployment-offline.md）：
#   backups/          更新前的備份
#   backend/data/     ChatGPT token 與 log（更新、退版都不動 log）
#   .deploy/state     目前版本、上一版、對應的備份
# 資料庫檔案在 Docker volume（kvgh_db-data），不在安裝目錄內。

# 專案名稱固定：容器與資料庫 volume 以它命名，改了會連到另一個空的資料庫。
PROJECT_NAME="kvgh"
DB_USER="kvgh"
DB_NAME="kvgh"
if [ -f "$SCRIPT_DIR/BUILD_INFO" ]; then
  MODE="offline"
  RELEASE_DIR="$SCRIPT_DIR"
  INSTALL_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
else
  MODE="online"
  RELEASE_DIR=""
  INSTALL_ROOT="$SCRIPT_DIR"
fi
STATE_DIR="$INSTALL_ROOT/.deploy"
STATE_FILE="$STATE_DIR/state"
LOCK_DIR="$STATE_DIR/lock"
BACKUP_DIR="$INSTALL_ROOT/backups"
DATA_DIR="$INSTALL_ROOT/backend/data"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-180}"
MIN_FREE_GB="${MIN_FREE_GB:-5}"
EXIT_HINT=""

# 設定檔、金鑰、備份只讓部署帳號讀取。
umask 077

fail() {
  echo "錯誤：$*" >&2
  exit 1
}

step() {
  echo
  echo "== $*"
}

# ---------- .env 與狀態檔 ----------

# 讀取 KEY=VALUE 檔案中的一個值；不 source，避免執行檔案內容。
# 沒有該行時回傳空字串。盡量比照 Compose 讀 .env：容許等號兩側空白、
# 去掉沒加引號的值後面的「 #註解」與成對的引號。不支援 ${變數} 插值，.env 請寫實際值。
read_value() {
  local file="$1" key="$2" value
  [ -f "$file" ] || return 0
  value="$(grep -E "^[[:space:]]*${key}[[:space:]]*=" "$file" | tail -1 | cut -d= -f2-)" || true
  value="${value#"${value%%[![:space:]]*}"}"
  case "$value" in
    \"* | \'*) ;;
    *) value="${value%%[[:space:]]#*}"; value="${value%"${value##*[![:space:]]}"}" ;;
  esac
  case "$value" in
    \"*\") value="${value#\"}"; value="${value%\"}" ;;
    \'*\') value="${value#\'}"; value="${value%\'}" ;;
  esac
  printf '%s' "$value"
}

# 設定 KEY=VALUE：已有該行就取代，沒有就附加；不改變檔案權限。
set_value() {
  local file="$1" key="$2" value="$3" tmp
  tmp="$(mktemp "$file.XXXXXX")"
  if grep -qE "^${key}=" "$file"; then
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k{print k "=" v; next} {print}' "$file" > "$tmp"
  else
    # 以 awk 輸出，檔案最後一行沒有換行時也不會和新的一行黏在一起。
    awk '{print}' "$file" > "$tmp"
    printf '%s=%s\n' "$key" "$value" >> "$tmp"
  fi
  cat "$tmp" > "$file"
  rm -f -- "$tmp"
}

# 值以單引號寫入，$、# 與空白才不會被 Compose 解讀；因此值本身不能含單引號與反斜線。
save_quoted() {
  case "$3" in
    *\'* | *\\*) return 1 ;;
  esac
  set_value "$1" "$2" "'$3'"
}

# CURRENT：最後一次成功啟動的版本；PREVIOUS／BACKUP：退版目標與它對應的備份。
# PENDING／PENDING_BACKUP：更新進行中（已備份、尚未成功啟動）時才有值；
# 此時資料庫可能已被新版升級，重跑或改裝其他版本都沿用同一份更新前備份。
write_state() {
  local tmp
  tmp="$(mktemp "$STATE_FILE.XXXXXX")"
  {
    printf 'CURRENT=%s\n' "$1"
    printf 'PREVIOUS=%s\n' "$2"
    printf 'BACKUP=%s\n' "$3"
    printf 'PENDING=%s\n' "${4:-}"
    printf 'PENDING_BACKUP=%s\n' "${5:-}"
    printf 'UPDATED_AT=%s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')"
  } > "$tmp"
  mv -f -- "$tmp" "$STATE_FILE"
}

lock() {
  mkdir -p "$STATE_DIR"
  mkdir "$LOCK_DIR" 2>/dev/null \
    || fail "另一個部署、更新或退版正在執行（$LOCK_DIR 存在）。確定沒有在執行時，刪除該資料夾後重試。"
  trap on_exit EXIT
}

# 失敗結束時，若腳本設了 EXIT_HINT（例如更新做到一半），提示接下來怎麼處理。
on_exit() {
  local rc=$?
  rmdir "$LOCK_DIR" 2>/dev/null || true
  if [ "$rc" -ne 0 ] && [ -n "$EXIT_HINT" ]; then
    echo >&2
    echo "$EXIT_HINT" >&2
  fi
}

# ---------- 版本與環境檢查 ----------

# 離線讀 BUILD_INFO；連網讀 git 版本，以目前帳號的 UID/GID 建置。
load_version() {
  if [ "$MODE" = "offline" ]; then
    [ "$(basename "$(dirname "$RELEASE_DIR")")" = "releases" ] \
      || fail "版本資料夾要放在 <安裝目錄>/releases/ 底下，目前在 $RELEASE_DIR。"
    load_build_info "$RELEASE_DIR"
  else
    command -v git >/dev/null || fail "找不到 git；沒有 git 的主機請改用離線版本資料夾。"
    BUILD_VERSION="$(git -C "$INSTALL_ROOT" rev-parse --short HEAD)" || fail "讀不到 git 版本，請用 git clone 取得專案。"
    [ -z "$(git -C "$INSTALL_ROOT" status --porcelain --untracked-files=no)" ] || BUILD_VERSION="$BUILD_VERSION-dirty"
    BUILD_PLATFORM=""
    BUILD_UID="$(id -u)"
    BUILD_GID="$(id -g)"
  fi
}

load_build_info() {
  local info="$1/BUILD_INFO"
  [ -f "$info" ] || fail "找不到 $info，版本資料夾不完整。"
  BUILD_VERSION="$(read_value "$info" VERSION)"
  BUILD_PLATFORM="$(read_value "$info" PLATFORM)"
  BUILD_UID="$(read_value "$info" APP_UID)"
  BUILD_GID="$(read_value "$info" APP_GID)"
  [ -n "$BUILD_VERSION" ] && [ -n "$BUILD_UID" ] && [ -n "$BUILD_GID" ] \
    || fail "$info 缺少 VERSION、APP_UID 或 APP_GID。"
}

check_environment() {
  local platform free_gb
  [ "$(id -u)" != "0" ] || fail "請用一般帳號執行，不要加 sudo。"
  command -v docker >/dev/null || fail "找不到 docker，需先安裝 Docker（Ubuntu 套件：docker.io docker-compose-v2 docker-buildx）。"
  docker info >/dev/null 2>&1 \
    || fail "無法使用 Docker：沒有啟動，或帳號不在 docker 群組（sudo usermod -aG docker $(id -un)，再登出登入）。"
  docker compose version >/dev/null 2>&1 || fail "找不到 Docker Compose 外掛（Ubuntu 套件：docker-compose-v2）。"
  if [ "$MODE" = "offline" ]; then
    case "$(uname -m)" in
      x86_64) platform="linux/amd64" ;;
      aarch64 | arm64) platform="linux/arm64" ;;
      *) platform="unknown/$(uname -m)" ;;
    esac
    [ "$platform" = "$BUILD_PLATFORM" ] \
      || fail "VM 是 $platform，映像是 $BUILD_PLATFORM，架構不符；請用 TARGET_PLATFORM=$platform 重新打包。"
    [ "$(id -u)" = "$BUILD_UID" ] && [ "$(id -g)" = "$BUILD_GID" ] \
      || fail "目前帳號 UID/GID 是 $(id -u)/$(id -g)，映像是 $BUILD_UID/$BUILD_GID；後端會寫不進 log。請用 APP_UID=$(id -u) APP_GID=$(id -g) 重新打包。"
    verify_checksums "$RELEASE_DIR"
  fi
  free_gb="$(df -Pk "$INSTALL_ROOT" | awk 'NR==2{print int($4/1024/1024)}')"
  [ "$free_gb" -ge "$MIN_FREE_GB" ] \
    || fail "磁碟只剩 ${free_gb} GB，至少需要 ${MIN_FREE_GB} GB（映像、資料庫、log）。"
  require_default_data_dir
  echo "版本 $BUILD_VERSION，剩餘空間 ${free_gb} GB。"
}

verify_checksums() {
  (cd "$1" && sha256sum --quiet -c SHA256SUMS) \
    || fail "$1 的校驗碼不符，檔案在複製過程中損壞，請重新複製。"
}

# 備份與還原固定操作 backend/data；Compose 若掛載別的路徑，備份到的就不是實際使用的檔案。
require_default_data_dir() {
  local configured
  configured="$(read_value "$INSTALL_ROOT/.env" BACKEND_DATA_DIR)"
  case "${configured:-./backend/data}" in
    ./backend/data | backend/data | "$DATA_DIR") ;;
    *) fail ".env 的 BACKEND_DATA_DIR=$configured；部署腳本只支援預設的 ./backend/data，請改回預設值。" ;;
  esac
}

# 把 .env 內的相對路徑轉為絕對路徑（以安裝目錄為準）。
resolve_path() {
  case "$1" in
    /*) printf '%s' "$1" ;;
    *) printf '%s' "$INSTALL_ROOT/${1#./}" ;;
  esac
}

hospital_path() {
  local configured
  configured="$(read_value "$INSTALL_ROOT/.env" HOSPITAL_DATA_HOST_DIR)"
  resolve_path "${configured:-./data}"
}

is_readable_dir() {
  [ -d "$1" ] && [ -r "$1" ] && [ -x "$1" ]
}

# 只讀取，不建立、不寫入、不刪除院方資料夾的任何內容。
check_hospital_dir() {
  local dir
  dir="$(hospital_path)"
  is_readable_dir "$dir" \
    || fail "院方資料夾 $dir 不存在或無法讀取；請檢查 .env 的 HOSPITAL_DATA_HOST_DIR 與資料夾權限。"
  [ -n "$(ls -A "$dir")" ] || echo "提醒：院方資料夾 $dir 是空的，首頁不會有病患。"
  echo "院方資料夾：$dir（系統只讀取）"
}

# ---------- Docker ----------

# 一律以安裝目錄的 compose 檔與 .env 執行，與目前所在目錄無關。
# shell 環境變數的優先序高於 .env，所以移除同名變數，避免操作到別的專案或資料。
dc() {
  env -u BACKEND_DATA_DIR -u HOSPITAL_DATA_HOST_DIR -u POSTGRES_PASSWORD -u COMPOSE_PROJECT_NAME -u COMPOSE_FILE \
    -u APP_UID -u APP_GID APP_VERSION="$BUILD_VERSION" \
    docker compose -p "$PROJECT_NAME" --project-directory "$INSTALL_ROOT" -f "$INSTALL_ROOT/docker-compose.yml" "$@"
}

# 在停止服務前完成，縮短停機時間；映像以版本號命名，不影響執行中的舊版。
prepare_images() {
  if [ "$MODE" = "offline" ]; then
    step "載入映像（約需數分鐘）"
    docker load -i "$RELEASE_DIR/images.tar.gz"
  else
    step "建置映像（需下載套件，第一次會比較久，請勿關閉終端機）"
    dc pull db nginx
    dc build
  fi
}

# 設定檔需讓 nginx（UID 101）讀得到，解開時不沿用較嚴的 umask。
extract_config() {
  (umask 022 && tar -xzf "$1/config.tar.gz" -C "$INSTALL_ROOT")
}

# 程式碼只供查看；執行的是映像內的程式。改了 source/ 不影響系統。
extract_source() {
  [ "$MODE" = "offline" ] && [ -f "$RELEASE_DIR/source.tar.gz" ] && [ ! -d "$RELEASE_DIR/source" ] || return 0
  rm -rf -- "$RELEASE_DIR/source.partial"
  mkdir "$RELEASE_DIR/source.partial"
  tar -xzf "$RELEASE_DIR/source.tar.gz" -C "$RELEASE_DIR/source.partial"
  mv -- "$RELEASE_DIR/source.partial" "$RELEASE_DIR/source"
  echo "這一版的程式碼：$RELEASE_DIR/source（僅供查看）"
}

# 固定值寫入 .env，之後手動執行 docker compose 也會用同一個專案與版本。
save_build_settings() {
  set_value "$INSTALL_ROOT/.env" COMPOSE_PROJECT_NAME "$PROJECT_NAME"
  set_value "$INSTALL_ROOT/.env" APP_UID "$BUILD_UID"
  set_value "$INSTALL_ROOT/.env" APP_GID "$BUILD_GID"
  set_value "$INSTALL_ROOT/.env" APP_VERSION "$BUILD_VERSION"
}

# 新版可能新增設定項目；列出來請人確認，不自動判斷是否必填。
# sort 與 comm 固定用 C 語系：Ubuntu 26.04 的 uutils 在 UTF-8 語系下兩者排序規則不一致，comm 會中止。
report_missing_settings() {
  local env_file missing
  for env_file in .env backend/.env; do
    missing="$(LC_ALL=C comm -23 \
      <(grep -oE '^[A-Z_][A-Z0-9_]*' "$INSTALL_ROOT/$env_file.example" | LC_ALL=C sort -u) \
      <(grep -oE '^[A-Z_][A-Z0-9_]*' "$INSTALL_ROOT/$env_file" | LC_ALL=C sort -u))"
    if [ -n "$missing" ]; then
      echo "提醒：$env_file.example 有、$env_file 沒有的設定（未設定時使用程式預設值）："
      printf '%s\n' "$missing" | sed 's/^/  /'
    fi
  done
}

# nginx 以 UID 101 執行，Compose 以 group_add 讓它加入 APP_GID；
# 資料夾屬於部署帳號、群組可寫加 setgid，nginx 就能寫入，後端也能刪舊檔，不需要 sudo。
# 若資料夾已改用其他擁有者（例如照 deployment-docker.md 以 sudo 設成 UID 101），保留原設定不動。
prepare_data_dirs() {
  local dir="$DATA_DIR/logs/nginx"
  mkdir -p "$dir"
  if [ "$(stat -c %u "$dir")" = "$(id -u)" ]; then
    chgrp "$BUILD_GID" "$dir"
    chmod 2770 "$dir"
  else
    echo "$dir 的擁有者不是目前帳號，保留現有權限。"
  fi
}

wait_healthy() {
  local service="$1" waited=0 container status
  while [ "$waited" -lt "$HEALTH_TIMEOUT_SECONDS" ]; do
    container="$(dc ps -q "$service")"
    if [ -n "$container" ]; then
      status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container")"
      [ "$status" = "healthy" ] && return 0
    fi
    sleep 3
    waited=$((waited + 3))
  done
  echo "$service 在 $HEALTH_TIMEOUT_SECONDS 秒內沒有就緒，最近的輸出：" >&2
  dc logs --tail 40 "$service" >&2 || true
  return 1
}

# 從後端容器經 nginx 開登入頁（首頁會轉址，容器內不一定連得到），確認 nginx 與前端都通；
# 前端剛啟動時可能短暫回 502，所以重試。
check_website() {
  dc exec -T backend python -c '
import sys, time, urllib.request
for _ in range(30):
    try:
        urllib.request.urlopen("http://nginx:8080/login", timeout=5).close()
        sys.exit(0)
    except OSError:
        time.sleep(2)
sys.exit(1)'
}

start_and_check() {
  local running_version
  step "啟動"
  dc config --quiet
  if ! dc up -d --no-build --pull never; then
    dc logs --tail 40 db backend >&2 || true
    fail "啟動失敗，請看上方輸出；另見 $DATA_DIR/logs/<今天>/app.jsonl 的 app.startup_failed。"
  fi
  wait_healthy backend || fail "後端沒有就緒。"
  # nginx 設定是掛載的檔案，內容變了容器不一定重建，所以檢查後明確重啟。
  dc exec -T nginx nginx -t
  dc restart nginx

  step "檢查"
  running_version="$(dc exec -T backend printenv APP_VERSION | tr -d '\r')"
  [ "$running_version" = "$BUILD_VERSION" ] || fail "後端回報的版本是 $running_version，預期 $BUILD_VERSION。"
  if ! check_website; then
    dc logs --tail 40 nginx frontend >&2 || true
    fail "後端正常，但網頁打不開，請看上方 nginx 與 frontend 輸出。"
  fi
  if ls "$DATA_DIR"/logs/nginx/access-*.log >/dev/null 2>&1; then
    echo "網頁、資料庫、nginx log 都正常。"
  else
    echo "警告：nginx 沒有寫出 log，網頁仍可使用；請檢查 $DATA_DIR/logs/nginx 的權限。" >&2
  fi
  dc ps
}

print_url() {
  local port
  port="$(read_value "$INSTALL_ROOT/.env" FRONTEND_PORT)"
  echo "網址：http://<主機位址>:${port:-3000}（在這台主機上用 localhost）"
}

# ---------- 備份 ----------

# 備份時後端已停止，但資料庫要在執行中；曾 docker compose down 的主機在這裡重新啟動它。
ensure_db_running() {
  dc up -d --no-build --pull never --no-deps --no-recreate db
  wait_healthy db || fail "資料庫沒有就緒。"
}

# 備份整個資料庫到指定檔案；讀得回目錄才算成功，避免留下截斷的檔案。
dump_database() {
  local target="$1"
  dc exec -T db pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "$target.partial" \
    && dc exec -T db pg_restore --list < "$target.partial" >/dev/null \
    && mv -f -- "$target.partial" "$target"
}
