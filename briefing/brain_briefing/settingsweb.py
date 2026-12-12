"""Trang cài đặt của central-brain (`brain-briefing settings-serve`).

Một trang web nhỏ để chủ đổi cách central-brain nhắc chủ động mà không sửa .env hay code:
  - giờ yên lặng (tin gấp đến lúc đó được giữ lại tới sáng) hoặc tắt hẳn
  - tối đa bao nhiêu tin gấp mỗi ngày
  - bật / tắt từng loại nhắc
  - nơi nhận của loại nhắc có thể thành Lời nhắc iPhone (phiên chat central-brain hay Lời nhắc iPhone)

Lưu vào data/notify/proactive-settings.json (xem proactive/config.py); lượt nhắc 5 phút kế tiếp dùng luôn.

An toàn:
  - chỉ nghe 127.0.0.1 (mặc định :8740); ra ngoài máy chủ qua `tailscale serve`, không mở cổng thẳng ra Internet
  - bắt buộc mật khẩu SETTINGS_WEB_PASSWORD (≥ 16 ký tự); sai 5 lần thì khoá đăng nhập 15 phút
  - phiên đăng nhập là cookie ký HMAC (HttpOnly, SameSite=Strict, Secure khi đi qua HTTPS), hết hạn sau 12 giờ
  - mọi lệnh ghi cần mã chống giả mạo (CSRF) gắn với phiên + kiểm tra Origin
  - trang không gửi tin, không đọc MCP, không giữ token nào khác (unit systemd gỡ hết token khỏi môi trường)
  - log không ghi mật khẩu, chỉ ghi "đăng nhập sai" / "đã lưu"
"""

from __future__ import annotations

import hashlib
import hmac
import html
import os
import secrets
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from .proactive import RULES, Rule
from .proactive import config as pconfig
from .proactive.core import State, log
from .settings import Settings

DEFAULT_LISTEN = "127.0.0.1:8740"
MIN_PASSWORD = 16
COOKIE = "cb_settings"
SESSION_SECONDS = 12 * 3600
MAX_FAILS = 5
LOCK_SECONDS = 15 * 60
MAX_BODY = 32 * 1024
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1", "[::1]")
ROUTE_NAMES = {"chat": "Phiên chat central-brain", "reminder": "Lời nhắc iPhone"}

CSP = ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; "
       "base-uri 'none'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def check_config(env: Mapping[str, str]) -> str | None:
    """Lý do không chạy được, hoặc None nếu ổn."""
    password = env.get("SETTINGS_WEB_PASSWORD") or ""
    if len(password) < MIN_PASSWORD:
        return f"SETTINGS_WEB_PASSWORD phải có ít nhất {MIN_PASSWORD} ký tự (vd. `openssl rand -base64 24`)"
    if len(set(password)) < 6:
        return "SETTINGS_WEB_PASSWORD quá đơn giản (ít ký tự khác nhau)"
    host, _, port = (env.get("SETTINGS_WEB_LISTEN") or DEFAULT_LISTEN).rpartition(":")
    if host not in LOCAL_HOSTS:
        return "SETTINGS_WEB_LISTEN chỉ được nghe 127.0.0.1 (ra ngoài dùng `tailscale serve`)"
    if not port.isdigit():
        return "SETTINGS_WEB_LISTEN phải có dạng 127.0.0.1:8740"
    return None


class Auth:
    """Mật khẩu → khoá ký cookie phiên và mã CSRF. Khoá đổi khi đổi mật khẩu (phiên cũ hết hiệu lực)."""

    def __init__(self, password: str, clock: Callable[[], float] = time.time):
        self._pw = hashlib.sha256(password.encode()).digest()
        self._key = hashlib.pbkdf2_hmac("sha256", password.encode(), b"central-brain-settings-web", 200_000)
        self._clock = clock
        self.fails: list[float] = []

    def _sign(self, purpose: str, value: str) -> str:
        return hmac.new(self._key, f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()

    def locked(self) -> bool:
        now = self._clock()
        self.fails = [t for t in self.fails if now - t < LOCK_SECONDS]
        return len(self.fails) >= MAX_FAILS

    def login(self, password: str) -> str | None:
        """Cookie phiên mới nếu đúng mật khẩu; None nếu sai hoặc đang khoá."""
        if self.locked():
            return None
        if not hmac.compare_digest(hashlib.sha256(password.encode()).digest(), self._pw):
            self.fails.append(self._clock())
            return None
        self.fails.clear()
        session = f"{int(self._clock()) + SESSION_SECONDS}.{secrets.token_hex(8)}"
        return f"{session}.{self._sign('session', session)}"

    def session(self, cookie: str | None) -> str | None:
        """Mã phiên nếu cookie hợp lệ và chưa hết hạn."""
        expiry, _, rest = (cookie or "").partition(".")
        nonce, _, sig = rest.partition(".")
        session = f"{expiry}.{nonce}"
        if not (expiry.isdigit() and nonce and sig) or int(expiry) < self._clock():
            return None
        return session if hmac.compare_digest(sig, self._sign("session", session)) else None

    def csrf(self, session: str) -> str:
        return self._sign("csrf", session)

    def csrf_ok(self, session: str, token: str) -> bool:
        return bool(token) and hmac.compare_digest(token, self.csrf(session))


def _same_origin(request: Request) -> bool:
    """Origin (nếu trình duyệt gửi) phải trùng máy chủ mà trình duyệt đang mở."""
    origin = request.headers.get("origin")
    if origin is None:
        return True
    hosts = {request.headers.get("host", ""), request.headers.get("x-forwarded-host", "")} - {""}
    return urlsplit(origin).netloc in hosts


def _secure(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"


async def _form(request: Request) -> dict[str, list[str]]:
    body = await request.body()
    if len(body) > MAX_BODY:
        return {}
    return parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)


def _first(form: Mapping[str, list[str]], key: str) -> str:
    return (form.get(key) or [""])[0]


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = f"""<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>
<style>
body{{font:15px/1.5 -apple-system,system-ui,sans-serif;max-width:760px;margin:0 auto;padding:16px;color:#222;background:#fafafa}}
h1{{font-size:20px}} h2{{font-size:16px;margin-top:24px}} table{{border-collapse:collapse;width:100%}}
td,th{{padding:6px 4px;border-bottom:1px solid #ddd;text-align:left;vertical-align:top}} small,.muted{{color:#666}}
.box{{background:#fff;border:1px solid #ddd;border-radius:8px;padding:12px;margin:12px 0}}
.ok{{color:#176c2e}} .warn{{color:#9a5b00}} button{{font-size:15px;padding:6px 14px}} input,select{{font-size:15px}}
@media (prefers-color-scheme:dark){{body{{background:#161616;color:#ddd}} .box{{background:#222;border-color:#333}}
td,th{{border-color:#333}} small,.muted{{color:#999}}}}
</style></head><body>{body}</body></html>"""
    resp = HTMLResponse(doc, status_code=status)
    resp.headers.update(SECURITY_HEADERS)
    return resp


def _redirect(to: str, request: Request) -> RedirectResponse:
    resp = RedirectResponse(to, status_code=303)
    resp.headers.update(SECURITY_HEADERS)
    return resp


def _login_page(message: str = "", status: int = 200) -> HTMLResponse:
    note = f'<p class="warn">{html.escape(message)}</p>' if message else ""
    return _page("Đăng nhập · central-brain", f"""<h1>Cài đặt central-brain</h1>{note}
<form method="post" action="login" class="box"><label>Mật khẩu<br>
<input type="password" name="password" autocomplete="current-password" required autofocus></label>
<p><button type="submit">Đăng nhập</button></p></form>""", status)


def _rules_table(rules: list[Rule], current: dict[str, Any]) -> str:
    off = set(current["disabled"])
    rows = []
    for r in rules:
        k = html.escape(r.kind)
        checked = "" if r.kind in off else " checked"
        if r.route == "reminder":  # loại có dữ liệu lời nhắc (tên, hạn, ghi chú) — chọn được nơi nhận
            where = current["routes"].get(r.kind, r.route)
            opts = "".join(f'<option value="{v}"{" selected" if v == where else ""}>{html.escape(n)}</option>'
                           for v, n in ROUTE_NAMES.items())
            route = f'<select name="route_{k}">{opts}</select>'
        else:
            route = f'<span class="muted">{ROUTE_NAMES["chat"]}</span>'
        rows.append(f'<tr><td><label><input type="checkbox" name="on" value="{k}"{checked}> '
                    f'<b>{html.escape(r.title)}</b></label><br><small>{html.escape(r.what)}</small><br>'
                    f'<small class="muted">{html.escape(r.source)} · {html.escape(r.when)}</small></td>'
                    f'<td>{route}</td></tr>')
    return "<table><tr><th>Loại nhắc</th><th>Nơi nhận</th></tr>" + "".join(rows) + "</table>"


class SettingsWeb:
    def __init__(self, notify_dir: Path, env: Mapping[str, str], password: str, *, rules: list[Rule] | None = None,
                 clock: Callable[[], float] = time.time, timezone: str = "Asia/Ho_Chi_Minh"):
        self.notify_dir = Path(notify_dir)
        self.tz = ZoneInfo(timezone)
        self.clock = clock
        self.env = dict(env)
        self.rules = list(RULES if rules is None else rules)
        self.auth = Auth(password, clock)

    @property
    def path(self) -> Path:
        return pconfig.path_of(self.notify_dir)

    def current(self) -> tuple[dict[str, Any], bool]:
        kinds = [r.kind for r in self.rules]
        saved = pconfig.load(self.path)
        if saved is None:
            return pconfig.from_env(self.env, self.rules), False
        return pconfig.clean(saved, kinds), True

    def status_html(self) -> str:
        state = State.load(self.notify_dir / "proactive.json")
        today = datetime.fromtimestamp(self.clock(), self.tz).date().isoformat()
        remind = state.marks.get("_remind")
        remind_line = ('<span class="ok">đã cấu hình</span>' if remind == "on"
                       else '<span class="warn">chưa cấu hình: loại chọn "Lời nhắc iPhone" vẫn đi phiên chat</span>'
                       if remind == "off" else '<span class="muted">chưa rõ (chưa có lượt nhắc nào chạy)</span>')
        sent = state.count if state.day == today else 0
        return (f'<div class="box"><b>Hiện trạng</b><br>Lời nhắc iPhone: {remind_line}<br>'
                f'Hôm nay đã gửi {sent} tin gấp · {len(state.held)} tin đang giữ · {len(state.batch)} tin chờ gộp 21:00'
                '</div>')

    def settings_page(self, session: str, message: str = "") -> HTMLResponse:
        cur, saved = self.current()
        csrf = html.escape(self.auth.csrf(session))
        origin = ("Đang dùng cài đặt lưu trên trang này." if saved
                  else "Chưa lưu trên trang này: đang dùng giá trị trong .env.")
        note = f'<p class="ok">{html.escape(message)}</p>' if message else ""
        quiet_checked = " checked" if cur["quiet_on"] else ""
        reset = (f'<form method="post" action="reset" class="box"><input type="hidden" name="csrf" value="{csrf}">'
                 '<button type="submit">Về mặc định (.env)</button> <small>Xoá cài đặt đã lưu trên trang này.</small>'
                 '</form>') if saved else ""
        body = f"""<h1>Cài đặt central-brain</h1>{note}
<p class="muted">{origin} Đổi xong có hiệu lực từ lượt nhắc kế tiếp (tối đa 5 phút).</p>
{self.status_html()}
<form method="post" action="save">
<input type="hidden" name="csrf" value="{csrf}">
<div class="box"><b>Giờ yên lặng</b><br>
<label><input type="checkbox" name="quiet_on" value="1"{quiet_checked}> Bật</label>
từ <input type="time" name="quiet_start" value="{cur['quiet_start']}"> đến
<input type="time" name="quiet_end" value="{cur['quiet_end']}"><br>
<small>Tin gấp đến trong giờ này được giữ lại, gửi khi hết giờ yên lặng.</small></div>
<div class="box"><b>Tối đa tin gấp mỗi ngày</b><br>
<input type="number" name="daily_max" min="1" max="{pconfig.MAX_DAILY}" value="{cur['daily_max']}"><br>
<small>Vượt mức thì tin dời sang bản gộp 21:00.</small></div>
<h2>Các loại nhắc</h2>
<p class="muted">Bỏ chọn để tắt. Lời nhắc thường có thể đi Lời nhắc iPhone; tin có nội dung gợi ý luôn vào phiên chat
central-brain. Việc gửi tin thay bạn, trả tiền, giao dịch hay xoá vẫn luôn hỏi bạn trước, dù cài gì ở đây.</p>
{_rules_table(self.rules, cur)}
<p><button type="submit">Lưu</button></p>
</form>
{reset}
<form method="post" action="logout"><input type="hidden" name="csrf" value="{csrf}">
<button type="submit">Đăng xuất</button></form>"""
        return _page("Cài đặt · central-brain", body)

    # ------------------------------------------------------------------ các đường dẫn
    def _session(self, request: Request) -> str | None:
        return self.auth.session(request.cookies.get(COOKIE))

    async def index(self, request: Request) -> Response:
        session = self._session(request)
        if session is None:
            return _login_page()
        msg = {"saved": "Đã lưu.", "reset": "Đã về mặc định theo .env."}.get(request.query_params.get("ok", ""), "")
        return self.settings_page(session, msg)

    async def login(self, request: Request) -> Response:
        if request.method == "GET":
            return _redirect("./", request)
        if not _same_origin(request):
            return _page("Từ chối", "<p>Yêu cầu không đến từ trang này.</p>", 403)
        if self.auth.locked():
            log("settings-web: đăng nhập đang bị khoá (sai nhiều lần)")
            return _login_page("Sai nhiều lần, thử lại sau 15 phút.", 429)
        cookie = self.auth.login(_first(await _form(request), "password"))
        if cookie is None:
            log("settings-web: đăng nhập sai")
            return _login_page("Sai mật khẩu.", 401)
        resp = _redirect("./", request)
        resp.set_cookie(COOKIE, cookie, max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                        secure=_secure(request), path="/")
        return resp

    async def _guarded(self, request: Request) -> tuple[str | None, dict[str, list[str]], Response | None]:
        session = self._session(request)
        if session is None:
            return None, {}, _login_page("Phiên đăng nhập đã hết, đăng nhập lại.", 401)
        form = await _form(request)
        if not _same_origin(request) or not self.auth.csrf_ok(session, _first(form, "csrf")):
            return None, {}, _page("Từ chối", "<p>Yêu cầu không hợp lệ, tải lại trang rồi thử lại.</p>", 403)
        return session, form, None

    async def save(self, request: Request) -> Response:
        session, form, bad = await self._guarded(request)
        if bad is not None:
            return bad
        kinds = [r.kind for r in self.rules]
        on = set(form.get("on") or [])
        raw = {
            "quiet_on": _first(form, "quiet_on") == "1",
            "quiet_start": _first(form, "quiet_start"),
            "quiet_end": _first(form, "quiet_end"),
            "daily_max": _first(form, "daily_max"),
            "disabled": [k for k in kinds if k not in on],
            "routes": {r.kind: (_first(form, f"route_{r.kind}") or r.route) if r.route == "reminder" else "chat"
                       for r in self.rules},
        }
        pconfig.save(self.path, pconfig.clean(raw, kinds))
        log("settings-web: đã lưu cài đặt nhắc chủ động")
        return _redirect("./?ok=saved", request)

    async def reset(self, request: Request) -> Response:
        session, _, bad = await self._guarded(request)
        if bad is not None:
            return bad
        pconfig.reset(self.path)
        log("settings-web: về mặc định (.env)")
        return _redirect("./?ok=reset", request)

    async def logout(self, request: Request) -> Response:
        session, _, bad = await self._guarded(request)
        if bad is not None:
            return bad
        resp = _redirect("./", request)
        resp.delete_cookie(COOKIE, path="/")
        return resp

    def app(self) -> Starlette:
        return Starlette(routes=[
            Route("/", self.index, methods=["GET"]),
            Route("/login", self.login, methods=["GET", "POST"]),
            Route("/save", self.save, methods=["POST"]),
            Route("/reset", self.reset, methods=["POST"]),
            Route("/logout", self.logout, methods=["POST"]),
        ])


def create_app(settings: Settings, env: Mapping[str, str] | None = None, **kw: Any) -> Starlette:
    env = os.environ if env is None else env
    kw.setdefault("timezone", settings.timezone)
    return SettingsWeb(settings.notify_dir, env, env.get("SETTINGS_WEB_PASSWORD") or "", **kw).app()


def serve(settings: Settings, env: Mapping[str, str] | None = None) -> int:
    import uvicorn

    env = os.environ if env is None else env
    problem = check_config(env)
    if problem:
        log(f"settings-serve: {problem}")
        return 1
    host, _, port = (env.get("SETTINGS_WEB_LISTEN") or DEFAULT_LISTEN).rpartition(":")
    app = create_app(settings, env)
    uvicorn.run(app, host=host.strip("[]"), port=int(port), log_level="warning", access_log=False,
                proxy_headers=False, server_header=False)
    return 0


__all__ = ["Auth", "SettingsWeb", "check_config", "create_app", "serve"]
