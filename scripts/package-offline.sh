#!/usr/bin/env bash
# 在有網路、有 Docker 的機器上，產生可帶進院內離線 VM 的版本資料夾。
# 產物：dist/kvgh-<版本>/（映像、設定檔、程式碼、部署腳本、BUILD_INFO、SHA256SUMS）
# 使用方式見 docs/deployment-offline.md。
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

# 目標 VM 的平台與部署帳號；預設為全新 x86_64 VM 的第一個帳號。
TARGET_PLATFORM="${TARGET_PLATFORM:-linux/amd64}"
APP_UID="${APP_UID:-1000}"
APP_GID="${APP_GID:-1000}"
# 映像名稱前綴，須與 docker-compose.yml 的 image 相同。
PROJECT_NAME="kvgh"
# 打包進 config.tar.gz 的檔案：只含 Compose 執行時需要的設定與範本。
CONFIG_FILES=(docker-compose.yml deploy/nginx/default.conf .env.example backend/.env.example)
# 直接放在版本資料夾、於 VM 上執行的腳本。
DEPLOY_SCRIPTS=(deploy.sh update.sh deploy/rollback.sh deploy/common.sh)

fail() {
  echo "錯誤：$*" >&2
  exit 1
}

command -v docker >/dev/null || fail "找不到 docker 指令，請在有安裝 Docker 的機器上執行。"
command -v git >/dev/null || fail "找不到 git 指令。"
docker buildx version >/dev/null 2>&1 || fail "Docker 缺少 buildx，無法指定建置平台。"
[[ "$APP_UID" =~ ^[0-9]+$ && "$APP_GID" =~ ^[0-9]+$ ]] || fail "APP_UID、APP_GID 必須是數字。"

# 映像以工作目錄建置、設定檔以 HEAD 打包，兩者必須是同一份程式碼。
if [ -n "$(git status --porcelain)" ]; then
  git status --short >&2
  fail "工作目錄有未 commit 的改動，請先 commit 或還原，打包內容才會對應單一版本。"
fi

VERSION="$(git rev-parse --short HEAD)"
OUT_DIR="dist/${PROJECT_NAME}-${VERSION}"
[ -e "$OUT_DIR" ] && fail "$OUT_DIR 已存在；要重新打包請先刪除它。"

# 從 docker-compose.yml 讀取指定服務的 image，版本只在那裡維護。
service_image() {
  awk -v service="  $1:" '$0==service{found=1; next} found && $1=="image:"{print $2; exit}' docker-compose.yml
}
NGINX_IMAGE="$(service_image nginx)"
DB_IMAGE="$(service_image db)"
[ -n "$NGINX_IMAGE" ] && [ -n "$DB_IMAGE" ] || fail "無法從 docker-compose.yml 讀到 nginx 或 db 的 image。"

echo "== 版本 $VERSION，平台 $TARGET_PLATFORM，UID/GID $APP_UID/$APP_GID"

echo "== 建置後端映像"
docker buildx build --platform "$TARGET_PLATFORM" --load \
  --build-arg "APP_UID=$APP_UID" --build-arg "APP_GID=$APP_GID" --build-arg "APP_VERSION=$VERSION" \
  -t "${PROJECT_NAME}-backend:$VERSION" backend

echo "== 建置前端映像"
# 空字串代表瀏覽器與 nginx 同源呼叫 API（與 docker-compose.yml 相同）。
docker buildx build --platform "$TARGET_PLATFORM" --load \
  --build-arg "NEXT_PUBLIC_API_BASE_URL=" \
  -t "${PROJECT_NAME}-frontend:$VERSION" frontend

echo "== 下載 nginx 與 PostgreSQL 映像"
docker pull --platform "$TARGET_PLATFORM" "$NGINX_IMAGE"
docker pull --platform "$TARGET_PLATFORM" "$DB_IMAGE"

EXPECTED_ARCH="${TARGET_PLATFORM#linux/}"
for image in "${PROJECT_NAME}-backend:$VERSION" "${PROJECT_NAME}-frontend:$VERSION" "$NGINX_IMAGE" "$DB_IMAGE"; do
  arch="$(docker image inspect --format '{{.Architecture}}' "$image")"
  [ "$arch" = "$EXPECTED_ARCH" ] || fail "$image 的架構是 $arch，預期 $EXPECTED_ARCH。"
done

mkdir -p "$OUT_DIR"
# 失敗時移除不完整的版本資料夾，避免被誤帶進醫院。
trap 'echo "打包失敗，移除 $OUT_DIR" >&2; rm -rf -- "$OUT_DIR"' ERR

echo "== 匯出映像（約數分鐘）"
docker save \
  "${PROJECT_NAME}-backend:$VERSION" "${PROJECT_NAME}-frontend:$VERSION" \
  "$NGINX_IMAGE" "$DB_IMAGE" | gzip > "$OUT_DIR/images.tar.gz"

echo "== 打包設定檔、程式碼與部署腳本"
git archive --format=tar HEAD "${CONFIG_FILES[@]}" | gzip > "$OUT_DIR/config.tar.gz"
# 程式碼供查看，不含院方資料（data/）與 git 歷史。
git archive --format=tar HEAD . ':!data' | gzip > "$OUT_DIR/source.tar.gz"
for script in "${DEPLOY_SCRIPTS[@]}"; do
  git show "HEAD:$script" > "$OUT_DIR/$(basename "$script")"
done
chmod 755 "$OUT_DIR/deploy.sh" "$OUT_DIR/update.sh" "$OUT_DIR/rollback.sh"
chmod 644 "$OUT_DIR/common.sh"

cat > "$OUT_DIR/BUILD_INFO" <<EOF
VERSION=$VERSION
PLATFORM=$TARGET_PLATFORM
APP_UID=$APP_UID
APP_GID=$APP_GID
NGINX_IMAGE=$NGINX_IMAGE
DB_IMAGE=$DB_IMAGE
BUILT_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

(
  cd "$OUT_DIR"
  files=(images.tar.gz config.tar.gz source.tar.gz BUILD_INFO deploy.sh update.sh rollback.sh common.sh)
  if command -v sha256sum >/dev/null; then
    sha256sum "${files[@]}" > SHA256SUMS
  else
    shasum -a 256 "${files[@]}" > SHA256SUMS
  fi
)
trap - ERR

echo
ls -lh "$OUT_DIR"
echo
echo "完成：$OUT_DIR"
echo "把整個資料夾複製到 VM 的 ~/kvgh-ai-nursing-record-audit/releases/ 底下，第一次部署執行裡面的 deploy.sh，更新執行 update.sh。"
