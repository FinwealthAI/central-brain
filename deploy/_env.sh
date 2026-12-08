# shellcheck shell=bash
# Hàm dùng chung cho script trong deploy/ (source, không chạy trực tiếp).
# Đọc .env KHÔNG bằng `source`: file chứa bí mật, chạy nó như shell là thực thi mọi thứ bên trong.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT/.env}"

die() { echo "LỖI: $*" >&2; exit 1; }

# env_get KEY [mặc định] — giá trị cuối cùng của KEY trong .env (bỏ cặp nháy bao ngoài nếu có).
env_get() {
  local key="$1" def="${2-}" line val
  [ -r "$ENV_FILE" ] || die "không đọc được $ENV_FILE"
  line="$(grep -E "^${key}=" "$ENV_FILE" | tail -n 1 || true)"
  val="${line#*=}"
  val="${val%$'\r'}"
  if [[ "$val" =~ ^\"(.*)\"$ || "$val" =~ ^\'(.*)\'$ ]]; then val="${BASH_REMATCH[1]}"; fi
  if [ -z "$val" ]; then val="$def"; fi
  printf '%s' "$val"
}

# notify "nội dung" — đẩy cảnh báo vào App OpenClaw qua Gateway cục bộ (127.0.0.1).
# Không còn gửi qua Telegram; nếu gateway đang tắt thì ghi log ra stderr (journald).
notify() {
  local py="$ROOT/briefing/.venv/bin/python"
  if [ ! -x "$py" ]; then
    echo "notify: không thấy $py — ghi log: $1" >&2
    return 1
  fi
  "$py" -I -m brain_briefing --env-file "$ENV_FILE" notify "$1" || {
    echo "notify: không đẩy được vào App OpenClaw — $1" >&2
    return 1
  }
}
