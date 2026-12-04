# central-brain

Trợ lý riêng trên tinphan-pc: **OpenClaw** (bản build từ mã nguồn, khoá chặt) nói chuyện với chủ qua **Brain Bot**
(Telegram), suy nghĩ bằng **LLM cục bộ** (Ollama, qwen3:14b), đọc dữ liệu qua các **MCP chỉ đọc**:

| Nguồn | Địa chỉ | Dữ liệu |
|---|---|---|
| comm-radar | 127.0.0.1:8710/mcp | việc người khác giao qua Telegram/WhatsApp/Zalo |
| finwealth | https://finwealth.vn/api/mcp/ | bản tin, thị trường, danh mục |
| private-finance | Tailscale :8090/mcp | ví cá nhân: sắp đến hạn, thẻ, ngân sách, nợ, mục tiêu |
| health | Tailscale :8765/mcp | hồ sơ sức khoẻ gia đình (ẩn danh) |
| thp | Tailscale :8770/mcp (máy chủ sonic) | Trợ lý danh mục: việc cần xử lý với khách, sự kiện, sở hữu ≥ 5% |

Quy ước MCP nội bộ: mỗi server có **token đầy đủ** (cho chủ dùng qua Claude/Cursor) và **token chỉ đọc** (cho
central-brain) — server chỉ liệt kê tool đọc cho token chỉ đọc. comm-radar: `MCP_READ_TOKEN`; health: `MCP_READ_TOKEN`;
ví: token tạo không có `--write`; thp: chỉ có tool đọc (`THP_MCP_TOKEN`). `make tokens` từ chối mọi token còn thấy tool ghi.

Bản tin sáng (07:30) và tổng kết tuần (20:00 Chủ nhật) **không** dùng cron của OpenClaw: `brain-briefing` (Python)
gọi đúng danh sách tool trong `briefing/sources.toml`, LLM cục bộ chỉ tóm tắt, nguồn nào lỗi được ghi ở cuối tin.

An ninh: đọc [HARDENING.md](HARDENING.md) — mô hình đe doạ, guard chống đầu độc bộ nhớ, giới hạn mạng, thử nghiệm.

## Cấu trúc

```
config/openclaw.json      cấu hình OpenClaw (JSON5, chỉ ${VAR}, quyền 600)
briefing/                 brain-briefing: bản tin, check-tokens, guard (Python, có test)
skills/                   skill cho agent (bản tin theo yêu cầu) — ngoài workspace, agent không sửa được
templates/                mẫu file nhân cách + MEMORY.md
deploy/                   cài đặt, systemd, egress, sao lưu/khôi phục, hardening_check
persona/      (gitignore) bản gốc file nhân cách — CHỦ sửa ở đây
data/         (gitignore) state/ (OpenClaw), workspace/ (agent), workspace.git/ (lịch sử), guard/
vendor/       (gitignore) mã nguồn OpenClaw đã build
```

## Cài lần đầu (tinphan-pc)

Cần: Node **24.22.1+** hoặc **26.12.1+** (có corepack), Python 3.12, git, Ollama đã `ollama pull qwen3:14b`,
comm-radar đang chạy, `age` (sao lưu).

```bash
make venv                                   # briefing/.venv
deploy/install-openclaw.sh                  # clone tag v2026.12.1, kiểm commit 6a27c358…, pnpm build → vendor/openclaw
cp .env.example .env && chmod 600 .env      # điền: token gateway, Brain Bot, owner id, token MCP chỉ đọc, BACKUP_*
make init                                   # persona/, data/, lịch sử workspace, guard lần đầu
$EDITOR persona/USER.md persona/SOUL.md     # guard tự áp dụng vào workspace
make check                                  # lint + test + cấu hình (không cần dịch vụ chạy)
make tokens                                 # token MCP chỉ đọc + đủ tool bản tin cần
make dry-morning                            # xem thử bản tin (không gửi)
sudo deploy/install-units.sh --start        # systemd: gateway, guard, bản tin, sao lưu, giới hạn mạng
make hardening && make egress-test          # kiểm toàn bộ + thử chặn mạng thật
```

Sau đó làm các thử nghiệm T3–T14 trong HARDENING.md mục 5.

## Hằng ngày

| Việc | Lệnh |
|---|---|
| Trạng thái | `systemctl status central-brain-gateway` · `systemctl list-timers 'central-brain-*'` |
| Log | `journalctl -u central-brain-gateway -f` · `journalctl -u 'central-brain-briefing@*'` |
| Gửi bản tin ngay | `sudo systemctl start central-brain-briefing@morning` |
| Sửa nhân cách | sửa `persona/*.md` (guard áp dụng trong vài giây, báo ✓) |
| Xem lịch sử bộ nhớ | `git --git-dir=data/workspace.git --work-tree=data/workspace log -p -- MEMORY.md memory/` |
| Sao lưu ngay | `sudo systemctl start central-brain-backup` |
| Khôi phục (thử mỗi tháng) | `deploy/restore.sh --identity KHOÁ_AGE central-brain-….tar.age` |
| Sau khi sửa cấu hình | `make check && sudo systemctl restart central-brain-gateway && make hardening` |

Lỗi của bất kỳ dịch vụ nào (`central-brain-*`) → tin ⚠️ qua Brain Bot.
