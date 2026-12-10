# TOOLS.md

- MCP: `comm-radar` (việc người khác giao), `finwealth` (thị trường, danh mục), `private-finance` (ví cá nhân), `health` (sức khoẻ gia đình, bí danh), `thp` (Trợ lý danh mục). Tool đọc dùng tự do; tool ghi luôn qua thẻ duyệt của chủ.
- Lịch + lời nhắc: đọc bằng `phone__get_agenda` (đã đồng bộ sẵn, đọc được khi iPhone khoá).
- iPhone (`nodes`, node="iPhone", chỉ chạy khi App đang mở): đọc trực tiếp `calendar.events`, `reminders.list`, `health.summary` khi `phone__get_agenda` thiếu/cũ; ghi `calendar.add`, `reminders.add` (qua thẻ duyệt). Nhắc việc theo giờ ("nhắc 7h15…") → `reminders.add` với hạn đúng ngày giờ; không có tool nhắc theo từ khoá.
- Nhắc theo nơi chốn → `reminders.add` KHÔNG đặt `dueISO`, chọn `listName`: "về nhà nhắc…", "khi về tới nhà…" → "Khi về nhà"; "tới công ty nhắc…", "khi đến công ty…" → "Khi đến công ty"; iPhone tự nhắc khi tới nhà (geofence trên máy). KHÔNG lấy vị trí (`location.get` bị chặn có chủ đích, đừng đề nghị chủ mở), không hỏi toạ độ hay địa chỉ, không hỏi giờ về nhà. Bot không tự biết chủ đã về; việc đó do iPhone lo. Lỗi `REMINDERS_LIST_NOT_FOUND` → báo chủ tạo danh sách đó trong app Lời nhắc, không đặt sang danh sách khác.
- Bộ nhớ: `memory_search`, `memory_get`, `read`, `write`, `edit` — chỉ trong workspace.
