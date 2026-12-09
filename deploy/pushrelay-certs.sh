#!/usr/bin/env bash
# Chuẩn bị trạm chuyển tiếp thông báo iPhone (gọi từ install-units.sh, cần root). Chạy lại được.
#   - CA riêng CHỈ hợp lệ cho ios-push-relay.openclaw.ai (nameConstraints critical); khoá CA bị xoá ngay sau khi ký
#     → không ai (kể cả tiến trình bị chiếm) ký thêm được chứng chỉ cho tên khác mà Gateway tin.
#   - /etc/hosts riêng cho unit gateway: bản sao /etc/hosts + dòng trỏ tên relay về 127.0.0.2.
#   - chép deploy/pushrelay.py vào /usr/local/lib/central-brain (root sở hữu, tài khoản tạm của trạm đọc được).
# Cấp lại chứng chỉ khi còn < 30 ngày (hoặc --renew).
set -euo pipefail
umask 022
HOST=ios-push-relay.openclaw.ai
ADDR=127.0.0.2
root="$(cd "$(dirname "$0")/.." && pwd)"
dir=/etc/central-brain/pushrelay
[ "$(id -u)" = 0 ] || { echo "chạy bằng sudo" >&2; exit 1; }

renew=0
[ "${1:-}" = --renew ] && renew=1
mkdir -p /etc/central-brain "$dir" /usr/local/lib/central-brain
chmod 755 /etc/central-brain "$dir" /usr/local/lib/central-brain
install -m 644 -o root -g root "$root/deploy/pushrelay.py" /usr/local/lib/central-brain/pushrelay.py

changed=0
if [ "$renew" = 1 ] || [ ! -s "$dir/ca.crt" ] || [ ! -s "$dir/leaf.crt" ] || [ ! -s "$dir/leaf.key" ] ||
   ! openssl verify -CAfile "$dir/ca.crt" "$dir/leaf.crt" >/dev/null 2>&1 ||
   ! openssl x509 -checkend $((30 * 86400)) -noout -in "$dir/leaf.crt" >/dev/null 2>&1; then
  changed=1
  work="$(mktemp -d)"
  trap 'rm -rf "$work"' EXIT
  openssl ecparam -name prime256v1 -genkey -noout -out "$work/ca.key"
  openssl req -x509 -new -key "$work/ca.key" -days 825 -subj "/CN=central-brain push relay CA" -out "$work/ca.crt" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:0" -addext "keyUsage=critical,keyCertSign" \
    -addext "nameConstraints=critical,permitted;DNS:$HOST"
  openssl ecparam -name prime256v1 -genkey -noout -out "$work/leaf.key"
  openssl req -new -key "$work/leaf.key" -subj "/CN=$HOST" -out "$work/leaf.csr"
  printf 'subjectAltName=DNS:%s\nextendedKeyUsage=serverAuth\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n' \
    "$HOST" >"$work/ext"
  openssl x509 -req -in "$work/leaf.csr" -CA "$work/ca.crt" -CAkey "$work/ca.key" -set_serial "0x$(openssl rand -hex 16)" \
    -days 800 -extfile "$work/ext" -out "$work/leaf.crt" 2>/dev/null
  shred -u "$work/ca.key" 2>/dev/null || rm -f "$work/ca.key"
  openssl verify -CAfile "$work/ca.crt" "$work/leaf.crt" >/dev/null
  install -m 644 -o root -g root "$work/ca.crt" "$dir/ca.crt"
  install -m 644 -o root -g root "$work/leaf.crt" "$dir/leaf.crt"
  install -m 600 -o root -g root "$work/leaf.key" "$dir/leaf.key"
  echo "✓ Đã cấp chứng chỉ trạm chuyển tiếp (CA chỉ cho $HOST, khoá CA đã xoá)"
fi

# /etc/hosts riêng của Gateway: dựng lại mỗi lần cài để theo kịp /etc/hosts của máy
{
  grep -v -E "(^|[[:space:]])${HOST//./\\.}([[:space:]]|$)" /etc/hosts || true
  echo "# central-brain: thông báo iPhone đi qua trạm chuyển tiếp cục bộ (deploy/pushrelay.py)"
  echo "$ADDR $HOST"
} >/etc/central-brain/gateway-hosts.new
chmod 644 /etc/central-brain/gateway-hosts.new
if cmp -s /etc/central-brain/gateway-hosts.new /etc/central-brain/gateway-hosts; then
  rm -f /etc/central-brain/gateway-hosts.new
else
  mv /etc/central-brain/gateway-hosts.new /etc/central-brain/gateway-hosts
  changed=1
fi

# CA/chứng chỉ/hosts mới: Gateway chỉ đọc CA + /etc/hosts lúc khởi động, trạm chỉ nạp chứng chỉ lúc khởi động →
# khởi động lại CẢ HAI (nếu đang chạy), không để một bên dùng bộ cũ làm hỏng bắt tay TLS
if [ "$changed" = 1 ]; then
  systemctl try-restart central-brain-pushrelay.service central-brain-gateway.service 2>/dev/null || true
fi
