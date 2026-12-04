#!/usr/bin/env bash
# Cài OpenClaw TỪ MÃ NGUỒN, ghim đúng tag + commit đã kiểm. Không dùng installer `curl | bash`, không `npm -g`.
#   deploy/install-openclaw.sh            → vendor/openclaw (hoặc BRAIN_OPENCLAW_DIR trong .env)
# Nâng cấp: đọc changelog + advisory, đổi BRAIN_OPENCLAW_TAG/BRAIN_OPENCLAW_COMMIT trong .env, chạy lại, rồi `make hardening`.
set -euo pipefail
umask 022
. "$(dirname "$0")/_env.sh"

if [ -r "$ENV_FILE" ]; then
  TAG="$(env_get BRAIN_OPENCLAW_TAG v2026.12.1)"
  COMMIT="$(env_get BRAIN_OPENCLAW_COMMIT 6a27c358fd6ccffdaa274b0760eb99085835b588)"
  DEST="$(env_get BRAIN_OPENCLAW_DIR "$ROOT/vendor/openclaw")"
else
  TAG=v2026.12.1 COMMIT=6a27c358fd6ccffdaa274b0760eb99085835b588 DEST="$ROOT/vendor/openclaw"
fi
REPO=https://github.com/openclaw/openclaw.git

# Node 24.22.1+ (nhánh 24) hoặc 26.12.1+: bản thấp hơn tin chứng chỉ của khoá eMudhra bị lộ (10/2026)
command -v node >/dev/null || die "chưa có node — cài Node 24.22.1+ hoặc 26.12.1+"
ver="$(node -p 'process.versions.node')"
python3 -I -c '
import sys
v = tuple(int(x) for x in sys.argv[1].split("."))
sys.exit(0 if (v[0] == 24 and v >= (24, 22, 1)) or v >= (26, 12, 1) else 1)' "$ver" ||
  die "Node $ver không đạt: cần 24.22.1+ (nhánh 24) hoặc 26.12.1+"
command -v git >/dev/null || die "chưa có git"
command -v corepack >/dev/null || die "chưa có corepack (đi kèm Node)"

# chỉ trong lúc build: không gửi thống kê
export DO_NOT_TRACK=1 CLAWHUB_DISABLE_TELEMETRY=1 OPENCLAW_NO_AUTO_UPDATE=1 COREPACK_ENABLE_DOWNLOAD_PROMPT=0

echo "[1/3] Lấy mã nguồn $TAG → $DEST"
if [ -d "$DEST/.git" ]; then
  git -C "$DEST" fetch -q --depth 1 origin "refs/tags/$TAG:refs/tags/$TAG"
  git -C "$DEST" checkout -q --detach "refs/tags/$TAG"
else
  mkdir -p "$(dirname "$DEST")"
  git clone -q --depth 1 --branch "$TAG" "$REPO" "$DEST"
fi
head="$(git -C "$DEST" rev-parse HEAD)"
[ "$head" = "$COMMIT" ] || die "commit $head ≠ $COMMIT đã ghim cho $TAG — tag bị đổi? Dừng, kiểm tra trước khi cài."
[ -z "$(git -C "$DEST" status --porcelain --untracked-files=no)" ] || die "$DEST có sửa đổi cục bộ — xoá thư mục rồi chạy lại"

echo "[2/3] Cài phụ thuộc + build (pnpm qua corepack, đúng lockfile)"
cd "$DEST"
corepack pnpm install --frozen-lockfile
corepack pnpm build

echo "[3/3] Kiểm tra"
node openclaw.mjs --version
echo "Xong. Trong .env: BRAIN_OPENCLAW_DIR=$DEST — rồi: make validate && sudo deploy/install-units.sh"
