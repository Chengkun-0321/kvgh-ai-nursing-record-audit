#!/usr/bin/env bash
# 退回上一版：還原更新前的備份並啟動上一版的映像。只支援離線版本資料夾。
# - 更新成功後發現問題：回到 PREVIOUS，還原那次更新前的備份。
# - 更新做到一半失敗：回到 CURRENT，還原這次更新前的備份。
# 退版前的資料庫會先備份到 backups/rolled-back-*/，不刪除；log 與院方資料夾完全不動。
# 可在任一版本資料夾執行（依 .deploy/state 判斷目標）。加 --yes 略過確認。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
[ -f "$SCRIPT_DIR/BUILD_INFO" ] || {
  echo "錯誤：退版只支援離線版本資料夾（releases/kvgh-<版本>/rollback.sh）。" >&2
  exit 1
}
. "$SCRIPT_DIR/common.sh"

db_psql() {
  dc exec -T db psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 -q "$@"
}

# 先還原到暫時的資料庫，成功後才在同一個交易內換名；備份檔有問題時，原本的資料庫不受影響。
restore_database() {
  local dump="$1"
  dc exec -T db dropdb -U "$DB_USER" --maintenance-db=postgres --if-exists --force "${DB_NAME}_restore"
  dc exec -T db dropdb -U "$DB_USER" --maintenance-db=postgres --if-exists --force "${DB_NAME}_old"
  dc exec -T db createdb -U "$DB_USER" --maintenance-db=postgres -T template0 "${DB_NAME}_restore"
  dc exec -T db pg_restore -U "$DB_USER" -d "${DB_NAME}_restore" --no-owner --exit-on-error < "$dump"
  db_psql --single-transaction \
    -c "ALTER DATABASE ${DB_NAME} RENAME TO ${DB_NAME}_old" \
    -c "ALTER DATABASE ${DB_NAME}_restore RENAME TO ${DB_NAME}"
  dc exec -T db dropdb -U "$DB_USER" --maintenance-db=postgres --force "${DB_NAME}_old"
}

load_version
[ -f "$STATE_FILE" ] || fail "找不到安裝紀錄 $STATE_FILE，沒有可退回的版本。"
lock

current="$(read_value "$STATE_FILE" CURRENT)"
previous="$(read_value "$STATE_FILE" PREVIOUS)"
backup="$(read_value "$STATE_FILE" BACKUP)"
pending="$(read_value "$STATE_FILE" PENDING)"
pending_backup="$(read_value "$STATE_FILE" PENDING_BACKUP)"

if [ -n "$pending" ]; then
  from="$pending"
  target="$current"
  restore="$pending_backup"
  new_state=("$current" "$previous" "$backup")
else
  [ -n "$previous" ] && [ -n "$backup" ] || fail "沒有上一版可退（第一次部署，或已經退過一次）。"
  from="$current"
  target="$previous"
  restore="$backup"
  new_state=("$previous" "" "")
fi

# 之後的映像、設定、版本號都以退版目標為準。
RELEASE_DIR="$INSTALL_ROOT/releases/kvgh-$target"
[ -d "$RELEASE_DIR" ] || fail "找不到 $RELEASE_DIR；退版需要上一版的版本資料夾。"
[ -f "$restore/db.dump" ] && [ -f "$restore/files.tar.gz" ] || fail "找不到完整的備份 $restore。"
load_build_info "$RELEASE_DIR"
step "檢查環境"
check_environment
check_hospital_dir

echo
echo "將從 $from 退回 $target，資料庫還原為 $restore。"
echo "更新之後產生的稽核結果不會出現在退版後的系統；退版前會先另存一份。"
if [ "${1:-}" != "--yes" ]; then
  read -r -p "確定要退版嗎？輸入 yes 繼續：" answer || answer=""
  [ "$answer" = "yes" ] || fail "已取消，沒有做任何變更。"
fi

prepare_images

EXIT_HINT="退版沒有完成，系統目前可能停止中。修正問題後重跑 rollback.sh；退版前的資料在 backups/rolled-back-*。"
step "停止系統並另存目前的資料"
ensure_db_running
dc stop nginx frontend backend
aside="$BACKUP_DIR/rolled-back-$from-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$aside/files"
dump_database "$aside/db.dump" || fail "無法備份目前的資料庫，沒有還原。"
echo "已存到 $aside"

step "還原更新前的資料"
restore_database "$restore/db.dump"
# logs/ 留在原地，log 才會連續。
find "$DATA_DIR" -mindepth 1 -maxdepth 1 ! -name logs -exec mv -- {} "$aside/files/" \;
tar -xzf "$restore/files.tar.gz" -C "$DATA_DIR"

step "套用 $target 的設定"
extract_config "$RELEASE_DIR"
save_build_settings
prepare_data_dirs
start_and_check

write_state "${new_state[@]}"
EXIT_HINT=""

step "已退回 $target"
print_url
echo "退版前的資料保留在 $aside。"
