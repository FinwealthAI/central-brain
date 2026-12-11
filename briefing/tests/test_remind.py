"""Lời nhắc iPhone cho việc comm-radar: nhận yêu cầu, hàng đợi, gửi qua Gateway, thử lại không tạo trùng."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import anyio
import httpx

from brain_briefing import phone, remind
from brain_briefing.gateway import GatewayError
from brain_briefing.settings import Settings

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
NOW = datetime(2026, 12, 11, 9, 0, tzinfo=TZ)
INGEST, READ, REMIND = "i" * 40, "r" * 40, "m" * 40
IPHONE = {"nodeId": "n-phone", "platform": "iOS 26", "connected": True, "commands": ["reminders.add", "reminders.list"]}
SHARE = {"nodeId": "n-share", "platform": "ios", "connected": True, "commands": []}


def _item(key="comm-radar-7", **over):
    raw = {"key": key, "title": "Gửi báo giá cho anh Hùng", "due": "2026-12-12T17:00:00+07:00",
           "notes": "Người nhờ: Hùng · zalo", **over}
    item = remind.parse_request(raw)
    assert isinstance(item, remind.Item)
    return item


class FakeGateway:
    def __init__(self, *, nodes=(IPHONE, SHARE), fail: str | None = None, on_phone=()):
        self.nodes, self.fail, self.on_phone = list(nodes), fail, list(on_phone)
        self.calls: list[tuple[str, dict]] = []

    async def __call__(self, method, params, timeout):
        self.calls.append((method, params))
        if method == "node.list":
            return {"nodes": self.nodes}
        if self.fail:
            raise GatewayError(self.fail)
        if params["command"] == "reminders.list":
            return {"ok": True, "payload": None,
                    "payloadJSON": json.dumps({"reminders": [{"title": "x", "notes": n} for n in self.on_phone]})}
        return {"ok": True, "payload": {"reminder": {"identifier": "r1"}}}

    def added(self):
        return [p["params"] for m, p in self.calls if m == "node.invoke" and p["command"] == "reminders.add"]


def _run(queue, gw, now=NOW):
    alerts, reports = [], []

    async def alert(text):
        alerts.append(text)

    async def report(text):
        reports.append(text)

    made = anyio.run(lambda: remind.deliver(queue, gw, now, alert=alert, report=report))
    return made, alerts, reports


def test_parse_request_validates_and_strips_marker():
    item = remind.parse_request({"key": "comm-radar-7", "title": "📡  Gọi  lại\n KH", "due": None})
    assert item == remind.Item("comm-radar-7", "Gọi lại KH", None, "")
    assert isinstance(remind.parse_request({"key": "Bad Key", "title": "x"}), str)
    assert isinstance(remind.parse_request({"key": "a", "title": ""}), str)
    assert isinstance(remind.parse_request({"key": "a", "title": "x", "due": "2026-12-12 17:00"}), str)  # thiếu múi giờ
    assert isinstance(remind.parse_request([1]), str)


def test_sends_to_iphone_with_marker_and_key_in_notes(tmp_path):
    queue = remind.Queue(tmp_path / "r.sqlite")
    assert queue.add(_item(), NOW)
    assert not queue.add(_item(title="khác"), NOW)  # comm-radar gửi lại cùng mã: không tạo lời nhắc thứ hai
    gw = FakeGateway()
    made, alerts, _ = _run(queue, gw)
    assert made == 1 and not alerts
    [params] = gw.added()
    assert params["title"] == "📡 Gửi báo giá cho anh Hùng"
    assert params["dueISO"] == "2026-12-12T17:00:00+07:00"
    assert params["notes"].endswith("Mã: comm-radar-7")
    invoke = [p for m, p in gw.calls if m == "node.invoke"][0]
    assert invoke["nodeId"] == "n-phone"  # không phải tiện ích chia sẻ
    assert queue.get("comm-radar-7")["state"] == "sent"
    assert _run(queue, gw)[0] == 0  # không gửi lại


def test_unreachable_iphone_defers_and_alerts_once(tmp_path):
    queue = remind.Queue(tmp_path / "r.sqlite")
    queue.add(_item("comm-radar-1"), NOW)
    queue.add(_item("comm-radar-2"), NOW)
    gw = FakeGateway(fail="Gateway từ chối node.invoke: node not connected")
    made, alerts, reports = _run(queue, gw)
    assert made == 0 and len(alerts) == 1 and not reports
    assert alerts[0] == "2 việc: Gửi báo giá cho anh Hùng. " + remind.ALERT_BODY  # tên việc đang chờ
    row = queue.get("comm-radar-2")
    assert row["state"] == "pending" and row["attempts"] == 1
    assert not queue.due(NOW + timedelta(seconds=30))  # chờ lùi, không dồn dập
    later = NOW + timedelta(minutes=5)
    assert _run(queue, gw, later)[1] == []  # thông báo chung tối đa 30 phút một lần
    assert len(_run(queue, gw, NOW + timedelta(hours=1))[1]) == 1


def test_retry_checks_phone_first_to_avoid_duplicates(tmp_path):
    queue = remind.Queue(tmp_path / "r.sqlite")
    queue.add(_item(), NOW)
    _run(queue, FakeGateway(fail="Không kết nối được Gateway 127.0.0.1:18789 (TimeoutError)"))
    gw = FakeGateway(on_phone=["Người nhờ: Hùng\n\nMã: comm-radar-7"])  # lần trước thực ra đã tạo được
    made, _, _ = _run(queue, gw, NOW + timedelta(hours=1))
    assert made == 1 and gw.added() == []
    assert queue.get("comm-radar-7")["state"] == "sent"


def test_permission_error_fails_and_reports_without_task_content(tmp_path):
    queue = remind.Queue(tmp_path / "r.sqlite")
    queue.add(_item(), NOW)
    made, alerts, reports = _run(queue, FakeGateway(fail="REMINDERS_PERMISSION_REQUIRED: grant Reminders"))
    assert made == 0 and not alerts
    assert queue.get("comm-radar-7")["state"] == "failed"
    assert len(reports) == 1 and "comm-radar-7" in reports[0] and "Hùng" not in reports[0]


def test_gives_up_after_three_days(tmp_path):
    queue = remind.Queue(tmp_path / "r.sqlite")
    queue.add(_item(), NOW)
    _run(queue, FakeGateway(nodes=[]), NOW + timedelta(days=4))
    assert queue.get("comm-radar-7")["state"] == "failed"


def test_ingest_drops_comm_radar_reminders(tmp_path):
    store = phone.Store(tmp_path / "p.sqlite")
    phone.ingest(store, {"reminders": " | 📡 Gửi báo giá cho anh Hùng\n | Mua sữa"}, NOW)
    assert [r["title"] for r in store.snapshot("reminders")[0]] == ["Mua sữa"]


def _settings(tmp_path, **over):
    base = Settings.from_env({"CENTRAL_BRAIN_DIR": str(tmp_path)})
    return dataclasses.replace(base, phone_ingest_token=INGEST, phone_mcp_token=READ, remind_token=REMIND,
                               gateway_token="g" * 40, **over)


def test_http_remind_local_only_and_token(tmp_path, monkeypatch):
    sent = []

    async def fake_deliver(queue, rpc, now, *, alert, report):
        sent.extend(r["key"] for r in queue.due(now))
        return 0

    monkeypatch.setattr(remind, "deliver", fake_deliver)
    app = phone.create_app(_settings(tmp_path), now=lambda: NOW)
    body = {"key": "comm-radar-9", "title": "Gọi lại KH"}

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with app.main.router.lifespan_context(app.main):
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8720") as client:
                auth = {"Authorization": f"Bearer {REMIND}"}
                assert (await client.post("/remind", json=body)).status_code == 401
                bad = await client.post("/remind", json=body, headers={"Authorization": f"Bearer {INGEST}"})
                assert bad.status_code == 401
                via_tailnet = await client.post("/remind", json=body, headers={**auth, "X-Forwarded-For": "100.1.2.3"})
                assert via_tailnet.status_code == 403
                assert (await client.post("/remind", json={"key": "x"}, headers=auth)).status_code == 400
                ok = await client.post("/remind", json=body, headers=auth)
                assert ok.status_code == 202 and ok.json() == {"queued": True, "duplicate": False}
                again = await client.post("/remind", json=body, headers=auth)
                assert again.json()["duplicate"] is True
                await anyio.sleep(0.05)

    anyio.run(run)
    assert "comm-radar-9" in sent


def test_remind_disabled_without_token_and_token_rules(tmp_path):
    good = _settings(tmp_path)
    assert phone.check_config(good) == ""
    assert phone.check_config(dataclasses.replace(good, remind_token="ngan"))
    assert phone.check_config(dataclasses.replace(good, remind_token=INGEST))
    assert phone.check_config(dataclasses.replace(good, remind_token="")) == ""
