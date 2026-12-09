# Phím tắt iPhone: đẩy lịch, lời nhắc, sức khoẻ lên máy nhà

Phím tắt chạy lúc máy đang mở khoá, gửi dữ liệu về máy nhà qua Tailscale (bật Tailscale trên iPhone). Máy nhà không đăng
nhập iCloud. Tên thao tác dưới đây là tên tiếng Anh trong app Phím tắt (gõ vào ô tìm thao tác là ra).

Cần có trước: URL và dòng `Bearer …` do `deploy/phone-setup.sh` in ra.

## 1. Tạo phím tắt "Đồng bộ Brain"

**Định dạng ngày:** mọi chỗ chèn ngày, bấm vào biến ngày → **Date Format: ISO 8601** → bật **Include ISO 8601 Time**.
Dấu ngăn giữa các phần là ` | ` (phím gạch đứng).

### Lịch
1. **Find Calendar Events** — bộ lọc: *Start Date* `is in the next` `7 days`.
2. **Repeat with Each** (kết quả trên).
3. Bên trong vòng lặp, **Text**: `[Repeat Item → Start Date] | [Repeat Item → End Date] | [Repeat Item → Title]`
4. Sau *End Repeat*: **Combine Text** `Repeat Results` bằng **New Lines**.
5. **Set Variable** tên `lich`.

### Lời nhắc
1. **Find Reminders** — bộ lọc: *Is Completed* `is` `false`.
2. **Repeat with Each** → **Text**: `[Repeat Item → Due Date] | [Repeat Item → Title]` (không có hạn thì phần đầu trống).
3. **Combine Text** → **Set Variable** `nhac`.

### Giấc ngủ
1. **Find Health Samples** — *Type* `is` `Sleep`, *Start Date* `is in the last` `2 days`.
2. **Repeat with Each** → **Text**: `[Repeat Item → Start Date] | [Repeat Item → End Date] | [Repeat Item → Value]`
3. **Combine Text** → **Set Variable** `ngu`.

### Số bước và nhịp tim nghỉ
1. **Find Health Samples** — *Type* `Steps`, *Start Date* `is today` → **Calculate Statistics**: `Sum` → **Set Variable** `buoc`.
2. **Find Health Samples** — *Type* `Resting Heart Rate`, *Start Date* `is today` → **Calculate Statistics**: `Average`
   → **Set Variable** `tim`.

### Gửi
**Get Contents of URL**
- URL: địa chỉ `…:8720/ingest`
- Method: **POST**
- Headers: `Authorization` = `Bearer …` (cả chữ `Bearer` và dấu cách)
- Request Body: **JSON**, 5 trường kiểu **Text**:

| Key | Giá trị |
|---|---|
| `calendar` | biến `lich` |
| `reminders` | biến `nhac` |
| `sleep` | biến `ngu` |
| `steps` | biến `buoc` |
| `resting_hr` | biến `tim` |

Thêm **Show Result** ở cuối rồi bấm chạy thử. Lần đầu iOS hỏi quyền đọc Lịch, Lời nhắc, Sức khoẻ và quyền gửi tới máy
chủ: cho phép. Kết quả đúng có dạng `Đã nhận 5 sự kiện; 3 lời nhắc; sức khoẻ: steps=…`. Nếu có chữ *sai định dạng* thì
xem lại phần định dạng ngày. Chạy ổn thì xoá **Show Result**.

So số bước với app Sức khoẻ: nếu cao hơn (iPhone và đồng hồ cùng đếm), trong **Find Health Samples** của số bước thêm
bộ lọc *Source* `is` đúng một thiết bị.

## 2. Cho tự chạy
Phím tắt → thẻ **Automation** → **+** → **App** → chọn một app mở mỗi sáng (vd Zalo), **Is Opened** → **Run Immediately**
→ chọn phím tắt "Đồng bộ Brain".

Muốn tắt thông báo mỗi lần chạy thì tắt **Notify When Run**.

## Chuyện gì xảy ra sau khi đẩy
- Lịch + lời nhắc: agent và bản tin sáng đọc được kể cả khi iPhone khoá (dữ liệu là bản của lần đẩy gần nhất).
- Sức khoẻ: lần đẩy đầu tiên từ 05:00 mỗi ngày, App OpenClaw nhận một tin *Sức khoẻ* (giấc ngủ đêm qua, nhịp tim nghỉ,
  số bước hôm qua). Tin do code soạn, không đưa cho mô hình AI lúc soạn.
