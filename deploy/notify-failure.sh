#!/usr/bin/env bash
# Gọi bởi central-brain-notify@<unit>.service khi unit lỗi (OnFailure=). Chỉ gửi tên unit + giờ, không gửi log.
set -euo pipefail
. "$(dirname "$0")/_env.sh"
unit="${1:?thiếu tên unit}"
[[ "$unit" =~ ^central-brain-[A-Za-z0-9@._-]+$ ]] || die "tên unit lạ: $unit"
notify "⚠️ central-brain: $unit LỖI lúc $(date '+%F %T'). Xem: journalctl -u $unit -n 50"
