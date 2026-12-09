from __future__ import annotations

import anyio

from brain_briefing import cronwatch, gateway

NOW = 1_800_000_000_000


def job(last, *, ok=True, delivered=True, enabled=True, jid="j1", name="Bản tóm tắt buổi sáng"):
    return {"id": jid, "name": name, "enabled": enabled,
            "state": {"lastRunAtMs": last, "lastRunStatus": "ok" if ok else "error", "lastDelivered": delivered}}


def test_first_run_only_alerts_recent():
    names, state = cronwatch.due([job(NOW - 60_000)], None, NOW)
    assert names == ["Bản tóm tắt buổi sáng"] and state == {"j1": NOW - 60_000}
    names, state = cronwatch.due([job(NOW - 3_600_000)], None, NOW)
    assert names == [] and state == {"j1": NOW - 3_600_000}


def test_alerts_once_per_run_and_only_when_delivered():
    prev = {"j1": NOW - 86_400_000}
    assert cronwatch.due([job(NOW - 86_400_000)], prev, NOW)[0] == []
    assert cronwatch.due([job(NOW)], prev, NOW)[0] == ["Bản tóm tắt buổi sáng"]
    assert cronwatch.due([job(NOW, ok=False)], prev, NOW)[0] == []
    assert cronwatch.due([job(NOW, delivered=False)], prev, NOW)[0] == []
    # tác vụ mới thêm sau lần đầu: báo
    assert cronwatch.due([job(NOW, jid="j2", name="Tổng kết tuần")], prev, NOW)[0] == ["Tổng kết tuần"]


def test_run_saves_state_before_alerting(tmp_path, monkeypatch):
    state_file = tmp_path / "notify" / "cron.json"
    alerted: list[str] = []

    async def fake_rpc(url, token, method, params, **kw):
        assert method == "cron.list"
        return {"jobs": [job(NOW - 1000)]}

    async def fake_alert(url, token, title, **kw):
        assert state_file.exists()
        alerted.append(title)
        return 1

    monkeypatch.setattr(gateway, "_rpc_call", fake_rpc)
    monkeypatch.setattr(gateway, "alert_phone", fake_alert)
    run = lambda: cronwatch.run("ws://127.0.0.1:1", "t" * 32, state_file, now_ms=NOW)  # noqa: E731
    assert anyio.run(run) == ["Bản tóm tắt buổi sáng"]
    assert anyio.run(run) == []
    assert alerted == ["Bản tóm tắt buổi sáng"]


def test_waits_until_run_settles_then_alerts():
    prev = {"j1": NOW - 86_400_000}
    running = {"id": "j1", "name": "Sáng", "state": {"lastRunAtMs": NOW, "lastRunStatus": "ok"}}
    names, state = cronwatch.due([running], prev, NOW)
    assert names == [] and state == prev  # chưa rõ đã gửi: không ghi mốc
    names, state = cronwatch.due([job(NOW, name="Sáng")], state, NOW)
    assert names == ["Sáng"] and state == {"j1": NOW}
    # lượt lỗi: ghi mốc, không báo; mốc không lùi
    assert cronwatch.due([job(NOW + 5, ok=False)], state, NOW)[1] == {"j1": NOW + 5}
    assert cronwatch.due([job(NOW - 5)], state, NOW)[1] == {"j1": NOW}


def test_corrupt_state_counts_as_first_run(tmp_path):
    f = tmp_path / "cron.json"
    f.write_text("{hỏng")
    assert cronwatch.load_state(f) is None
    names, _ = cronwatch.due([job(NOW - 3_600_000)], cronwatch.load_state(f), NOW)
    assert names == []
