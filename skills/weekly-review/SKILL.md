---
name: weekly-review
description: "Tổng kết tuần theo yêu cầu: việc xong/còn mở, tài chính, ưu tiên tuần tới. Dùng khi chủ hỏi 'tổng kết tuần', 'tuần này thế nào'."
metadata: { "openclaw": { "emoji": "📊" } }
---

# Tổng kết tuần

Gọi ĐÚNG các công cụ sau, theo thứ tự, mỗi cái một lần. Cái nào lỗi thì ghi lại tên và đi tiếp.

1. `comm-radar__list_tasks` với status="active", limit=50
2. `comm-radar__list_tasks` với status="done", limit=30
3. `private-finance__get_financial_overview`
4. `private-finance__get_budgets`
5. `private-finance__get_debts`
6. `private-finance__get_goals`

Trả lời văn bản thuần, tối đa ~40 dòng, theo nhóm:
CÔNG VIỆC (đã xong bao nhiêu, còn mở bao nhiêu, việc quá hạn/tồn lâu) ·
TÀI CHÍNH (ngân sách vượt, nợ, tiến độ mục tiêu) · TUẦN TỚI (tối đa 3 ưu tiên, chỉ dựa trên dữ liệu).
Cuối cùng một dòng "Thiếu: …" liệt kê công cụ lỗi (nếu có).

Không tự ghi gì vào bộ nhớ trong lúc tổng kết. Bản tổng kết tự động tối Chủ nhật đã kèm thay đổi bộ nhớ nguyên văn.
