#!/usr/bin/env bash
# 在院內離線 VM 上安裝或更新系統：執行版本資料夾裡的這支腳本即可。
#   第一次安裝：<安裝目錄>/.deploy/state 不存在時
#   更新：已有安裝紀錄時；會先停後端、備份 DB（不含 log），再換成本版本
# 全程不建置、不連網。說明見 docs/deployment-offline.md。
set -euo pipefail
# shellcheck source=common.sh
. "$(dirname "$0")/common.sh"

MIN_FREE_GB="${MIN_FREE_GB:-5}"

require_release_layout
load_build_info "$RELEASE_DIR"
lock
cd "$INSTALL_ROOT"

echo "安裝目錄：$INSTALL_ROOT"
echo "安裝版本：$BUILD_VERSION"

# ---------- 1. 檢查環境 ----------
step "檢查環境"
case "$(uname -m)" in
  x86_64) vm_platform="linux/amd64" ;;
  aarch64 | arm64) vm_platform="linux/arm64" ;;
  *) vm_platform="unknown/$(uname -m)" ;;
esac
[ "$vm_platform" = "$BUILD_PLATFORM" ] \
  || fail "VM 是 $vm_platform，映像是 $BUILD_PLATFORM，架構不符；請用 TARGET_PLATFORM=$vm_platform 重新打包。"
[ "$(id -u)" = "$BUILD_UID" ] && [ "$(id -g)" = "$BUILD_GID" ] \
  || fail "目前帳號 UID/GID 是 $(id -u)/$(id -g)，映像是 $BUILD_UID/$BUILD_GID；後端會寫不進 DB 與 log。請用 APP_UID=$(id -u) APP_GID=$(id -g) 重新打包。"
command -v docker >/dev/null || fail "找不到 docker 指令；VM 需先安裝 Docker。"
docker info >/dev/null 2>&1 || fail "無法使用 Docker：Docker 沒有啟動，或目前帳號沒有權限（需加入 docker 群組）。"
docker compose version >/dev/null 2>&1 || fail "找不到 Docker Compose 外掛（docker compose）。"
free_gb="$(df -Pk "$INSTALL_ROOT" | awk 'NR==2{print int($4/1024/1024)}')"
[ "$free_gb" -ge "$MIN_FREE_GB" ] \
  || fail "安裝目錄所在磁碟只剩 ${free_gb} GB，至少需要 ${MIN_FREE_GB} GB（映像、DB、30 天 log）。"
verify_checksums "$RELEASE_DIR"
echo "架構 $vm_platform、UID/GID $(id -u)/$(id -g)、剩餘空間 ${free_gb} GB、校驗碼正確。"

require_default_data_dir

current="$(read_value "$STATE_FILE" CURRENT)"
if [ -z "$current" ]; then
  mode="install"
elif [ "$current" = "$BUILD_VERSION" ]; then
  mode="reapply"
  [ -z "$(read_value "$STATE_FILE" PENDING)" ] \
    || fail "有一個沒完成的更新（$(read_value "$STATE_FILE" PENDING)），DB 可能已被新版升級；要回到 $current 請執行 rollback.sh。"
else
  mode="update"
fi

# ---------- 2. 更新：停後端並備份 DB ----------
backup_file="$(read_value "$STATE_FILE" BACKUP)"
previous="$(read_value "$STATE_FILE" PREVIOUS)"
pending_backup="$(read_value "$STATE_FILE" PENDING_BACKUP)"
if [ "$mode" = "update" ]; then
  [ -d "$INSTALL_ROOT/releases/kvgh-$current" ] \
    || echo "警告：找不到目前版本的資料夾 releases/kvgh-$current，更新後將無法退版。" >&2
  if [ -n "$pending_backup" ]; then
    # 上次更新沒完成，DB 可能已被升級；不能再備份一次當成「更新前」。
    step "接續未完成的更新（$current → $BUILD_VERSION），沿用更新前備份"
    [ -f "$pending_backup" ] || fail "找不到更新前備份 $pending_backup，無法安全繼續。"
    EXIT_HINT="更新沒有完成，系統目前沒有完整運作。可修正問題後重跑本腳本，或執行 rollback.sh 回到 $current。"
    dc stop backend || true
  else
    step "停止後端並備份 DB（$current → $BUILD_VERSION）"
    dc stop backend
    EXIT_HINT="更新在備份階段中止，系統仍是 $current，但後端已停止。修正問題後重跑本腳本；或在 $INSTALL_ROOT 執行 docker compose start backend 恢復原本的服務。"
    mkdir -p "$BACKUP_DIR"
    chmod 700 "$BACKUP_DIR"
    pending_backup="$BACKUP_DIR/data-before-$BUILD_VERSION-$(date +%Y%m%d-%H%M%S).tgz"
    # log 不備份：更新與退版都不動 logs/，log 會一直連續保留。
    if ! (umask 077 && tar -czf "$pending_backup" -C "$INSTALL_ROOT/backend" --exclude='data/logs' data); then
      rm -f -- "$pending_backup"
      dc start backend || true
      fail "備份失敗（磁碟空間或權限？），已嘗試重新啟動原本的後端，系統維持在 $current。"
    fi
  fi
  echo "更新前備份：$pending_backup"
  write_state "$current" "$previous" "$backup_file" "$BUILD_VERSION" "$pending_backup"
fi

# 從這裡開始系統可能處於新舊混合狀態，中斷時提示處理方式。
if [ "$mode" = "update" ]; then
  EXIT_HINT="更新沒有完成，系統目前沒有完整運作。可修正問題後重跑本腳本，或執行 rollback.sh 回到 $current。"
fi

# ---------- 3. 載入映像、放設定檔 ----------
step "載入映像（第一次約需數分鐘）"
load_images "$RELEASE_DIR"
step "放置設定檔"
extract_config "$RELEASE_DIR"

# ---------- 4. 設定檔 ----------
step "檢查 .env"
for env_file in .env backend/.env; do
  if [ ! -f "$env_file" ]; then
    (umask 077 && cp "$env_file.example" "$env_file")
    echo "已建立 $env_file"
  fi
done
# 映像名稱是 <專案>-<服務>，專案名稱必須與打包時相同，Compose 才找得到映像。
set_value .env COMPOSE_PROJECT_NAME "$BUILD_PROJECT"
set_value .env APP_UID "$BUILD_UID"
set_value .env APP_GID "$BUILD_GID"
require_default_data_dir

if [ -z "$(read_value backend/.env LLM_KEY_ENCRYPTION_KEY)" ]; then
  key="$(docker run --rm --network none --entrypoint python "$BUILD_PROJECT-backend:$BUILD_VERSION" \
    -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
  set_value backend/.env LLM_KEY_ENCRYPTION_KEY "$key"
  echo "已產生 LLM_KEY_ENCRYPTION_KEY（存在 backend/.env；遺失後已儲存的模型 API key 無法解密，請另外備份）"
fi

# 新版本可能新增設定項目；列出來請人確認，不自動判斷是否必填。
# sort 與 comm 固定用 C 語系：Ubuntu 26.04 的 uutils 在 UTF-8 語系下兩者排序規則不一致，comm 會中止。
for env_file in .env backend/.env; do
  missing="$(LC_ALL=C comm -23 \
    <(grep -oE '^[A-Z_][A-Z0-9_]*' "$env_file.example" | LC_ALL=C sort -u) \
    <(grep -oE '^[A-Z_][A-Z0-9_]*' "$env_file" | LC_ALL=C sort -u))"
  if [ -n "$missing" ]; then
    echo "提醒：$env_file.example 有、$env_file 沒有的設定（未設定時使用程式預設值）："
    printf '  %s\n' $missing
  fi
done

todo=()
[ -n "$(read_value backend/.env DEMO_LOGIN_USERNAME)" ] || todo+=("backend/.env：填 DEMO_LOGIN_USERNAME（網頁登入帳號）")
[ -n "$(read_value backend/.env DEMO_LOGIN_PASSWORD)" ] || todo+=("backend/.env：填 DEMO_LOGIN_PASSWORD（網頁登入密碼）")
hospital_dir="$(read_value .env HOSPITAL_DATA_HOST_DIR)"
hospital_dir="${hospital_dir:-./data}"
case "$hospital_dir" in
  /*) hospital_path="$hospital_dir" ;;
  *) hospital_path="$INSTALL_ROOT/${hospital_dir#./}" ;;
esac
[ -d "$hospital_path" ] || todo+=(".env：HOSPITAL_DATA_HOST_DIR=$hospital_dir 不存在；把院方資料放到 $hospital_path，或改成實際路徑")
if [ "${#todo[@]}" -gt 0 ]; then
  echo
  echo "還差以下設定，填好後重新執行本腳本："
  printf '  - %s\n' "${todo[@]}"
  exit 2
fi
[ -n "$(ls -A "$hospital_path")" ] || echo "提醒：院方資料目錄 $hospital_path 是空的，首頁不會有病患。"

# ---------- 5. 資料夾 ----------
step "準備資料夾"
prepare_data_dirs "$BUILD_GID"

# ---------- 6. 啟動 ----------
step "啟動"
dc config --quiet
start_stack
wait_backend_healthy
reload_nginx

running_version="$(dc exec -T backend printenv APP_VERSION | tr -d '\r')"
[ "$running_version" = "$BUILD_VERSION" ] \
  || fail "後端回報的版本是 $running_version，預期 $BUILD_VERSION。"

if [ "$mode" = "update" ]; then
  write_state "$BUILD_VERSION" "$current" "$pending_backup"
  previous="$current"
else
  write_state "$BUILD_VERSION" "$previous" "$backup_file"
fi
EXIT_HINT=""

port="$(read_value .env FRONTEND_PORT)"
step "完成：目前版本 $BUILD_VERSION"
dc ps
echo
echo "網址：http://<VM 位址>:${port:-3000}"
case "$mode" in
  install)
    echo "接下來：登入網頁 →「設定 → LLM 模型」新增院內模型並設為使用中 → 手動稽核一項（R01～R04 或 R06）確認可用。"
    ;;
  update)
    echo "已從 $previous 更新。請登入並手動稽核一項確認可用；有問題執行 rollback.sh 回到 $previous。"
    echo "確認穩定後，可刪除更早版本的資料夾、backups/ 裡較舊的備份與舊映像（docker image rm kvgh-backend:<版本> kvgh-frontend:<版本>）；上一版 $previous 留著供退版。"
    ;;
  reapply)
    echo "版本未變，已重新套用設定並重啟。"
    ;;
esac
