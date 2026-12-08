#!/usr/bin/env bash
# Tiện ích ghép nối App OpenClaw (iOS/iPadOS/macOS) với central-brain qua Tailscale Serve (127.0.0.1:18789).
# Cách dùng:
#   deploy/app-pair.sh                  → tạo QR + Setup Code cho App OpenClaw
#   deploy/app-pair.sh code             → chỉ in Setup Code (không vẽ QR ASCII)
#   deploy/app-pair.sh list             → xem danh sách thiết bị đang chờ duyệt / đã ghép
#   deploy/app-pair.sh approve <ID>     → duyệt thiết bị sau khi quét QR trên App
set -euo pipefail
. "$(dirname "$0")/_env.sh"

oc_dir="$(env_get BRAIN_OPENCLAW_DIR "$ROOT/vendor/openclaw")"
[ -f "$oc_dir/openclaw.mjs" ] || die "không thấy $oc_dir/openclaw.mjs"
node_bin="$(env_get BRAIN_NODE_BIN)"
if [ -z "$node_bin" ]; then node_bin="$(command -v node || true)"; fi
[ -x "$node_bin" ] || die "không thấy node"

token="$(env_get OPENCLAW_GATEWAY_TOKEN)"
[ ${#token} -ge 32 ] || die "OPENCLAW_GATEWAY_TOKEN thiếu hoặc < 32 ký tự"

run_oc() {
  python3 - "$ENV_FILE" "$ROOT" "$node_bin" "$oc_dir/openclaw.mjs" "$@" <<'PY'
import os, sys
from pathlib import Path

env_file, root, node_bin, oc_entry, *args = sys.argv[1:]
env = os.environ.copy()
for line in Path(env_file).read_text(encoding="utf-8").splitlines():
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    k = k.strip()
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        v = v[1:-1]
    env[k] = v
env["CENTRAL_BRAIN_DIR"] = root
env["CENTRAL_BRAIN_WORKSPACE"] = f"{root}/data/workspace"
env["OPENCLAW_CONFIG_PATH"] = f"{root}/config/openclaw.json"
env["OPENCLAW_STATE_DIR"] = f"{root}/data/state"
env["HOME"] = f"{root}/data/state/home"
os.execvpe(node_bin, [node_bin, oc_entry, *args], env)
PY
}

cmd="${1:-qr}"
case "$cmd" in
  qr|code)
    host="$(tailscale status --json 2>/dev/null | python3 -c 'import sys,json; d=json.load(sys.stdin); print((d.get("Self",{}).get("DNSName") or "").rstrip("."))' || true)"
    [ -n "$host" ] || die "không lấy được tên miền MagicDNS từ tailscale status"
    if ! tailscale serve status 2>/dev/null | grep -q "127.0.0.1:18789"; then
      echo "! Lưu ý: chưa thấy tailscale serve trỏ vào http://127.0.0.1:18789" >&2
      echo "  Hãy chạy trước: sudo tailscale serve --bg http://127.0.0.1:18789" >&2
    fi
    url="wss://${host}"
    echo "URL Gateway (Tailscale nội bộ): $url"
    if [ "$cmd" = "code" ]; then
      run_oc qr --url "$url" --setup-code-only
    else
      run_oc qr --url "$url"
    fi
    echo ""
    echo "Sau khi quét QR / nhập mã trên App OpenClaw, duyệt thiết bị bằng:"
    echo "  $ROOT/deploy/app-pair.sh list"
    echo "  $ROOT/deploy/app-pair.sh approve <requestId>"
    ;;
  list)
    run_oc devices list
    ;;
  approve)
    req_id="${2:?cần <requestId> (chạy: deploy/app-pair.sh list)}"
    run_oc devices approve "$req_id"
    ;;
  -h|--help)
    sed -n '2,7p' "$0"
    ;;
  *)
    die "lệnh không hỗ trợ: $cmd (dùng: qr | code | list | approve <ID>)"
    ;;
esac
