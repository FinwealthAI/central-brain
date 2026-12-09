"""Dịch vụ phone: đọc dữ liệu Phím tắt gửi, gộp lịch, xác thực hai token, tin sức khoẻ."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import anyio
import httpx

from brain_briefing import phone
from brain_briefing.settings import Settings

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
NOW = datetime(2026, 12, 9, 7, 30, tzinfo=TZ)
INGEST, READ = "i" * 40, "r" * 40


def _settings(tmp_path, **over):
    base = Settings.from_env({"CENTRAL_BRAIN_DIR": str(tmp_path)})
    return dataclasses.replace(base, phone_ingest_token=INGEST, phone_mcp_token=READ, **over)


def test_parse_number_vietnamese_and_machine_formats():
    assert phone.parse_number("8.230", 0, 200_000) == 8230
    assert phone.parse_number("8230", 0, 200_000) == 8230
    assert phone.parse_number("62,5", 20, 250) == 62.5
    assert phone.parse_number("62.125", 20, 250) == 62.125
    assert phone.parse_number("", 0, 10) is None
    assert phone.parse_number("999999999", 0, 200_000) is None


def test_sleep_merges_overlaps_skips_awake_and_older_nights():
    text = "\n".join([
        "2026-12-07T23:00:00+07:00 | 2026-12-08T05:00:00+07:00 | Core",  # đêm trước: bỏ
        "2026-12-08T22:00:00+07:00 | 2026-12-09T06:00:00+07:00 | Trên giường",
        "2026-12-08T23:00:00+07:00 | 2026-12-09T02:00:00+07:00 | Core",
        "2026-12-09T01:00:00+07:00 | 2026-12-09T03:00:00+07:00 | REM",
        "2026-12-09T03:00:00+07:00 | 2026-12-09T03:30:00+07:00 | Awake",
        "2026-12-09T03:30:00+07:00 | 2026-12-09T05:30:00+07:00 | Ngủ sâu",
    ])
    assert phone.sleep_minutes(text, TZ, NOW.date()) == (360, 0)


def test_ingest_keeps_old_data_when_every_line_is_broken(tmp_path):
    store = phone.Store(tmp_path / "p.sqlite")
    phone.ingest(store, {"calendar": "2026-12-09T09:00:00+07:00 | 2026-12-09T10:00:00+07:00 | Họp"}, NOW)
    reply = phone.ingest(store, {"calendar": "9 thg 12 | 10:00 | Họp"}, NOW)
    assert "sai định dạng" in reply
    assert [e["title"] for e in store.snapshot("calendar")[0]] == ["Họp"]
    phone.ingest(store, {"calendar": ""}, NOW)
    assert store.snapshot("calendar")[0] == []


def test_agenda_merges_google_and_dedupes(tmp_path, monkeypatch):
    store = phone.Store(tmp_path / "p.sqlite")
    phone.ingest(store, {
        "calendar": "2026-12-09T09:00:00+07:00 | 2026-12-09T10:00:00+07:00 | Họp | phòng 2",
        "reminders": "2026-12-09T10:00:00+07:00 | Đăng ký nhập học\n | Mua sữa",
    }, NOW)
    ics = (b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:t\r\n"
           b"BEGIN:VEVENT\r\nUID:1\r\nDTSTART:20261209T020000Z\r\nDTEND:20261209T030000Z\r\nSUMMARY:H\xe1\xbb\x8dp | "
           b"ph\xc3\xb2ng 2\r\nEND:VEVENT\r\n"
           b"BEGIN:VEVENT\r\nUID:2\r\nDTSTART;VALUE=DATE:20261201\r\nDTEND;VALUE=DATE:20261202\r\n"
           b"RRULE:FREQ=WEEKLY\r\nSUMMARY:Giao ban\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    google = phone.GoogleCalendar(("https://calendar.google.com/calendar/ical/x/private-abc/basic.ics",))
    monkeypatch.setattr(google, "_fetch", lambda url: ics)
    out = phone.agenda(store, google, NOW, 7)
    assert [(e["title"], e["start"], e["source"]) for e in out["calendar"]] == [
        ("Họp | phòng 2", "2026-12-09 09:00", "iPhone"),
        ("Giao ban", "2026-12-15", "Google"),
    ]
    assert out["reminders"] == [{"due": "2026-12-09 10:00", "title": "Đăng ký nhập học"},
                                {"due": None, "title": "Mua sữa"}]
    assert out["google_calendar"] == "ok"


def test_google_error_never_leaks_secret_url(monkeypatch):
    secret = "https://calendar.google.com/calendar/ical/x/private-SECRET/basic.ics"

    def boom(url, **_):
        raise httpx.ConnectError(f"cannot reach {url}")

    monkeypatch.setattr(phone.httpx, "get", boom)
    events, status = phone.GoogleCalendar((secret,)).events(NOW, NOW + timedelta(days=1))
    assert events == [] and "SECRET" not in status and "ConnectError" in status


def test_health_message_sent_once_a_day(tmp_path, monkeypatch):
    sent = []

    async def fake_send(url, token, text, **kw):
        sent.append(text)

    monkeypatch.setattr(phone.gateway, "send", fake_send)
    store = phone.Store(tmp_path / "p.sqlite")
    phone.ingest(store, {"steps": "8.230"}, NOW - timedelta(days=1))
    phone.ingest(store, {"resting_hr": "62", "steps": "100"}, NOW)
    anyio.run(phone.push_health, _settings(tmp_path), store, NOW)
    anyio.run(phone.push_health, _settings(tmp_path), store, NOW)
    assert len(sent) == 1
    assert "Nhịp tim nghỉ 62" in sent[0] and "8.230 bước" in sent[0]


def test_http_tokens_are_separate(tmp_path):
    app = phone.create_app(_settings(tmp_path), now=lambda: NOW)

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with app.main.router.lifespan_context(app.main):
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8720") as client:
                push = {"reminders": " | Mua sữa"}
                assert (await client.post("/ingest", json=push)).status_code == 401
                bad = await client.post("/ingest", json=push, headers={"Authorization": f"Bearer {READ}"})
                assert bad.status_code == 401
                ok = await client.post("/ingest", json=push, headers={"Authorization": f"Bearer {INGEST}"})
                assert ok.status_code == 200 and "1 lời nhắc" in ok.text
                call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
                headers = {"Accept": "application/json, text/event-stream"}
                no = await client.post("/mcp", json=call, headers={**headers, "Authorization": f"Bearer {INGEST}"})
                assert no.status_code == 401
                yes = await client.post("/mcp", json=call, headers={**headers, "Authorization": f"Bearer {READ}"})
                assert yes.status_code == 200 and "get_agenda" in yes.text

    anyio.run(run)


def test_refuses_weak_or_shared_tokens(tmp_path):
    good = _settings(tmp_path)
    assert phone.check_config(good) == ""
    assert phone.check_config(dataclasses.replace(good, phone_ingest_token="ngan"))
    assert phone.check_config(dataclasses.replace(good, phone_mcp_token=INGEST))
    assert phone.check_config(dataclasses.replace(good, phone_listen="0.0.0.0:8720"))
