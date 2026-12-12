# masking-proxy — trạm che tên

Trạm nhỏ (Node, không thư viện ngoài) chạy trên máy, đứng trước **mọi** lượt gọi AI của gateway OpenClaw. Dịch vụ
systemd: `central-brain-maskproxy`, nghe `127.0.0.1:8730`.

| Tuyến | Đi tới | Xử lý |
|---|---|---|
| `/gemini/…` | `https://generativelanguage.googleapis.com/…` | **che** rồi mới gửi; trả lời đổi bí danh → tên |
| `/local/<tên>/…` | địa chỉ trong `MASK_PROXY_LOCAL_UPSTREAMS` | cho qua **nguyên văn** khi IP thật là máy này / mạng nhà; không phải thì che như đám mây |

- **Che bằng đúng bộ che của alias-guard** (`plugins/alias-guard`): bảng bí danh chung → bí danh dự án → tên thật;
  SĐT, email, số giấy tờ, số thẻ/tài khoản, ngày sinh, mã y tế, biển số; nội dung khối `<file>`; tên tài khoản và tên
  máy. Một nơi giữ quy tắc, không chép.
- **Vì sao cần, khi đã có alias-guard**: alias-guard là hook trong OpenClaw. Tác vụ phụ (đặt tên phiên, tóm tắt tiến
  độ) không đi qua hook đó, nên trước đây phải ép chạy cục bộ. Trạm nằm ngoài OpenClaw, nên mọi yêu cầu (kể cả tác vụ
  phụ, và những đường OpenClaw thêm sau này) đều bị che, và gateway không còn đường tự ra Google (egress chỉ mở cho trạm).
- **"Cục bộ" kiểm bằng IP, không tin tên**: loopback, 10/8, 172.16/12, 192.168/16, link-local, IPv6 ULA. Tailscale
  (100.64/10, fd7a:115c:a1e0::/48) KHÔNG tính (có thể là VPS), trừ khi ghi trong `MASK_PROXY_TRUSTED_NETS`. Tên phân
  giải ra nhiều IP thì tất cả phải cục bộ. Kết nối đúng IP đã kiểm.
- **Chặn khi không chắc**: bảng bí danh thiếu/lỗi, thân không phải JSON, tuyến lạ, đường dẫn có `..` → trả lỗi, không
  gửi gì. Model trên máy vẫn chạy khi bảng lỗi (không cần che).
- **Trả lời**: chỉ phần chữ (`parts[].text`) được đổi bí danh → tên, kể cả luồng SSE bị cắt giữa bí danh. Tham số gọi
  tool giữ bí danh (như alias-guard hiện nay). Tắt: `MASK_PROXY_RESTORE=0`.
- **Nhật ký** (`journalctl -u central-brain-maskproxy`): mỗi lượt một dòng JSON — tuyến, cách xử lý (`cloud-masked`,
  `local-pass`, `local-not-local-masked`, `blocked:<lý do>`), model, mã trả về, số byte, số chuỗi đã đổi. Không ghi nội
  dung, header, query (khoá API).
- **Kiểm tra payload thật**: đặt `CENTRAL_BRAIN_PAYLOAD_AUDIT=<file.jsonl>` cho unit (drop-in tạm), rồi
  `deploy/privacy_audit.py <file>`. `make hardening` báo ✗ khi còn bật.

Biến (đặt trong `.env`, `install-units.sh` chép vào unit; trạm không đọc `.env`):

| Biến | Mặc định | |
|---|---|---|
| `MASK_PROXY_LOCAL_UPSTREAMS` | `lmstudio=http://127.0.0.1:1234` | `tên=URL`, cách nhau dấu phẩy; tên khớp `/local/<tên>/` trong `config/openclaw.json` |
| `MASK_PROXY_TRUSTED_NETS` | (trống) | dải thêm được coi là cục bộ, vd máy LM Studio trong nhà qua Tailscale `100.x.y.z/32` |
| `IMAGE_MODE` | `local` | `local`: trạm gỡ mọi ảnh khỏi yêu cầu gửi Gemini (lớp thứ hai sau alias-guard); `cloud`, `auto` như alias-guard |

Test: `cd masking-proxy && node --test` (dữ liệu giả, máy chủ AI giả trên 127.0.0.1; không cần thư viện).
