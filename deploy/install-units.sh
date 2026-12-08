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

# bảng bí danh dùng chung với comm-radar: gắn CẢ THƯ MỤC chỉ đọc (gắn một file sẽ trỏ mãi vào bản cũ khi trình soạn
# thảo lưu bằng cách thay file)
aliases="$(env_get BRAIN_ALIASES_FILE "$(dirname "$ROOT")/comm-radar/config/aliases.yaml")"
aliases="$(readlink -f "$aliases" || true)"
[ -f "$aliases" ] || die "không thấy bảng bí danh $aliases — tạo từ comm-radar/config/aliases.example.yaml hoặc đặt BRAIN_ALIASES_FILE"
[[ "$aliases" =~ ^/[A-Za-z0-9/._-]+$ ]] || die "đường dẫn bảng bí danh có ký tự đặc biệt: $aliases"
aliases_dir="$(dirname "$aliases")"
gemini_flag=()
if [ -n "$(env_get BRAIN_GEMINI_KEY)" ]; then gemini_flag=(--gemini); else echo "! Chưa có BRAIN_GEMINI_KEY: không mở mạng tới Gemini"; fi

user_home="$(getent passwd "$user" | cut -d: -f6)"
[ -n "$user_home" ] || die "không tìm thấy thư mục home của $user"
workspace_parent="$(dirname "$ROOT")"
agy_bin="$(env_get AGY_ACP_BIN /snap/antigravity-cli/current/bin/agy)"
agy_port="$(env_get AGY_ACP_BRIDGE_PORT 18791)"
agy_token="$(env_get AGY_ACP_BRIDGE_TOKEN)"
if [ -z "$agy_token" ]; then
  agy_token="$(openssl rand -hex 32)"
  printf '\nAGY_ACP_BRIDGE_TOKEN=%s\nAGY_ACP_BRIDGE_PORT=%s\n' "$agy_token" "$agy_port" >>"$ENV_FILE"
  chown "$user:$group" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "✓ Đã sinh AGY_ACP_BRIDGE_TOKEN mới trong .env"
fi
agy_env="$ROOT/data/agy-acp.env"
umask 077
printf 'AGY_ACP_BRIDGE_TOKEN=%s\nAGY_ACP_BRIDGE_PORT=%s\n' "$agy_token" "$agy_port" >"$agy_env"
chown "$user:$group" "$agy_env"
chmod 600 "$agy_env"
umask 022

backup_dir="$(env_get BACKUP_DIR)"
units=(central-brain-gateway.service central-brain-briefing@.service central-brain-guard.service
       central-brain-guard.path central-brain-guard.timer central-brain-morning.timer central-brain-weekly.timer
       central-brain-notify@.service agy-acp-bridge.service)
enable=(central-brain-gateway.service central-brain-guard.path central-brain-guard.timer agy-acp-bridge.service)
if [ -n "$backup_dir" ]; then
  [[ "$backup_dir" =~ ^/[A-Za-z0-9/._-]+$ ]] || die "BACKUP_DIR phải là đường dẫn tuyệt đối, không ký tự đặc biệt"
  sudo -u "$user" mkdir -p "$backup_dir" || die "tài khoản $user không tạo được $backup_dir"
  units+=(central-brain-backup.service central-brain-backup.timer)
  enable+=(central-brain-backup.timer)
else
  echo "! Chưa đặt BACKUP_DIR: bỏ qua unit sao lưu"
fi

render() {
  sed -e "s|@USER@|$user|g" -e "s|@GROUP@|$group|g" -e "s|@DIR@|$ROOT|g" -e "s|@NODE@|$node_bin|g" \
      -e "s|@OPENCLAW@|$oc_dir|g" -e "s|@NODE_ROOT@|$node_root|g" -e "s|@BACKUP_DIR@|$backup_dir|g" \
      -e "s|@ALIASES@|$aliases|g" -e "s|@ALIASES_DIR@|$aliases_dir|g" \
      -e "s|@USER_HOME@|$user_home|g" -e "s|@WORKSPACE_PARENT@|$workspace_parent|g" -e "s|@AGY_BIN@|$agy_bin|g" "$1"
}
for unit in "${units[@]}"; do
  render "$ROOT/deploy/systemd/$unit.in" >"/etc/systemd/system/$unit"
  chmod 644 "/etc/systemd/system/$unit"
done

dropin=/etc/systemd/system/central-brain-.service.d
mkdir -p "$dropin"
python3 -I "$ROOT/deploy/egress.py" --hosts "$(env_get EGRESS_HOSTS finwealth.vn)" --extra "$(env_get EGRESS_EXTRA)" "${gemini_flag[@]}" \
  >"$dropin/10-egress.conf.new"
mv "$dropin/10-egress.conf.new" "$dropin/10-egress.conf"
chmod 644 "$dropin/10-egress.conf"

for unit in "${units[@]}"; do
  case "$unit" in *@.service) continue ;; esac
  systemd-analyze verify "/etc/systemd/system/$unit" 2>&1 | grep -v -e '^$' || true
done
systemctl daemon-reload
systemctl enable "${enable[@]}"
if [ "$start" = 1 ]; then
  systemctl restart agy-acp-bridge.service central-brain-gateway.service
  systemctl start central-brain-guard.path central-brain-guard.timer
  [ -n "$backup_dir" ] && systemctl start central-brain-backup.timer
fi
echo "OK. Kiểm tra: make hardening   ·   Bật: sudo systemctl start agy-acp-bridge central-brain-gateway"
systemctl list-timers 'central-brain-*' --no-pager || true
