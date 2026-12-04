1. LỖI NGHIÊM TRỌNG:
- **`thp/Dockerfile.mcp:2-11` & `thp/thp_mcp/server.py:80-85`**
  - **Mô tả:** `Dockerfile.mcp` dùng nền `python:3.12-slim` (Debian slim không cài sẵn gói hệ thống `tzdata`) nhưng không chạy `apt-get install tzdata`. Trong khi đó `Settings.today()` gọi `ZoneInfo(self.timezone)` (mặc định `"Asia/Ho_Chi_Minh"`), còn `Settings.check()` không kiểm tra múi giờ lúc khởi động.
  - **Kịch bản gây lỗi cụ thể:** Nếu `thp_mcp/requirements.txt` (không có trong diff) không cài gói Python `tzdata`, container `thp_mcp` vẫn khởi động bình thường và `brain-briefing check-tokens` (`tools/list`) vẫn trả 200 OK, nhưng **mọi lệnh gọi tool** (`get_portfolio_assistant`, `get_ownership`, `get_thp_status`) sẽ crash ngay tại `settings.today()` với `zoneinfo.ZoneInfoNotFoundError`. Bộ test `thp/thp_mcp/tests/test_server.py` không bắt được vì các test đều truyền `TODAY` trực tiếp và `HttpTests` chỉ gọi `tools/list`. (Ngay cả khi có gói Python `tzdata`, `TZ` cấu hình sai vẫn không fail-fast lúc khởi động.)
  - **Cách sửa:** Cài `tzdata` trong `Dockerfile.mcp` (hoặc ghim gói `tzdata` trong `thp_mcp/requirements.txt`), gọi thử `ZoneInfo(self.timezone)` trong `Settings.check()` để chặn sớm khi khởi động, và thêm test HTTP gọi `tools/call` không truyền `today`.

2. LỖI VỪA:
- **`thp/event_calendar_export.diff:39-44` (`src/event_calendar.py:~798-804`)**
  - **Mô tả:** `export_json()` dùng tên file tạm cố định `.lich_su_kien.json.tmp`, không xoá file tạm khi có ngoại lệ, và chỉ `os.chmod(tmp, 0o600)` sau khi đã ghi xong dữ liệu.
  - **Kịch bản gây lỗi cụ thể:** Khi cron chạy `scripts/event_calendar.sh` trùng lúc người dùng/dashboard kích hoạt chạy on-demand (`output_ondemand`) trong cùng một ngày, tiến trình B mở cùng `.lich_su_kien.json.tmp` với `O_TRUNC` sẽ xoá trắng file mà tiến trình A đang ghi dở → A gọi `os.replace(tmp, path)` làm ghi đè `lich_su_kien.json` bằng JSON bị cắt cụt (phá vỡ tính nguyên tử, khiến `thp_mcp` bỏ qua bản hôm nay), đồng thời B crash `FileNotFoundError` ở `os.chmod`/`os.replace`. Nếu `json.dump` lỗi (hết đĩa…), file tạm chứa tên + số TK khách cũng bị bỏ sót trên đĩa.
  - **Cách sửa:** Tạo file tạm duy nhất bằng `tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")` (tự dùng `O_CREAT | O_EXCL` và quyền `0o600` ngay khi tạo), bọc `try/except` để `os.unlink(tmp)` khi lỗi rồi mới `os.replace(tmp, path)`.

- **`thp/thp_mcp/server.py:156-175`**
  - **Mô tả:** `portfolio_assistant()` cho phép `days` tới 60 và trả về `"window": "<today> → <today+days>"`, nhưng không trả `horizon_end` từ snapshot và không kẹp `end` theo `horizon_end` (vốn chỉ tính trước khoảng 30 ngày trong `event_calendar.py`).
  - **Kịch bản gây lỗi cụ thể:** Chủ hỏi "45 ngày tới có sinh nhật khách hay cổ tức nào không?" (hoặc snapshot cũ vài ngày và hỏi 30 ngày tới). Agent gọi `get_portfolio_assistant(days=45)`, nhận `window` kéo dài đủ 45 ngày nhưng `events` trống hoàn toàn sau `horizon_end` → agent trả lời sai rằng không có sự kiện trong giai đoạn đó, gây bỏ lỡ sinh nhật khách/GDKHQ/hạn xử lý.
  - **Cách sửa:** Đọc `horizon_end` từ `data`, trả kèm trường `horizon_end` trong kết quả; nếu `end > horizon_end` thì kẹp `window` về `horizon_end` và ghi rõ trong `note` giới hạn ngày của dữ liệu.

- **`central-brain/deploy/hardening_check.py:238-269, 326-338`**
  - **Mô tả:** `hardening_check.py` không đối chiếu danh sách server, biến URL và biến token giữa `config/openclaw.json` (thứ OpenClaw thực chạy) với `briefing/sources.toml` (thứ `brain-briefing check-tokens` kiểm tra); đồng thời `check_resolved_urls()` chỉ kiểm biến kết thúc bằng `_MCP_URL` dù `check_config()` chấp nhận mọi `${VAR}`.
  - **Kịch bản gây lỗi cụ thể:** (1) Thêm một MCP server vào `openclaw.json` nhưng quên thêm vào `sources.toml`, hoặc đổi `headers.Authorization` trong `openclaw.json` sang một biến token có quyền ghi khác với `sources.toml` → `make hardening` vẫn báo `ĐẠT` trong khi OpenClaw chạy với token ghi chưa qua `check-tokens`. (2) Đặt `url: "${THP_URL}"` (không có hậu tố `_MCP_URL`) trỏ tới `http://<IP-công-khai>/mcp` → cả `check_config()` lẫn `check_resolved_urls()` đều bỏ qua, làm rò Bearer token qua HTTP không mã hoá.
  - **Cách sửa:** Trong `hardening_check.py`, trích xuất trực tiếp mọi `${VAR}` từ `mcp.servers.<name>.url` để kiểm tra `is_private_url`/HTTPS, và đối chiếu mỗi server trong `config/openclaw.json` phải khớp `url` + biến token (cũng như `toolFilter.include`) với tập server được `check-tokens` kiểm tra.

- **`central-brain/config/openclaw.json:120-134` & `central-brain/deploy/hardening_check.py:51-52`**
  - **Mô tả:** Lớp phòng vệ thứ 2 (`tools.deny` / `MCP_WRITE_DENY`) chỉ chặn 15 động từ theo mẫu `*__<verb>_*`, thiếu 31 động từ ghi đã được định nghĩa trong `central-brain/briefing/brain_briefing/mcpcall.py:20-23` (`WRITE_NAME`), và không khớp tên tool không có dấu `_` phía sau động từ.
  - **Kịch bản gây lỗi cụ thể:** Nếu token đầy đủ của `comm-radar` (hoặc server nội bộ khác) bị đặt nhầm vào `.env` và `toolFilter.include` bị sửa nhầm/nới rộng, các tool ghi như `*__approve_*`, `*__reject_*`, `*__cancel_*`, `*__mark_*`, `*__edit_*`, `*__close_*`, `*__archive_*`, `*__save_*`, `*__import_*` hay `*__write` (không có `_`) sẽ lọt qua `tools.deny`.
  - **Cách sửa:** Sinh `MCP_WRITE_DENY` từ cùng tập động từ của `WRITE_NAME` (bao gồm cả `*__<verb>_*` và `*__<verb>`), và đồng bộ vào `tools.deny` của `config/openclaw.json`.

- **`thp/docker-compose.yml:46-52` & `thp/Dockerfile.mcp:1-14`**
  - **Mô tả:** Container `thp_mcp` không đặt `USER` (chạy bằng `root` UID 0) và thêm `cap_add: [DAC_READ_SEARCH]` chỉ để đọc file `lich_su_kien.json` quyền `0600` thuộc tài khoản khác trên host.
  - **Kịch bản gây lỗi cụ thể:** Nếu thư viện HTTP/MCP có lỗ hổng hoặc có file riêng tư quyền `0600` khác nằm trong `./output_ondemand`, tiến trình `root` + `CAP_DAC_READ_SEARCH` vượt qua toàn bộ phân quyền đọc trên thư mục gắn vào (và `CAP_DAC_READ_SEARCH` là capability rủi ro cao nếu cấu hình seccomp của Docker bị nới).
  - **Cách sửa:** Chạy `thp_mcp` dưới đúng UID/GID của tài khoản chạy `src/event_calendar.py` (`user: "${THP_MCP_UID:-1000}:${THP_MCP_GID:-1000}"` hoặc dùng nhóm chung quyền `0640`), và bỏ hẳn `cap_add: [DAC_READ_SEARCH]` để giữ `cap_drop: [ALL]`.

3. GỢI Ý:
- **`central-brain/briefing/brain_briefing/mcpcall.py:151-157`:** Cho `list_tools()` lặp theo `next_cursor` (có giới hạn số trang) để `check-tokens` giữ nguyên tắc fail-closed ngay cả khi một server MCP phân trang kết quả `tools/list`.
- **`health/server.py:610-618`:** Kiểm tra độ dài tối thiểu (vd ≥ 24 ký tự như `thp_mcp`) cho `MCP_READ_TOKEN` và `MCP_AUTH_TOKEN`, tránh lỗi cấu hình nhầm kiểu cờ bật/tắt (`MCP_READ_TOKEN=1`) khiến `Bearer 1` mở được toàn bộ hồ sơ sức khoẻ.
- **`thp/thp_mcp/server.py:112-128`:** Trong `latest_snapshot()`, lọc thêm `not p.is_symlink() and p.is_dir()` cho thư mục ngày `YYYY-MM-DD`, vì hiện tại `_load()` chỉ kiểm tra `is_symlink()` trên file `lich_su_kien.json`.

4. KẾT LUẬN:
Task cần sửa trước khi triển khai (tối thiểu là xử lý `tzdata`/kiểm tra `ZoneInfo` trong `thp_mcp`, sửa race condition file tạm ở `export_json`, bổ sung `horizon_end`, và đồng bộ kiểm định `openclaw.json`–`sources.toml` cùng `tools.deny`).

---

## Phản hồi của Claude

| # | Phát hiện | Đánh giá | Xử lý |
|---|---|---|---|
| NT1 | `python:3.12-slim` có thể thiếu tzdata → mọi lời gọi tool lỗi ở `ZoneInfo` | **Một phần** — đã build image và gọi tool thật qua central-brain, múi giờ chạy được; nhưng không có gì bảo đảm | `Settings.check()` thử `ZoneInfo` lúc khởi động (sai → dừng ngay, không đợi lần gọi tool). Test `test_bad_timezone_fails_at_startup`, và test HTTP `tools/call` dùng đồng hồ thật `test_tool_call_over_http_uses_real_clock` |
| V1 | `export_json` dùng tên tạm cố định, `O_TRUNC`: hai lần chạy cùng ngày ghi đè nhau; lỗi giữa chừng để sót file có tên khách | **Đúng** | `tempfile.mkstemp` (O_EXCL, 600 ngay khi tạo) trong cùng thư mục, `os.replace`, lỗi thì xoá file tạm. Test: chạy lại cùng ngày + lỗi ngay trong `json.dump` → chỉ còn `lich_su_kien.json` |
| V2 | `days` tới 60 nhưng dữ liệu chỉ tính tới `horizon_end` (30 ngày) → agent kết luận sai "không có sự kiện" | **Đúng** | Kẹp cửa sổ về `horizon_end`, trả `horizon_end`, `note` nói rõ sau ngày đó không có nghĩa là không có sự kiện. Test `test_window_clamped_to_snapshot_horizon` |
| V3 | hardening không đối chiếu openclaw.json ↔ sources.toml; chỉ kiểm biến `*_MCP_URL` | **Đúng** | `check_sources_match`: mọi server OpenClaw dùng phải có trong sources.toml, cùng URL (hoặc cùng biến URL) và cùng biến token → `make tokens` kiểm đúng token OpenClaw gửi. `check_resolved_urls` lấy mọi `${VAR}` trong `mcp.servers.*.url`. Test `test_hardening_rules.py` (khớp/thiếu/khác token/khác URL + cấu hình thật của repo) |
| V4 | `tools.deny` chỉ 15 động từ, thiếu mẫu không có `_` sau động từ | **Đúng** | Một danh sách `WRITE_VERBS` (45 động từ) trong `mcpcall.py` sinh cả `WRITE_NAME` lẫn mẫu chặn `*__<verb>_*` + `*__<verb>`; openclaw.json có đủ 90 mẫu; `make hardening` đòi khớp. Đã kiểm lại: không tool đọc nào của 5 server trùng mẫu. `openclaw config validate` hợp lệ |
| V5 | Container thp_mcp chạy root + `CAP_DAC_READ_SEARCH` | **Đúng** | Bỏ `cap_add`, giữ `cap_drop: [ALL]`; chạy bằng đúng uid đã ghi file (`THP_MCP_UID/GID`, mặc định 0 = `docker compose run app` ghi bằng root; root không capability vẫn đọc được file của chính mình) |
| G1 | `list_tools` không đọc trang tiếp (`next_cursor`) → tool ghi ở trang sau lọt `check-tokens` | **Đúng** | Đọc hết các trang (tối đa 20, quá thì báo lỗi). Test: tool ghi ở trang 2 vẫn bị thấy; cursor lặp vô hạn bị chặn |
| G2 | health không kiểm độ dài token (`MCP_READ_TOKEN=1`) | **Đúng** | `MCP_READ_TOKEN` < 24 ký tự → từ chối khởi động. `MCP_AUTH_TOKEN` (đang dùng thật) không ép để không làm hỏng bản đang chạy khi nâng cấp. Test `test_short_read_token_refused` |
| G3 | Thư mục ngày là symlink vẫn được đọc | **Đúng** | Chỉ nhận thư mục thật (`is_dir` và không symlink). Test `test_symlinked_date_dir_ignored` |

Kiểm lại: central-brain 88 test, health 426 test, thp_mcp 14 test đều đạt; pyflakes sạch; `hardening_check` chỉ còn ✗ do Node 24.21.0 của máy thử.
