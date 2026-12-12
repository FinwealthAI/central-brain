# Cài cả hệ 4 dự án

Hướng dẫn chung: thứ tự cài, cổng, token nào tạo ở đâu và dán vào đâu, cách thử cả hệ bằng dữ liệu mẫu. Từng dự án có
`SETUP.md` riêng với các bước chi tiết; trang này chỉ nói phần nối giữa chúng.

| Dự án | Repo | Làm gì | Hướng dẫn |
|---|---|---|---|
| comm-radar | `FinwealthAI/comm-radar` | nghe tin nhắn, trích việc được giao | `SETUP.md` của repo |
| home-wallet (ví) | `FinwealthAI/private_finance` (sẽ đổi tên thành `home-wallet`) | sổ tài chính gia đình, bảo hiểm | `SETUP.md` của repo |
| health_finwealth | `FinwealthAI/health_finwealth` | hồ sơ sức khoẻ gia đình | `SETUP.md` của repo |
| central-brain | `FinwealthAI/central-brain` | trợ lý riêng, đọc 3 dự án trên | [../SETUP.md](../SETUP.md) |

## Quy tắc chung

- **Chỉ qua API.** Các dự án nói chuyện với nhau qua HTTP/MCP bằng token, không mở DB, file cấu hình hay thư mục của
  nhau, kể cả khi cùng máy.
- **Bảo hiểm chỉ ghi ở ví.** health_finwealth tự nhập lại từ ví qua MCP; central-brain chỉ đề xuất ghi qua MCP ghi của ví,
  có thẻ duyệt mỗi lần.
- **Mỗi MCP có hai loại token**: token đầy đủ cho bạn (Claude/Cursor) và token chỉ đọc cho thành phần tự động.
  central-brain dùng token chỉ đọc cho bản tin; token ghi chỉ dùng khi bạn yêu cầu.
- **Một bảng bí danh chung.** comm-radar giữ bảng tên thật → bí danh (sửa ở trang `/aliases` của comm-radar). central-brain,
  ví và health kéo về qua `GET /internal/aliases`, giữ bản sao khi comm-radar tắt. Thứ tự che tên giống nhau ở cả 4
  dự án: 1) bảng chung; 2) không có trong bảng thì bí danh riêng của dự án (comm-radar: tên chủ trong `me.aliases` →
  "TÔI"; ví, health: `MCP_MEMBER_ALIASES`; central-brain không có bảng riêng); 3) không ai đặt bí danh thì tên đi
  **nguyên văn** tới AI đám mây. Trùng tên thì bảng chung thắng. SĐT, email, số giấy tờ, số tài khoản, ngày sinh vẫn
  được che. Trang `/aliases` có mục "Tên chưa có bí danh" lấy từ tin gần đây. central-brain chỉ chặn gửi model khi
  chưa từng chép được bảng nào (comm-radar không trả lời ngay từ đầu), vì lúc đó không biết chủ đã đặt bí danh gì.
- Mọi phần riêng (khoá, token, tên, IP) nằm trong file không commit (`.env`, `config/*.yaml`, `import/`…), có bản
  `*.example` đi kèm.

## Sơ đồ

```
 comm-radar :8710 ──MCP + bí danh──┐
                                   ▼
 home-wallet MCP :8082 ──MCP──► central-brain ◄── App OpenClaw (iPhone, Tailscale)
        │                          ▲
        │ token dịch vụ            │ MCP
        ▼                          │
 health_finwealth :8765 ───────────┘
```

## Thứ tự cài

1. **comm-radar.** Tạo `MCP_READ_TOKEN`, `NAMES_TOKEN`. Kiểm `curl 127.0.0.1:8710/healthz`.
2. **home-wallet.** Chạy Firefly, tạo user và token Firefly, bật ví. Đăng nhập web ví một lần bằng email chủ, rồi tạo 3
   token MCP (bảng dưới).
3. **health_finwealth.** Dán token dịch vụ của ví vào `WALLET_MCP_TOKEN`, tạo `MCP_READ_TOKEN`, `MCP_AUTH_TOKEN`,
   tạo tài khoản quản trị, `./start.sh`.
4. **central-brain.** Dán các token của 3 dự án trên vào `.env`, `make tokens` phải ✓ hết, rồi cài dịch vụ.
5. **Phone (tuỳ chọn).** `deploy/phone-setup.sh` ở central-brain tạo `COMM_RADAR_REMIND_TOKEN`; dán sang
   `IPHONE_REMIND_TOKEN` của comm-radar, `make up` ở comm-radar.

Dự án nào chưa cài thì bỏ qua: central-brain để URL giữ chỗ `http://127.0.0.1:9/mcp` cho nguồn đó, health_finwealth để
trống `WALLET_MCP_TOKEN` (dùng sổ riêng của app).

## Cổng

| Dịch vụ | Cổng | Nghe ở | Ghi chú |
|---|---|---|---|
| comm-radar (web, MCP `/mcp`, API `/internal/*`) | 8710 | 127.0.0.1 + IP Tailscale | central-brain luôn gọi `127.0.0.1:8710`: **phải cùng máy** |
| Firefly III | 80 | 127.0.0.1 | chỉ cần lúc tạo user và token |
| ví, giao diện (wallet-ui) | 8081 | 127.0.0.1 (+ Tailscale qua override) | |
| ví, MCP (wallet-mcp) | 8082 | 127.0.0.1 (+ Tailscale qua override) | trong container là 8090 |
| health_finwealth (web + MCP `/mcp`) | 8765 | `MCP_HOST` | |
| central-brain gateway | 18789 | 127.0.0.1 | App vào qua `tailscale serve` |
| central-brain phone | 8720 | 127.0.0.1 | comm-radar gửi lời nhắc tới đây: **cùng máy** |
| central-brain trạm che tên | 8730 | 127.0.0.1 | mọi lượt gọi AI của gateway và lệnh prompt-tune (đề xuất prompt cho comm-radar) đi qua đây (Gemini che tên, LM Studio cho qua) |
| central-brain trang cài đặt | 8740 | 127.0.0.1 | cần `SETTINGS_WEB_PASSWORD`; mở qua `tailscale serve --https=8740` |

## Token: tạo ở đâu, dán vào đâu

| Token | Tạo ở | Dán vào |
|---|---|---|
| `MCP_READ_TOKEN` (comm-radar `.env`) | tự sinh | central-brain `COMM_RADAR_MCP_TOKEN` |
| `NAMES_TOKEN` (comm-radar `.env`) | tự sinh | central-brain `COMM_RADAR_NAMES_TOKEN` |
| `ALIASES_READ_TOKEN` (comm-radar `.env`, tuỳ chọn) | tự sinh | ví `COMM_RADAR_ALIASES_TOKEN` (`firefly-iii/.env`), health `COMM_RADAR_ALIASES_TOKEN` (`mcp/.env`) |
| token dịch vụ ví | `docker exec -it wallet_mcp node mcp-admin.js service --email <email-chủ> --label "Health Finwealth" --tools get_health_insurance_data` | health_finwealth `WALLET_MCP_TOKEN` |
| token đọc ví | `docker exec -it wallet_mcp node mcp-admin.js token --email <email-chủ> --label central-brain` | central-brain `WALLET_MCP_TOKEN` |
| token ghi ví | `docker exec -it wallet_mcp node mcp-admin.js token --email <email-chủ> --label central-brain-ghi --write --privacy off` | central-brain `WALLET_WRITE_MCP_TOKEN` |
| `MCP_READ_TOKEN` (health `mcp/.env`) | tự sinh | central-brain `HEALTH_MCP_TOKEN` |
| `MCP_AUTH_TOKEN` (health `mcp/.env`) | tự sinh | central-brain `HEALTH_WRITE_MCP_TOKEN` |
| `COMM_RADAR_REMIND_TOKEN` (central-brain `.env`) | `deploy/phone-setup.sh` | comm-radar `IPHONE_REMIND_TOKEN` |

URL trong `.env` bên dùng:

| Biến | Cùng máy | Máy khác qua Tailscale |
|---|---|---|
| health `WALLET_MCP_URL` | `http://127.0.0.1:8082/mcp` | `http://<IP máy ví>:8082/mcp` |
| central-brain `WALLET_MCP_URL` | `http://127.0.0.1:8082/mcp` | `http://<IP máy ví>:8082/mcp` |
| central-brain `HEALTH_MCP_URL` | `http://127.0.0.1:8765/mcp` | `http://<IP máy health>:8765/mcp` |
| ví `COMM_RADAR_ALIASES_URL` | `http://<IP Tailscale máy này>:8710/internal/aliases` (ví chạy trong Docker) | `http://<IP máy comm-radar>:8710/internal/aliases` |
| health `COMM_RADAR_ALIASES_URL` | `http://127.0.0.1:8710/internal/aliases` | `http://<IP máy comm-radar>:8710/internal/aliases` |

Gọi từ máy khác thì bên nhận phải mở cổng trên IP Tailscale và có đúng `host:cổng` trong danh sách host được phép:
`ALLOWED_HOSTS` của `wallet-mcp` (trong `firefly-iii/docker-compose.override.yml`), `MCP_ALLOWED_HOSTS` của health.

Sinh bí mật: `openssl rand -hex 32` hoặc `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`. Mỗi token một
giá trị riêng, không dùng lại giữa các dự án.

## Kiểm cả hệ sau khi cài

Ở central-brain:

```bash
make tokens        # mỗi nguồn: ✓ token đúng, chỉ đọc, đủ tool bản tin cần
make hardening     # cấu hình + dịch vụ + mạng ra
```

`make tokens` báo ✗ ở nguồn nào thì xem mục "Nối với các dự án khác" trong `SETUP.md` của dự án đó.

## Thử cả hệ bằng dữ liệu mẫu (không tài khoản, không Docker)

Dữ liệu bịa hết. Dùng để biết 4 dự án nối được với nhau trước khi điền tài khoản thật. Clone 4 repo cạnh nhau trong
`~/workspace` (thư mục ví đặt tên `home-wallet`), cài thư viện của từng dự án theo mục 3 trong `SETUP.md` của nó, rồi
mở 6 cửa sổ:

```bash
# 1. comm-radar mẫu ở cổng 8710 (central-brain chỉ tìm comm-radar ở cổng này)
cd ~/workspace/comm-radar
core/.venv/bin/python core/scripts/make_sample_db.py --out /tmp/he-mau/radar
(set -a; . /tmp/he-mau/radar/sample.env; set +a; HTTP_PORT=8710 core/.venv/bin/comm-radar serve)
```

```bash
# 2. ví mẫu: Firefly giả (cổng 8099)
cd ~/workspace/home-wallet/WalletUIClone
node scripts/sample-data.js --out /tmp/he-mau/vi --serve
```

```bash
# 3. ví mẫu: giao diện (cổng 18081)
cd ~/workspace/home-wallet/WalletUIClone
(set -a; . /tmp/he-mau/vi/sample.env; set +a; PORT=18081 node server.js)
```

```bash
# 4. ví mẫu: MCP (cổng 18082)
cd ~/workspace/home-wallet/WalletUIClone
(set -a; . /tmp/he-mau/vi/sample.env; set +a; PORT=18082 WALLET_UI_URL=http://127.0.0.1:18081 node mcp-server.js)
```

```bash
# 5. health mẫu (cổng 8799), đọc bảo hiểm từ MCP ví mẫu bằng token dịch vụ tạo trên DB ví mẫu
cd ~/workspace/health_finwealth/mcp
.venv/bin/python scripts/tao_db_mau.py --out /tmp/he-mau/health
TOKEN_VI=$(cd ~/workspace/home-wallet/WalletUIClone && WALLET_DB_FILE=/tmp/he-mau/vi/wallet-ui.db \
  node mcp-admin.js service --email a@example.com --label "Health Finwealth" --tools get_health_insurance_data \
  | awk '/^TOKEN/{getline; print $1}')
(set -a; . /tmp/he-mau/health/env.sh; set +a; WALLET_MCP_URL=http://127.0.0.1:18082/mcp \
 WALLET_MCP_TOKEN=$TOKEN_VI .venv/bin/python -m health_finwealth.web)
```

Cửa sổ 6: central-brain kiểm token của cả 3 nguồn và chép bảng bí danh. Ba file mẫu dùng chung tên `MCP_READ_TOKEN`
nên lấy từng giá trị bằng `grep`:

```bash
cd ~/workspace/central-brain
val() { grep "^$2=" "$1" | cut -d= -f2-; }
{
  echo "COMM_RADAR_MCP_TOKEN=$(val /tmp/he-mau/radar/sample.env MCP_READ_TOKEN)"
  echo "COMM_RADAR_NAMES_TOKEN=$(val /tmp/he-mau/radar/sample.env NAMES_TOKEN)"
  echo "WALLET_MCP_URL=http://127.0.0.1:18082/mcp"
  echo "WALLET_MCP_TOKEN=$(val /tmp/he-mau/vi/sample.env MCP_TOKEN_STRICT)"
  echo "HEALTH_MCP_URL=http://127.0.0.1:8799/mcp"
  echo "HEALTH_MCP_TOKEN=$(val /tmp/he-mau/health/env.sh MCP_READ_TOKEN)"
  echo "BRAIN_ALIASES_FILE=/tmp/he-mau/cb-aliases.yaml"
} > /tmp/he-mau/cb.env
B="env CENTRAL_BRAIN_DIR=$PWD briefing/.venv/bin/brain-briefing --env-file /tmp/he-mau/cb.env"
$B check-tokens --expect comm-radar --expect private-finance --expect health
$B aliases-sync && head -3 /tmp/he-mau/cb-aliases.yaml
```

Kết quả đúng: ba dòng ✓ cho `comm-radar`, `private-finance`, `health`; bảng bí danh giả chép về được. Trang Bồi thường
của health mẫu (`http://127.0.0.1:8799`, `nha_mau` / `matkhau-mau-1`) ghi "lấy từ Finwealth — 1 hồ sơ bồi thường của 1
hợp đồng", tức là đã đọc được MCP ví mẫu. Hai bộ mẫu bịa tên khác nhau nên trang báo hợp đồng chưa khớp với ai: đó là
bình thường. Log của comm-radar mẫu có lỗi gọi LLM cũng bình thường (bộ mẫu không có LLM). Dừng: Ctrl+C ở
từng cửa sổ, `rm -rf /tmp/he-mau`.

Phần không thử được bằng dữ liệu mẫu: Docker (Firefly thật, connector tin nhắn), OpenClaw và App, systemd, LLM trên máy,
đăng nhập Telegram/WhatsApp/Zalo/Gmail. Các phần đó kiểm theo mục "Kiểm tra chạy đúng" trong `SETUP.md` của từng dự án.
