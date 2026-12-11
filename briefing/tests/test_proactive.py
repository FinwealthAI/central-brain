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
        if tool == "list_broker_events":
            return FakeResult({"events": []})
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

    async def send(text):
        sent.append(text)

    settings = SimpleNamespace(notify_dir=tmp_path)
    to_names = lambda text: text.replace("KH-A", "Anh Hùng")  # noqa: E731
    run = lambda now: proactive.run(servers(), settings, now, proactive.Policy(), to_names,  # noqa: E731
                                    connect=connect, send=send)
    assert anyio.run(run, at(15, 2)) == 1
    assert len(sent) == 1 and "Anh Hùng" in sent[0] and "KH-A" not in sent[0]
    assert "Trùng lịch" in sent[0] and "FPT về hôm nay" in sent[0] and "Nộp hồ sơ" in sent[0]
    assert ("thp", "get_portfolio_assistant", {"days": 7}) in calls
    # lượt sau: không lặp tin, không hỏi THP lần nữa trong ngày
    calls.clear()
    assert anyio.run(run, at(15, 7)) == 0
    assert not any(c[0] == "thp" for c in calls)
    saved = json.loads((tmp_path / "proactive.json").read_text(encoding="utf-8"))
    assert saved["thp_day"] == "2026-12-10" and saved["count"] == 1


def test_run_send_failure_keeps_items(tmp_path):
    @asynccontextmanager
    async def connect(server, timeout):
        yield FakeClient(server, [])

    attempts = []

    async def failing(text):
        attempts.append(text)
        raise gateway.GatewayError("tắt")

    async def ok(text):
        attempts.append(text)

    settings = SimpleNamespace(notify_dir=tmp_path)
    assert anyio.run(lambda: proactive.run(servers(), settings, at(10), proactive.Policy(), str,
                                           connect=connect, send=failing)) == 0
    assert anyio.run(lambda: proactive.run(servers(), settings, at(10, 5), proactive.Policy(), str,
                                           connect=connect, send=ok)) == 1
    assert "Trùng lịch" in attempts[-1] and len(attempts) == 2
    saved = json.loads((tmp_path / "proactive.json").read_text(encoding="utf-8"))
    assert saved["count"] == 1 and saved["held"] == []


def test_weekend_and_outside_window_skip_thp():
    state = proactive.State()
    assert not any(s.server == "thp" for s in proactive.steps(at(14, 59), state))
    assert not any(s.server == "thp" for s in proactive.steps(datetime(2026, 12, 12, 15, 5, tzinfo=TZ), state))
    assert any(s.server == "thp" for s in proactive.steps(at(15, 5), state))


@pytest.mark.parametrize("raw", ["{", "[]", '{"day": 1, "unknown": 2}'])
def test_state_load_corrupt(tmp_path, raw):
    path = tmp_path / "proactive.json"
    path.write_text(raw, encoding="utf-8")
    state = proactive.State.load(path)
    assert isinstance(state, proactive.State)
    state.save(path)
    assert proactive.State.load(path).sent == {}


# ------------------------------------------------------------------ 12:00 tiền về chưa xử lý · 21:00 việc tồn

def test_cash_today_with_and_without_cash_in():
    today = date(2026, 12, 10)
    new = {"cash_in": {"today": [{"code": "FPT", "kind": "cash"}, {"code": "HDB", "kind": "shares"}]}}
    assert [c["code"] for c in proactive.cash_today(new, today)] == ["FPT"]
    old = {"events": [{"date": "2026-12-10", "title": "Tiền cổ tức FPT về", "detail": "x"},
                      {"date": "2026-12-11", "title": "Tiền cổ tức VNM về"},
                      {"date": "2026-12-10", "title": "GDKHQ cổ tức tiền ACB"}]}
    assert [c["code"] for c in proactive.cash_today(old, today)] == ["FPT"]


def test_parse_cash_chats():
    assert proactive.parse_cash_chats(proactive.DEFAULT_CASH_CHATS) == [("zalo", "Linh"), ("viber", "THP Team Cu li")]
    assert proactive.parse_cash_chats(" Linh , ,viber:A:B") == [("", "Linh"), ("viber:a", "B")]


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
    chats = [("zalo", "Linh"), ("viber", "THP Team Cu li")]
    one = [{"code": "FPT", "accounts": 3, "receive": "1đ"}]
    two = one + [{"code": "VNM"}]
    assert proactive.cash_noon_items(one, {"FPT"}, False, chats, today) == []
    assert proactive.cash_noon_items(one, set(), True, chats, today) == []  # một khoản: tin chung là đủ
    items = proactive.cash_noon_items(two, set(), True, chats, today)    # hai khoản: phải nêu mã
    assert len(items) == 1 and "• FPT: 3 TK" in items[0].text and "• VNM" in items[0].text
    assert "Linh (Zalo) / THP Team Cu li (Viber)" in items[0].text and items[0].urgent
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
    out = proactive.route(state, [left, bday], at(21, 7), policy)
    assert proactive.render(*out[0]) == "🌙 Tin tối\nViệc tồn hôm nay:\n⏳ A\nKhác:\n🎂 B"
    assert proactive.render(proactive.BATCH_TITLE, [asdict_item(bday)]) == "🌙 Tin tối\n🎂 B"


def asdict_item(it):
    from dataclasses import asdict
    return asdict(it)


class NoonClient(FakeClient):
    async def call_tool(self, tool, args):
        self.calls.append((self.server.name, tool, args))
        if tool == "get_portfolio_assistant":
            return FakeResult({"events": [{"date": "2026-12-10", "title": "Tiền cổ tức FPT về"}]})
        if tool == "search_recent_discussions" and args.get("chat_name"):
            hit = args["chat_name"] == "Linh" and args["query"] == "FPT" and self.linh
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

    async def send(text):
        sent.append(text)

    settings = SimpleNamespace(notify_dir=tmp_path)
    anyio.run(lambda: proactive.run(servers(), settings, at(12, 3), proactive.Policy(), str, connect=connect,
                                    send=send))
    assert bool(sent) is expect
    if expect:
        assert "chưa thấy nhắn soạn chứng từ rút" in sent[0] and "FPT" in sent[0]
    assert json.loads((tmp_path / "proactive.json").read_text(encoding="utf-8"))["noon_day"] == "2026-12-10"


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

    async def send(text):
        sent.append(text)

    settings = SimpleNamespace(notify_dir=tmp_path)
    run = lambda now: proactive.run(servers(), settings, now, proactive.Policy(), str,  # noqa: E731
                                    connect=connect, send=send)
    assert anyio.run(run, at(9)) == 1
    assert "VDS" in sent[0] and "= 10/12/2026" in sent[0] and "TCB" not in sent[0] and "SIP" not in sent[0]
    assert ("comm-radar", "list_broker_events", {"kind": "share_allocation", "days": 3}) in calls
    calls.clear()
    assert anyio.run(run, at(9, 30)) == 0  # chưa đủ 1 giờ: không hỏi THP lại
    assert not any(c[0] == "thp" for c in calls)
    assert anyio.run(run, at(10, 5)) == 0 and any(c[0] == "thp" for c in calls)  # hỏi lại, nhưng không báo trùng
    assert len(sent) == 1


def test_no_events_no_thp_call(tmp_path):
    calls = []

    @asynccontextmanager
    async def connect(server, timeout):
        yield FakeClient(server, calls)

    anyio.run(lambda: proactive.run(servers(), SimpleNamespace(notify_dir=tmp_path), at(9), proactive.Policy(), str,
                                    connect=connect, send=lambda text: anyio.sleep(0)))
    assert ("comm-radar", "list_broker_events", {"kind": "share_allocation", "days": 3}) in calls
    assert not any(c[0] == "thp" for c in calls)
