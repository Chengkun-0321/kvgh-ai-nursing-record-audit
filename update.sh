#!/usr/bin/env bash
# 更新到新版本，或改了 .env 之後重新套用設定。第一次部署用 deploy.sh。
#   連網主機：git pull 後在專案根目錄執行 ./update.sh
#   離線主機：把新的版本資料夾放進 releases/，執行裡面的 update.sh
# 換版時先停後端、備份，再啟動新版；院方資料夾只檢查能否讀取，不會寫入或刪除。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -f "$SCRIPT_DIR/common.sh" ]; then
  . "$SCRIPT_DIR/common.sh"
else
  . "$SCRIPT_DIR/deploy/common.sh"
fi

# 停止後端並備份資料庫與 backend/data（不含 log）；完成後設定 pending_backup。
backup_before_update() {
  local dir partial
  dir="$BACKUP_DIR/before-$BUILD_VERSION-$(date +%Y%m%d-%H%M%S)"
  partial="$dir.partial"
  ensure_db_running
  EXIT_HINT="更新在備份階段中止，系統仍是 $current，但後端可能已停止。在 $INSTALL_ROOT 執行 docker compose start backend 可恢復服務；或修正問題後重跑 update.sh。"
  dc stop backend
  mkdir -p "$partial"
  if ! dump_database "$partial/db.dump" \
    || ! tar -czf "$partial/files.tar.gz" --exclude='./logs' -C "$DATA_DIR" .; then
    rm -rf -- "$partial"
    dc start backend || true
    fail "備份失敗（磁碟空間或權限？），沒有更新，已嘗試重新啟動原本的後端。"
  fi
  mv -- "$partial" "$dir"
  pending_backup="$dir"
}

load_version
lock
current="$(read_value "$STATE_FILE" CURRENT)"
previous="$(read_value "$STATE_FILE" PREVIOUS)"
backup="$(read_value "$STATE_FILE" BACKUP)"
pending="$(read_value "$STATE_FILE" PENDING)"
pending_backup="$(read_value "$STATE_FILE" PENDING_BACKUP)"
[ -n "$current" ] || fail "這台主機還沒有部署成功過，請先執行 deploy.sh。"

# 同版本只重新套用設定。-dirty 代表程式碼有未 commit 的改動，版本號相同內容也可能不同，一律當成換版。
is_update=1
case "$BUILD_VERSION" in
  *-dirty) ;;
  "$current") is_update="" ;;
esac
if [ -z "$is_update" ] && [ -n "$pending" ]; then
  fail "有一個沒完成的更新（$pending），資料庫可能已被新版升級，不能直接啟動 $current。離線主機請執行 rollback.sh；連網主機見 docs/deployment-docker.md「更新失敗時」。"
fi

step "檢查環境"
check_environment
check_hospital_dir
[ -n "$(read_value "$INSTALL_ROOT/.env" POSTGRES_PASSWORD)" ] || fail ".env 沒有資料庫密碼（POSTGRES_PASSWORD），請從備份找回。"
if [ "$MODE" = "offline" ] && [ -n "$is_update" ] && [ ! -d "$INSTALL_ROOT/releases/kvgh-$current" ]; then
  echo "警告：找不到目前版本的資料夾 releases/kvgh-$current，更新後將無法退版。" >&2
fi

prepare_images

if [ -n "$is_update" ]; then
  if [ -n "$pending_backup" ]; then
    # 上次更新沒完成，資料庫可能已被升級；不能再備份一次當成「更新前」。
    step "接續未完成的更新（$current → $BUILD_VERSION），沿用更新前備份"
    [ -f "$pending_backup/db.dump" ] || fail "找不到更新前備份 $pending_backup，無法安全繼續。"
    dc stop backend || true
  else
    step "停止後端並備份（$current → $BUILD_VERSION）"
    backup_before_update
  fi
  echo "更新前備份：$pending_backup"
  write_state "$current" "$previous" "$backup" "$BUILD_VERSION" "$pending_backup"
  # 從這裡開始系統可能處於新舊混合狀態。
  if [ "$MODE" = "offline" ]; then
    EXIT_HINT="更新沒有完成。可修正問題後重跑 update.sh，或執行 rollback.sh 回到 $current。"
  else
    EXIT_HINT="更新沒有完成。可修正問題後重跑 update.sh；更新前備份在 $pending_backup。"
  fi
fi

step "套用設定"
if [ "$MODE" = "offline" ]; then extract_config "$RELEASE_DIR"; fi
save_build_settings
report_missing_settings
prepare_data_dirs
extract_source
start_and_check

if [ -n "$is_update" ]; then
  write_state "$BUILD_VERSION" "$current" "$pending_backup"
  EXIT_HINT=""
  step "更新完成：$current → $BUILD_VERSION"
  print_url
  echo "請登入並手動稽核一項確認可用。更新前備份：$pending_backup"
  if [ "$MODE" = "offline" ]; then
    echo "有問題時執行 rollback.sh 回到 $current；上一版的資料夾與備份請先保留。"
  fi
else
  step "已重新套用設定，版本不變（$BUILD_VERSION）"
  print_url
fi
