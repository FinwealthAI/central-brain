#!/usr/bin/env bash
# Tạo token cho dịch vụ phone, (tuỳ chọn) lưu địa chỉ iCal bí mật của Google Calendar. Chạy bằng tài khoản thường:
#   deploy/phone-setup.sh
# Chạy lại được: token đã có thì giữ nguyên.
set -euo pipefail
umask 077
. "$(dirname "$0")/_env.sh"
[ "$(id -u)" != 0 ] || die "chạy KHÔNG sudo"
[ -w "$ENV_FILE" ] || die "không ghi được $ENV_FILE"

add() { # add KEY VALUE
  [ -z "$(tail -c1 "$ENV_FILE")" ] || echo >>"$ENV_FILE"
  printf '%s=%s\n' "$1" "$2" >>"$ENV_FILE"
}
for key in PHONE_INGEST_TOKEN PHONE_MCP_TOKEN COMM_RADAR_REMIND_TOKEN; do
  if [ -z "$(env_get "$key")" ]; then add "$key" "$(openssl rand -hex 32)"; echo "✓ Đã tạo $key"; fi
done

if [ -z "$(env_get GOOGLE_CALENDAR_ICS_URLS)" ]; then
  echo
  echo "Google Calendar (Enter để bỏ qua). Trên máy tính: calendar.google.com → Cài đặt → chọn lịch →"
  echo "'Địa chỉ bí mật ở định dạng iCal' → sao chép. Dán vào đây (không hiện ra màn hình);"
  read -rsp "nhiều lịch thì cách nhau dấu phẩy: " url; echo
  if [ -n "$url" ]; then
    [[ "$url" =~ ^https://[^[:space:]\"\']+$ ]] || die "địa chỉ phải bắt đầu bằng https://, không có khoảng trắng"
    add GOOGLE_CALENDAR_ICS_URLS "$url"
    echo "✓ Đã lưu địa chỉ iCal"
  fi
fi
chmod 600 "$ENV_FILE"
mkdir -p "$ROOT/data/phone"

host="$(tailscale status --json 2>/dev/null | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' || echo "<máy>.<tailnet>.ts.net")"
cat <<MSG

Tiếp theo trên máy này:
  sudo deploy/install-units.sh --start
  sudo tailscale serve --bg --https=8720 http://127.0.0.1:8720

Điền vào Phím tắt trên iPhone (docs/phim-tat-iphone.md):
  URL:            https://$host:8720/ingest
  Authorization:  Bearer $(env_get PHONE_INGEST_TOKEN)

Lời nhắc iPhone khi nhận việc trên comm-radar: thêm vào comm-radar/.env rồi chạy lại comm-radar (make up):
  IPHONE_REMIND_URL=http://127.0.0.1:8720/remind
  IPHONE_REMIND_TOKEN=<giá trị COMM_RADAR_REMIND_TOKEN trong .env của central-brain>
MSG
