#!/usr/bin/env bash
# Giải mã + kiểm tra một bản sao lưu của deploy/backup.sh vào thư mục MỚI (không đụng dữ liệu đang chạy),
# rồi in các bước chép vào chỗ. Chạy được trên máy mới: chỉ cần khoá age hoặc passphrase gpg.
#
#   deploy/restore.sh --identity ~/age/central-brain.key central-brain-20261207-030000.tar.age [thư_mục_đích]
#   deploy/restore.sh --passfile ~/.config/central-brain/backup.pass central-brain-….tar.gpg   (bỏ --passfile: gpg hỏi)
#
# Nên chạy thử mỗi tháng một lần: bản sao lưu chưa từng khôi phục thử thì chưa chắc dùng được.
set -euo pipefail
umask 077
. "$(dirname "$0")/_env.sh"

identity="" passfile=""
while [ $# -gt 0 ]; do
  case "$1" in
    --identity) identity="${2:?thiếu đường dẫn khoá}"; shift 2 ;;
    --passfile) passfile="${2:?thiếu đường dẫn file passphrase}"; shift 2 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    -*) die "tuỳ chọn lạ: $1" ;;
    *) break ;;
  esac
done
archive="${1:?dùng: deploy/restore.sh [--identity KHOÁ | --passfile FILE] BẢN_SAO_LƯU [THƯ_MỤC_ĐÍCH]}"
dest="${2:-$ROOT/restore-$(date +%Y%m%d-%H%M%S)}"
[ -f "$archive" ] || die "không thấy $archive"
if [ -e "$dest" ] && [ -n "$(ls -A "$dest")" ]; then die "$dest đã có dữ liệu — chọn thư mục trống"; fi
mkdir -p "$dest"
chmod 700 "$dest"
dest="$(cd "$dest" && pwd)"

case "$archive" in
  *.age)
    command -v age >/dev/null || die "chưa cài age"
    [ -n "$identity" ] || die "bản .age cần --identity <file khoá bí mật age>"
    decrypt() { age -d -i "$identity" -- "$archive"; } ;;
  *.gpg)
    command -v gpg >/dev/null || die "chưa cài gpg"
    if [ -n "$passfile" ]; then
      decrypt() { gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$passfile" --decrypt -- "$archive"; }
    else
      decrypt() { gpg --quiet --decrypt -- "$archive"; }
    fi ;;
  *) die "không nhận ra đuôi file (cần .tar.age hoặc .tar.gpg)" ;;
esac

echo "[1/2] Giải mã → $dest"
decrypt | tar -xf - -C "$dest" --no-same-owner
echo "[2/2] Kiểm tra toàn vẹn (MANIFEST.sha256)"
(cd "$dest" && sha256sum -c --quiet MANIFEST.sha256) || die "sai checksum — bản sao lưu hỏng"

cat <<MSG

Đã giải mã và kiểm tra: $dest
Để đưa vào chạy (trong $ROOT):
  sudo systemctl stop central-brain-gateway central-brain-guard.path central-brain-guard.timer central-brain-phone central-brain-proactive.timer central-brain-cronwatch.timer central-brain-digest.timer
  mv data data.cu-\$(date +%F) && mv persona persona.cu-\$(date +%F)   # giữ bản cũ tới khi chạy ổn
  cp -a "$dest/data" data && cp -a "$dest/persona" persona && chmod 700 data persona
  cp "$dest/env/.env" .env && chmod 600 .env
  cp "$dest/config/openclaw.json" config/openclaw.json && chmod 600 config/openclaw.json
  deploy/init-workspace.sh            # sửa lại quyền (skills/ chỉ đọc, file nhân cách 400), chạy guard
  sudo systemctl start central-brain-guard.path central-brain-guard.timer central-brain-gateway central-brain-phone central-brain-proactive.timer central-brain-cronwatch.timer central-brain-digest.timer
  make hardening
Xong thì xoá $dest (chứa .env và phiên chat dạng trần).
MSG
