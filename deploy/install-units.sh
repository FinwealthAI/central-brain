#!/usr/bin/env bash
# Cài systemd unit cho central-brain (cần sudo). Chạy lại được: sau khi đổi đường dẫn, Node, BACKUP_DIR, IP finwealth.
#   sudo deploy/install-units.sh [--user TÀI_KHOẢN] [--start]
# Dịch vụ chạy bằng tài khoản thường (mặc định: người gọi sudo), KHÔNG bằng root.
set -euo pipefail
umask 022
. "$(dirname "$0")/_env.sh"

user="${SUDO_USER:-}" start=0
while [ $# -gt 0 ]; do
  case "$1" in
    --user) user="${2:?thiếu tên tài khoản}"; shift 2 ;;
    --start) start=1; shift ;;
    -h|--help) sed -n '2,4p' "$0"; exit 0 ;;
    *) die "tuỳ chọn lạ: $1" ;;
  esac
done
[ "$(id -u)" = 0 ] || die "chạy bằng sudo"
if [ -z "$user" ] || [ "$user" = root ]; then
  die "cần --user <tài khoản chạy dịch vụ> (không chạy bằng root)"
fi
id "$user" >/dev/null 2>&1 || die "không có tài khoản $user"
group="$(id -gn "$user")"
[[ "$ROOT" =~ ^[A-Za-z0-9/._-]+$ ]] || die "đường dẫn $ROOT có ký tự đặc biệt — chuyển thư mục"
[ "$(stat -c %U "$ENV_FILE")" = "$user" ] || die "$ENV_FILE phải thuộc $user"

oc_dir="$(env_get BRAIN_OPENCLAW_DIR "$ROOT/vendor/openclaw")"
[ -f "$oc_dir/openclaw.mjs" ] || die "không thấy $oc_dir/openclaw.mjs — chạy deploy/install-openclaw.sh"
node_bin="$(env_get BRAIN_NODE_BIN)"
if [ -z "$node_bin" ]; then
  node_bin="$(sudo -u "$user" -H bash -lc 'command -v node' || true)"
fi
[ -x "$node_bin" ] || die "không thấy node — đặt BRAIN_NODE_BIN=/đường/dẫn/node trong .env"
# đường dẫn thật (nvm/symlink): gateway chỉ thấy /home qua BindReadOnlyPaths → gắn cả thư mục cài Node
node_bin="$(readlink -f "$node_bin")"
node_root="$(dirname "$(dirname "$node_bin")")"
[[ "$node_bin$node_root" =~ ^[A-Za-z0-9/._-]+$ ]] || die "đường dẫn Node có ký tự đặc biệt: $node_bin"
oc_dir="$(readlink -f "$oc_dir")"
"$node_bin" -e 'const [a,b,c]=process.versions.node.split(".").map(Number);process.exit((a===24&&(b>22||b===22&&c>=1))||a>26||(a===26&&(b>12||b===12&&c>=1))?0:1)' ||
  die "Node $("$node_bin" -v) không đạt: cần 24.22.1+ hoặc 26.12.1+"
[ -x "$ROOT/briefing/.venv/bin/brain-briefing" ] || die "chưa cài briefing — chạy: make venv"
[ -d "$ROOT/data/workspace" ] || die "chưa có data/ — chạy deploy/init-workspace.sh (bằng $user, không sudo)"

# bảng bí danh: BẢN CHÉP của central-brain, lấy từ comm-radar qua API (brain-briefing aliases-sync, timer 5 phút) —
# không đọc thẳng file của comm-radar. Gắn CẢ THƯ MỤC chỉ đọc (aliases-sync thay cả file khi ghi).
aliases="$(env_get BRAIN_ALIASES_FILE "$ROOT/data/aliases/aliases.yaml")"
case "$aliases" in */comm-radar/*) die "BRAIN_ALIASES_FILE đang trỏ vào thư mục comm-radar — bỏ dòng này trong .env (central-brain tự chép bảng qua API về data/aliases/)" ;; esac
sudo -u "$user" mkdir -p -m 700 "$(dirname "$aliases")"
sudo -u "$user" env CENTRAL_BRAIN_DIR="$ROOT" CENTRAL_BRAIN_ALIASES="$aliases" \
  "$ROOT/briefing/.venv/bin/brain-briefing" --env-file "$ENV_FILE" aliases-sync ||
  echo "! Chưa chép được bảng bí danh từ comm-radar (xem lỗi trên; cần comm-radar chạy, NAMES_TOKEN = COMM_RADAR_NAMES_TOKEN)"
aliases="$(readlink -f "$aliases" || true)"
[ -f "$aliases" ] || die "chưa có bảng bí danh $aliases — đặt COMM_RADAR_NAMES_TOKEN (= NAMES_TOKEN của comm-radar), bật comm-radar có config/aliases.yaml rồi chạy lại"
[[ "$aliases" =~ ^/[A-Za-z0-9/._-]+$ ]] || die "đường dẫn bảng bí danh có ký tự đặc biệt: $aliases"
aliases_dir="$(dirname "$aliases")"
gemini=0
if [ -n "$(env_get BRAIN_GEMINI_KEY)" ]; then gemini=1; else echo "! Chưa có BRAIN_GEMINI_KEY: không mở mạng tới Gemini"; fi

# trạm che tên (masking-proxy): địa chỉ thật của model trên máy, dải mạng tin cậy thêm, chế độ ảnh — lấy từ .env
local_upstreams="$(env_get MASK_PROXY_LOCAL_UPSTREAMS "lmstudio=http://127.0.0.1:1234")"
[[ "$local_upstreams" =~ ^[a-z0-9_=:/.,-]+$ ]] || die "MASK_PROXY_LOCAL_UPSTREAMS có ký tự lạ (dạng: lmstudio=http://127.0.0.1:1234, không dùng IPv6 trong ngoặc)"
trusted_nets="$(env_get MASK_PROXY_TRUSTED_NETS)"
[[ "$trusted_nets" =~ ^[0-9a-fA-F:./,]*$ ]] || die "MASK_PROXY_TRUSTED_NETS có ký tự lạ (dạng: 100.101.102.103/32,...)"
image_mode="$(env_get IMAGE_MODE cloud)"
case "$image_mode" in local|cloud|auto) ;; *) die "IMAGE_MODE phải là local, cloud hoặc auto" ;; esac

# biến đã đổi tên: gateway (openclaw.json) chỉ đọc tên mới, bản tin còn nhận tên cũ kèm cảnh báo
for pair in FINWEALTH_MCP_TOKEN:FINWEALTH_VN_MCP_TOKEN PRIVATE_FINANCE_MCP_URL:WALLET_MCP_URL \
            PRIVATE_FINANCE_MCP_TOKEN:WALLET_MCP_TOKEN PRIVATE_FINANCE_WRITE_MCP_TOKEN:WALLET_WRITE_MCP_TOKEN; do
  old="${pair%%:*}" new="${pair#*:}"
  if [ -n "$(env_get "$old")" ] && [ -z "$(env_get "$new")" ]; then
    die "$old đã đổi tên: đổi thành $new trong .env (gateway chỉ đọc tên mới)"
  fi
done

backup_dir="$(env_get BACKUP_DIR)"
units=(central-brain-maskproxy.service central-brain-gateway.service central-brain-guard.service central-brain-guard.path central-brain-guard.timer
       central-brain-digest.service central-brain-digest.timer central-brain-notify@.service central-brain-phone.service
       central-brain-pushrelay.socket central-brain-pushrelay.service central-brain-cronwatch.service
       central-brain-cronwatch.timer central-brain-proactive.service central-brain-proactive.timer
       central-brain-aliases.service central-brain-aliases.timer central-brain-settings.service
       central-brain-prompttune.service central-brain-prompttune.timer
       central-brain-storecatalog.service central-brain-storecatalog.timer)
enable=(central-brain-maskproxy.service central-brain-gateway.service central-brain-guard.path central-brain-guard.timer central-brain-digest.timer
        central-brain-pushrelay.socket central-brain-cronwatch.timer central-brain-proactive.timer central-brain-aliases.timer)
if [ -n "$(env_get PHONE_INGEST_TOKEN)" ]; then
  sudo -u "$user" mkdir -p -m 700 "$ROOT/data/phone"
  enable+=(central-brain-phone.service)
else
  echo "! Chưa chạy deploy/phone-setup.sh: chưa bật dịch vụ phone"
fi
if [ -n "$(env_get SETTINGS_WEB_PASSWORD)" ]; then
  enable+=(central-brain-settings.service)
else
  systemctl disable --now central-brain-settings.service 2>/dev/null || true
  echo "! Chưa đặt SETTINGS_WEB_PASSWORD: chưa bật trang cài đặt (127.0.0.1:8740)"
fi
# đề xuất prompt trích việc cho comm-radar: cần token chung với comm-radar (PROMPT_TUNE_TOKEN) và khoá Gemini
if [ -n "$(env_get COMM_RADAR_PROMPT_TOKEN)" ] && [ "$gemini" = 1 ]; then
  enable+=(central-brain-prompttune.timer)
  prompttune=1
else
  systemctl disable --now central-brain-prompttune.timer 2>/dev/null || true
  prompttune=0
  echo "! Chưa đặt COMM_RADAR_PROMPT_TOKEN (hoặc BRAIN_GEMINI_KEY): chưa bật đề xuất prompt cho comm-radar"
fi

# dữ liệu cần lưu: gửi comm-radar danh mục luồng ghi có thật của ví / Health (token chung STORE_TOKEN bên comm-radar)
if [ -n "$(env_get COMM_RADAR_STORE_TOKEN)" ]; then
  enable+=(central-brain-storecatalog.timer)
  storecatalog=1
else
  systemctl disable --now central-brain-storecatalog.timer 2>/dev/null || true
  storecatalog=0
  echo "! Chưa đặt COMM_RADAR_STORE_TOKEN: chưa gửi danh mục dữ liệu cần lưu cho comm-radar"
fi

# dọn unit đã bỏ: cầu nối agy (phiên chạy lệnh trên PC), bản tin Python (nay là cron của OpenClaw)
for old in agy-acp-bridge.service central-brain-morning.timer central-brain-weekly.timer; do
  if [ -e "/etc/systemd/system/$old" ]; then
    systemctl disable --now "$old" 2>/dev/null || true
    rm -f "/etc/systemd/system/$old"
    echo "✓ Đã gỡ $old"
  fi
done
rm -f /etc/systemd/system/central-brain-briefing@.service "$ROOT/data/agy-acp.env"
if grep -q '^AGY_ACP_BRIDGE_' "$ENV_FILE"; then
  sed -i '/^AGY_ACP_BRIDGE_\(TOKEN\|PORT\)=/d' "$ENV_FILE"
  chown "$user:$group" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "✓ Đã xoá token cầu nối agy khỏi .env"
fi
if [ -n "$backup_dir" ]; then
  [[ "$backup_dir" =~ ^/[A-Za-z0-9/._-]+$ ]] || die "BACKUP_DIR phải là đường dẫn tuyệt đối, không ký tự đặc biệt"
  sudo -u "$user" mkdir -p "$backup_dir" || die "tài khoản $user không tạo được $backup_dir"
  units+=(central-brain-backup.service central-brain-backup.timer)
  enable+=(central-brain-backup.timer)
else
  echo "! Chưa đặt BACKUP_DIR: bỏ qua unit sao lưu"
fi

# thông báo iPhone: CA giới hạn tên + /etc/hosts riêng của gateway + mã trạm chuyển tiếp (xem HARDENING.md mục 4b)
"$ROOT/deploy/pushrelay-certs.sh"
sudo -u "$user" mkdir -p -m 700 "$ROOT/data/notify"

render() {
  sed -e "s|@USER@|$user|g" -e "s|@GROUP@|$group|g" -e "s|@DIR@|$ROOT|g" -e "s|@NODE@|$node_bin|g" \
      -e "s|@OPENCLAW@|$oc_dir|g" -e "s|@NODE_ROOT@|$node_root|g" -e "s|@BACKUP_DIR@|$backup_dir|g" \
      -e "s|@ALIASES@|$aliases|g" -e "s|@ALIASES_DIR@|$aliases_dir|g" \
      -e "s|@LOCAL_UPSTREAMS@|$local_upstreams|g" -e "s|@TRUSTED_NETS@|$trusted_nets|g" -e "s|@IMAGE_MODE@|$image_mode|g" "$1"
}
for unit in "${units[@]}"; do
  render "$ROOT/deploy/systemd/$unit.in" >"/etc/systemd/system/$unit"
  chmod 644 "/etc/systemd/system/$unit"
done

dropin=/etc/systemd/system/central-brain-.service.d
mkdir -p "$dropin"
python3 -I "$ROOT/deploy/egress.py" --hosts "$(env_get EGRESS_HOSTS finwealth.vn)" --extra "$(env_get EGRESS_EXTRA)" \
  >"$dropin/10-egress.conf.new"
mv "$dropin/10-egress.conf.new" "$dropin/10-egress.conf"
chmod 644 "$dropin/10-egress.conf"
# Gemini: CHỈ trạm che tên được ra dải IP Google (gateway không tự gửi được, kể cả khi bị lừa đổi baseUrl)
proxy_dropin=/etc/systemd/system/central-brain-maskproxy.service.d
if [ "$gemini" = 1 ]; then
  mkdir -p "$proxy_dropin"
  python3 -I "$ROOT/deploy/egress.py" --gemini-dropin >"$proxy_dropin/20-egress-gemini.conf.new"
  mv "$proxy_dropin/20-egress-gemini.conf.new" "$proxy_dropin/20-egress-gemini.conf"
  chmod 644 "$proxy_dropin/20-egress-gemini.conf"
else
  rm -f "$proxy_dropin/20-egress-gemini.conf"
fi

for unit in "${units[@]}"; do
  case "$unit" in *@.service) continue ;; esac
  systemd-analyze verify "/etc/systemd/system/$unit" 2>&1 | grep -v -e '^$' || true
done
systemctl daemon-reload
systemctl enable "${enable[@]}"
if [ "$start" = 1 ]; then
  if [ -n "$(env_get PHONE_INGEST_TOKEN)" ]; then systemctl restart central-brain-phone.service; fi
  if [ -n "$(env_get SETTINGS_WEB_PASSWORD)" ]; then systemctl restart central-brain-settings.service; fi
  if [ "$prompttune" = 1 ]; then systemctl start central-brain-prompttune.timer; fi
  if [ "$storecatalog" = 1 ]; then systemctl start central-brain-storecatalog.timer; fi
  systemctl stop central-brain-pushrelay.service 2>/dev/null || true
  systemctl restart central-brain-pushrelay.socket
  systemctl restart central-brain-maskproxy.service
  systemctl restart central-brain-gateway.service
  systemctl start central-brain-guard.path central-brain-guard.timer central-brain-digest.timer central-brain-cronwatch.timer \
    central-brain-proactive.timer central-brain-aliases.timer
  [ -n "$backup_dir" ] && systemctl start central-brain-backup.timer
fi
echo "OK. Kiểm tra: make hardening   ·   Bật: sudo systemctl restart central-brain-maskproxy central-brain-gateway"
systemctl list-timers 'central-brain-*' --no-pager || true
