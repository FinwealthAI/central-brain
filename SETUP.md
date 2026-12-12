# Cài central-brain từ đầu

Đi từ lúc clone code đến lúc chạy được, kèm cách nối với 3 dự án còn lại. Cài cả hệ 4 dự án theo đúng thứ tự thì xem
[docs/SYSTEM.md](docs/SYSTEM.md). Các bước kiểm an toàn chi tiết nằm ở [HARDENING.md](HARDENING.md).

central-brain đứng **cuối** chuỗi: nó đọc comm-radar, ví (home-wallet) và home-health qua MCP. Nên
cài các dự án kia trước để có token dán vào đây. Thiếu dự án nào thì nguồn đó báo "chưa cấu hình", phần còn lại vẫn chạy.

## 0. Cần gì

| Thứ | Để làm gì | Bắt buộc? |
|---|---|---|
| Linux có systemd (Ubuntu 24.04 trở lên), git, sudo | chạy dịch vụ | có |
| Node **24.22.1+** hoặc **26.12.1+** (có corepack) | OpenClaw và plugin alias-guard | có |
| Python 3.12+ | brain-briefing (bản tin, guard, phone) | có |
| LM Studio đã tải `qwen/qwen4-35b-a3b`, bật Developer › Start Server | model trên máy | có |
| comm-radar đang chạy **trên cùng máy** | việc được giao, bảng bí danh | có |
| Bot Telegram riêng (@BotFather), user id Telegram của bạn | kênh dự phòng | có |
| Tailscale, App OpenClaw trên iPhone | nói chuyện với trợ lý | nên có |
| Khoá Gemini API của project **đã bật thanh toán** | model chính trên mạng | tuỳ chọn (trống = chỉ LM Studio) |
| age | mã hoá bản sao lưu | nên có |

## 1. Clone

```bash
mkdir -p ~/workspace && cd ~/workspace
git clone https://github.com/<your-org>/central-brain.git
cd central-brain
```

Nhánh có tách phần cấu hình cá nhân đang là `tach-cau-hinh-ca-nhan`. Chưa gộp vào `main` thì thêm `-b tach-cau-hinh-ca-nhan`
vào lệnh clone.

## 2. Tạo file riêng (không commit)

```bash
cp .env.example .env && chmod 600 .env
```

Mỗi dòng trong `.env.example` có chú thích ngay phía trên. Chú thích luôn ở dòng riêng, không viết sau giá trị.

| Biến trong `.env` | Điền gì | Lấy ở đâu |
|---|---|---|
| `OPENCLAW_GATEWAY_TOKEN` | `openssl rand -hex 32` | tự sinh |
| `BRAIN_CONTROL_UI_ORIGIN` | `https://<tên-máy>.<tailnet>.ts.net` | Tailscale |
| `BRAIN_GEMINI_KEY` | khoá Gemini (trống = chỉ LM Studio) | Google Cloud, project có thanh toán |
| `BRAIN_BOT_TOKEN`, `OWNER_TELEGRAM_ID` | bot riêng (khác Radar Bot) và user id của bạn | @BotFather, @userinfobot |
| `COMM_RADAR_MCP_TOKEN` | = `MCP_READ_TOKEN` | comm-radar `.env` |
| `COMM_RADAR_NAMES_TOKEN` | = `NAMES_TOKEN` | comm-radar `.env` |
| `WALLET_MCP_URL`, `WALLET_MCP_TOKEN` | URL MCP ví và token **chỉ đọc** | home-wallet, xem mục 6 |
| `WALLET_WRITE_MCP_TOKEN` | token ghi của ví | home-wallet, xem mục 6 |
| `HEALTH_MCP_URL`, `HEALTH_MCP_TOKEN` | URL MCP health và = `MCP_READ_TOKEN` | home-health `mcp/.env` |
| `HEALTH_WRITE_MCP_TOKEN` | = `MCP_AUTH_TOKEN` | home-health `mcp/.env` |
| `BRIEFING_LLM_*`, `BRIEFING_MODEL` | địa chỉ LM Studio hoặc Ollama trên máy | |
| `IMAGE_MODE` | `local`, `cloud` hoặc `auto` (bắt buộc chọn, xem dưới) | tự chọn |
| `MASK_PROXY_LOCAL_UPSTREAMS` | để trống nếu LM Studio ở `127.0.0.1:1234`; khác thì `lmstudio=http://<máy>:<cổng>` | trạm che tên, xem `masking-proxy/README.md` |
| `MASK_PROXY_TRUSTED_NETS` | để trống; chỉ điền khi LM Studio ở máy khác trong nhà qua Tailscale (`100.x.y.z/32`) | |
| `BACKUP_DIR`, `BACKUP_AGE_RECIPIENT` | thư mục sao lưu và khoá công khai `age1…` | `age-keygen` |

Nguồn nào chưa có thì giữ URL giữ chỗ `http://127.0.0.1:9/mcp` và để trống token. URL không được để trống (OpenClaw
từ chối cấu hình). Tên cũ `PRIVATE_FINANCE_*` vẫn được bản tin nhận kèm cảnh báo, nhưng gateway thì không: dùng `WALLET_*`.

**Chọn `IMAGE_MODE` (ảnh bạn gửi trong chat, như ảnh phiếu khám, sao kê):**

- `local`: ảnh không bao giờ rời máy. Cần một model đọc được ảnh trong LM Studio (đặt `IMAGE_LOCAL_MODEL` và khai model
  đó trong `config/openclaw.json`). Máy không đủ mạnh hoặc model chưa chạy thì trợ lý trả lời là chưa đọc được ảnh và
  chỉ biến cần đổi. Bỏ trống cũng là `local`.
- `cloud`: ảnh gửi nguyên bản lên Gemini, máy không có AI đọc ảnh vẫn dùng được. Đổi lại, mọi chữ in trong ảnh (họ tên,
  số thẻ, số tài khoản) tới Google nguyên văn, vì lớp che chỉ che được chữ gõ, không che được chữ trong ảnh. Dùng khoá
  có thanh toán (Google không dùng dữ liệu của khoá trả phí để huấn luyện).
- `auto`: dùng model trên máy khi nó đang chạy, không thì gửi lên Gemini. Log ghi lượt nào đi đường nào.

Các token của dịch vụ phone (`PHONE_*`, `COMM_RADAR_REMIND_TOKEN`) **không điền tay**: `deploy/phone-setup.sh` tự tạo.

## 3. Thử nhanh bằng dữ liệu mẫu (không cần OpenClaw, không cần tài khoản)

Dữ liệu bịa, không ghi vào `data/`. Chạy bản tin không LLM, nhắc chủ động và kiểm token trên các server MCP giả.

```bash
make venv                                                     # briefing/.venv
cd briefing
.venv/bin/python scripts/sample_data.py --out /tmp/cb-mau/du-lieu
.venv/bin/python scripts/sample_scenarios.py --repo .. --data /tmp/cb-mau/du-lieu --out /tmp/cb-mau/ket-qua
cat /tmp/cb-mau/ket-qua/check_tokens.txt                      # mỗi nguồn một dòng ✓
head -40 /tmp/cb-mau/ket-qua/briefing.txt                     # bản tin dựng từ dữ liệu giả
.venv/bin/python -m pytest -q                                 # test Python (bản tin, guard, phone)
cd ..
```

Test của plugin alias-guard dùng thư viện của OpenClaw, nên `make test` và `make check` chỉ chạy đủ sau
`deploy/install-openclaw.sh` (mục 4).

Thử nối với comm-radar thật đang chạy bằng dữ liệu mẫu. central-brain luôn tìm comm-radar ở cổng 8710, nên bật
comm-radar theo mục 3 trong SETUP.md của nó nhưng với `HTTP_PORT=8710`, rồi:

```bash
. /tmp/radar-mau/sample.env      # token giả của comm-radar mẫu
printf 'COMM_RADAR_MCP_TOKEN=%s\nCOMM_RADAR_NAMES_TOKEN=%s\nBRAIN_ALIASES_FILE=/tmp/cb-mau/aliases.yaml\n' \
  "$MCP_READ_TOKEN" "$NAMES_TOKEN" > /tmp/cb-mau/thu.env
CENTRAL_BRAIN_DIR=$PWD briefing/.venv/bin/brain-briefing --env-file /tmp/cb-mau/thu.env check-tokens --expect comm-radar
CENTRAL_BRAIN_DIR=$PWD briefing/.venv/bin/brain-briefing --env-file /tmp/cb-mau/thu.env aliases-sync
head -5 /tmp/cb-mau/aliases.yaml # bảng bí danh giả chép về qua API
```

## 4. Chạy thật

```bash
deploy/install-openclaw.sh                  # clone OpenClaw đúng tag, kiểm commit, pnpm build → vendor/openclaw
make init                                   # persona/, data/, lịch sử workspace, guard lần đầu
$EDITOR persona/USER.md persona/SOUL.md     # bạn là ai, giọng trợ lý
make check                                  # lint + test + cấu hình (chưa cần dịch vụ chạy)
make tokens                                 # gọi thử từng MCP: token đúng, chỉ đọc, đủ tool bản tin cần
make dry-digest                             # xem thử báo cáo cuối ngày (không gửi)
sudo deploy/install-units.sh --start        # systemd: gateway, guard, bản tin, sao lưu, giới hạn mạng ra
deploy/phone-setup.sh                       # tuỳ chọn: dịch vụ phone (lịch, lời nhắc iPhone)
make hardening && make egress-test          # kiểm toàn bộ + thử chặn mạng thật
```

Sau đó ghép App OpenClaw trên iPhone (`deploy/app-pair.sh`) và làm các thử nghiệm T3–T14 trong HARDENING.md mục 5.
Trước khi bật Gemini, kiểm payload gửi model theo HARDENING.md mục 1b.

## 5. Kiểm tra chạy đúng

```bash
make tokens                                          # mỗi nguồn đã cấu hình: ✓
systemctl status central-brain-gateway               # active (running)
systemctl status central-brain-maskproxy             # trạm che tên: active (running)
journalctl -u central-brain-maskproxy -n 5           # mỗi lượt gọi AI một dòng: cloud-masked / local-pass
systemctl list-timers 'central-brain-*'              # có aliases, digest, proactive, backup
ls -l data/aliases/aliases.yaml                      # bảng bí danh đã chép về từ comm-radar
make hardening                                       # không còn ✗
```

Trên App OpenClaw, nhắn "việc hôm nay": trợ lý trả lời và gọi được comm-radar.

## 6. Nối với các dự án khác

| Nguồn | URL trong `.env` | Token ở đây | Tạo ở dự án kia |
|---|---|---|---|
| comm-radar | cố định `127.0.0.1:8710` (cùng máy) | `COMM_RADAR_MCP_TOKEN` | `MCP_READ_TOKEN` trong `.env` |
| comm-radar (bí danh) | `COMM_RADAR_ALIASES_URL` (mặc định đúng) | `COMM_RADAR_NAMES_TOKEN` | `NAMES_TOKEN` trong `.env` |
| ví, đọc | `WALLET_MCP_URL=http://<máy ví>:8082/mcp` | `WALLET_MCP_TOKEN` | `docker exec -it wallet_mcp node mcp-admin.js token --email <email>` |
| ví, ghi | cùng URL | `WALLET_WRITE_MCP_TOKEN` | `… mcp-admin.js token --email <email> --write --privacy off` |
| health, đọc | `HEALTH_MCP_URL=http://<máy health>:8765/mcp` | `HEALTH_MCP_TOKEN` | `MCP_READ_TOKEN` trong `mcp/.env` |
| health, ghi | cùng URL | `HEALTH_WRITE_MCP_TOKEN` | `MCP_AUTH_TOKEN` trong `mcp/.env` |
| central-brain → comm-radar (việc tự nhận) | `COMM_RADAR_HANDOFF_URL` (mặc định `http://127.0.0.1:8710/internal/handoff`) | `COMM_RADAR_HANDOFF_TOKEN` (tuỳ chọn) | `HANDOFF_TOKEN` trong `.env` |
| central-brain → comm-radar (đề xuất prompt) | `COMM_RADAR_PROMPT_URL` (mặc định `http://127.0.0.1:8710`) | `COMM_RADAR_PROMPT_TOKEN` (tuỳ chọn) | `PROMPT_TUNE_TOKEN` trong `.env` |
| central-brain → comm-radar (dữ liệu cần lưu) | `COMM_RADAR_STORE_CATALOG_URL`, `COMM_RADAR_STORE_URL` (mặc định `http://127.0.0.1:8710/internal/store-catalog`, `…/store-items`) | `COMM_RADAR_STORE_TOKEN` (tuỳ chọn) | `STORE_TOKEN` trong `.env` |
| comm-radar → phone | comm-radar gọi `http://127.0.0.1:8720/remind` | `COMM_RADAR_REMIND_TOKEN` (phone-setup.sh tạo) | dán vào `IPHONE_REMIND_TOKEN` của comm-radar |

**Tên không có bí danh được gửi nguyên văn.** central-brain không có bảng bí danh riêng: tên có trong bảng chung (trang
`/aliases` của comm-radar) được thay bằng bí danh trước khi gửi model trên mây; tên không có trong bảng được gửi
**nguyên văn**. SĐT, email, số giấy tờ, số tài khoản vẫn được che. Chỉ khi chưa từng chép được bảng nào (comm-radar
không trả lời ngay từ đầu), central-brain mới chặn gửi model.

Ví và health ở máy khác thì mở cổng trên IP Tailscale bên đó và thêm đúng `host:cổng` vào danh sách host được phép
(`ALLOWED_HOSTS` của `wallet-mcp`, `MCP_ALLOWED_HOSTS` của health). Email dùng tạo token ví phải đăng nhập web ví ít nhất
một lần. Sau khi đổi token: `make tokens`, rồi `sudo systemctl restart central-brain-gateway`.

Các dự án chỉ nói chuyện với nhau qua API/MCP, không mở DB hay file của nhau.

## 7. Sự cố hay gặp

- `install-units.sh` dừng vì `PRIVATE_FINANCE_*`: đổi tên biến sang `WALLET_*` trong `.env`.
- `make tokens` báo ✗ "có tool ghi": token đọc của ví được tạo với `--write`. Tạo lại không có `--write`.
- `make tokens` báo 401 hoặc 403: token sai, hoặc `host:cổng` trong URL chưa có trong danh sách host được phép bên kia.
- Chủ thấy mã `NG-…` thay cho tên: thiếu `COMM_RADAR_NAMES_TOKEN`, hoặc comm-radar không chạy.
- Các lỗi khác: `journalctl -u central-brain-gateway -f` và HARDENING.md.
