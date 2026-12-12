# Quy tắc bắt buộc cho AI agent (Claude Code, Antigravity…)

Repo này CÔNG KHAI. Dữ liệu thật (bộ nhớ agent, persona, bản tin) chỉ nằm trên máy chủ.

## Không đọc dữ liệu thật

KHÔNG đọc, ghi, sao chép hay truy vấn:

- `data/`, `persona/`, `restore-*/`, `.env`, workspace và thư mục trạng thái của OpenClaw trên máy chủ
- file nhật ký payload / taint của alias-guard, bảng bí danh thật (`comm-radar/config/aliases.yaml` và bản chép `central-brain/data/aliases/`)
- bản sao lưu (`*.age`, `*.gpg`, thư mục `BACKUP_DIR`)

Không dùng đường vòng (script, gọi hàm của app trên dữ liệu thật, đổi tên đường dẫn, wildcard).
Bị chặn thì dừng lại và báo người dùng, không tìm cách khác.

Thay vào đó: xem dữ liệu qua MCP của từng dự án (đã ẩn danh); hiểu cấu trúc bằng mã nguồn;
kiểm thử bằng dữ liệu giả trong thư mục tạm, như các test hiện có.

## Giữ các lớp bảo vệ

- Không nới `deploy/hardening_check.py`, `FORBIDDEN_ENV`, `UnsetEnvironment=` của unit systemd hay danh sách tool ghi
  (`briefing/sources.toml`, `toolFilter` trong `openclaw.json`) nếu người dùng không yêu cầu rõ.
- alias-guard phải đóng khi lỗi: không đọc được bảng bí danh thì KHÔNG gửi gì ra model đám mây.

## Không đưa dữ liệu cá nhân vào git hay log

- Không commit tên người thật, số điện thoại, email, id chat, số tiền thật hay bí mật. Ví dụ dùng tên giả.
- Không ghi log tên người, số tiền hay nội dung tin nhắn; log chỉ ghi id nội bộ, số đếm, trạng thái.
- Thấy dữ liệu cá nhân hoặc bí mật đã nằm trong lịch sử git: báo người dùng, KHÔNG tự viết lại lịch sử.

## Chỉ nói chuyện với dự án khác qua API / MCP

Bốn dự án (central-brain, comm-radar, home-wallet / Ví (trước là private_finance), health_finwealth) là các thành phần riêng. Một thành phần
chỉ lấy hay gửi dữ liệu của thành phần khác qua API / MCP mà bên kia mở ra, có token riêng và quyền tối thiểu.
KHÔNG mở DB, file cấu hình, thư mục dữ liệu hay volume của dự án khác, kể cả chỉ đọc, kể cả làm "đường dự phòng".
Cần dữ liệu mà bên kia chưa có API: thêm API bên đó (chỉ đọc, đúng phạm vi cần) rồi gọi, không đọc thẳng file.
Ở đây: central-brain gọi MCP của comm-radar, Ví, Health, Finwealth, THP; bảng bí danh là bản chép riêng
(`data/aliases/`, lệnh `aliases-sync` qua `GET /internal/aliases`), không đọc `comm-radar/config/aliases.yaml`.
