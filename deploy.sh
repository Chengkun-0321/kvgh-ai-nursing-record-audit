#!/usr/bin/env bash
# 第一次部署。之後換版或改設定用 update.sh。
#   連網主機：git clone 後在專案根目錄執行 ./deploy.sh
#   離線主機：執行 releases/kvgh-<版本>/deploy.sh
# 中途失敗可以直接重跑；已填好的設定不會被覆蓋。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -f "$SCRIPT_DIR/common.sh" ]; then
  . "$SCRIPT_DIR/common.sh"
else
  . "$SCRIPT_DIR/deploy/common.sh"
fi

ENV_FILE="$INSTALL_ROOT/.env"
BACKEND_ENV="$INSTALL_ROOT/backend/.env"

# DEPLOY_ALLOW_PIPE 供自動測試以管線輸入答案。
require_terminal() {
  [ -t 0 ] || [ -n "${DEPLOY_ALLOW_PIPE:-}" ] || fail "缺少設定 $1，請在終端機執行，或先填入設定檔。"
}

create_env_files() {
  local file
  for file in "$ENV_FILE" "$BACKEND_ENV"; do
    if [ ! -f "$file" ]; then
      cp "$file.example" "$file"
      chmod 600 "$file"
      echo "已建立 $file"
    fi
  done
}

ask_hospital_dir() {
  local answer
  is_readable_dir "$(hospital_path)" && return 0
  require_terminal HOSPITAL_DATA_HOST_DIR
  echo "找不到院方資料夾 $(hospital_path)。"
  while :; do
    read -r -p "資訊處上傳資料的資料夾（完整路徑）：" answer || fail "沒有輸入。"
    case "$answer" in
      /*) ;;
      *) echo "請輸入以 / 開頭的完整路徑。"; continue ;;
    esac
    if ! is_readable_dir "$answer"; then
      echo "$answer 不存在，或目前帳號無法讀取，請確認後重新輸入。"
      continue
    fi
    save_quoted "$ENV_FILE" HOSPITAL_DATA_HOST_DIR "$answer" && break
    echo "路徑不可包含單引號或反斜線，請重新輸入。"
  done
}

ask_login() {
  local username password confirm
  if [ -z "$(read_value "$BACKEND_ENV" DEMO_LOGIN_USERNAME)" ]; then
    require_terminal DEMO_LOGIN_USERNAME
    while :; do
      read -r -p "自訂網頁登入帳號：" username || fail "沒有輸入。"
      [ -n "$username" ] && save_quoted "$BACKEND_ENV" DEMO_LOGIN_USERNAME "$username" && break
      echo "不可空白，也不可包含單引號或反斜線，請重新輸入。"
    done
  fi
  if [ -z "$(read_value "$BACKEND_ENV" DEMO_LOGIN_PASSWORD)" ]; then
    require_terminal DEMO_LOGIN_PASSWORD
    while :; do
      read -r -s -p "自訂網頁登入密碼（畫面不會顯示）：" password || fail "沒有輸入。"
      echo
      read -r -s -p "再輸入一次密碼：" confirm || fail "沒有輸入。"
      echo
      if [ "$password" != "$confirm" ]; then
        echo "兩次輸入不同，請重新輸入。"
        continue
      fi
      [ -n "$password" ] && save_quoted "$BACKEND_ENV" DEMO_LOGIN_PASSWORD "$password" && break
      echo "不可空白，也不可包含單引號或反斜線，請重新輸入。"
    done
  fi
}

# 只含十六進位字元，放進連線字串不需跳脫。
ensure_db_password() {
  local password
  [ -z "$(read_value "$ENV_FILE" POSTGRES_PASSWORD)" ] || return 0
  if docker volume inspect "${PROJECT_NAME}_db-data" >/dev/null 2>&1; then
    fail "資料庫已存在，但 .env 沒有它的密碼（POSTGRES_PASSWORD）。請從原本的 .env 找回；重新產生的密碼連不上既有資料庫。"
  fi
  password="$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
  [ "${#password}" -eq 48 ] || fail "無法產生資料庫密碼。"
  set_value "$ENV_FILE" POSTGRES_PASSWORD "$password"
  echo "已產生資料庫密碼，存在 .env。"
}

backend_python() {
  docker run --rm --network none --env LLM_KEY_ENCRYPTION_KEY --entrypoint python "kvgh-backend:$BUILD_VERSION" -c "$1"
}

# 金鑰留空或格式錯誤時後端仍會啟動，但無法儲存模型 API key，登入憑證也可被偽造，所以在啟動前擋下。
ensure_encryption_key() {
  local key
  if [ -z "$(read_value "$BACKEND_ENV" LLM_KEY_ENCRYPTION_KEY)" ]; then
    key="$(backend_python 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())' | tr -d '\r\n')"
    [ -n "$key" ] || fail "無法產生加密金鑰。"
    set_value "$BACKEND_ENV" LLM_KEY_ENCRYPTION_KEY "$key"
    echo "已產生模型 API key 的加密金鑰，存在 backend/.env。"
  fi
  key="$(read_value "$BACKEND_ENV" LLM_KEY_ENCRYPTION_KEY)"
  LLM_KEY_ENCRYPTION_KEY="$key" backend_python \
    'import os; from cryptography.fernet import Fernet; Fernet(os.environ["LLM_KEY_ENCRYPTION_KEY"].encode())' >/dev/null 2>&1 \
    || fail "backend/.env 的 LLM_KEY_ENCRYPTION_KEY 格式不正確。全新安裝可把等號後面清空再重跑，由腳本重新產生。"
}

load_version
lock
current="$(read_value "$STATE_FILE" CURRENT)"
[ -z "$current" ] || fail "這台主機已經部署過（目前版本 $current）。換版或改設定請用 update.sh。"

step "檢查環境"
check_environment
# 舊的 Docker 部署使用 SQLite；直接換成 PostgreSQL 會看到空的系統，誤以為資料遺失。
[ ! -f "$DATA_DIR/app.db" ] \
  || fail "發現舊的 SQLite 資料庫 $DATA_DIR/app.db。新版改用 PostgreSQL，不會自動搬移舊資料；確定要從空的資料庫開始時，先把這個檔案移到別處再重跑。"

step "準備設定"
if [ "$MODE" = "offline" ]; then extract_config "$RELEASE_DIR"; fi
create_env_files
ask_hospital_dir
check_hospital_dir
case "$(hospital_path)" in
  "$INSTALL_ROOT"/*) echo "提醒：院方資料夾在安裝目錄內；正式環境建議放在外面，避免重裝時被一起刪除。" ;;
esac
ask_login
ensure_db_password
save_build_settings
prepare_data_dirs

prepare_images
ensure_encryption_key
extract_source
start_and_check
write_state "$BUILD_VERSION" "" ""

step "部署完成，版本 $BUILD_VERSION"
print_url
echo "接下來：登入網頁 →「設定 → LLM 模型」設定模型 → 手動稽核一項確認可用。"
echo "請另外保管 .env 與 backend/.env（含資料庫密碼與加密金鑰）。"
