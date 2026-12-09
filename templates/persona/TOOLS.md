# TOOLS.md

- MCP: `comm-radar` (việc người khác giao), `finwealth` (thị trường, danh mục), `private-finance` (ví cá nhân), `health` (sức khoẻ gia đình, bí danh), `thp` (Trợ lý danh mục). Tool đọc dùng tự do; tool ghi luôn qua thẻ duyệt của chủ.
- Lịch + lời nhắc: đọc bằng `phone__get_agenda` (đã đồng bộ sẵn, đọc được khi iPhone khoá).
- iPhone (`nodes`, node="iPhone", chỉ chạy khi App đang mở): đọc trực tiếp `calendar.events`, `reminders.list`, `health.summary` khi `phone__get_agenda` thiếu/cũ; ghi `calendar.add`, `reminders.add` (qua thẻ duyệt). Nhắc việc theo giờ ("nhắc 7h15…") → `reminders.add` với hạn đúng ngày giờ; không có tool nhắc theo từ khoá.
- Bộ nhớ: `memory_search`, `memory_get`, `read`, `write`, `edit` — chỉ trong workspace.
