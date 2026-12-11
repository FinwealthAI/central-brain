#!/usr/bin/env bash
# Gọi bởi central-brain-notify@<unit>.service khi unit lỗi (OnFailure=). Chỉ gửi tên unit + giờ, không gửi log.
set -euo pipefail
. "$(dirname "$0")/_env.sh"
unit="${1:?thiếu tên unit}"
[[ "$unit" =~ ^central-brain-[A-Za-z0-9@._-]+$ ]] || die "tên unit lạ: $unit"
# unit lỗi liên tục (vd nhắc chủ động 5 phút/lần): báo tối đa 1 lần/giờ cho mỗi unit
stamp="${STATE_DIRECTORY:-}/$unit"
if [ -n "${STATE_DIRECTORY:-}" ] && [ -n "$(find "$stamp" -mmin -60 2>/dev/null)" ]; then
  echo "đã báo $unit trong 60 phút qua — bỏ qua" >&2
  exit 0
fi
notify "⚠️ central-brain: $unit LỖI lúc $(date '+%F %T'). Xem: journalctl -u $unit -n 50"
if [ -n "${STATE_DIRECTORY:-}" ]; then touch "$stamp"; fi
