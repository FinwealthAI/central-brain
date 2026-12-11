#!/usr/bin/env bash
# Sao lưu MÃ HOÁ central-brain vào BACKUP_DIR: central-brain-<thời điểm>.tar.age (hoặc .tar.gpg) gồm
#   data/state/          trạng thái OpenClaw (phiên chat, chỉ mục bộ nhớ, ghép cặp…) — SQLite chép nhất quán
#   data/workspace/      workspace của agent (MEMORY.md, memory/, file nhân cách đang dùng)
#   data/workspace.git/  lịch sử workspace (bằng chứng khi bộ nhớ/nhân cách bị sửa)
#   data/guard/          trạng thái guard
#   data/phone/          lịch sức khoẻ/lịch đã nhận từ iPhone + hàng chờ nhắc comm-radar → iPhone (SQLite)
#   data/notify/         mốc chống lặp của nhắc chủ động / báo iPhone (không có = gửi lại tin cũ)
#   persona/             bản gốc file nhân cách do chủ sửa
#   env/.env, config/openclaw.json, MANIFEST.sha256
# KHÔNG bao giờ ghi bản trần ra đĩa: phần chưa mã hoá chỉ nằm trong RAM (/dev/shm) rồi bị xoá. Lỗi → nhắn Brain Bot.
# Chạy hằng đêm bằng central-brain-backup.timer (deploy/install-units.sh).
set -euo pipefail
umask 077
. "$(dirname "$0")/_env.sh"

stage="" out="" gnupg_home=""
finish() {
  local rc=$?
  [ -n "$stage" ] && rm -rf -- "$stage"
  [ -n "$gnupg_home" ] && rm -rf -- "$gnupg_home"
  [ -n "$out" ] && rm -f -- "$out.part"
  if [ "$rc" -ne 0 ]; then
    notify "⚠️ central-brain: sao lưu LỖI (mã $rc) lúc $(date '+%F %T'). Xem: journalctl -u central-brain-backup" || true
  fi
  exit "$rc"
}
trap finish EXIT

backup_dir="$(env_get BACKUP_DIR)"
recipient="$(env_get BACKUP_AGE_RECIPIENT)"
passfile="$(env_get BACKUP_GPG_PASSFILE)"
keep_days="$(env_get BACKUP_KEEP_DAYS 14)"
[ -n "$backup_dir" ] || die "chưa đặt BACKUP_DIR trong .env"
[[ "$keep_days" =~ ^[0-9]+$ ]] || die "BACKUP_KEEP_DAYS phải là số ngày"

if [ -n "$recipient" ]; then
  command -v age >/dev/null || die "đã đặt BACKUP_AGE_RECIPIENT nhưng chưa cài age (sudo apt install age)"
  [[ "$recipient" == age1* ]] || die "BACKUP_AGE_RECIPIENT phải là khoá CÔNG KHAI age1…"
  ext=age
  encrypt() { age -r "$recipient"; }
elif [ -n "$passfile" ]; then
  command -v gpg >/dev/null || die "chưa cài gpg"
  { [ -r "$passfile" ] && [ -s "$passfile" ]; } || die "không đọc được BACKUP_GPG_PASSFILE ($passfile)"
  ext=gpg
  gpg_opts=(--batch --quiet --yes --pinentry-mode loopback --passphrase-file "$passfile")
  encrypt() { gpg "${gpg_opts[@]}" --symmetric --cipher-algo AES256 --compress-algo none; }
else
  die "chưa cấu hình mã hoá: đặt BACKUP_AGE_RECIPIENT (khuyên dùng) hoặc BACKUP_GPG_PASSFILE trong .env"
fi

[ -d "$ROOT/data" ] || die "chưa có $ROOT/data — chạy deploy/init-workspace.sh trước"
exec 9>"$ROOT/data/.backup.lock"
flock -n 9 || die "một lần sao lưu khác đang chạy"

ts="$(date +%Y%m%d-%H%M%S)"
shm="${BACKUP_STAGING_DIR:-/dev/shm}"  # phải là tmpfs (RAM): .env + phiên chat dạng trần nằm tạm ở đây
{ [ -d "$shm" ] && [ -w "$shm" ]; } || die "không ghi được $shm (tmpfs) — không gom bản trần ra đĩa"
stage="$(mktemp -d -p "$shm" central-brain-backup.XXXXXX)"
if [ "$ext" = gpg ]; then  # mã hoá đối xứng không cần keyring; systemd để HOME chỉ đọc → gpg dùng thư mục tạm trong RAM
  gnupg_home="$(mktemp -d -p "$shm" central-brain-gnupg.XXXXXX)"
  export GNUPGHOME="$gnupg_home"
fi

echo "[1/3] Gom dữ liệu…"
# giữ khoá của guard khi chép workspace + lịch sử git + trạng thái guard: không chép giữa chừng một lần commit
mkdir -p "$ROOT/data/guard"
flock -w 300 "$ROOT/data/guard/lock" \
  python3 -I "$ROOT/deploy/stage_data.py" "$ROOT/data" "$stage/data" state workspace workspace.git guard phone notify \
  || die "không gom được dữ liệu (hoặc guard giữ khoá quá 5 phút)"
python3 -I "$ROOT/deploy/stage_data.py" "$ROOT" "$stage" persona
mkdir -p "$stage/env" "$stage/config"
cp -- "$ENV_FILE" "$stage/env/.env"
cp -- "$ROOT/config/openclaw.json" "$stage/config/openclaw.json"
(cd "$stage" && find . -type f ! -name MANIFEST.sha256 -print0 | sort -z | xargs -0 -r sha256sum) >"$stage/MANIFEST.sha256"

mkdir -p "$backup_dir"
chmod 700 "$backup_dir" 2>/dev/null || true
out="$backup_dir/central-brain-$ts.tar.$ext"
echo "[2/3] Mã hoá ($ext) → $out"
tar -cf - -C "$stage" . | encrypt >"$out.part"
if [ "$ext" = age ]; then
  [ "$(head -c 21 "$out.part")" = "age-encryption.org/v1" ] || die "file age không hợp lệ"
else  # có passphrase ngay trên máy → giải mã thử toàn bộ (ghi danh sách ra file: grep -q đóng ống sớm → tar SIGPIPE)
  gpg "${gpg_opts[@]}" --decrypt "$out.part" | tar -tf - >"$stage/.list" || die "giải mã thử bản gpg thất bại"
  grep -qx "./MANIFEST.sha256" "$stage/.list" || die "bản gpg thiếu MANIFEST.sha256"
fi
chmod 600 "$out.part" 2>/dev/null || true  # exFAT/NTFS/SMB không có quyền POSIX
mv -- "$out.part" "$out"
date +%s >"$ROOT/data/.last_backup"

echo "[3/3] Dọn bản cũ (giữ $keep_days ngày, tối thiểu 3 bản)…"
mapfile -t all < <(find "$backup_dir" -maxdepth 1 -type f \( -name 'central-brain-*.tar.age' -o -name 'central-brain-*.tar.gpg' \) | sort -r)
for f in "${all[@]:3}"; do
  if [ -n "$(find "$f" -maxdepth 0 -mtime +"$keep_days")" ]; then
    rm -f -- "$f"
    echo "  xoá $(basename "$f")"
  fi
done
find "$backup_dir" -maxdepth 1 -type f -name 'central-brain-*.part' -mtime +0 -delete 2>/dev/null || true

echo "OK $(du -h "$out" | cut -f1) → $out"
