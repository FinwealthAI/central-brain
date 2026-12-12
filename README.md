# central-brain

Trợ lý riêng chạy trên máy của bạn: **OpenClaw** (bản build từ mã nguồn) — **một agent duy nhất** nói chuyện với chủ qua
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

**Trạm che tên** (`masking-proxy/`, dịch vụ `central-brain-maskproxy`, 127.0.0.1:8730) đứng trước MỌI lượt gọi AI,
ngoài OpenClaw: Gemini được che tên rồi mới ra Google (kể cả tác vụ phụ không qua alias-guard), LM Studio cho qua nguyên
văn khi địa chỉ thật là máy này/mạng nhà. Chỉ trạm được ra dải IP Google; gateway không tự gửi được.

Không có `BRAIN_GEMINI_KEY` thì chạy hoàn toàn bằng LM Studio.

| Nguồn | Địa chỉ | Dữ liệu |
|---|---|---|
| comm-radar | 127.0.0.1:8710/mcp | việc người khác giao qua Telegram/WhatsApp/Zalo |
| finwealth | https://finwealth.vn/api/mcp/ | bản tin, thị trường, danh mục |
| private-finance | Tailscale :8082/mcp | ví cá nhân (repo home-wallet): sắp đến hạn, thẻ, ngân sách, nợ, mục tiêu |
| health | Tailscale :8765/mcp | hồ sơ sức khoẻ gia đình (ẩn danh) |
| thp | Tailscale :8770/mcp (máy chủ chạy THP) | Trợ lý danh mục: việc cần xử lý với khách, sự kiện, sở hữu ≥ 5% |
| thp-write | Tailscale :8771/mcp (máy chủ chạy THP) | GHI vào THP qua dashboard: ngày CP về, phí lưu ký / lãi margin, chạy báo cáo — thẻ duyệt mỗi lần |
| health-write | cùng URL với health | GHI hồ sơ sức khoẻ: dinh dưỡng, nhập phiếu — thẻ duyệt mỗi lần (không ghi bảo hiểm) |
| private-finance-write | cùng URL với private-finance | GHI sổ ví: đề xuất giao dịch/thẻ/bảo hiểm (giá trị, hồ sơ bồi thường)/mục tiêu rồi xác nhận — thẻ duyệt mỗi lần |

Quy ước MCP nội bộ: mỗi server có **token đầy đủ** (cho chủ dùng qua Claude/Cursor) và **token chỉ đọc** (cho
central-brain). Giai đoạn 1 (12/2026): central-brain vẫn dùng token chỉ đọc; agent thấy tool nào là do
`toolFilter.include` (danh sách trắng) trong `config/openclaw.json`. Mở một tool ghi = thêm vào `toolFilter.include`
+ đổi sang token có quyền ghi; mỗi lần gọi vẫn qua thẻ duyệt. `make tokens` từ chối token thấy tool ghi, trừ
tool khai báo tường minh trong `write_tools` của server đó ở `briefing/sources.toml` (hiện `thp-write`,
`health-write`, `private-finance-write`; hai server sau dùng chung URL với server đọc, chỉ khác token
`HEALTH_WRITE_MCP_TOKEN` / `WALLET_WRITE_MCP_TOKEN`);
`hardening_check` đòi mọi tool ghi trong `toolFilter.include` đều đã khai báo ở đó.

Repo ví đổi tên `private_finance` → `home-wallet`, nên biến của nó là `WALLET_MCP_URL`, `WALLET_MCP_TOKEN`,
`WALLET_WRITE_MCP_TOKEN` (tên cũ `PRIVATE_FINANCE_*` bản tin còn nhận kèm cảnh báo; gateway chỉ đọc tên mới nên
`install-units.sh` dừng nếu `.env` còn tên cũ mà thiếu tên mới). Tên server MCP `private-finance` /
`private-finance-write` giữ nguyên, vì agent, skill và alias-guard gọi tool theo tiền tố `private-finance__`.

Bật MCP ghi THP: trên máy chủ THP đặt `THP_MCP_WRITE_TOKEN`, `DASHBOARD_SERVICE_TOKEN` (khác nhau, `openssl rand -hex 32`),
`THP_MCP_DASHBOARD_URL`, `THP_MCP_WRITE_BIND` vào `.env` của THP → `./scripts/dashboard.sh restart` →
`docker compose --profile mcp up -d --build thp_mcp_write`. Ở đây: thêm `THP_WRITE_MCP_URL` / `THP_WRITE_MCP_TOKEN` vào
`.env` TRƯỚC, rồi mới thêm vào `config/openclaw.json` (Gateway tự nạp lại file; thiếu biến thì lần khởi động sau lỗi):
```json5
      // THP GHI (thp/thp_mcp/write.py): mỗi lần gọi tool ghi alias-guard hiện thẻ duyệt
      "thp-write": {
        url: "${THP_WRITE_MCP_URL}",
        transport: "streamable-http",
        headers: { Authorization: "Bearer ${THP_WRITE_MCP_TOKEN}" },
        requestTimeoutMs: 30000,
        toolFilter: { include: ["get_receive_pending", "set_receive_date", "record_monthly_fees", "run_daily_report",
                                "get_job_status", "get_plan", "add_plan_order", "cancel_plan_order",
                                "confirm_plan_order_done", "list_inbox_files", "run_msup_report", "run_msup_plan_image"] },
      },
```
Kế hoạch chỉ đạo (THP và nhà đầu tư riêng, tham số `portfolio`) sửa từng lệnh: thêm / bỏ / đã đạt. File giao dịch, khớp lệnh
gửi kèm ngay trong chat App: lượt có file (khối `<file>` OpenClaw rút từ file) chạy bằng LLM nội bộ, không dự phòng cloud
(alias-guard `before_model_resolve`, `attachments.mjs`); mọi yêu cầu gửi model cloud bị ẩn nội dung khối `<file>` (kể cả
trong lịch sử) và che chuỗi dạng số TK. `thp_mcp_write` đọc bản Gateway lưu (`data/workspace{,/main}/media/inbound`,
gắn chỉ đọc) theo tên file, đẩy vào hộp thư THP rồi chạy `run_daily_report(trade_file=…)` / `run_msup_report(…)`.
Sau đó `make check && make tokens && sudo systemctl restart central-brain-gateway && make hardening`.

**Hai tầng duyệt, khác nhau:** comm-radar duyệt *việc có thật không* (`candidate → open`, chưa thực thi gì);
central-brain duyệt *từng hành động với thông số cụ thể* (thẻ trên App). Nhận/bỏ việc chỉ làm ở comm-radar.
comm-radar có chế độ duyệt (trang Thêm → Chế độ duyệt): luôn hỏi, tự nhận khi độ tin cậy cao, hoặc luôn tự nhận. Việc tự
nhận (trừ việc tiền / lệnh / xoá / ký, luôn chờ duyệt) hiện trong nhắc chủ động "🤝 Việc giao trợ lý" kèm câu gõ sẵn để
trợ lý soạn nháp hoặc chuẩn bị ghi chú. Trợ lý chỉ chuẩn bị: gửi tin, trả tiền, đặt lệnh, xoá vẫn qua thẻ duyệt tầng hai.

**Bản tin sáng 07:00** = cron của OpenClaw (job "Bản tóm tắt buổi sáng") chạy trên agent main, đi qua alias-guard như
mọi lượt chat; nội dung yêu cầu mẫu ở `config/morning-cron-prompt.txt`. Trong cron không có ai duyệt → mọi hành động bị
chặn. **Báo cáo cuối ngày 21:00** (`brain-briefing digest`): bộ nhớ / tính cách / ghi chú agent đã đổi, nguyên văn,
⚠ cho những lần ghi ngay sau khi agent đọc dữ liệu người khác.

**Nhắc chủ động** (`brain-briefing proactive`, timer 5 phút, code thuần không LLM, chỉ gọi tool MCP CHỈ ĐỌC). Danh mục
loại nhắc xếp theo dự án con (`briefing/brain_briefing/proactive/rules/`: `personal.py` comm-radar + phone, `thp.py`,
`msup.py`); xem bảng đang chạy: `briefing/.venv/bin/python -m brain_briefing proactive --list`. Tắt bớt:
`PROACTIVE_DISABLE=unanswered,thp` (theo loại hoặc theo nguồn). Bước đọc trùng giữa các loại chỉ gọi MCP một lần; một
loại lỗi không làm hỏng loại khác. Mỗi loại nhắc có tiêu đề riêng (cột "tiêu đề" của `--list`): tin gấp tách theo
tiêu đề, thông báo iPhone = tiêu đề + các từ đầu của tin. Thêm loại / dự án con mới (kèm tiêu đề mới): hướng dẫn ở đầu
`proactive/__init__.py`.
- Việc & lịch: việc comm-radar có hạn trong 5 giờ tới; hai lịch trùng giờ (nhắc đừng nhận thêm lịch vào khung đó).
- THP: 12:00 ngày thường tiền cổ tức về hôm nay mà chưa thấy nhắn soạn chứng từ rút trong các chat xử lý
  chứng từ đặt ở `PROACTIVE_CASH_CHATS` (vd `zalo:Lan,viber:Nhóm chứng từ`; để trống thì tắt nhắc này; chat phải bật
  "Ra MCP" trong comm-radar); 15:00 tiền/CP cổ tức THP về hôm nay hoặc đã
  về mà DB chưa ghi; **16:00 ngày giao dịch chưa chạy báo cáo THP hôm nay** (`daily_report.date` của bản dữ liệu Trợ
  lý); **ngày giao dịch đầu tiên của tháng (từ 08:30) tháng trước chưa nhập đủ lãi margin / phí lưu ký** (`monthly_fees`,
  cùng quy tắc mục Việc cần làm trên dashboard). Ngày giao dịch theo `trading_calendar` (ngày nghỉ Finwealth) của THP.
- CP cổ tức / thưởng / quyền mua đã phân bổ về TK (comm-radar `list_broker_events`: LLM trên máy đọc thư CTCK, không
  theo người gửi / tiêu đề) khớp lô THP đang chờ ngày về (`receive_pending`, mã + ĐKCC) → hỏi chủ; chủ nhắn lại thì agent
  ghi qua MCP ghi THP (`thp-write__set_receive_date`, thẻ duyệt). Hỏi THP tối đa mỗi giờ.
- Canh giá THP (ngày thường 09:00–15:00, đọc `thp.get_price_watch` mỗi lượt): sau lượt canh giá tự động (5 phút sau mỗi
  lần Finwealth chụp giá: 09:35 … 14:35, chỉ khi kế hoạch còn lệnh đang bật) hoặc sau chạy báo cáo / kế hoạch, lệnh MUA
  của kế hoạch THP / nhà đầu tư riêng đã ĐẠT hoặc sắp chạm giá chỉ đạo (≤ 2%) → báo; mỗi lệnh một lần mỗi ngày, sắp chạm → đạt
  thì báo lại; bỏ lượt bấm tay trên dashboard. Lượt chạy sau 15:00 (vd mốc 15:20 của THP) không nhắc — chủ chọn vậy.
- Nhà đầu tư riêng (tên đặt ở `TRADE_DIRECTIVE_INVESTOR` trong .env, giống comm-radar): chỉ đạo MUA (comm-radar `list_trade_directives`: LLM trên máy đọc tin của người gửi khai báo trong
  `radar.yaml` `msup_directive_senders`, kiểm mã + giá có trong tin) → hỏi chủ kèm câu lệnh soạn sẵn ("Thêm vào kế hoạch
  <tên>: mua X giá Y giá trị Z, rồi chạy lại kế hoạch <tên>"). Không tự mở lượt agent (nội dung do người khác
  viết): chủ nhắn thì agent gọi `add_plan_order` / `run_msup_plan_image` (thẻ duyệt từng bước); tool chạy kế hoạch chờ
  xong rồi trả các dòng "MUA ĐẠT / MUA sắp chạm" để agent báo luôn. **08:00 ngày giao dịch chưa gửi bản tin sáng** (hôm
  nay chưa có tin nào của chủ trong các chat có nhà đầu tư đó).
- **Tin chưa trả lời** (rules/contacts.py, loại chung, không riêng nhà đầu tư nào): người hoặc chat chủ chọn trên web
  comm-radar (Thêm › Nhắc tin chưa trả lời) nhắn quá số phút đặt bên đó (mặc định 10, đặt riêng từng mục được) mà chủ chưa
  trả lời trong cùng chat. comm-radar `get_contact_activity`, chỉ đếm giờ. Bộ nhắc chạy mỗi 5 phút nên tin chờ được báo
  trễ thêm tối đa 5 phút.
**Tin tối 21:00**, chỉ gửi khi có mục: việc tồn hôm nay (comm-radar hạn tới hết hôm nay, lời nhắc iPhone tới hạn), sinh
nhật / giỗ / cưới trong lịch trước 3 ngày, tin duyệt bồi thường bảo hiểm (gợi ý ghi hồ sơ bồi thường ở ví; Health tự nhập lại), tin gấp vượt
giới hạn. Giờ yên lặng 22:00–07:00 giữ tin gấp tới 07:00; tối đa 8 tin gấp/ngày (`PROACTIVE_QUIET_HOURS=22:00-07:00`,
`PROACTIVE_DAILY_MAX=8` trong .env).
**Nơi nhận:** central-brain là nơi báo duy nhất (comm-radar không tự nhắn). Lời nhắc thường (việc sắp tới hạn) đi
**Lời nhắc iPhone** khi đã đặt `COMM_RADAR_REMIND_TOKEN`: hạn của lời nhắc là hạn của việc, cùng mã với lời nhắc
comm-radar tạo lúc nhận việc nên không tạo trùng. Chưa đặt token hoặc dịch vụ phone lỗi thì tin đi phiên chat như cũ.
Tin có gợi ý hay câu gõ sẵn (trùng lịch, việc giao trợ lý, bồi thường…) luôn vào phiên chat. Đổi theo loại nhắc:
`PROACTIVE_ROUTES=deadline=chat`; `brain-briefing proactive --list` hiện nơi nhận từng loại.
Mỗi điều kiện báo một lần (`data/notify/proactive.json`). Xem thử: `make dry-proactive`.

**Trang cài đặt** (`brain-briefing settings-serve`, 127.0.0.1:8740): đổi giờ yên lặng (hoặc tắt), số tin gấp tối đa
mỗi ngày, bật / tắt từng loại nhắc và nơi nhận (phiên chat hay Lời nhắc iPhone) trên web, không sửa .env. Lưu ở
`data/notify/proactive-settings.json` và thắng các biến `PROACTIVE_*` trong .env; nút "Về mặc định" xoá file. Lượt nhắc
kế tiếp (≤ 5 phút) dùng luôn. Bật: đặt `SETTINGS_WEB_PASSWORD` (≥ 16 ký tự, vd. `openssl rand -base64 24`) trong .env,
chạy lại `sudo deploy/install-units.sh`, rồi `tailscale serve --bg --https=8740 http://127.0.0.1:8740` để mở trên iPhone
qua Tailscale. Trang chỉ nghe 127.0.0.1, cần mật khẩu (sai 5 lần khoá 15 phút), không giữ token nào, không gửi tin; việc
gửi tin thay bạn, trả tiền, giao dịch hay xoá vẫn luôn hỏi bạn dù cài gì.

**Đề xuất prompt trích việc cho comm-radar** (`brain-briefing prompt-tune`, timer 10 phút): khi bạn bấm "Nhờ Google
đề xuất" ở trang Prompt trích việc bên comm-radar, lệnh này đọc prompt hiện tại và gói lỗi đã ẩn danh (mẫu lỗi + ví dụ
giả do model trên máy của comm-radar viết; không có tin nhắn thật) qua API, gửi Gemini **qua trạm che tên**, xin sửa
theo nguyên tắc chung thay vì vá từng ví dụ, rồi gửi bản đề xuất về comm-radar. comm-radar chấm lại trên máy bằng các
việc bạn đã duyệt; bạn tự bấm "Dùng bản này". Mỗi gói lỗi thử tối đa 2 lần. Bật: cùng một chuỗi ngẫu nhiên ≥ 24 ký tự
cho `COMM_RADAR_PROMPT_TOKEN` ở đây và `PROMPT_TUNE_TOKEN` bên comm-radar, có `BRAIN_GEMINI_KEY`, rồi chạy lại
`sudo deploy/install-units.sh`. Dịch vụ chỉ ra mạng tới máy này (comm-radar 8710, trạm che tên 8730).

**Dữ liệu cần lưu từ thư** (`brain-briefing store-catalog`, timer mỗi ngày + loại nhắc chủ động `store`): comm-radar
đọc thư tìm số liệu nên ghi vào ví hay Health (biến động số dư, sao kê, giá trị bảo hiểm, kết quả khám), nhưng chỉ cho
các luồng ghi có thật. `store-catalog` liệt kê tool GHI mà ví và Health khai báo qua MCP (chỉ `tools/list`, không gọi
tool), giữ luồng có đủ tool ghi + tool chốt và nằm trong `write_tools` của sources.toml, rồi gửi danh mục sang comm-radar.
Nhắc chủ động đọc mục mới qua MCP `list_store_items`, hỏi bạn trong tin tối kèm câu gõ sẵn; bạn gõ thì trợ lý mới đề
xuất ghi (propose_… / prepare_import) và chỉ chốt khi bạn duyệt thẻ. Bật: cùng một chuỗi ngẫu nhiên ≥ 24 ký tự cho
`COMM_RADAR_STORE_TOKEN` ở đây và `STORE_TOKEN` bên comm-radar, rồi chạy lại `sudo deploy/install-units.sh`.

**Lịch, lời nhắc, sức khoẻ khi iPhone khoá** (`brain-briefing phone-serve`, 127.0.0.1:8720): Phím tắt iPhone đẩy dữ
liệu lên lúc đang mở khoá ([hướng dẫn](docs/phim-tat-iphone.md)), cộng Google Calendar qua iCal bí mật. Agent chỉ đọc
lịch + lời nhắc (`phone__get_agenda`); số sức khoẻ không qua LLM — code tự gửi vào App.

**Thông báo iPhone**: mọi tin code gửi vào chat đều có TIÊU ĐỀ riêng theo loại tin; iPhone hiện tiêu đề đó, bên dưới là
các từ đầu của tin (≤ 110 ký tự, bỏ markdown, che dãy số ≥ 6 chữ số như số tài khoản). Đoạn đầu này rời máy (relay
OpenClaw → Apple); cả tin chỉ nằm trong App. Tiêu đề: nhắc chủ động = `Rule.title` (`brain-briefing proactive --list`);
tin khác = hằng số trong `gateway.py` (📒 Báo cáo cuối ngày, 🛡 Cảnh báo guard, ⚠️ Cảnh báo hệ thống, ❤️ Sức khoẻ,
📡 Việc mới từ comm-radar); tác vụ định kỳ OpenClaw (bản tin sáng…) = tên tác vụ, dòng dưới cố định (code không đọc
nội dung tin của agent). `gateway.send` bắt buộc `title`: thêm loại tin mới = đặt tiêu đề mới. Đi qua trạm chuyển tiếp
cục bộ để Gateway vẫn bị khoá mạng ([HARDENING.md mục 4b](HARDENING.md)).

An ninh: đọc [HARDENING.md](HARDENING.md) — mô hình đe doạ, guard chống đầu độc bộ nhớ, giới hạn mạng, thử nghiệm.

## Cấu trúc

```
config/openclaw.json      cấu hình OpenClaw (JSON5, chỉ ${VAR}, quyền 600)
briefing/                 brain-briefing: guard, báo cáo cuối ngày, check-tokens, dịch vụ phone (Python, có test)
plugins/alias-guard/      plugin OpenClaw: bí danh quanh mọi yêu cầu model + chính sách tool/thẻ duyệt (node --test)
masking-proxy/            trạm che tên trước mọi lượt gọi AI, dùng chung bộ che của alias-guard (node --test)
skills/                   skill cho agent (bản tin theo yêu cầu) — ngoài workspace, agent không sửa được
templates/                mẫu file nhân cách + MEMORY.md
deploy/                   cài đặt, systemd, egress, sao lưu/khôi phục, hardening_check
persona/      (gitignore) bản gốc file nhân cách — CHỦ sửa ở đây
data/         (gitignore) state/ (OpenClaw), workspace/ (agent), workspace.git/ (lịch sử), guard/
vendor/       (gitignore) mã nguồn OpenClaw đã build
```

Dữ liệu mẫu để thử / so sánh nhánh (toàn bộ là dữ liệu giả, không đụng `data/`): `cd briefing && python
scripts/sample_data.py --out /tmp/cb-sample` tạo kết quả MCP giả, kho phone, hàng đợi lời nhắc, trạng thái nhắc chủ
động và `.env` giả; `scripts/fake_mcp.py` dựng server MCP giả từ đó; `scripts/sample_scenarios.py --repo <bản mã>
--data /tmp/cb-sample --out <thư mục>` chạy bản tin không LLM, nhắc chủ động ở giờ cố định, check-tokens… để `diff`.

## Phần riêng của từng người: sửa ở đâu

Code và `config/openclaw.json` không chứa tên, máy, IP hay khoá của ai. Người dùng mới chỉ sửa các chỗ không commit:

| Chỗ | Chép từ | Chứa gì |
|---|---|---|
| `.env` | `.env.example` | Token gateway/bot/MCP, khoá Gemini, URL các MCP qua Tailscale, `BRAIN_CONTROL_UI_ORIGIN` (địa chỉ ts.net của máy), `OWNER_TELEGRAM_ID`, nhà đầu tư riêng (`TRADE_DIRECTIVE_*`), sao lưu |
| `persona/*.md` | `templates/persona/` (`make init` tự chép) | Bạn là ai, giọng trợ lý (`USER.md`, `SOUL.md`…) |
| `data/aliases/aliases.yaml` | (tự tạo) | Bản chép bảng bí danh tên thật: `brain-briefing aliases-sync` (timer 2 phút) lấy bảng bí danh chung từ comm-radar qua `GET /internal/aliases` bằng `COMM_RADAR_NAMES_TOKEN`; central-brain không đọc thẳng file của comm-radar |

Nguồn MCP nào không có (vd THP là hệ riêng của người dùng gốc) thì giữ URL giữ chỗ `http://127.0.0.1:9/mcp`, để trống
token: bản tin ghi "chưa cấu hình", các nhắc của nguồn đó im lặng (tắt hẳn: `PROACTIVE_DISABLE=thp`).

## Cài lần đầu

Từng bước từ lúc clone, kèm thử bằng dữ liệu mẫu và cách nối token với 3 dự án kia: [SETUP.md](SETUP.md). Cài cả
hệ 4 dự án theo thứ tự: [docs/SYSTEM.md](docs/SYSTEM.md). Tóm tắt:

Cần: Node **24.22.1+** hoặc **26.12.1+** (có corepack), Python 3.12, git, LM Studio đã tải qwen/qwen4-35b-a3b,
comm-radar đang chạy (có `config/aliases.yaml`, `NAMES_TOKEN` = `COMM_RADAR_NAMES_TOKEN` bên này), `age` (sao lưu); tuỳ chọn: khoá Gemini API của project đã bật thanh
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
| Thêm bí danh | trang `/aliases` của comm-radar (bảng chung của 4 dự án; mục "Tên chưa có bí danh" liệt kê tên đang đi nguyên văn lên Gemini). central-brain chép về trong 2 phút, hoặc chạy `brain-briefing --env-file .env aliases-sync`; thử: `docker compose exec core comm-radar aliases --test "…"` |
| Kiểm payload gửi model | HARDENING.md mục 1b → `python3 -I deploy/privacy_audit.py payload.jsonl` |
| Xem lịch sử bộ nhớ | `git --git-dir=data/workspace.git --work-tree=data/workspace log -p -- main/MEMORY.md main/memory/ MEMORY.md memory/` |
| Sao lưu ngay | `sudo systemctl start central-brain-backup` |
| Khôi phục (thử mỗi tháng) | `deploy/restore.sh --identity KHOÁ_AGE central-brain-….tar.age` |
| Sau khi sửa cấu hình | `make check && sudo systemctl restart central-brain-gateway && make hardening` |

Lỗi của bất kỳ dịch vụ nào (`central-brain-*`) → tin ⚠️ vào App OpenClaw.
