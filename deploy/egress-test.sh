#!/usr/bin/env bash
# Thử giới hạn mạng ra THẬT (cần sudo): chạy curl trong một unit tạm tên central-brain-* (nhận cùng drop-in egress).
#   example.com      phải BỊ CHẶN
#   api.telegram.org phải BỊ CHẶN (đã bỏ Telegram hoàn toàn)
#   finwealth.vn     phải QUA ĐƯỢC
#   generativelanguage.googleapis.com phải BỊ CHẶN (chỉ trạm che tên central-brain-maskproxy được ra Gemini)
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
  echo "✗ api.telegram.org KHÔNG bị chặn (HTTP $code) — chạy lại sudo deploy/install-units.sh"
  fail=1
else
  echo "✓ api.telegram.org bị chặn (đã tắt Telegram)"
fi
if code="$(probe c https://finwealth.vn/)"; then
  echo "✓ finwealth.vn qua được (HTTP $code)"
else
  echo "✗ finwealth.vn bị chặn — chạy lại sudo deploy/install-units.sh"
  fail=1
fi
if code="$(probe d https://generativelanguage.googleapis.com/)"; then
  echo "✗ Gemini KHÔNG bị chặn với dịch vụ thường (HTTP $code) — gateway có thể bỏ qua trạm che tên; chạy lại sudo deploy/install-units.sh"
  fail=1
else
  echo "✓ Gemini bị chặn với dịch vụ thường (chỉ trạm che tên được ra)"
fi
exit "$fail"
