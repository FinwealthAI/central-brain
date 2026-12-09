### 1. LỖI NGHIÊM TRỌNG

1. **`deploy/pushrelay.py:36, 45-51, 170-201` — Không kiểm tra nội dung JSON và không giới hạn kích thước header chuyển tiếp (lỗ hổng rò rỉ dữ liệu ra ngoài)**
   - **Mô tả:** `pushrelay.py` là lớp ranh giới bảo mật duy nhất ngoài Gateway, nhưng không hề parse JSON (`json.loads`), không kiểm tra/giới hạn các trường trong payload 8 KB, và không giới hạn độ dài giá trị của 5 header trong `FORWARD_HEADERS` (mỗi dòng header trong `http.server` tối đa 64 KB → tới ~320 KB/yêu cầu). Nguyên tắc "chỉ gửi thông báo chung chung, không kèm nội dung tin" chỉ nằm ở `brain-briefing`, hoàn toàn không được cưỡng chế tại trạm chuyển tiếp.
   - **Kịch bản gây lỗi cụ thể:**
     - Nếu OpenClaw Gateway (hiện tại hoặc sau khi nâng cấp) tự gửi thông báo đẩy kèm đoạn trích tin nhắn/dữ liệu tài chính/sức khoẻ, `pushrelay.py` chuyển thẳng nguyên văn tới `ios-push-relay.openclaw.ai` và Apple APNs.
     - Nếu agent bị prompt injection hoặc một plugin trong Gateway bị chiếm gửi `POST https://ios-push-relay.openclaw.ai/v1/push/send`, kẻ tấn công có thể nhồi dữ liệu nhạy cảm vào 8 KB body hoặc ~320 KB trong 5 header `authorization` / `x-openclaw-gateway-*` (kể cả không có token hợp lệ, gói tin vẫn rời máy lên máy chủ ngoài trước khi upstream trả `401`), tốc độ lên tới ~3,2 MB/phút.
   - **Cách sửa:** Giới hạn chặt độ dài và ký tự cho từng header trong `FORWARD_HEADERS` (vd ASCII in được `0x20–0x7E`, không CR/LF, tối đa ≤ 512 byte; `x-openclaw-gateway-signed-at-ms` chỉ gồm chữ số; `content-type` khớp đúng `application/json`). Parse body bằng `json.loads` (từ chối nếu không phải JSON object hợp lệ), chỉ cho phép đúng tập khoá giao thức `/v1/push/send`, giảm `MAX_BODY` (vd 1–2 KB), và cưỡng chế ngay tại trạm rằng nội dung thông báo (`aps.alert.body`) khớp câu cố định / tiêu đề ngắn (≤ 60 ký tự).

2. **`deploy/pushrelay.py:113, 191-203` — Rò rỉ `authorization` token vào log/journald khi `putheader` ném `ValueError`**
   - **Mô tả:** `do_POST` chép thẳng giá trị các header (gồm `authorization`) vào `fwd` rồi truyền sang `http.client.HTTPSConnection.request()` → `putheader()`. Nếu giá trị header chứa ký tự không hợp lệ (như CR/LF hoặc ký tự điều khiển), `putheader()` ném `ValueError("Invalid header value '<giá trị gốc>'")`. Khối `except` ở dòng 202 chỉ bắt `(OSError, http.client.HTTPException, ssl.SSLError)` nên `ValueError` không được bắt; `ThreadingHTTPServer.handle_error()` in toàn bộ traceback kèm nguyên văn giá trị `authorization` ra `stderr` (journald), vi phạm trực tiếp yêu cầu không ghi token vào log.
   - **Kịch bản gây lỗi cụ thể:** Một yêu cầu cục bộ (hoặc lỗi tạo header từ Gateway) gửi `Authorization` chứa ký tự bất hợp lệ → `putheader` ném `ValueError` chứa nguyên token → journald ghi lại token dạng chữ rõ.
   - **Cách sửa:** Xác thực ký tự hợp lệ (chỉ ASCII in được, không `\r`/`\n`) cho mọi giá trị trong `fwd` trước khi gọi `forward()`, đồng thời ghi đè `RelayServer.handle_error()` để không bao giờ in traceback hay dữ liệu yêu cầu ra `stderr`.

3. **`briefing/brain_briefing/cronwatch.py:46-56` — Cập nhật mốc `lastRunAtMs` trước khi kiểm tra giao tin hoàn tất → mất thông báo vĩnh viễn**
   - **Mô tả:** Dòng 47 gán `new_state[job_id] = last` vô điều kiện trước cả khi kiểm tra `last <= seen` (dòng 52) và trước khi kiểm tra `lastRunStatus == "ok"` / `lastDelivered is True` (dòng 54).
   - **Kịch bản gây lỗi cụ thể:**
     - Timer `cron-notify` chạy đúng lúc tác vụ định kỳ đã ghi `lastRunAtMs` nhưng chưa chạy xong hoặc chưa giao xong vào chat (`lastRunStatus != "ok"` hoặc `lastDelivered` chưa là `True`) → `cronwatch` bỏ qua thông báo nhưng vẫn lưu `last` vào `data/notify/cron.json`. Lượt sau khi tác vụ giao tin xong (`lastDelivered: true`, cùng `lastRunAtMs`), điều kiện `last <= seen` bỏ qua → mất thông báo vĩnh viễn.
     - Nếu có lệch đồng hồ / lùi mốc (`last < seen`), dòng 47 ghi đè ngược `new_state[job_id]` về giá trị nhỏ hơn thay vì giữ `seen`.
   - **Cách sửa:** Kiểm tra `seen is not None and last <= seen` trước khi chạm vào `new_state`. Chỉ cập nhật `new_state[job_id] = last` khi bỏ qua job cũ do `not fresh` ở lần chạy đầu, hoặc sau khi job đã đạt điều kiện dòng 54 (không lưu mốc khi lượt chạy chưa `ok` / chưa `lastDelivered is True`).

4. **`deploy/pushrelay-certs.sh:22-50`, `deploy/systemd/central-brain-gateway.service.in:28-29`, `deploy/systemd/central-brain-pushrelay.service.in:13-14` — Gia hạn chứng chỉ (`--renew`) tạo CA mới nhưng không khởi động lại đồng bộ hai service → đứt TLS**
   - **Mô tả:** Khi cấp lại chứng chỉ (`--renew` hoặc còn < 30 ngày), script sinh CA mới hoàn toàn và ghi đè `ca.crt`, `leaf.crt`, `leaf.key` (cũng như `mv` tạo inode mới cho `gateway-hosts`), nhưng không khởi động lại `central-brain-pushrelay.service` lẫn `central-brain-gateway.service`. `pushrelay` chỉ nạp `LoadCredential` lúc khởi động, Node.js chỉ đọc `NODE_EXTRA_CA_CERTS` lúc khởi động, và file bind-mount `/etc/hosts` bám theo inode cũ. Ngoài ra dòng 22 chỉ kiểm tra `[ ! -s "$dir/leaf.crt" ]`, bỏ sót trường hợp thiếu `ca.crt` hoặc `leaf.key`.
   - **Kịch bản gây lỗi cụ thể:** Chạy `sudo deploy/pushrelay-certs.sh --renew`. Nếu không khởi động lại cả hai, `pushrelay` vẫn dùng chứng chỉ cũ tới lúc hết hạn; tệ hơn, nếu chỉ 1 trong 2 service khởi động lại trước (do crash/cập nhật), Gateway tin CA mới còn `pushrelay` dùng leaf của CA cũ (hoặc ngược lại) → mọi bắt tay TLS đều lỗi, thông báo iPhone tịt hoàn toàn một cách âm thầm vì `alert_phone` nuốt lỗi.
   - **Cách sửa:** Kiểm tra đủ cả `ca.crt`, `leaf.crt`, `leaf.key` (và `openssl verify`) tại dòng 22; sau khi cấp lại chứng chỉ hoặc cập nhật `gateway-hosts`, khởi động lại đồng thời cả hai service (`systemctl try-restart central-brain-pushrelay.service central-brain-gateway.service`).

---

### 2. LỖI VỪA

1. **`briefing/brain_briefing/cronwatch.py:21-26, 48-51, 63` — File `cron.json` rỗng hoặc hỏng gây bão thông báo cho toàn bộ tác vụ lịch sử**
   - **Mô tả:** Dòng 63 chỉ truyền `state = None` khi file không tồn tại. Nếu `cron.json` tồn tại nhưng rỗng hoặc lỗi JSON, `load_state()` trả `{}` (không phải `None`), làm biểu thức `fresh = state is not None or ...` ở dòng 49 luôn đúng cho mọi job bất kể chạy từ bao giờ.
   - **Kịch bản gây lỗi cụ thể:** `data/notify/cron.json` bị hỏng/rỗng → `cron-notify` bắn hàng loạt thông báo iPhone cho tất cả các tác vụ định kỳ cũ từng chạy thành công.
   - **Cách sửa:** Cho `load_state()` trả `None` khi file không tồn tại, không đọc được, hoặc không phải JSON dict hợp lệ, và bỏ điều kiện `if state_file.exists()` ở dòng 63.

2. **`deploy/pushrelay.py:151, 178-180` — `str.isdigit()` nhận ký tự số Latin-1 (`¹`, `²`, `³`) gây crash handler**
   - **Mô tả:** Header HTTP giải mã theo `iso-8859-1`; các ký tự `¹` (`0xb9`), `²` (`0xb2`), `³` (`0xb3`) có `.isdigit() == True` nhưng `int()` ném `ValueError`.
   - **Kịch bản gây lỗi cụ thể:** Yêu cầu gửi `Content-Length: ²` vượt qua kiểm tra dòng 178 (hoặc dòng 151 trong `_drain`) làm crash thread xử lý với `ValueError` không được bắt.
   - **Cách sửa:** Kiểm tra `s.isascii() and s.isdigit()` ở cả dòng 151 và 178.

3. **`deploy/pushrelay.py:91-107` — Rò rỉ socket khi `wrap_socket()` lỗi và nguy cơ quá hạn 20s khi IPv6 bị treo**
   - **Mô tả:** `self._context.wrap_socket(sock, ...)` (dòng 105) nằm ngoài `try/except`, nên nếu bắt tay TLS thất bại hoặc timeout thì `sock` không được đóng. Ngoài ra `connect()` duyệt tuần tự từng địa chỉ với `UPSTREAM_TIMEOUT = 15s` mỗi địa chỉ: Cloudflare luôn trả 2 bản ghi AAAA trước A; nếu IPv6 bị drop gói (không trả `ENETUNREACH` ngay), `pushrelay` mất 30s mới thử IPv4, vượt quá `timeout = 20s` của `gateway.py`.
   - **Kịch bản gây lỗi cụ thể:** Mạng gia đình có IPv6 bị blackhole → mọi lệnh `push.test` đều quá hạn ở `gateway.py` trước khi `pushrelay` chuyển sang IPv4; hoặc lỗi TLS lặp lại làm rò rỉ file descriptor.
   - **Cách sửa:** Bọc `wrap_socket` trong `try/except` và đóng `sock` khi lỗi; đặt timeout kết nối ngắn hơn cho từng địa chỉ (vd 4–5s) trong tổng ngân sách 15s.

4. **`deploy/pushrelay.py:41-42, 153, 185-199, 237` — Trừ rate-limit trước khi xác thực header và lỗ hổng giữ kẹt 4 slot cục bộ (slowloris)**
   - **Mô tả:** `limiter.allow()` gọi ở dòng 189 trước khi kiểm tra trùng header và thiếu `authorization` (dòng 194–199), nên request 400/401 vẫn đốt hạn mức 10 lần/phút. Bên cạnh đó, `settimeout(10.0)` chỉ áp dụng cho từng lần `recv()`, không phải tổng thời gian request; vì `127.0.0.2:443` mở cho mọi tiến trình cục bộ trên máy, 4 kết nối nhỏ giọt 1 byte mỗi 9 giây sẽ chiếm trọn `MAX_CONCURRENT = 4` vĩnh viễn.
   - **Kịch bản gây lỗi cụ thể:** Tiến trình cục bộ khác gửi 10 request không auth hoặc mở 4 kết nối chậm vào `127.0.0.2:443` → Gateway bị chặn hoàn toàn việc gửi thông báo iPhone.
   - **Cách sửa:** Kiểm tra xong `FORWARD_HEADERS` và `authorization` rồi mới gọi `limiter.allow()`; đặt mốc hạn chót tổng (`deadline = time.monotonic() + CLIENT_TIMEOUT`) và giảm `settimeout` theo thời gian còn lại trước mỗi lần đọc.

5. **`briefing/brain_briefing/gateway.py:18, 110` — Header `Host` sai cú pháp khi dùng địa chỉ IPv6 loopback `::1`**
   - **Mô tả:** `LOOPBACK_HOSTS` cho phép `::1`, nhưng `urlparse("ws://[::1]:18789").hostname` bỏ cặp ngoặc vuông trả về `"::1"`. Dòng 110 gửi `Host: ::1:18789` thay vì `Host: [::1]:18789`.
   - **Kịch bản gây lỗi cụ thể:** Đặt `OPENCLAW_GATEWAY_URL=ws://[::1]:18789` → máy chủ HTTP/WebSocket từ chối bắt tay với `400 Bad Request`.
   - **Cách sửa:** Format `host_hdr = f"[{host}]" if ":" in host else host` trước khi ghép vào header `Host: {host_hdr}:{port}`.

---

### 3. GỢI Ý

1. **`deploy/systemd/central-brain-cronwatch.service.in:11, 16, 19`:** Thay vì nạp cả `.env` rồi dùng danh sách đen `UnsetEnvironment=` (hiện chưa loại `TELEGRAM_BOT_TOKEN` và sẽ tự động lọt mọi khoá mới thêm sau này), hãy tách file môi trường riêng chỉ chứa URL/token Gateway (hoặc dùng `LoadCredential=`). Đồng thời đảm bảo bộ cài tạo sẵn `@DIR@/data/notify` trước khi chạy unit, vì `BindPaths=` sẽ làm systemd báo lỗi `226/NAMESPACE` nếu thư mục chưa tồn tại.
2. **`briefing/brain_briefing/cronwatch.py:66-68` & `gateway.py:215-234`:** Chỉ ghi `save_state()` khi `new_state != state` để tránh ghi đĩa mỗi vài phút; nếu nhiều cron job hoàn tất cùng lúc, cân nhắc gộp thành 1 thông báo hoặc tái sử dụng 1 kết nối WebSocket cho `node.list` + các lệnh `push.test` để không chạm ngưỡng `10 lần/phút` của `pushrelay`.
3. **`deploy/systemd/central-brain-gateway.service.in:6-7`:** Thêm `central-brain-pushrelay.socket` vào dòng `After=` (cùng với `Wants=`) để tránh race lúc khởi động máy khi Gateway chạy trước lúc socket `127.0.0.2:443` sẵn sàng.

---

### 4. KẾT LUẬN

Cần sửa — cần khoá chặt xác thực JSON body/độ dài header và chặn rò rỉ token qua `ValueError` trong `pushrelay.py`, sửa lỗi ghi mốc sớm trong `cronwatch.py`, và đồng bộ khởi động lại cả hai service khi gia hạn chứng chỉ trong `pushrelay-certs.sh`.
