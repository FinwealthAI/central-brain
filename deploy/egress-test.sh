#!/usr/bin/env bash
# Thử giới hạn mạng ra THẬT (cần sudo): chạy curl trong một unit tạm tên central-brain-* (nhận cùng drop-in egress).
#   example.com     phải BỊ CHẶN
#   api.telegram.org phải QUA ĐƯỢC
set -uo pipefail
user="$(id -un)"
probe() {
  sudo systemd-run --quiet --wait --pipe --collect --unit="central-brain-egresstest-$1" -p User="$user" \
    curl -sS -o /dev/null -m 8 -w '%{http_code}' "$2" 2>/dev/null
}
fail=0
if code="$(probe a https://example.com/)"; then
  echo "✗ example.com KHÔNG bị chặn (HTTP $code) — drop-in egress chưa áp?"
  fail=1
else
  echo "✓ example.com bị chặn"
fi
if code="$(probe b https://api.telegram.org/)"; then
  echo "✓ api.telegram.org qua được (HTTP $code)"
else
  echo "✗ api.telegram.org bị chặn — Brain Bot sẽ không chạy; chạy lại sudo deploy/install-units.sh"
  fail=1
fi
exit "$fail"
