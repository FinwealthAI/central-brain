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
        if tool == "get_contact_activity":
            return FakeResult({"contacts": []})
        if tool == "list_handoff_tasks":
            return FakeResult({"tasks": []})
        if tool == "list_store_items":
            return FakeResult({"items": []})
        raise AssertionError(tool)


def servers():
    return {n: sources.Server(n, f"http://127.0.0.1/{n}", "t" * 32) for n in ("comm-radar", "phone")}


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
    assert anyio.run(run, at(15, 2)) == 2
    assert titles == ["⏰ Việc sắp tới hạn", "⚠️ Trùng lịch"]
    assert "Nộp hồ sơ Anh Hùng" in sent[0] and "KH-A" not in sent[0]
    assert "Trùng lịch" in sent[1]
    assert ("comm-radar", "get_contact_activity", {"hours": 12}) in calls
    # lượt sau: không lặp tin
    assert anyio.run(run, at(15, 7)) == 0
    saved = json.loads((tmp_path / "proactive.json").read_text(encoding="utf-8"))
    assert saved["count"] == 2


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
            if self.server.name == "comm-radar":
                await anyio.sleep(10)
            return FakeResult({"ok": True})

    @asynccontextmanager
    async def connect(server, timeout):
        yield Slow(server)

    steps = [sources.Step("a", "comm-radar", "list_tasks", {}), sources.Step("b", "phone", "get_agenda", {})]

    async def go():
        start = anyio.current_time()
        out = await mcpcall.run_steps(servers(), steps, connect=connect, timeout=5, budget=0.2)
        return out, anyio.current_time() - start

    out, took = anyio.run(go)
    assert not out[0].ok and out[1].ok and took < 2


@pytest.mark.parametrize("raw", ["{", "[]", '{"day": 1, "unknown": 2}'])
def test_state_load_corrupt(tmp_path, raw):
    path = tmp_path / "proactive.json"
    path.write_text(raw, encoding="utf-8")
    state = proactive.State.load(path)
    assert isinstance(state, proactive.State)
    state.save(path)
    assert proactive.State.load(path).sent == {}


# ------------------------------------------------------------------ 21:00 việc tồn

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


# ------------------------------------------------------------------ tin chưa trả lời

def contact(first_today=None, waiting=(), chat_type="group"):
    return {"contacts": [{"name": "Anh Bình", "my_first_today": first_today, "my_messages_today": 0 if not first_today
                          else 1, "chats": [{"platform": "whatsapp", "chat": "NH-1", "chat_type": chat_type,
                                             "last_me": "2026-12-10 07:55",
                                             "waiting": [{"time": t, "text": x} for t, x in waiting]}]}]}


def test_unanswered_items_after_10_minutes():
    data = contact("2026-12-10 07:55", [("2026-12-10 09:50", "mai họp mấy giờ em"), ("2026-12-10 09:55", "??")])
    assert proactive.unanswered_items(data, at(9, 59)) == []
    [it] = proactive.unanswered_items(data, at(10, 0))
    assert "Anh Bình nhắn 10 phút chưa trả lời (whatsapp · nhóm NH-1, từ 09:50, 2 tin): «mai họp mấy giờ em» / «??»" \
        in it.text
    assert it.key == "unanswered:Anh Bình:whatsapp:NH-1:2026-12-10 09:50"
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
        return await super().call_tool(tool, args)


def run_all(tmp_path, now, calls, sent, rules=None):
    @asynccontextmanager
    async def connect(server, timeout):
        yield AllClient(server, calls)

    async def send(text, title=""):
        sent.append(text)

    return anyio.run(lambda: proactive.run(servers(), SimpleNamespace(notify_dir=tmp_path), now, proactive.Policy(),
                                           str, connect=connect, send=send, rules=rules))


def test_run_calls_each_tool_once_and_does_not_repeat(tmp_path):
    calls, sent = [], []
    assert run_all(tmp_path, at(8, 31), calls, sent) == 2   # trùng lịch, chưa trả lời (việc 17:00 còn quá 5 giờ)
    assert calls.count(("comm-radar", "get_contact_activity", {"hours": 12})) == 1
    assert any("nhắn 51 phút chưa trả lời" in t for t in sent)
    assert run_all(tmp_path, at(8, 36), calls, sent) == 0               # không lặp


def test_disable_and_broken_rule_isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PROACTIVE_DISABLE", "unanswered, phone")
    kinds = {r.kind for r in proactive.active_rules()}
    assert "unanswered" not in kinds and not any(r.source == "phone" for r in proactive.active_rules())
    assert "deadline" in kinds and "(tắt)" in proactive.describe()

    async def boom(ctx):
        raise RuntimeError("hỏng")
    broken = proactive.Rule("broken", "x", "", "", lambda ctx: [sources.Step("a", "phone", "get_agenda", {"days": 7})],
                            boom)
    ok = [r for r in proactive.RULES if r.kind == "conflict"]
    calls, sent = [], []
    assert run_all(tmp_path, at(10), calls, sent, [broken, *ok]) == 1 and "Trùng lịch" in sent[0]


def test_state_migrates_legacy_marks(tmp_path):
    path = tmp_path / "proactive.json"
    path.write_text(json.dumps({"evening_day": "2026-12-10"}), encoding="utf-8")
    state = proactive.State.load(path)
    assert state.marks == {"leftover": "2026-12-10"}
    state.save(path)
    assert "evening_day" not in json.loads(path.read_text(encoding="utf-8"))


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
