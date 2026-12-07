# install.sh、rollback.sh 共用的函式；由兩者 source，不單獨執行。
# 目錄結構（見 docs/deployment-offline.md）：
#   <安裝目錄>/releases/kvgh-<版本>/   帶進來的版本資料夾（本檔所在位置）
#   <安裝目錄>/backups/                 更新前的 DB 備份
#   <安裝目錄>/backend/data/            DB 與 log（更新、退版都不刪 log）
#   <安裝目錄>/.deploy/state            目前版本、上一版、對應的備份檔

RELEASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_ROOT="$(cd "$RELEASE_DIR/../.." && pwd)"
STATE_DIR="$INSTALL_ROOT/.deploy"
STATE_FILE="$STATE_DIR/state"
LOCK_DIR="$STATE_DIR/lock"
BACKUP_DIR="$INSTALL_ROOT/backups"
DATA_DIR="$INSTALL_ROOT/backend/data"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-180}"

fail() {
  echo "錯誤：$*" >&2
  exit 1
}

step() {
  echo
  echo "== $*"
}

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
    cat "$file" > "$tmp"
    printf '%s=%s\n' "$key" "$value" >> "$tmp"
  fi
  cat "$tmp" > "$file"
  rm -f -- "$tmp"
}

require_release_layout() {
  [ "$(basename "$(dirname "$RELEASE_DIR")")" = "releases" ] \
    || fail "版本資料夾要放在 <安裝目錄>/releases/ 底下，目前在 $RELEASE_DIR。"
}

# 依 BUILD_INFO 載入本版本資訊。
load_build_info() {
  local info="$1/BUILD_INFO"
  [ -f "$info" ] || fail "找不到 $info，版本資料夾不完整。"
  BUILD_VERSION="$(read_value "$info" VERSION)"
  BUILD_PLATFORM="$(read_value "$info" PLATFORM)"
  BUILD_UID="$(read_value "$info" APP_UID)"
  BUILD_GID="$(read_value "$info" APP_GID)"
  BUILD_PROJECT="$(read_value "$info" PROJECT_NAME)"
  BUILD_NGINX_IMAGE="$(read_value "$info" NGINX_IMAGE)"
  [ -n "$BUILD_VERSION" ] && [ -n "$BUILD_PROJECT" ] && [ -n "$BUILD_NGINX_IMAGE" ] \
    || fail "$info 缺少 VERSION、PROJECT_NAME 或 NGINX_IMAGE。"
}

verify_checksums() {
  local dir="$1"
  (cd "$dir" && sha256sum --quiet -c SHA256SUMS) \
    || fail "$dir 的校驗碼不符，檔案在複製過程中損壞，請重新複製。"
}

lock() {
  mkdir -p "$STATE_DIR"
  mkdir "$LOCK_DIR" 2>/dev/null \
    || fail "另一個安裝或退版正在執行（$LOCK_DIR 存在）。確定沒有在執行時，刪除該資料夾後重試。"
  trap on_exit EXIT
}

# 失敗結束時，若腳本設了 EXIT_HINT（例如更新做到一半），提示接下來怎麼處理。
on_exit() {
  local rc=$?
  rmdir "$LOCK_DIR" 2>/dev/null || true
  if [ "$rc" -ne 0 ] && [ -n "${EXIT_HINT:-}" ]; then
    echo >&2
    echo "$EXIT_HINT" >&2
  fi
}

# CURRENT：最後一次成功啟動的版本；PREVIOUS／BACKUP：退版目標與它對應的 DB 備份。
# PENDING／PENDING_BACKUP：更新進行中（已備份、尚未成功啟動）時才有值；
# 此時 DB 可能已被新版升級，重跑或改裝其他版本都沿用同一份更新前備份。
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

# 一律以安裝目錄的 compose 檔與 .env 執行，與目前所在目錄無關。
# 固定專案名稱，並移除 shell 裡同名的環境變數：它們的優先序高於 .env，
# 會讓腳本操作到別的專案或別的資料目錄。
dc() {
  env -u COMPOSE_PROJECT_NAME -u BACKEND_DATA_DIR -u COMPOSE_FILE \
    docker compose -p "$BUILD_PROJECT" --project-directory "$INSTALL_ROOT" -f "$INSTALL_ROOT/docker-compose.yml" "$@"
}

# 每次都重新載入：latest 與 nginx 的 tag 在各版本共用，只看 tag 存在無法確定內容是這一版的。
load_images() {
  docker load -i "$1/images.tar.gz"
}

# 設定檔需讓 nginx（UID 101）讀得到，解開時不沿用呼叫者可能較嚴的 umask。
extract_config() {
  (umask 022 && tar -xzf "$1/config.tar.gz" -C "$INSTALL_ROOT")
}

# nginx 以 UID 101 執行，Compose 以 group_add 讓它加入 APP_GID；
# 資料夾屬於部署帳號、群組可寫加 setgid，nginx 就能寫入，後端也能刪舊檔，不需要 sudo。
# 若資料夾已改用其他擁有者（例如照 deployment-docker.md 以 sudo 設成 UID 101），保留原設定不動。
prepare_data_dirs() {
  local gid="$1" dir="$DATA_DIR/logs/nginx"
  mkdir -p "$dir"
  if [ "$(stat -c %u "$dir")" = "$(id -u)" ]; then
    chgrp "$gid" "$dir"
    chmod 2770 "$dir"
  else
    echo "$dir 的擁有者不是目前帳號，保留現有權限。"
  fi
}

# 腳本固定在 backend/data 備份與還原；Compose 若掛載別的路徑，備份到的就不是真正的 DB。
require_default_data_dir() {
  local configured
  configured="$(read_value "$INSTALL_ROOT/.env" BACKEND_DATA_DIR)"
  case "${configured:-./backend/data}" in
    ./backend/data | backend/data | "$INSTALL_ROOT/backend/data") ;;
    *) fail ".env 的 BACKEND_DATA_DIR=$configured；install.sh、rollback.sh 只支援預設的 ./backend/data，請改回預設值。" ;;
  esac
}

start_stack() {
  if docker compose up --help 2>/dev/null | grep -q -- '--pull'; then
    dc up -d --no-build --pull never
  else
    dc up -d --no-build
  fi
}

wait_backend_healthy() {
  local waited=0 container status
  while [ "$waited" -lt "$HEALTH_TIMEOUT_SECONDS" ]; do
    container="$(dc ps -q backend)"
    if [ -n "$container" ]; then
      status="$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$container")"
      [ "$status" = "healthy" ] && return 0
    fi
    sleep 5
    waited=$((waited + 5))
  done
  echo "後端在 $HEALTH_TIMEOUT_SECONDS 秒內沒有變成 healthy。最近的容器輸出：" >&2
  dc logs --tail 40 backend >&2 || true
  echo "另見 $DATA_DIR/logs/<今天>/app.jsonl 的 app.startup_failed（step 欄位指出失敗的步驟）。" >&2
  return 1
}

# nginx 設定是掛載的檔案，內容變了容器不一定重建，所以檢查後明確重啟。
reload_nginx() {
  dc exec -T nginx nginx -t
  dc restart nginx
}
