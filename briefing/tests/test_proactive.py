from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import anyio
import pytest

from brain_briefing import gateway, proactive, sources

TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def at(h, m=0, d=10):
    return datetime(2026, 12, d, h, m, tzinfo=TZ)


# ------------------------------------------------------------------ điều kiện

def test_deadline_window_and_kinds():
    now = at(9)
    tasks = [
        {"id": 1, "deadline": "2026-12-10 13:30", "title": "Gửi báo cáo", "kind": "self_commitment",
         "platform": "zalo", "chat": "Nhóm A"},
        {"id": 2, "deadline": "2026-12-10 14:01", "title": "quá 5 giờ"},
        {"id": 3, "deadline": "2026-12-10 08:59", "title": "đã quá hạn"},
        {"id": 4, "deadline": None, "title": "không hạn"},
        {"id": 5, "deadline": "2026-12-10 10:00", "title": "Ký hợp đồng", "kind": "requested", "requester": "KH-A"},
        {"id": 6, "deadline": "2026-12-10 10:00", "title": "xong rồi", "status": "likely_done"},
    ]
    items = proactive.deadline_items(tasks, now)
    assert [it.key for it in items] == ["deadline:1:2026-12-10 13:30", "deadline:5:2026-12-10 10:00"]
    assert "Còn 4 giờ 30 phút" in items[0].text and "việc bạn đã hứa" in items[0].text and "zalo · Nhóm A" in items[0].text
    assert "KH-A nhờ" in items[1].text and all(it.urgent for it in items)


def test_conflicts_skip_all_day_past_and_same_title():
    now = at(9)
    events = [
        {"start": "2026-12-10 14:00", "end": "15:00", "title": "Họp khách", "source": "iPhone"},
        {"start": "2026-12-10 14:30", "end": "15:30", "title": "Khám răng", "source": "Google"},
        {"start": "2026-12-10 15:00", "end": "16:00", "title": "Sát nhưng không trùng"},  # trùng Khám răng 15:00–15:30
        {"start": "2026-12-10", "all_day": True, "title": "Cả ngày"},
        {"start": "2026-12-10 07:00", "end": "08:00", "title": "Đã qua"},
        {"start": "2026-12-10 07:30", "end": "08:30", "title": "Đã qua 2"},
        {"start": "2026-12-11 10:00", "end": "11:00", "title": "Họp"},
        {"start": "2026-12-11 10:00", "end": "11:00", "title": "họp"},  # cùng lịch ở hai nguồn
    ]
    items = proactive.conflict_items(events, now)
    texts = [it.text for it in items]
    assert len(items) == 2, texts
    assert "14:00–15:00 Họp khách ↔ 14:30–15:30 Khám răng" in texts[0]
    assert "Khám răng" in texts[1] and "Sát nhưng không trùng" in texts[1]
    assert "Đừng nhận thêm lịch" in texts[0]
    # khoá ổn định giữa các lượt
    assert [it.key for it in proactive.conflict_items(events, now)] == [it.key for it in items]


def test_special_days_keywords():
    events = [
        {"start": "2026-12-13", "all_day": True, "title": "Sinh nhật mẹ"},
        {"start": "2026-12-12 18:00", "end": "20:00", "title": "Đám giỗ ông nội"},
        {"start": "2026-12-11 09:00", "end": "10:00", "title": "Họp 9 giờ"},          # "giờ" không phải "giỗ"
        {"start": "2026-12-11 09:00", "end": "10:00", "title": "Tổng kết cuối năm"},  # "cuối" không phải "cưới"
        {"start": "2026-12-15", "all_day": True, "title": "Sinh nhật bạn"},          # còn 5 ngày: chưa báo
        {"start": "2026-12-10", "all_day": True, "title": "Đám cưới Lan"},
    ]
    items = proactive.special_items(events, date(2026, 12, 10))
    assert [it.text.split(" — ")[0] for it in items] == ["🎂 Sinh nhật mẹ", "🎂 Đám giỗ ông nội", "🎂 Đám cưới Lan"]
    assert "còn 3 ngày" in items[0].text and "hôm nay" in items[2].text
    assert not any(it.urgent for it in items)


def test_claim_detection():
    msgs = [
        {"time": "2026-12-09 10:00", "platform": "gmail", "chat": "Bảo hiểm X", "sender": "NG-1",
         "text": "Thông báo: hồ sơ bồi thường số 123 đã được DUYỆT chi trả 2.500.000đ"},
        {"time": "2026-12-09 11:00", "platform": "gmail", "chat": "Bảo hiểm X", "sender": "NG-1",
         "text": "Chúng tôi đã nhận hồ sơ bồi thường, đang xem xét"},
        {"time": "2026-12-09 12:00", "platform": "gmail", "chat": "Bảo hiểm X", "sender": "TÔI",
         "text": "Xin hỏi hồ sơ bồi thường đã duyệt chưa?"},
        {"time": "2026-12-09 13:00", "platform": "gmail", "chat": "Y", "sender": "NG-2",
         "text": "Your claim has been approved"},
    ]
    items = proactive.claim_items(msgs)
    assert len(items) == 2 and "Ghi hồ sơ bồi thường" in items[0].text and not items[0].urgent
    # bảo hiểm chỉ ghi ở ví (propose_insurance_claim); Health tự nhập từ ví, không có tool ghi bảo hiểm cho agent
    assert "vào ví" in items[0].text and "Health tự nhập" in items[0].text


def test_thp_cash_in_message():
    result = {"data_date": "2026-12-09", "stale": True, "cash_in": {
        "today": [{"code": "FPT", "kind": "cash", "accounts": 3, "receive": "31,228,609,000đ", "recorded": True}],
        "unrecorded": [{"code": "AAA", "pay": "2026-12-08", "recorded": False, "record_issue": "AAA chưa có"}],
        "upcoming": [{"code": "BBB"}]}}
    items = proactive.thp_items(result, date(2026, 12, 10))
    assert len(items) == 1 and items[0].urgent and items[0].key == "thp:2026-12-10"
    assert "FPT về hôm nay" in items[0].text and "DB đã ghi" in items[0].text
    assert "AAA đã về 08/12 nhưng DB chưa ghi/lệch: AAA chưa có" in items[0].text
    assert "BBB" not in items[0].text and "dữ liệu THP ngày 2026-12-09" in items[0].text
    assert proactive.thp_items({"cash_in": {"today": [], "unrecorded": []}}, date(2026, 12, 10)) == []


# ------------------------------------------------------------------ chính sách gửi

def item(key, urgent=True, until=None):
    return proactive.Item(key=key, kind="x", text=f"mục {key}", urgent=urgent, until=until)


def test_route_urgent_now_once_batch_at_21():
    policy, state = proactive.Policy(), proactive.State()
    out = proactive.route(state, [item("a"), item("b", urgent=False)], at(10), policy)
    assert [(t, [r["key"] for r in rs]) for t, rs in out] == [("🔔 Nhắc chủ động", ["a"])]
    assert proactive.route(state, [item("a"), item("b", urgent=False)], at(10, 5), policy) == []  # đã báo
    out = proactive.route(state, [], at(21), policy)
    assert [r["key"] for r in out[0][1]] == ["b"] and state.batch == []


def test_route_quiet_hours_hold_then_flush_and_expire():
    policy, state = proactive.Policy(), proactive.State()
    assert proactive.route(state, [item("late"), item("gone", until=at(6, 30, 11).isoformat())],
                           at(23), policy) == []
    assert proactive.route(state, [], at(6, 55, 11), policy) == []  # vẫn yên lặng
    out = proactive.route(state, [], at(7, 0, 11), policy)
    assert [r["key"] for r in out[0][1]] == ["late"]  # "gone" hết hạn lúc 06:30 → bỏ
    assert state.count == 1 and state.day == "2026-12-11"


def test_route_daily_cap_spills_to_batch():
    policy, state = proactive.Policy(daily_max=2), proactive.State()
    for i, minute in enumerate((0, 5, 10)):
        out = proactive.route(state, [item(f"u{i}")], at(10, minute), policy)
        assert len(out) == (1 if i < 2 else 0)
    assert [r["key"] for r in state.batch] == ["u2"]
    out = proactive.route(state, [], at(21, 0), policy)
    assert [r["key"] for r in out[0][1]] == ["u2"]


def test_policy_from_env():
    p = proactive.Policy.from_env({"PROACTIVE_QUIET_HOURS": "23:00-06:30", "PROACTIVE_DAILY_MAX": "3"})
    assert (p.quiet_start, p.quiet_end, p.daily_max) == (time(23), time(6, 30), 3)
    assert proactive.Policy.from_env({"PROACTIVE_DAILY_MAX": "x"}).daily_max == 8
    assert p.quiet(at(23, 30)) and p.quiet(at(6)) and not p.quiet(at(6, 30))


# ------------------------------------------------------------------ một lượt đầy đủ (MCP giả)

@dataclass
class FakeResult:
    structured_content: dict
    is_error: bool = False


class FakeClient:
    def __init__(self, server, calls):
        self.server, self.calls = server, calls

    async def call_tool(self, tool, args):
        self.calls.append((self.server.name, tool, args))
        if tool == "list_tasks":
            return FakeResult({"tasks": [{"id": 9, "deadline": "2026-12-10 17:00", "title": "Nộp hồ sơ KH-A",
                                          "kind": "requested", "requester": "KH-A"}]})
        if tool == "get_agenda":
            return FakeResult({"calendar": [
                {"start": "2026-12-10 16:00", "end": "17:00", "title": "A"},
                {"start": "2026-12-10 16:30", "end": "17:30", "title": "B"}]})
        if tool == "search_recent_discussions":
            return FakeResult({"messages": []})
        if tool == "list_handoff_tasks":
            return FakeResult({"tasks": []})
        if tool == "list_store_items":
            return FakeResult({"items": []})
        if tool == "list_broker_events":
            return FakeResult({"events": []})
        if tool == "list_trade_directives":
            return FakeResult({"directives": []})
        if tool == "get_price_watch":
            return FakeResult({"data_date": "2026-12-01", "stale": True, "near_orders": []})
        if tool == "get_portfolio_assistant":
            return FakeResult({"cash_in": {"today": [{"code": "FPT", "kind": "cash", "accounts": 1,
                                                      "receive": "1đ", "recorded": True}]}})
        raise AssertionError(tool)


def servers():
    return {n: sources.Server(n, f"http://127.0.0.1/{n}", "t" * 32) for n in ("comm-radar", "phone", "thp")}


def test_run_end_to_end(tmp_path):
    calls, sent = [], []

    @asynccontextmanager
    async def connect(server, timeout):
        yield FakeClient(server, calls)

    titles = []

    async def send(text, title=""):
        sent.append(text)
        titles.append(title)

    settings = SimpleNamespace(notify_dir=tmp_path)
    to_names = lambda text: text.replace("KH-A", "Anh Hùng")  # noqa: E731
    run = lambda now: proactive.run(servers(), settings, now, proactive.Policy(), to_names,  # noqa: E731
                                    connect=connect, send=send)
    # mỗi loại nhắc một tin, tiêu đề riêng
    assert anyio.run(run, at(15, 2)) == 3
    assert titles == ["⏰ Việc sắp tới hạn", "⚠️ Trùng lịch", "💰 THP: cổ tức về hôm nay"]
    assert "Nộp hồ sơ Anh Hùng" in sent[0] and "KH-A" not in sent[0]
    assert "Trùng lịch" in sent[1] and "FPT về hôm nay" in sent[2]
    assert ("thp", "get_portfolio_assistant", {"days": 7}) in calls
    # lượt sau: không lặp tin, không hỏi THP lần nữa trong ngày
    calls.clear()
    assert anyio.run(run, at(15, 7)) == 0
    assert not any(c[:2] == ("thp", "get_portfolio_assistant") for c in calls)
    saved = json.loads((tmp_path / "proactive.json").read_text(encoding="utf-8"))
    assert saved["marks"]["thp"] == "2026-12-10" and saved["count"] == 3


def test_run_send_failure_keeps_items(tmp_path):
    @asynccontextmanager
    async def connect(server, timeout):
        yield FakeClient(server, [])

    attempts = []

    async def failing(text, title=""):
        attempts.append(text)
        raise gateway.GatewayError("tắt")

    async def ok(text, title=""):
        attempts.append(text)

    settings = SimpleNamespace(notify_dir=tmp_path)
    assert anyio.run(lambda: proactive.run(servers(), settings, at(10), proactive.Policy(), str,
                                           connect=connect, send=failing)) == 0
    assert anyio.run(lambda: proactive.run(servers(), settings, at(10, 5), proactive.Policy(), str,
                                           connect=connect, send=ok)) == 1
    assert "Trùng lịch" in attempts[-1] and len(attempts) == 2
    saved = json.loads((tmp_path / "proactive.json").read_text(encoding="utf-8"))
    assert saved["count"] == 1 and saved["held"] == []


def test_run_any_send_error_keeps_items_and_saves_after_each_send(tmp_path):
    @asynccontextmanager
    async def connect(server, timeout):
        yield FakeClient(server, [])

    settings = SimpleNamespace(notify_dir=tmp_path)
    seen = []

    async def crash(text, title=""):
        # tin chưa tới máy: đã nằm sẵn trong hàng chờ trên đĩa (tiến trình bị giết lúc này cũng không mất tin)
        seen.append(json.loads((tmp_path / "proactive.json").read_text(encoding="utf-8")))
        raise RuntimeError("đứt giữa chừng")

    assert anyio.run(lambda: proactive.run(servers(), settings, at(10), proactive.Policy(), str,
                                           connect=connect, send=crash)) == 0
    assert seen[0]["held"] and seen[0]["count"] == 0
    saved = json.loads((tmp_path / "proactive.json").read_text(encoding="utf-8"))
    assert saved["held"] and saved["count"] == 0


def test_run_skips_when_another_run_holds_lock(tmp_path):
    import fcntl

    async def never(text, title=""):
        raise AssertionError("không được gửi")

    with open(tmp_path / "proactive.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert anyio.run(lambda: proactive.run(servers(), SimpleNamespace(notify_dir=tmp_path), at(10),
                                               proactive.Policy(), str, connect=None, send=never)) == 0
    assert not (tmp_path / "proactive.json").exists()


def test_run_steps_servers_in_parallel_with_budget():
    from brain_briefing import mcpcall

    class Slow:
        def __init__(self, server):
            self.server = server

        async def call_tool(self, tool, args):
            if self.server.name == "thp":
                await anyio.sleep(10)
            return FakeResult({"ok": True})

    @asynccontextmanager
    async def connect(server, timeout):
        yield Slow(server)

    steps = [sources.Step("a", "thp", "get_portfolio_assistant", {}), sources.Step("b", "phone", "get_agenda", {})]

    async def go():
        start = anyio.current_time()
        out = await mcpcall.run_steps(servers(), steps, connect=connect, timeout=5, budget=0.2)
        return out, anyio.current_time() - start

    out, took = anyio.run(go)
    assert not out[0].ok and out[1].ok and took < 2


def test_weekend_and_outside_window_skip_thp():
    state = proactive.State()
    def thp_assistant(now):
        return any(s.server == "thp" and s.tool == "get_portfolio_assistant" and s.args == {"days": 7}
                   for s in proactive.steps(now, state))
    assert not thp_assistant(at(14, 59))
    assert not thp_assistant(datetime(2026, 12, 12, 15, 5, tzinfo=TZ))
    assert thp_assistant(at(15, 5))


@pytest.mark.parametrize("raw", ["{", "[]", '{"day": 1, "unknown": 2}'])
def test_state_load_corrupt(tmp_path, raw):
    path = tmp_path / "proactive.json"
    path.write_text(raw, encoding="utf-8")
    state = proactive.State.load(path)
    assert isinstance(state, proactive.State)
    state.save(path)
    assert proactive.State.load(path).sent == {}


# ------------------------------------------------------------------ 12:00 tiền về chưa xử lý · 21:00 việc tồn

def test_thp_item_expires_end_of_day():
    from brain_briefing.proactive.rules.thp import thp_items
    items = thp_items({"cash_in": {"today": [{"code": "FPT", "kind": "cash", "accounts": 1, "receive": "1đ"}]}},
                      date(2026, 12, 10))
    assert items and items[0].until.startswith("2026-12-10T23:59")


def test_cash_today_with_and_without_cash_in():
    today = date(2026, 12, 10)
    new = {"cash_in": {"today": [{"code": "FPT", "kind": "cash"}, {"code": "HDB", "kind": "shares"}]}}
    assert [c["code"] for c in proactive.cash_today(new, today)] == ["FPT"]
    old = {"events": [{"date": "2026-12-10", "title": "Tiền cổ tức FPT về", "detail": "x"},
                      {"date": "2026-12-11", "title": "Tiền cổ tức VNM về"},
                      {"date": "2026-12-10", "title": "GDKHQ cổ tức tiền ACB"}]}
    assert [c["code"] for c in proactive.cash_today(old, today)] == ["FPT"]


def test_parse_cash_chats():
    assert proactive.parse_cash_chats(proactive.DEFAULT_CASH_CHATS) == []          # mặc định: chưa cấu hình = tắt
    assert proactive.parse_cash_chats("zalo:Hà,viber:Nhóm chứng từ") == [("zalo", "Hà"), ("viber", "Nhóm chứng từ")]
    assert proactive.parse_cash_chats(" Hà , ,viber:A:B") == [("", "Hà"), ("viber:a", "B")]


def test_handled_codes_today_platform_and_words():
    today = date(2026, 12, 10)
    msgs = [
        {"time": "2026-12-10 09:29", "platform": "zalo", "text": "tiền cổ tức FPT nay về, em làm phiếu dùm a"},
        {"time": "2026-12-09 09:00", "platform": "zalo", "text": "VNM rút"},          # hôm qua
        {"time": "2026-12-10 10:00", "platform": "viber", "text": "HPG chứng từ"},    # khác nền tảng
        {"time": "2026-12-10 10:05", "platform": "zalo", "text": "FPTS không phải FPT? có, FPTX"},
    ]
    assert proactive.handled_codes(msgs, ["FPT", "VNM", "HPG"], "zalo", today) == ({"FPT"}, False)
    generic = [{"time": "2026-12-10 11:00", "platform": "zalo", "text": "Em soạn chứng từ rút giúp anh"}]
    assert proactive.handled_codes(generic, ["FPT"], "zalo", today) == (set(), True)


def test_cash_noon_items_rules():
    today = date(2026, 12, 10)
    chats = [("zalo", "Hà"), ("viber", "Nhóm chứng từ")]
    one = [{"code": "FPT", "accounts": 3, "receive": "1đ"}]
    two = one + [{"code": "VNM"}]
    assert proactive.cash_noon_items(one, {"FPT"}, False, chats, today) == []
    assert proactive.cash_noon_items(one, set(), True, chats, today) == []  # một khoản: tin chung là đủ
    items = proactive.cash_noon_items(two, set(), True, chats, today)    # hai khoản: phải nêu mã
    assert len(items) == 1 and "• FPT: 3 TK" in items[0].text and "• VNM" in items[0].text
    assert "Hà (Zalo) / Nhóm chứng từ (Viber)" in items[0].text and items[0].urgent
    assert [ln for ln in proactive.cash_noon_items(two, {"FPT"}, False, chats, today)[0].text.splitlines()
            if ln.startswith("•")] == ["• VNM"]


def test_leftover_items():
    now = at(21, 2)
    tasks = [{"id": 1, "deadline": "2026-12-10 17:00", "title": "Gửi báo cáo", "kind": "self_commitment"},
             {"id": 2, "deadline": "2026-12-08 09:00", "title": "Cũ", "requester": "KH-A"},
             {"id": 3, "deadline": "2026-12-11 09:00", "title": "Mai"},
             {"id": 4, "deadline": "2026-12-10 10:00", "title": "Xong", "status": "likely_done"},
             {"id": 5, "deadline": None, "title": "Không hạn"}]
    reminders = [{"due": "2026-12-10 08:00", "title": "Mua thuốc"}, {"due": None, "title": "Không hạn"},
                 {"due": "2026-12-12 08:00", "title": "Sau"}]
    texts = [it.text for it in proactive.leftover_items(tasks, reminders, now)]
    assert texts == ["⏳ Gửi báo cáo — hạn 17:00 10/12 (tự hứa)", "⏳ Cũ — quá hạn từ 09:00 08/12 (KH-A nhờ)",
                     "⏳ Mua thuốc — lời nhắc iPhone 08:00 10/12"]


def test_evening_silent_when_nothing_and_grouped_otherwise():
    policy, state = proactive.Policy(), proactive.State()
    assert proactive.route(state, [], at(21, 2), policy) == []
    left = proactive.Item(key="l1", kind="leftover", text="⏳ A", urgent=False)
    bday = proactive.Item(key="s1", kind="special", text="🎂 B", urgent=False)
    left.title, bday.title = "⏳ Việc tồn hôm nay", "🎂 Ngày đặc biệt"
    out = proactive.route(state, [bday, left], at(21, 7), policy)
    assert out[0][0] == proactive.BATCH_TITLE
    # tin tối: mỗi tiêu đề một mục, việc tồn trước
    assert proactive.render(*out[0]) == "**⏳ Việc tồn hôm nay**\n⏳ A\n\n**🎂 Ngày đặc biệt**\n🎂 B"
    assert proactive.render(proactive.BATCH_TITLE, [asdict_item(bday)]) == "🎂 B"


def asdict_item(it):
    from dataclasses import asdict
    return asdict(it)


class NoonClient(FakeClient):
    async def call_tool(self, tool, args):
        self.calls.append((self.server.name, tool, args))
        if tool == "get_portfolio_assistant":
            return FakeResult({"events": [{"date": "2026-12-10", "title": "Tiền cổ tức FPT về"}]})
        if tool == "search_recent_discussions" and args.get("chat_name"):
            hit = args["chat_name"] == "Hà" and args["query"] == "FPT" and self.linh
            return FakeResult({"messages": [{"time": "2026-12-10 09:29", "platform": "zalo",
                                             "text": "tiền cổ tức FPT nay về"}] if hit else []})
        if tool == "list_tasks":
            return FakeResult({"tasks": []})
        if tool == "get_agenda":
            return FakeResult({"calendar": [], "reminders": []})
        return FakeResult({"messages": []})


@pytest.mark.parametrize("linh, expect", [(True, False), (False, True)])
def test_noon_end_to_end(tmp_path, linh, expect):
    sent = []

    @asynccontextmanager
    async def connect(server, timeout):
        c = NoonClient(server, [])
        c.linh = linh
        yield c

    async def send(text, title=""):
        sent.append(text)

    settings = SimpleNamespace(notify_dir=tmp_path)
    anyio.run(lambda: proactive.run(servers(), settings, at(12, 3), proactive.Policy(), str, connect=connect,
                                    send=send))
    assert bool(sent) is expect
    if expect:
        assert "chưa thấy nhắn soạn chứng từ rút" in sent[0] and "FPT" in sent[0]
    assert json.loads((tmp_path / "proactive.json").read_text(encoding="utf-8"))["marks"]["cash_noon"] == "2026-12-10"


# ------------------------------------------------------------------ CP đã phân bổ (comm-radar) → ghi date_receive THP

def ev(symbol, record, day="2026-12-10", detail="Cổ tức bằng cổ phiếu 10:1"):
    return {"kind": "share_allocation", "symbol": symbol, "record_date": record, "effective_date": day,
            "detail": detail, "time": f"{day} 08:43", "chat": "Mail công ty"}


PENDING = [
    {"symbol": "VDS", "ex_date": "2026-10-30", "qty": 12000, "accounts": ["TK#AAA111", "Cô Lan"], "rights": False},
    {"symbol": "CLI", "ex_date": "2026-09-18", "qty": 500, "accounts": ["TK#AAA111"], "rights": True},
    {"symbol": "DSH", "ex_date": "2026-09-01", "qty": 100, "accounts": [], "rights": False},  # khác đợt (ĐKCC xa)
    {"symbol": "TCB", "ex_date": "2026-10-29", "qty": 1000000, "accounts": ["TK#BBB222"], "rights": False},
]


def test_receive_items_match_symbol_and_record_date():
    events = [ev("VDS", "2026-11-02"), ev("CLI", "2026-09-21", detail="Thực hiện quyền 1:1"), ev("DSH", "2026-10-29"),
              ev("FPT", "2026-11-30")]
    [item] = proactive.receive_items(events, PENDING)
    assert item.urgent and item.key == "receive:2026-12-10:CLI:2026-09-18,VDS:2026-10-30"
    assert ("• VDS — CP cổ tức/thưởng, GDKHQ 30/10/2026: 12.000 CP · 2 TK (TK#AAA111, Cô Lan) — ĐKCC 02/11: "
            "Cổ tức bằng cổ phiếu 10:1") in item.text
    assert "CLI — CP quyền mua" in item.text and "DSH" not in item.text and "TCB" not in item.text
    assert '"Ghi ngày về THP VDS GDKHQ 30/10/2026; CLI GDKHQ 18/09/2026 = 10/12/2026"' in item.text \
        or '"Ghi ngày về THP CLI GDKHQ 18/09/2026; VDS GDKHQ 30/10/2026 = 10/12/2026"' in item.text


def test_receive_items_without_record_date_needs_single_lot_and_not_before_ex():
    one = [{"symbol": "VIB", "ex_date": "2026-09-10", "qty": 95000, "accounts": ["TK#C"], "rights": False}]
    [item] = proactive.receive_items([ev("VIB", None, day="2026-11-09")], one)
    assert "ngày 09/11/2026" in item.text and "ĐKCC" not in item.text
    two = one + [{"symbol": "VIB", "ex_date": "2026-11-20", "qty": 1, "accounts": [], "rights": False}]
    assert proactive.receive_items([ev("VIB", None, day="2026-11-09")], two) == []
    assert proactive.receive_items([ev("VIB", None, day="2026-09-01")], one) == []   # trước GDKHQ
    # hai sự kiện cùng mã: lấy lần phân bổ sớm nhất
    [item] = proactive.receive_items([ev("VIB", "2026-09-11", day="2026-11-12"),
                                      ev("VIB", "2026-09-11", day="2026-11-09")], one)
    assert item.key.startswith("receive:2026-11-09:")


class ReceiveClient(FakeClient):
    async def call_tool(self, tool, args):
        self.calls.append((self.server.name, tool, args))
        if tool == "list_broker_events":
            return FakeResult({"events": [ev("VDS", "2026-11-02"), ev("SIP", "2026-11-20")]})
        if tool == "get_portfolio_assistant":
            return FakeResult({"receive_pending": PENDING})
        if tool == "list_tasks":
            return FakeResult({"tasks": []})
        if tool == "get_agenda":
            return FakeResult({"calendar": [], "reminders": []})
        return FakeResult({"messages": []})


def test_receive_end_to_end_asks_thp_hourly(tmp_path):
    calls, sent = [], []

    @asynccontextmanager
    async def connect(server, timeout):
        yield ReceiveClient(server, calls)

    async def send(text, title=""):
        sent.append(text)

    settings = SimpleNamespace(notify_dir=tmp_path)
    run = lambda now: proactive.run(servers(), settings, now, proactive.Policy(), str,  # noqa: E731
                                    connect=connect, send=send)
    assert anyio.run(run, at(9)) == 1
    assert "VDS" in sent[0] and "= 10/12/2026" in sent[0] and "TCB" not in sent[0] and "SIP" not in sent[0]
    assert ("comm-radar", "list_broker_events", {"kind": "share_allocation", "days": 3}) in calls
    calls.clear()
    assert anyio.run(run, at(9, 30)) == 0  # chưa đủ 1 giờ: không hỏi THP lại
    assert not any(c[:2] == ("thp", "get_portfolio_assistant") for c in calls)
    assert anyio.run(run, at(10, 5)) == 0 and any(c[:2] == ("thp", "get_portfolio_assistant") for c in calls)  # hỏi lại, nhưng không báo trùng
    assert len(sent) == 1


def test_no_events_no_thp_call(tmp_path):
    calls = []

    @asynccontextmanager
    async def connect(server, timeout):
        yield FakeClient(server, calls)

    receive = [r for r in proactive.RULES if r.kind == "receive"]
    anyio.run(lambda: proactive.run(servers(), SimpleNamespace(notify_dir=tmp_path), at(9), proactive.Policy(), str,
                                    connect=connect, send=lambda text: anyio.sleep(0), rules=receive))
    assert ("comm-radar", "list_broker_events", {"kind": "share_allocation", "days": 3}) in calls
    assert not any(c[:2] == ("thp", "get_portfolio_assistant") for c in calls)


# ------------------------------------------------------------------ canh giá THP + chỉ đạo Ms Lan

def _order(**kw):
    base = {"portfolio": "Ms Lan", "symbol": "VCB", "side": "Mua", "price": "46,9", "guide": "≤47",
            "gap_label": "+0,2%", "met": True, "near": True, "size": "500 M"}
    return {**base, **kw}


def test_price_watch_items_buy_only_today_not_manual():
    today = date(2026, 12, 10)
    result = {"data_date": "2026-12-10", "trigger": "auto:10:25", "as_of_label": "Giá 10:15 10/12",
              "near_orders": [
                  _order(),
                  _order(symbol="HPG", price="19,8", guide="≤19,5", gap_label="−1,5%", met=False, size="1 B",
                         account="TK#ABC123", buy_limit_warn="room còn 900K CP"),
                  _order(symbol="FPT", side="Bán", guide="≥49"),                      # lệnh bán: bỏ
                  _order(symbol="MBB", completed=True),                                # đã khớp đủ: bỏ
              ]}
    items = proactive.price_watch_items(result, today)
    assert [it.kind for it in items] == ["price_watch", "price_watch"] and all(it.urgent for it in items)
    assert items[0].text == ("📈 Ms Lan · MUA VCB ĐẠT giá: 46,9 (chỉ đạo ≤47) · 500 M — canh giá 10:25 "
                             "(Giá 10:15 10/12)")
    assert "sắp chạm giá: 19,8 (chỉ đạo ≤19,5, −1,5%)" in items[1].text and "TK#ABC123" in items[1].text
    assert "⚠ room còn 900K CP" in items[1].text
    # sắp chạm → đạt là khoá mới (báo lại); hôm khác / bấm tay / dữ liệu cũ thì im
    assert items[1].key != proactive.price_watch_items(
        {**result, "near_orders": [_order(symbol="HPG", guide="≤19,5", account="TK#ABC123")]}, today)[0].key
    assert proactive.price_watch_items({**result, "data_date": "2026-12-09"}, today) == []
    assert proactive.price_watch_items({**result, "trigger": "manual"}, today) == []
    assert proactive.price_watch_items({**result, "stale": True}, today) == []
    report = proactive.price_watch_items({**result, "trigger": "report", "updated_at": "2026-12-10T16:20:05+07:00"},
                                         today)
    assert "canh giá 16:20" in report[0].text


def test_directive_items_buy_and_change():
    now = at(10)
    items = proactive.directive_items([
        {"id": 7, "time": "2026-12-10 09:55", "chat": "Team hỗ trợ", "portfolio": "msup", "symbol": "IMP",
         "action": "buy", "price": "29", "amount": "50tr", "plan_amount": "50M",
         "quote": "IMP mua tiếp từ 29k cho 50tr tiếp nha e"},
        {"id": 8, "time": "2026-12-10 09:56", "chat": "Team hỗ trợ", "portfolio": "msup", "symbol": "MBB",
         "action": "change_price", "price": "16,9", "old_price": "16,5", "amount": None, "plan_amount": None,
         "quote": "nâng 16.5 lên thành 16.9 nha e"},
        {"id": 9, "symbol": "VIB", "action": "buy", "price": "12,5", "amount": None, "plan_amount": None, "quote": "x"},
        {"id": 10, "symbol": "", "action": "buy", "price": "1"},                     # thiếu mã: bỏ
        {"id": 11, "symbol": "FPT", "action": "buy", "price": None},                 # thiếu giá: bỏ
        {"id": 12, "symbol": "FPT", "action": "buy", "price": "45", "portfolio": "thp"},  # không phải Ms Lan
    ], now)
    assert [it.key for it in items] == ["directive:7", "directive:8", "directive:9"]
    assert "«IMP mua tiếp từ 29k cho 50tr tiếp nha e» → MUA IMP giá ≤ 29 · 50M" in items[0].text
    assert '"Thêm vào kế hoạch Ms Lan: mua IMP giá 29 giá trị 50M, rồi chạy lại kế hoạch Ms Lan"' in items[0].text
    assert "đổi giá MUA MBB 16,5 → 16,9" in items[1].text
    assert '"Kế hoạch Ms Lan: đổi giá mua MBB từ 16,5 thành 16,9, rồi chạy lại kế hoạch Ms Lan"' in items[1].text
    assert "giá trị chưa rõ" in items[2].text
    assert items[0].until == "2026-12-11T09:55:00+07:00"


class WatchClient(FakeClient):
    async def call_tool(self, tool, args):
        self.calls.append((self.server.name, tool, args))
        if tool == "get_price_watch":
            return FakeResult({"data_date": "2026-12-10", "trigger": "auto:10:25", "near_orders": [_order()]})
        if tool == "list_trade_directives":
            return FakeResult({"directives": [{"id": 3, "time": "2026-12-10 09:58", "chat": "Team", "symbol": "FPT",
                                               "action": "buy", "price": "45", "plan_amount": "500M",
                                               "quote": "FPT 45 mua 500M nha"}]})
        if tool in ("list_tasks", "search_recent_discussions"):
            return FakeResult({"tasks": [], "messages": []})
        if tool == "get_agenda":
            return FakeResult({"calendar": []})
        if tool == "list_broker_events":
            return FakeResult({"events": []})
        raise AssertionError(tool)


def test_run_price_watch_and_directive_once(tmp_path):
    calls, sent = [], []

    @asynccontextmanager
    async def connect(server, timeout):
        yield WatchClient(server, calls)

    async def send(text, title=""):
        sent.append(text)

    settings = SimpleNamespace(notify_dir=tmp_path)
    run = lambda now: proactive.run(servers(), settings, now, proactive.Policy(), str,  # noqa: E731
                                    connect=connect, send=send)
    assert anyio.run(run, at(10, 30)) == 2                                       # canh giá + chỉ đạo: hai tin
    assert "MUA VCB ĐẠT giá" in sent[0] and "Ms Lan chỉ đạo" in sent[1] and "mua FPT giá 45 giá trị 500M" in sent[1]
    assert ("thp", "get_price_watch", {}) in calls
    assert ("comm-radar", "list_trade_directives", {"hours": 24}) in calls
    assert anyio.run(run, at(10, 35)) == 0                                       # không lặp
    # cuối tuần / ngoài giờ: không đọc canh giá
    assert not any(s.tool == "get_price_watch" for s in proactive.steps(at(8, 59), proactive.State()))
    assert any(s.tool == "get_price_watch" for s in proactive.steps(at(14, 59), proactive.State()))
    assert not any(s.tool == "get_price_watch" for s in proactive.steps(at(15, 0), proactive.State()))
    assert not any(s.tool == "get_price_watch"
                   for s in proactive.steps(datetime(2026, 12, 12, 10, 30, tzinfo=TZ), proactive.State()))


# ------------------------------------------------------------------ khung danh mục + loại nhắc mới (12/2026)

CAL = {"trading_calendar": {"years": [2026, 2027], "non_trading_days": ["2026-12-31", "2027-01-01"]}}


def test_trading_calendar_helpers():
    assert proactive.trading_day(date(2026, 12, 10), CAL)
    assert not proactive.trading_day(date(2026, 12, 12), CAL)               # thứ Bảy
    assert not proactive.trading_day(date(2026, 12, 31), CAL)               # nghỉ lễ
    assert proactive.trading_day(date(2026, 12, 31), None)                  # không có lịch → T2–T6
    assert proactive.first_trading_day_of_month(date(2027, 1, 4), CAL)      # 1/1 nghỉ, 2–3 cuối tuần
    assert not proactive.first_trading_day_of_month(date(2027, 1, 5), CAL)
    assert proactive.first_trading_day_of_month(date(2026, 12, 1), CAL)


def test_monthly_fees_first_trading_day_only():
    data = {**CAL, "generated_at": "2026-12-31T09:05:00+00:00", "monthly_fees": [
        {"month": "2026-12", "month_label": "12/2026", "problems": ["chưa nhập lãi margin", "phí lưu ký thiếu 2 TK"]},
        {"month": "2027-01", "month_label": "01/2027", "problems": ["chưa nhập phí lưu ký"]}]}  # tháng này: chưa tới
    items = proactive.monthly_fees_items(data, date(2027, 1, 4), TZ)
    assert len(items) == 1 and items[0].key == "monthly_fees:2026-12" and items[0].urgent
    assert "Tháng 12/2026: chưa nhập lãi margin; phí lưu ký thiếu 2 TK" in items[0].text
    assert "16:05 31/12" in items[0].text and "01/2027" not in items[0].text
    assert proactive.monthly_fees_items(data, date(2027, 1, 5)) == []        # không phải ngày GD đầu tháng
    assert proactive.monthly_fees_items({**data, "monthly_fees": []}, date(2027, 1, 4)) == []


def test_daily_report_items():
    today = date(2026, 12, 10)
    assert proactive.daily_report_items({**CAL, "daily_report": {"date": "2026-12-10"}}, today) == []
    [it] = proactive.daily_report_items({**CAL, "daily_report": {"date": "2026-12-09"}}, today)
    assert it.key == "daily_report:2026-12-10" and "lần gần nhất 09/12" in it.text
    assert "chưa thấy lần nào" in proactive.daily_report_items({"daily_report": {"date": None}}, today)[0].text
    assert proactive.daily_report_items({"data_date": "2026-12-10"}, today) == []          # THP cũ: không có trường
    assert proactive.daily_report_items({**CAL, "daily_report": {"date": "2026-12-30"}}, date(2026, 12, 31)) == []


def contact(first_today=None, waiting=(), chat_type="group"):
    return {"contacts": [{"name": "Ms Lan", "my_first_today": first_today, "my_messages_today": 0 if not first_today
                          else 1, "chats": [{"platform": "whatsapp", "chat": "NH-1", "chat_type": chat_type,
                                             "last_me": "2026-12-10 07:55",
                                             "waiting": [{"time": t, "text": x} for t, x in waiting]}]}]}


def test_morning_bulletin_items():
    now = at(8, 2)
    [it] = proactive.morning_bulletin_items(contact(), CAL, now)
    assert it.key == "morning_bulletin:Ms Lan:2026-12-10" and "08:02 chưa thấy gửi bản tin sáng" in it.text
    assert "whatsapp · NH-1" in it.text
    assert proactive.morning_bulletin_items(contact("2026-12-10 07:55"), CAL, now) == []
    assert proactive.morning_bulletin_items(contact(), CAL, at(8, 2, 31)) == []          # nghỉ lễ
    assert proactive.morning_bulletin_items({"contacts": []}, CAL, now) == []


def test_unanswered_items_after_10_minutes():
    data = contact("2026-12-10 07:55", [("2026-12-10 09:50", "VCB sao rồi e"), ("2026-12-10 09:55", "??")])
    assert proactive.unanswered_items(data, at(9, 59)) == []
    [it] = proactive.unanswered_items(data, at(10, 0))
    assert "Ms Lan nhắn 10 phút chưa trả lời (whatsapp · nhóm NH-1, từ 09:50, 2 tin): «VCB sao rồi e» / «??»" \
        in it.text
    assert it.key == "unanswered:Ms Lan:whatsapp:NH-1:2026-12-10 09:50"
    assert it.until == at(12, 50).isoformat()
    assert proactive.unanswered_items(contact(waiting=[]), at(10)) == []


def test_unanswered_uses_minutes_set_in_comm_radar():
    data = contact("2026-12-10 07:55", [("2026-12-10 09:50", "hỏi")])
    data["contacts"][0]["alert_minutes"] = 30
    assert proactive.unanswered_items(data, at(10, 0)) == []
    assert proactive.unanswered_items(data, at(10, 20))
    data["contacts"][0]["chats"][0]["alert_minutes"] = 5                  # mức riêng của chat thắng
    [it] = proactive.unanswered_items(data, at(9, 55))
    data["contacts"][0].update(kind="chat", name="Nhóm KH")
    [it] = proactive.unanswered_items(data, at(9, 55))
    assert "Chat Nhóm KH có tin 5 phút chưa trả lời" in it.text


class AllClient(FakeClient):
    async def call_tool(self, tool, args):
        self.calls.append((self.server.name, tool, args))
        if tool == "get_contact_activity":
            return FakeResult(contact(None, [("2026-12-10 07:40", "chào e")]))
        if tool == "get_portfolio_assistant":
            return FakeResult({**CAL, "daily_report": {"date": "2026-12-09"}, "monthly_fees": [],
                               "cash_in": {"today": []}})
        if tool == "get_price_watch":
            return FakeResult({"data_date": "2026-12-01", "stale": True})
        return await super().call_tool(tool, args)


def run_all(tmp_path, now, calls, sent, rules=None):
    @asynccontextmanager
    async def connect(server, timeout):
        yield AllClient(server, calls)

    async def send(text, title=""):
        sent.append(text)

    return anyio.run(lambda: proactive.run(servers(), SimpleNamespace(notify_dir=tmp_path), now, proactive.Policy(),
                                           str, connect=connect, send=send, rules=rules))


def test_morning_run_calls_each_tool_once_and_sends_new_kinds(tmp_path):
    calls, sent = [], []
    assert run_all(tmp_path, at(8, 31), calls, sent) == 3   # trùng lịch, bản tin sáng, chưa trả lời: 3 tin
    # THP_DAY dùng chung cho monthly_fees + morning_bulletin: gọi đúng một lần; get_contact_activity cũng vậy
    assert calls.count(("thp", "get_portfolio_assistant", {"days": 1})) == 1
    assert calls.count(("comm-radar", "get_contact_activity", {"hours": 12})) == 1
    assert any("chưa thấy gửi bản tin sáng cho Ms Lan" in t for t in sent)
    assert any("nhắn 51 phút chưa trả lời" in t for t in sent)
    calls.clear()
    assert run_all(tmp_path, at(8, 36), calls, sent) == 0               # không lặp; hôm nay đã xét xong
    assert ("thp", "get_portfolio_assistant", {"days": 1}) not in calls


def test_daily_report_run_at_16(tmp_path):
    calls, sent = [], []
    rules = [r for r in proactive.RULES if r.kind == "daily_report"]
    assert run_all(tmp_path, at(15, 59), calls, sent, rules) == 0 and calls == []
    assert run_all(tmp_path, at(16, 0), calls, sent, rules) == 1 and "chưa chạy báo cáo THP hôm nay" in sent[0]
    assert run_all(tmp_path, at(16, 5), calls, sent, rules) == 0
    assert calls.count(("thp", "get_portfolio_assistant", {"days": 1})) == 1


def test_disable_and_broken_rule_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PROACTIVE_DISABLE", "unanswered, thp")
    kinds = {r.kind for r in proactive.active_rules()}
    assert "unanswered" not in kinds and not any(r.source == "thp" for r in proactive.active_rules())
    assert "directive" in kinds and "(tắt)" in proactive.describe()

    async def boom(ctx):
        raise RuntimeError("hỏng")
    broken = proactive.Rule("broken", "x", "", "", lambda ctx: [sources.Step("a", "phone", "get_agenda", {"days": 7})],
                            boom)
    ok = [r for r in proactive.RULES if r.kind == "conflict"]
    calls, sent = [], []
    assert run_all(tmp_path, at(10), calls, sent, [broken, *ok]) == 1 and "Trùng lịch" in sent[0]


def test_state_migrates_legacy_marks(tmp_path):
    path = tmp_path / "proactive.json"
    path.write_text(json.dumps({"thp_day": "2026-12-10", "noon_day": "2026-12-09", "receive_at": "x"}), encoding="utf-8")
    state = proactive.State.load(path)
    assert state.marks == {"thp": "2026-12-10", "cash_noon": "2026-12-09", "receive": "x"}
    state.save(path)
    assert "thp_day" not in json.loads(path.read_text(encoding="utf-8"))


def test_rules_declare_every_tool_they_call(tmp_path):
    """make tokens kiểm theo Rule.tools: mọi tool một loại nhắc gọi phải được khai báo."""
    declared = {(srv, t) for srv, tools in proactive.required_tools(proactive.RULES).items() for t in tools}
    assert all(rule.tools for rule in proactive.RULES)
    for hour, minute in ((8, 31), (9, 5), (12, 5), (15, 5), (16, 5), (21, 5)):
        calls = []
        (tmp_path / str(hour)).mkdir()
        run_all(tmp_path / str(hour), at(hour, minute), calls, [])
        assert calls and {(c[0], c[1]) for c in calls} <= declared, (hour, calls)


def test_every_rule_has_unique_title_and_items_carry_it(tmp_path):
    titles = [r.title for r in proactive.RULES]
    assert all(t.strip() for t in titles) and len(set(titles)) == len(titles)
    sent = []

    @asynccontextmanager
    async def connect(server, timeout):
        yield AllClient(server, [])

    async def send(text, title=""):
        sent.append((title, text))

    anyio.run(lambda: proactive.run(servers(), SimpleNamespace(notify_dir=tmp_path), at(8, 31), proactive.Policy(),
                                    str, connect=connect, send=send))
    by_kind = {r.title: r.kind for r in proactive.RULES}
    assert sent and all(title in by_kind for title, _ in sent)
    assert not any(text.startswith(proactive.URGENT_TITLE) for _, text in sent)  # tiêu đề nằm ở gateway, không ở thân


def test_daily_cap_counts_messages_and_old_queue_items_get_fallback_title():
    policy, state = proactive.Policy(daily_max=1), proactive.State()
    a = proactive.Item(key="a", kind="deadline", text="⏰ A", urgent=True, title="⏰ Việc sắp tới hạn")
    b = proactive.Item(key="b", kind="conflict", text="⚠️ B", urgent=True, title="⚠️ Trùng lịch")
    out = proactive.route(state, [a, b], at(10), policy)
    assert [t for t, _ in out] == ["⏰ Việc sắp tới hạn"] and [r["key"] for r in state.batch] == ["b"]
    state2 = proactive.State(held=[{"key": "x", "kind": "deadline", "text": "cũ", "urgent": True}])
    assert proactive.route(state2, [], at(10), proactive.Policy())[0][0] == proactive.URGENT_TITLE


def test_unconfigured_personal_rules_are_off(monkeypatch):
    """Chưa đặt TRADE_DIRECTIVE_INVESTOR / PROACTIVE_CASH_CHATS (bản clone mới) → bản tin sáng và rút cổ tức tắt, không hỏi
    MCP. Chỉ đạo mua và tin chưa trả lời vẫn hỏi comm-radar như main (comm-radar chưa khai ai thì trả rỗng)."""
    from brain_briefing.proactive.engine import Ctx
    monkeypatch.delenv("TRADE_DIRECTIVE_INVESTOR", raising=False)
    state = proactive.State()
    kinds = {r.kind: r for r in proactive.RULES}
    ctx = Ctx(at(8, 30), state, options={"cash_chats": None})
    assert kinds["directive"].needs(ctx) and kinds["unanswered"].needs(ctx)
    assert kinds["morning_bulletin"].needs(ctx) == []
    assert kinds["cash_noon"].needs(Ctx(at(12, 5), state, options={"cash_chats": None})) == []
    assert kinds["cash_noon"].needs(Ctx(at(12, 5), state, options={"cash_chats": "zalo:Hà"}))
    monkeypatch.setenv("TRADE_DIRECTIVE_INVESTOR", "Ms Lan")
    assert kinds["directive"].needs(ctx) and kinds["morning_bulletin"].needs(ctx)


def test_morning_bulletin_uses_only_contact_when_names_differ():
    """Tên bên comm-radar khác TRADE_DIRECTIVE_INVESTOR mà comm-radar chỉ theo dõi một người → vẫn nhắc."""
    result = {"contacts": [{"name": "nhà đầu tư", "chats": [{"platform": "zalo", "chat": "X"}], "my_first_today": None}]}
    assert proactive.morning_bulletin_items(result, None, at(8, 5), name="Ms Lan")
    two = {"contacts": result["contacts"] + [{"name": "Khác", "chats": [{"platform": "zalo", "chat": "Y"}]}]}
    assert proactive.morning_bulletin_items(two, None, at(8, 5), name="Ms Lan") == []


# ------------------------------------------------------------------ việc comm-radar tự nhận, giao trợ lý (dữ liệu giả)

from brain_briefing.proactive.rules import handoff  # noqa: E402


def _ho(**kw):
    base = {"id": 31, "status": "open", "kind": "requested", "title": "Tổng hợp danh mục tháng 11 cho KH-A",
            "requester": "KH-A", "platform": "zalo", "chat": "KH-A", "deadline": "2026-12-13 17:00",
            "urgency": "normal", "handoff": "ready", "handoff_kind": "prep"}
    return {**base, **kw}


def test_handoff_items_prep_draft_and_urgency():
    items, back = handoff.handoff_items([_ho(), _ho(id=32, title="Trả lời mail KH-B về phí", handoff_kind="draft",
                                                    deadline="2026-12-10 20:00")], at(15))
    assert back == [] and [it.key for it in items] == ["handoff:31", "handoff:32"]
    assert "Chuẩn bị ghi chú và lời nhắc cho việc #31" in items[0].text and not items[0].urgent
    assert "Soạn nháp trả lời cho việc #32" in items[1].text and "tự gửi" in items[1].text and items[1].urgent


@pytest.mark.parametrize("title", ["Chuyển tiền cổ tức cho KH-A", "Đặt lệnh mua 1000 HPG", "bán FPT giá 120",
                                   "Thanh toán thẻ", "Xoá file cũ", "Ký hợp đồng với KH-C"])
def test_handoff_risky_goes_back_to_owner(title):
    items, back = handoff.handoff_items([_ho(title=title)], at(15))
    assert items == [] and back == [31]


def test_handoff_not_risky_words():
    for title in ("Hỏi bạn về lịch họp", "Lịch mùa thi của con", "Báo cáo ban giám đốc"):
        assert not handoff.risky({"title": title}), title


def test_handoff_skips_uncertain_and_already_claimed():
    items, back = handoff.handoff_items([_ho(assignee_uncertain=True), _ho(id=33, handoff="claimed")], at(15))
    assert items == [] and back == [31]


def test_handoff_reports_claimed_only_with_token(monkeypatch, tmp_path):
    posted = []
    monkeypatch.setattr(handoff, "_post", lambda url, token, tid, state, note="": posted.append((url, tid, state)) or True)
    anyio.run(handoff.report, {}, [31], [32])
    assert posted == []                                          # thiếu token: chỉ báo chủ, không gọi comm-radar
    anyio.run(handoff.report, {"handoff_url": "http://127.0.0.1:8710/internal/handoff", "handoff_token": "h" * 32},
              [31], [32])
    assert posted == [("http://127.0.0.1:8710/internal/handoff", 31, "claimed"),
                      ("http://127.0.0.1:8710/internal/handoff", 32, "skipped")]


def test_handoff_rule_in_full_run(monkeypatch, tmp_path):
    class HandoffClient(FakeClient):
        async def call_tool(self, tool, args):
            if tool == "list_handoff_tasks":
                self.calls.append((self.server.name, tool, args))
                return FakeResult({"tasks": [_ho()]})
            return await super().call_tool(tool, args)

    posted, sent, calls = [], [], []
    monkeypatch.setattr(handoff, "_post", lambda url, token, tid, state, note="": posted.append((tid, state)) or True)

    @asynccontextmanager
    async def connect(server, timeout):
        yield HandoffClient(server, calls)

    async def send(text, title=""):
        sent.append((title, text))

    settings = SimpleNamespace(notify_dir=tmp_path, handoff_url="http://127.0.0.1:8710/internal/handoff",
                               handoff_token="h" * 32)
    rules = [r for r in proactive.RULES if r.kind == "handoff"]
    anyio.run(lambda: proactive.run(servers(), settings, at(21, 5), proactive.Policy(), str, connect=connect,
                                    send=send, rules=rules))
    assert posted == [(31, "claimed")]
    assert sent and sent[0][0] == proactive.BATCH_TITLE and "#31" in sent[0][1]   # không gấp: vào tin tối


# ------------------------------------------------------------------ nơi nhận: phiên chat / Lời nhắc iPhone


def test_routes_defaults_and_override():
    from brain_briefing.proactive import engine
    from brain_briefing.proactive.core import parse_routes
    assert parse_routes("deadline=chat, unanswered=reminder,bad=xx,=chat") == {"deadline": "chat",
                                                                             "unanswered": "reminder"}
    rules = proactive.RULES
    assert engine.routes(rules, {})["deadline"] == "reminder" and engine.routes(rules, {})["conflict"] == "chat"
    assert engine.routes(rules, {"PROACTIVE_ROUTES": "deadline=chat,khong-co=reminder"})["deadline"] == "chat"
    assert "khong-co" not in engine.routes(rules, {"PROACTIVE_ROUTES": "khong-co=reminder"})
    # chưa cấu hình Lời nhắc iPhone → không có hàm gửi (mọi tin đi phiên chat)
    assert engine.remind_sender(SimpleNamespace()) is None
    assert engine.remind_sender(SimpleNamespace(remind_token="r" * 32, phone_listen="127.0.0.1:8720")) is not None


def _route_run(tmp_path, remind, env=None):
    calls, sent, reminders = [], [], []

    @asynccontextmanager
    async def connect(server, timeout):
        yield FakeClient(server, calls)

    async def send(text, title=""):
        sent.append(title)

    async def rem(payload):
        if remind == "fail":
            raise OSError("phone tắt")
        reminders.append(payload)

    to_names = lambda text: text.replace("KH-A", "Anh Hùng")  # noqa: E731
    n = anyio.run(lambda: proactive.run(servers(), SimpleNamespace(notify_dir=tmp_path), at(15, 2), proactive.Policy(),
                                        to_names, connect=connect, send=send,
                                        remind=None if remind is None else rem, env=env or {}))
    return n, sent, reminders


def test_deadline_goes_to_iphone_reminders_when_configured(tmp_path):
    n, sent, reminders = _route_run(tmp_path, "ok")
    assert "⏰ Việc sắp tới hạn" not in sent and "⚠️ Trùng lịch" in sent      # gợi ý (trùng lịch) vẫn vào chat
    assert len(reminders) == 1 and n == len(sent)                            # lời nhắc không tính là tin chat
    r = reminders[0]
    assert r["key"].startswith("comm-radar-") and "Anh Hùng" in r["title"] and "KH-A" not in r["title"]
    assert r["due"].startswith("2026-12-10T")                                # hạn của việc, có múi giờ
    # lượt sau không tạo lại
    n2, sent2, reminders2 = _route_run(tmp_path, "ok")
    assert reminders2 == [] and n2 == 0


def test_reminder_failure_or_not_configured_falls_back_to_chat(tmp_path):
    _n, sent, reminders = _route_run(tmp_path / "a", "fail")
    assert "⏰ Việc sắp tới hạn" in sent and reminders == []
    _n, sent, _r = _route_run(tmp_path / "b", None)
    assert "⏰ Việc sắp tới hạn" in sent
    _n, sent, reminders = _route_run(tmp_path / "c", "ok", {"PROACTIVE_ROUTES": "deadline=chat"})
    assert "⏰ Việc sắp tới hạn" in sent and reminders == []
