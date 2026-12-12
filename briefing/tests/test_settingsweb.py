"""Trang cài đặt nhắc chủ động: file cài đặt, đăng nhập, CSRF, lưu / về mặc định. Dữ liệu giả."""

from __future__ import annotations

import json
import re
from datetime import time
from pathlib import Path
from urllib.parse import urlencode

import anyio

from brain_briefing import settingsweb
from brain_briefing.proactive import Policy, Rule
from brain_briefing.proactive import config as pconfig
from brain_briefing.proactive.engine import enabled, routes

PASSWORD = "mat-khau-gia-cho-test-123"
NOW = 1_800_000_000.0


def _rule(kind: str, source: str = "comm_radar", route: str = "chat") -> Rule:
    return Rule(kind, source, "mỗi lượt", f"điều kiện {kind}", lambda ctx: [], lambda ctx, data: [],
                title=f"Tiêu đề {kind}", route=route)


RULES = [_rule("deadline", route="reminder"), _rule("unanswered"), _rule("thp", source="thp")]
KINDS = [r.kind for r in RULES]


# ------------------------------------------------------------------ file cài đặt
def test_effective_without_saved_is_env():
    env = {"PROACTIVE_QUIET_HOURS": "23:00-06:00", "OTHER": "x"}
    assert pconfig.effective(env, None, KINDS) == env


def test_effective_overrides_env(tmp_path):
    path = pconfig.path_of(tmp_path)
    pconfig.save(path, pconfig.clean({"quiet_on": True, "quiet_start": "21:30", "quiet_end": "6:00", "daily_max": "3",
                                      "disabled": ["unanswered", "khong-co"], "routes": {"deadline": "chat"}}, KINDS))
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    env = pconfig.effective({"PROACTIVE_DISABLE": "thp", "PROACTIVE_DAILY_MAX": "8"}, pconfig.load(path), KINDS)
    policy = Policy.from_env(env)
    assert (policy.quiet_start, policy.quiet_end, policy.daily_max) == (time(21, 30), time(6, 0), 3)
    assert [r.kind for r in enabled(RULES, env)] == ["deadline", "thp"]  # web thắng .env (thp bật lại)
    assert routes(RULES, env)["deadline"] == "chat"


def test_quiet_off_never_quiet():
    env = pconfig.effective({}, {"quiet_on": False}, KINDS)
    from datetime import datetime
    policy = Policy.from_env(env)
    assert not any(policy.quiet(datetime(2026, 12, 12, h, 0)) for h in range(24))


def test_clean_rejects_junk():
    s = pconfig.clean({"quiet_start": "25:99", "daily_max": "9999", "routes": {"deadline": "email", "x": "chat"}},
                      KINDS)
    assert s["quiet_start"] == "22:00" and s["daily_max"] == pconfig.MAX_DAILY and s["routes"] == {}


def test_from_env_reads_source_disable_and_routes():
    s = pconfig.from_env({"PROACTIVE_DISABLE": "thp", "PROACTIVE_ROUTES": "deadline=chat",
                          "PROACTIVE_QUIET_HOURS": "00:00-00:00"}, RULES)
    assert s["disabled"] == ["thp"] and s["routes"]["deadline"] == "chat" and s["quiet_on"] is False


def test_broken_file_falls_back(tmp_path):
    pconfig.path_of(tmp_path).write_text("{không phải json")
    assert pconfig.load(pconfig.path_of(tmp_path)) is None


# ------------------------------------------------------------------ cấu hình dịch vụ
def test_check_config():
    assert settingsweb.check_config({"SETTINGS_WEB_PASSWORD": "ngan"})
    assert settingsweb.check_config({"SETTINGS_WEB_PASSWORD": "a" * 20})  # quá đơn giản
    assert settingsweb.check_config({"SETTINGS_WEB_PASSWORD": PASSWORD, "SETTINGS_WEB_LISTEN": "0.0.0.0:8740"})
    assert settingsweb.check_config({"SETTINGS_WEB_PASSWORD": PASSWORD}) is None


def test_auth_lockout_and_expiry():
    clock = [NOW]
    auth = settingsweb.Auth(PASSWORD, lambda: clock[0])
    for _ in range(settingsweb.MAX_FAILS):
        assert auth.login("sai") is None
    assert auth.locked() and auth.login(PASSWORD) is None
    clock[0] += settingsweb.LOCK_SECONDS + 1
    cookie = auth.login(PASSWORD)
    session = auth.session(cookie)
    assert session and auth.csrf_ok(session, auth.csrf(session)) and not auth.csrf_ok(session, "x")
    assert auth.session(cookie[:-1] + ("0" if cookie[-1] != "0" else "1")) is None
    assert settingsweb.Auth("mat-khau-khac-hoan-toan-99", lambda: clock[0]).session(cookie) is None
    clock[0] += settingsweb.SESSION_SECONDS + 1
    assert auth.session(cookie) is None


# ------------------------------------------------------------------ trang web (gọi ASGI trực tiếp, không cần mạng)
def _call(app, method: str, path: str, form: dict | None = None, headers: dict | None = None):
    body = urlencode(form or {}, doseq=True).encode()
    path, _, query = path.partition("?")
    hdrs = {"host": "127.0.0.1:8740", **(headers or {})}
    if form is not None:
        hdrs["content-type"] = "application/x-www-form-urlencoded"
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "query_string": query.encode(), "root_path": "",
             "headers": [(k.lower().encode(), v.encode()) for k, v in hdrs.items()],
             "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8740)}
    out: dict = {"headers": [], "body": b""}
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
            out["headers"] = [(k.decode(), v.decode()) for k, v in msg["headers"]]
        elif msg["type"] == "http.response.body":
            out["body"] += msg.get("body", b"")

    anyio.run(app, scope, receive, send)
    out["text"] = out["body"].decode()
    return out


def _cookie(resp) -> str:
    for k, v in resp["headers"]:
        if k == "set-cookie" and v.startswith(settingsweb.COOKIE + "="):
            assert "HttpOnly" in v and "SameSite=strict" in v
            return v.split(";", 1)[0].split("=", 1)[1]
    raise AssertionError("không có cookie")


def _web(tmp_path: Path, env: dict | None = None):
    clock = [NOW]
    web = settingsweb.SettingsWeb(tmp_path, env or {}, PASSWORD, rules=RULES, clock=lambda: clock[0])
    return web, web.app()


def test_needs_login(tmp_path):
    _, app = _web(tmp_path)
    page = _call(app, "GET", "/")
    assert page["status"] == 200 and 'type="password"' in page["text"] and "Tiêu đề" not in page["text"]
    assert dict(page["headers"])["content-security-policy"].startswith("default-src 'none'")
    assert _call(app, "POST", "/save", {"daily_max": "1"})["status"] == 401
    assert not pconfig.path_of(tmp_path).exists()
    assert _call(app, "POST", "/login", {"password": "sai"})["status"] == 401


def test_save_and_reset(tmp_path):
    _, app = _web(tmp_path, {"PROACTIVE_DISABLE": "thp"})
    cookie = _cookie(_call(app, "POST", "/login", {"password": PASSWORD}))
    auth = {"cookie": f"{settingsweb.COOKIE}={cookie}"}
    page = _call(app, "GET", "/", headers=auth)
    assert "Tiêu đề deadline" in page["text"] and "đang dùng giá trị trong .env" in page["text"]
    assert 'name="route_deadline"' in page["text"] and 'name="route_unanswered"' not in page["text"]
    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', page["text"])[1]
    form = {"csrf": csrf, "quiet_on": "1", "quiet_start": "22:30", "quiet_end": "06:30", "daily_max": "5",
            "on": ["deadline"], "route_deadline": "chat"}
    # thiếu / sai CSRF hoặc khác Origin: từ chối, không ghi file
    assert _call(app, "POST", "/save", {**form, "csrf": "x"}, auth)["status"] == 403
    assert _call(app, "POST", "/save", form, {**auth, "origin": "https://evil.example"})["status"] == 403
    assert not pconfig.path_of(tmp_path).exists()
    ok = _call(app, "POST", "/save", form, {**auth, "origin": "http://127.0.0.1:8740"})
    assert ok["status"] == 303
    saved = json.loads(pconfig.path_of(tmp_path).read_text())
    assert saved["disabled"] == ["thp", "unanswered"] and saved["routes"]["deadline"] == "chat"
    assert saved["daily_max"] == 5 and saved["quiet_start"] == "22:30"
    assert "Đang dùng cài đặt lưu trên trang này" in _call(app, "GET", "/?ok=saved", headers=auth)["text"]
    assert _call(app, "POST", "/reset", {"csrf": csrf}, auth)["status"] == 303
    assert not pconfig.path_of(tmp_path).exists()


def test_status_shows_remind_mark(tmp_path):
    (tmp_path / "proactive.json").write_text(json.dumps({"marks": {"_remind": "off"}, "held": [{"x": 1}]}))
    web, app = _web(tmp_path)
    assert "chưa cấu hình" in web.status_html() and "1 tin đang giữ" in web.status_html()
