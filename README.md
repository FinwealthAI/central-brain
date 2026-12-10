# central-brain

Trợ lý riêng trên tinphan-pc: **OpenClaw** (bản build từ mã nguồn) — **một agent duy nhất** nói chuyện với chủ qua
**App OpenClaw** (iPhone, qua Tailscale), suy nghĩ bằng **Gemini API** (`gemini-4-hydrogen`, khoá project trả phí; nén
hội thoại `gemini-3.8-flash`) với **LM Studio cục bộ** làm dự phòng và cho việc phụ (đặt tên phiên, tóm tắt tiến độ).

Plugin **alias-guard** đứng giữa agent và thế giới:
- **Bí danh**: tên thật trong bảng (dùng chung với comm-radar), SĐT, email, số giấy tờ/tài khoản, tên tài khoản và tên
  máy được thay trước khi gửi Gemini; tin trả lời chủ được đổi bí danh về tên.
- **Chính sách tool** (`plugins/alias-guard/policy.mjs`): đọc → tự do; ghi **bộ nhớ / tính cách** → không hỏi, có
  trong **báo cáo cuối ngày 21:00**; mọi **hành động** (thêm lịch/lời nhắc, ghi vào MCP…) → **thẻ duyệt trên App**;
  file quy tắc (AGENTS/TOOLS/HEARTBEAT/BOOTSTRAP), `skills/` → chặn.
- Luôn hỏi dù sau này nới lỏng: việc **ra ngoài / không rút lại được** (gửi cho người khác, xoá, tiền — thẻ mức
  `critical`) và việc trong lượt mà agent **vừa đọc dữ liệu do người khác viết** (comm-radar, tin tức — thẻ ghi rõ lý do).

Không có `BRAIN_GEMINI_KEY` thì chạy hoàn toàn bằng LM Studio.

| Nguồn | Địa chỉ | Dữ liệu |
|---|---|---|
| comm-radar | 127.0.0.1:8710/mcp | việc người khác giao qua Telegram/WhatsApp/Zalo |
| finwealth | https://finwealth.vn/api/mcp/ | bản tin, thị trường, danh mục |
| private-finance | Tailscale :8090/mcp | ví cá nhân: sắp đến hạn, thẻ, ngân sách, nợ, mục tiêu |
| health | Tailscale :8765/mcp | hồ sơ sức khoẻ gia đình (ẩn danh) |
| thp | Tailscale :8770/mcp (máy chủ sonic) | Trợ lý danh mục: việc cần xử lý với khách, sự kiện, sở hữu ≥ 5% |

Quy ước MCP nội bộ: mỗi server có **token đầy đủ** (cho chủ dùng qua Claude/Cursor) và **token chỉ đọc** (cho
central-brain). Giai đoạn 1 (12/2026): central-brain vẫn dùng token chỉ đọc; agent thấy tool nào là do
`toolFilter.include` (danh sách trắng) trong `config/openclaw.json`. Mở một tool ghi = thêm vào `toolFilter.include`
+ đổi sang token có quyền ghi; mỗi lần gọi vẫn qua thẻ duyệt. `make tokens` hiện còn từ chối token thấy tool ghi —
nới khi mở tool ghi đầu tiên.

**Hai tầng duyệt, khác nhau:** comm-radar duyệt *việc có thật không* (`candidate → open`, chưa thực thi gì);
central-brain duyệt *từng hành động với thông số cụ thể* (thẻ trên App). Nhận/bỏ việc chỉ làm ở comm-radar.

**Bản tin sáng 07:00** = cron của OpenClaw (job "Bản tóm tắt buổi sáng") chạy trên agent main, đi qua alias-guard như
mọi lượt chat; nội dung yêu cầu mẫu ở `config/morning-cron-prompt.txt`. Trong cron không có ai duyệt → mọi hành động bị
chặn. **Báo cáo cuối ngày 21:00** (`brain-briefing digest`): bộ nhớ / tính cách / ghi chú agent đã đổi, nguyên văn,
⚠ cho những lần ghi ngay sau khi agent đọc dữ liệu người khác.

**Nhắc chủ động** (`brain-briefing proactive`, timer 5 phút, code thuần không LLM). Gửi ngay: việc comm-radar có hạn
trong 5 giờ tới; hai lịch trùng giờ (nhắc đừng nhận thêm lịch vào khung đó); 12:00 ngày thường tiền cổ tức về hôm nay
mà chưa thấy nhắn soạn chứng từ rút trong Zalo Linh / Viber "THP Team Cu li" (`PROACTIVE_CASH_CHATS`, chat phải bật
"Ra MCP" trong comm-radar); 15:00 tiền/CP cổ tức THP về hôm nay hoặc đã về mà DB chưa ghi (trước khi chạy báo cáo THP).
**Tin tối 21:00**, chỉ gửi khi có mục: việc tồn hôm nay (comm-radar hạn tới hết hôm nay, lời nhắc iPhone tới hạn), sinh
nhật / giỗ / cưới trong lịch trước 3 ngày, tin duyệt bồi thường bảo hiểm (gợi ý ghi vào private-finance), tin gấp vượt
giới hạn. Giờ yên lặng 22:00–07:00 giữ tin gấp tới 07:00; tối đa 8 tin gấp/ngày (`PROACTIVE_QUIET_HOURS=22:00-07:00`,
`PROACTIVE_DAILY_MAX=8` trong .env).
Mỗi điều kiện báo một lần (`data/notify/proactive.json`). Xem thử: `make dry-proactive`.

**Lịch, lời nhắc, sức khoẻ khi iPhone khoá** (`brain-briefing phone-serve`, 127.0.0.1:8720): Phím tắt iPhone đẩy dữ
liệu lên lúc đang mở khoá ([hướng dẫn](docs/phim-tat-iphone.md)), cộng Google Calendar qua iCal bí mật. Agent chỉ đọc
lịch + lời nhắc (`phone__get_agenda`); số sức khoẻ không qua LLM — code tự gửi vào App.

**Thông báo iPhone**: có tin mới trong chat (bản tin sáng, báo cáo cuối ngày, sức khoẻ, cảnh báo) → iPhone hiện thông
báo chung chung "Có tin mới — mở OpenClaw để xem", không kèm nội dung. Đi qua trạm chuyển tiếp cục bộ để Gateway vẫn
bị khoá mạng ([HARDENING.md mục 4b](HARDENING.md)).

An ninh: đọc [HARDENING.md](HARDENING.md) — mô hình đe doạ, guard chống đầu độc bộ nhớ, giới hạn mạng, thử nghiệm.

## Cấu trúc

```
config/openclaw.json      cấu hình OpenClaw (JSON5, chỉ ${VAR}, quyền 600)
briefing/                 brain-briefing: guard, báo cáo cuối ngày, check-tokens, dịch vụ phone (Python, có test)
plugins/alias-guard/      plugin OpenClaw: bí danh quanh mọi yêu cầu model + chính sách tool/thẻ duyệt (node --test)
skills/                   skill cho agent (bản tin theo yêu cầu) — ngoài workspace, agent không sửa được
templates/                mẫu file nhân cách + MEMORY.md
deploy/                   cài đặt, systemd, egress, sao lưu/khôi phục, hardening_check
persona/      (gitignore) bản gốc file nhân cách — CHỦ sửa ở đây
data/         (gitignore) state/ (OpenClaw), workspace/ (agent), workspace.git/ (lịch sử), guard/
vendor/       (gitignore) mã nguồn OpenClaw đã build
```

## Cài lần đầu (tinphan-pc)

Cần: Node **24.22.1+** hoặc **26.12.1+** (có corepack), Python 3.12, git, LM Studio đã tải qwen/qwen4-35b-a3b,
comm-radar đang chạy (có `config/aliases.yaml`), `age` (sao lưu); tuỳ chọn: khoá Gemini API của project đã bật thanh
toán (KHÔNG `/login google`).

```bash
make venv                                   # briefing/.venv
deploy/install-openclaw.sh                  # clone tag v2026.12.1, kiểm commit 6a27c358…, pnpm build → vendor/openclaw
cp .env.example .env && chmod 600 .env      # điền: token gateway, token MCP chỉ đọc, BACKUP_*,
                                            #   BRAIN_GEMINI_KEY (để trống = chỉ LM Studio)
make init                                   # persona/, data/, lịch sử workspace, guard lần đầu
$EDITOR persona/USER.md persona/SOUL.md     # guard tự áp dụng vào workspace
make check                                  # lint + test + cấu hình (không cần dịch vụ chạy)
make tokens                                 # token MCP chỉ đọc + đủ tool bản tin cần
make dry-digest                             # xem thử báo cáo cuối ngày (không gửi)
sudo deploy/install-units.sh --start        # systemd: gateway, guard, bản tin, sao lưu, giới hạn mạng
make hardening && make egress-test          # kiểm toàn bộ + thử chặn mạng thật
```

Sau đó làm các thử nghiệm T3–T14 trong HARDENING.md mục 5, và kiểm payload gửi model (HARDENING.md mục 1b) trước
khi bật Gemini.

## Hằng ngày

| Việc | Lệnh |
|---|---|
| Trạng thái | `systemctl status central-brain-gateway` · `systemctl list-timers 'central-brain-*'` |
| Log | `journalctl -u central-brain-gateway -f` · `journalctl -u 'central-brain-briefing@*'` |
| Bản tin sáng | App OpenClaw → Automations → "Bản tóm tắt buổi sáng" (chạy ngay / sửa giờ) |
| Nhắc chủ động | xem thử (không gửi): `make dry-proactive` · log: `journalctl -u central-brain-proactive` |
| Báo cáo cuối ngày ngay | `sudo systemctl start central-brain-digest` · xem thử: `make dry-digest` |
| Thẻ duyệt | App hiện thẻ khi agent muốn hành động; không thấy thẻ thì gõ `/approve <mã>`. Log: `journalctl -u central-brain-gateway \| grep "alias-guard: \(xin duyệt\|CHẶN\)"` |
| Sửa quy tắc / nhân cách | sửa `persona/*.md` (guard áp dụng trong vài giây, báo ✓). AGENTS/TOOLS/HEARTBEAT/BOOTSTRAP: agent không sửa được; SOUL/USER/IDENTITY: agent tự cập nhật được, bản chủ sửa ở persona/ đè lên |
| Tên người lạ (NG-/TC-xxxxx) | comm-radar tự đặt mã; tin gửi chủ tự đổi về tên (alias-guard hỏi `/internal/alias-names` bằng `COMM_RADAR_NAMES_TOKEN`), Gemini chỉ thấy mã. Không cần sửa tay |
| Thêm bí danh | sửa `../comm-radar/config/aliases.yaml` (alias-guard và comm-radar tự nạp lại); thử: `docker compose exec core comm-radar aliases --test "…"` |
| Kiểm payload gửi model | HARDENING.md mục 1b → `python3 -I deploy/privacy_audit.py payload.jsonl` |
| Xem lịch sử bộ nhớ | `git --git-dir=data/workspace.git --work-tree=data/workspace log -p -- main/MEMORY.md main/memory/ MEMORY.md memory/` |
| Sao lưu ngay | `sudo systemctl start central-brain-backup` |
| Khôi phục (thử mỗi tháng) | `deploy/restore.sh --identity KHOÁ_AGE central-brain-….tar.age` |
| Sau khi sửa cấu hình | `make check && sudo systemctl restart central-brain-gateway && make hardening` |

Lỗi của bất kỳ dịch vụ nào (`central-brain-*`) → tin ⚠️ vào App OpenClaw.
