#!/usr/bin/env bash
# 選用診斷摘要；不讀取 DB 檔、不封存環境設定或憑證。
set -euo pipefail
umask 077

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
COLLECT_TIMEOUT_SECONDS="${COLLECT_TIMEOUT_SECONDS:-30}"
PACK_TIMEOUT_SECONDS=60
cd "$ROOT_DIR"

if ! [[ "$COLLECT_TIMEOUT_SECONDS" =~ ^[1-9][0-9]*$ ]]; then
  echo "診斷逾時秒數必須為正整數。" >&2
  exit 2
fi
command -v docker >/dev/null || { echo "找不到 Docker，無法收集診斷摘要。" >&2; exit 1; }
STAGING_DIR="$(mktemp -d "${TMPDIR:-/tmp}/kvgh-diagnostics.XXXXXXXX")"
trap 'rm -rf -- "$STAGING_DIR"' EXIT
MISSING_FILE="$STAGING_DIR/MISSING.txt"
: > "$MISSING_FILE"

# 由 PID（正整數）列出本次命令的後代與自身，供逾時時完整停止。
command_tree() {
  local parent_pid="$1" child_pid
  while IFS= read -r child_pid; do
    [ -n "$child_pid" ] && command_tree "$child_pid"
  done < <(ps -eo pid=,ppid= | awk -v parent="$parent_pid" '$2 == parent {print $1}')
  printf '%s\n' "$parent_pid"
}

# 第一個參數為正整數秒數，其餘為命令；回傳命令退出碼或逾時失敗碼。
run_bounded() {
  local seconds="$1"
  shift
  if command -v timeout >/dev/null 2>&1; then
    timeout -k 2 "$seconds" "$@"
    return
  fi
  # 主機不需 Python 或 GNU timeout；監看程序只終止本次啟動的命令。
  rm -f -- "$STAGING_DIR/timed-out"
  "$@" &
  local command_pid=$! watchdog_pid result=0
  (
    # 停止監看時同時回收 sleep，避免遺留背景程序持有輸出管線。
    trap 'kill "$sleep_pid" 2>/dev/null || true; exit 0' TERM
    sleep "$seconds" &
    sleep_pid=$!
    wait "$sleep_pid" || exit 0
    : > "$STAGING_DIR/timed-out"
    command_pids="$(command_tree "$command_pid")"
    # PID 清單來自 ps；刻意分詞，涵蓋 Compose 設定管線的子程序。
    # shellcheck disable=SC2086
    kill -TERM $command_pids 2>/dev/null || true
    sleep 2
    # shellcheck disable=SC2086
    kill -KILL $command_pids 2>/dev/null || true
  ) &
  watchdog_pid=$!
  wait "$command_pid" || result=$?
  if [ ! -e "$STAGING_DIR/timed-out" ]; then
    kill "$watchdog_pid" 2>/dev/null || true
  fi
  wait "$watchdog_pid" 2>/dev/null || true
  return "$result"
}

# 接受項目名稱與安全原因，附加至缺漏清單，不輸出原始錯誤。
record_missing() {
  printf '%s：%s\n' "$1" "$2" >> "$MISSING_FILE"
}

# 接受輸出檔名及命令；單項失敗只記缺漏，讓後續收集繼續。
collect() {
  local filename="$1" result=0
  shift
  # stderr 可能含連線機密；只記退出碼，失敗項目不保留部分內容。
  run_bounded "$COLLECT_TIMEOUT_SECONDS" "$@" > "$STAGING_DIR/$filename" 2>/dev/null || result=$?
  if [ "$result" -ne 0 ]; then
    rm -f -- "$STAGING_DIR/$filename"
    record_missing "$filename" "收集失敗或逾時（退出碼 ${result}）"
  fi
}

collect compose-ps.txt docker compose ps --all
collect container-ids.txt docker compose ps --all --quiet
INSPECT_FORMAT='{"image":{{json .Image}},"created":{{json .Created}},"status":{{json .State.Status}},"restarts":{{.RestartCount}},"health":{{if .State.Health}}{"status":{{json .State.Health.Status}},"failing_streak":{{.State.Health.FailingStreak}},"checks":[{{range $i, $check := .State.Health.Log}}{{if $i}},{{end}}{"start":{{json $check.Start}},"end":{{json $check.End}},"exit_code":{{$check.ExitCode}}}{{end}}]}{{else}}null{{end}}}'
if [ -s "$STAGING_DIR/container-ids.txt" ]; then
  while IFS= read -r container_id; do
    if [[ "$container_id" =~ ^[a-f0-9]{12,64}$ ]]; then
      collect "inspect-$container_id.json" docker inspect --format "$INSPECT_FORMAT" "$container_id"
    else
      record_missing inspect "容器 ID 格式不符"
    fi
  done < "$STAGING_DIR/container-ids.txt"
else
  record_missing inspect "未取得任何容器 ID"
fi

collect backend-running.txt docker compose ps --status running --quiet backend
if [ -s "$STAGING_DIR/backend-running.txt" ]; then
  collect db-summary.json docker compose exec -T backend python -m app.diagnostics
else
  collect db-summary.json docker compose run --rm -T --no-deps --entrypoint python backend -m app.diagnostics
fi

# Compose 負責 .env 插值及相對路徑解析；完整設定僅經管線，不落地、不印出。
read_data_dir() {
  docker compose config --format json --no-env-resolution |
    docker compose run --rm -T --no-deps --entrypoint python backend -c '
import json, sys
config = json.load(sys.stdin)
mounts = config["services"]["backend"]["volumes"]
print(next(mount["source"] for mount in mounts if mount["target"] == "/app/data"))
'
}
# 函式要在目前 shell 執行，讓管線的兩端都受逾時保護。
export -f read_data_dir
collect backend-data-dir.txt bash -o pipefail -c read_data_dir
if [ -s "$STAGING_DIR/backend-data-dir.txt" ]; then
  IFS= read -r backend_data_dir < "$STAGING_DIR/backend-data-dir.txt"
  collect disk-free.txt df -h "$backend_data_dir"
  collect disk-usage.txt du -sh "$backend_data_dir"
else
  record_missing disk-free.txt "無法取得 Compose 的 BACKEND_DATA_DIR"
  record_missing disk-usage.txt "無法取得 Compose 的 BACKEND_DATA_DIR"
fi

ARCHIVE="$ROOT_DIR/diagnostics-$(TZ=CST-8 date +%Y%m%d-%H%M).zip"
# 不覆蓋同分鐘既有診斷包；暫存包維持 0600，成功後才發布。
PACK_CODE='
from pathlib import Path
import sys, zipfile
with zipfile.ZipFile(sys.stdout.buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
    for path in sorted(Path("/diagnostics").iterdir()):
        if path.suffix in {".txt", ".json"} and path.is_file() and not path.is_symlink():
            archive.write(path, path.name)
'
if ! run_bounded "$PACK_TIMEOUT_SECONDS" docker compose run --rm -T --no-deps \
    --user "$(id -u):$(id -g)" --volume "$STAGING_DIR:/diagnostics:ro" \
    --entrypoint python backend -c "$PACK_CODE" > "$STAGING_DIR/archive.zip.part" 2>/dev/null; then
  echo "診斷打包失敗或逾時；請確認後端映像及 Docker 可用。" >&2
  exit 1
fi
if ! ln "$STAGING_DIR/archive.zip.part" "$ARCHIVE" 2>/dev/null; then
  # /tmp 與專案可能不同檔案系統；noclobber 仍保護既有檔案。
  if ! (set -C; cat "$STAGING_DIR/archive.zip.part" > "$ARCHIVE") 2>/dev/null; then
    echo "無法建立診斷包，請確認權限且同分鐘沒有既有檔案。" >&2
    exit 1
  fi
fi
printf '診斷摘要已建立：%s（權限 0600）。\n' "$ARCHIVE"
if [ -s "$MISSING_FILE" ]; then
  echo "部分項目未收集成功，請查看包內 MISSING.txt。"
fi
