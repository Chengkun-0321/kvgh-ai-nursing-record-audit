#!/usr/bin/env bash
# 退回上一版：還原更新前的 DB 備份並啟動上一版的映像。
# - 更新成功後發現問題：回到 PREVIOUS，DB 還原為那次更新前的備份。
# - 更新做到一半失敗：回到 CURRENT，DB 還原為這次更新前的備份。
# 退版前的 DB 等檔案會移到 backups/rolled-back-*/ 保留，不刪除；logs/ 完全不動，log 連續保留。
# 可在任一版本資料夾執行（依 <安裝目錄>/.deploy/state 判斷目標）。加 --yes 略過確認。
set -euo pipefail
# shellcheck source=common.sh
. "$(dirname "$0")/common.sh"

require_release_layout
[ -f "$STATE_FILE" ] || fail "找不到安裝紀錄 $STATE_FILE，沒有可退回的版本。"
lock
cd "$INSTALL_ROOT"
require_default_data_dir

current="$(read_value "$STATE_FILE" CURRENT)"
previous="$(read_value "$STATE_FILE" PREVIOUS)"
backup="$(read_value "$STATE_FILE" BACKUP)"
pending="$(read_value "$STATE_FILE" PENDING)"
pending_backup="$(read_value "$STATE_FILE" PENDING_BACKUP)"

if [ -n "$pending" ]; then
  from="$pending（未完成的更新）"
  target="$current"
  restore="$pending_backup"
  new_state=("$current" "$previous" "$backup")
else
  [ -n "$previous" ] && [ -n "$backup" ] || fail "安裝紀錄沒有上一版（可能是第一次安裝，或已經退過一次）。"
  from="$current"
  target="$previous"
  restore="$backup"
  new_state=("$previous" "" "")
fi

target_dir="$INSTALL_ROOT/releases/kvgh-$target"
[ -d "$target_dir" ] || fail "找不到 $target_dir；退版需要上一版的版本資料夾。"
[ -f "$restore" ] || fail "找不到 DB 備份 $restore。"
load_build_info "$target_dir"
verify_checksums "$target_dir"

echo "將從 $from 退回 $target。"
echo "DB 會還原為 $restore；目前的 DB 會移到 backups/ 保留。log 不受影響。"
if [ "${1:-}" != "--yes" ]; then
  read -r -p "確定要退版嗎？輸入 yes 繼續：" answer
  [ "$answer" = "yes" ] || fail "已取消，沒有做任何變更。"
fi

EXIT_HINT="退版沒有完成，系統目前可能停止中。修正問題後可重跑 rollback.sh（DB 已移出的部分在 backups/rolled-back-*）。"

step "停止系統"
if [ -f docker-compose.yml ]; then
  dc down
fi

step "還原 DB"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
aside="$BACKUP_DIR/rolled-back-${pending:-$current}-$(date +%Y%m%d-%H%M%S)"
mkdir -m 700 "$aside"
# 除了 logs/ 以外全部移開；logs/ 留在原地，log 才會連續。
find "$DATA_DIR" -mindepth 1 -maxdepth 1 ! -name logs -exec mv -t "$aside" -- {} +
tar -xzf "$restore" -C "$INSTALL_ROOT/backend"
echo "退版前的 DB 已移到 $aside"

step "載入 $target 的映像與設定"
load_images "$target_dir"
extract_config "$target_dir"
prepare_data_dirs "$BUILD_GID"

step "啟動"
dc config --quiet
start_stack
wait_backend_healthy
reload_nginx

running_version="$(dc exec -T backend printenv APP_VERSION | tr -d '\r')"
[ "$running_version" = "$target" ] || fail "後端回報的版本是 $running_version，預期 $target。"

write_state "${new_state[@]}"
EXIT_HINT=""

step "完成：已退回 $target"
dc ps
echo
echo "退版前的 DB 保留在 $aside；$from 執行期間的 log 仍在 backend/data/logs/，可帶出去分析。"
