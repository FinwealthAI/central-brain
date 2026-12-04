#!/usr/bin/env bash
# Tạo cấu trúc dữ liệu central-brain. Chạy lại được: KHÔNG ghi đè dữ liệu đã có.
#   persona/              bản gốc file nhân cách — CHỦ sửa ở đây (guard tự áp dụng vào workspace)
#   data/state/           OPENCLAW_STATE_DIR
#   data/workspace/       workspace của agent (MEMORY.md, memory/; skills/ luôn rỗng + chỉ đọc)
#   data/workspace.git/   lịch sử workspace — NẰM NGOÀI workspace để agent không sửa được cấu hình git
#   data/guard/           trạng thái guard + file bị cách ly
set -euo pipefail
umask 077
. "$(dirname "$0")/_env.sh"

[ -f "$ENV_FILE" ] || die "chưa có .env — cp .env.example .env && chmod 600 .env rồi điền"
chmod 600 "$ENV_FILE" "$ROOT/config/openclaw.json"
mkdir -p "$ROOT/data/state/home" "$ROOT/data/workspace/memory" "$ROOT/data/guard" "$ROOT/persona"
chmod 700 "$ROOT/data" "$ROOT/data/state" "$ROOT/data/state/home" "$ROOT/data/workspace" \
  "$ROOT/data/workspace/memory" "$ROOT/data/guard" "$ROOT/persona"

for f in "$ROOT"/templates/persona/*.md; do
  name="$(basename "$f")"
  if [ ! -e "$ROOT/persona/$name" ]; then
    cp -- "$f" "$ROOT/persona/$name"
    echo "  tạo persona/$name"
  fi
done
[ -e "$ROOT/data/workspace/MEMORY.md" ] || cp -- "$ROOT/templates/MEMORY.md" "$ROOT/data/workspace/MEMORY.md"

bin="$ROOT/briefing/.venv/bin/brain-briefing"
[ -x "$bin" ] || die "chưa cài briefing — chạy: make venv"
# guard: tạo lịch sử git, áp file nhân cách (400), khoá skills/ (500), cách ly file lạ
CENTRAL_BRAIN_DIR="$ROOT" "$bin" --env-file "$ENV_FILE" guard
echo "OK. Sửa persona/USER.md và persona/SOUL.md theo ý bạn (guard tự áp dụng)."
