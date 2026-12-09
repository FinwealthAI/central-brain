#!/usr/bin/env python3
"""Trạm chuyển tiếp thông báo iPhone: Gateway → trạm này (127.0.0.2:443) → https://ios-push-relay.openclaw.ai.

Gateway bị kernel chặn mọi IP ngoài danh sách (IPAddressDeny=any). Riêng tên ios-push-relay.openclaw.ai được trỏ về
127.0.0.2 bằng /etc/hosts riêng của unit gateway; Gateway tin chứng chỉ của trạm qua một CA chỉ hợp lệ cho đúng tên
đó (nameConstraints, khoá CA đã xoá). Trạm kết thúc TLS rồi CHỈ chuyển tiếp đúng một kiểu yêu cầu:

  POST /v1/push/send, Host = ios-push-relay.openclaw.ai, JSON ≤ 4 KB đúng khuôn yêu cầu thông báo
  (relayHandle, pushType, priority, payload), header ngắn, tối đa 10 lần/phút

tới máy chủ thật (đích cố định trong mã, không lấy từ yêu cầu). Mọi thứ khác bị từ chối → Gateway không dùng được
trạm để gửi dữ liệu đi nơi khác. Không ghi nội dung hay token vào log.

Chỉ dùng thư viện chuẩn. Chạy bằng systemd (socket activation, fd 3; chứng chỉ qua LoadCredential=cert,key):
  python3 -I pushrelay.py
Thử cục bộ:  python3 -I pushrelay.py --listen 127.0.0.1:8443 --cert leaf.crt --key leaf.key
"""

from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
import socket
import ssl
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

UPSTREAM_HOST = "ios-push-relay.openclaw.ai"
UPSTREAM_PORT = 443
PATH = "/v1/push/send"
MAX_BODY = 4 * 1024  # = giới hạn payload APNs
MAX_HEADER_VALUE = 1024
MAX_RESPONSE = 64 * 1024
MAX_HEADER_COUNT = 32
RATE_LIMIT = 10  # yêu cầu
RATE_WINDOW = 60.0  # giây
MAX_CONCURRENT = 4
CLIENT_TIMEOUT = 5.0  # mỗi lần đọc
CLIENT_DEADLINE = 15.0  # tổng thời gian một kết nối (chống nhỏ giọt giữ chỗ)
CONNECT_TIMEOUT = 4.0  # mỗi địa chỉ upstream (IPv6 bị nuốt gói thì sang IPv4 nhanh)
UPSTREAM_TIMEOUT = 12.0
# thân yêu cầu Gateway gửi relay (push-apns: relayHandle, pushType, priority, payload APNs)
BODY_KEYS = {"relayHandle", "pushType", "priority", "payload"}
PUSH_TYPES = {"alert", "background"}
# chỉ các header Gateway gửi cho relay (push-apns: authorization, content-type, x-openclaw-gateway-*)
FORWARD_HEADERS = (
    "authorization",
    "content-type",
    "x-openclaw-gateway-device-id",
    "x-openclaw-gateway-signature",
    "x-openclaw-gateway-signed-at-ms",
)


def log(msg: str) -> None:
    print(f"pushrelay: {msg}", file=sys.stderr, flush=True)


class RateLimiter:
    def __init__(self, limit: int = RATE_LIMIT, window: float = RATE_WINDOW, clock=time.monotonic) -> None:
        self.limit, self.window, self.clock = limit, window, clock
        self.hits: deque[float] = deque()
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            now = self.clock()
            while self.hits and now - self.hits[0] >= self.window:
                self.hits.popleft()
            if len(self.hits) >= self.limit:
                return False
            self.hits.append(now)
            return True


def header_ok(name: str, value: str) -> bool:
    """Giá trị header chuyển tiếp: ASCII in được, ngắn (không thành kênh chở dữ liệu, không làm putheader ném lỗi
    kèm nguyên giá trị — có cả token — vào log)."""
    if not value or len(value) > MAX_HEADER_VALUE or not all(" " <= c <= "~" for c in value):
        return False
    if name == "x-openclaw-gateway-signed-at-ms":
        return value.isascii() and value.isdigit() and len(value) <= 16
    if name == "content-type":
        return value.lower().replace(" ", "") in ("application/json", "application/json;charset=utf-8")
    return True


def body_ok(body: bytes) -> bool:
    """Đúng khuôn yêu cầu gửi thông báo của Gateway — không cho chở JSON tuỳ ý."""
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return (isinstance(data, dict) and set(data) <= BODY_KEYS and {"relayHandle", "pushType", "payload"} <= set(data)
            and isinstance(data["relayHandle"], str) and 0 < len(data["relayHandle"]) <= 512
            and data["pushType"] in PUSH_TYPES and isinstance(data["payload"], dict)
            and (type(data.get("priority", 10)) is int))


def _num(value: str | None) -> int | None:
    value = (value or "").strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 9 else None


def resolve_public(host: str, port: int) -> list[tuple]:
    """Địa chỉ của máy chủ thật, bỏ mọi IP không công khai (chống DNS trỏ về máy này / mạng nội bộ / Tailscale)."""
    out = []
    for family, socktype, proto, _canon, addr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(addr[0])
        if ip.is_global:
            out.append((family, socktype, proto, addr))
    return out


class UpstreamConnection(http.client.HTTPSConnection):
    """HTTPS tới đúng UPSTREAM_HOST, kiểm chứng chỉ bằng kho CA hệ thống, chỉ nối tới IP công khai."""

    def __init__(self) -> None:
        super().__init__(UPSTREAM_HOST, UPSTREAM_PORT, timeout=UPSTREAM_TIMEOUT, context=ssl.create_default_context())

    def connect(self) -> None:
        last: OSError | None = None
        addrs = resolve_public(UPSTREAM_HOST, UPSTREAM_PORT)
        if not addrs:
            raise OSError("DNS không trả IP công khai")
        for family, socktype, proto, addr in addrs:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(CONNECT_TIMEOUT)
            try:
                sock.connect(addr)
                sock.settimeout(UPSTREAM_TIMEOUT)
                self.sock = self._context.wrap_socket(sock, server_hostname=UPSTREAM_HOST)
            except OSError as exc:  # ssl.SSLError là OSError
                sock.close()
                last = exc
                continue
            return
        raise last or OSError("không kết nối được")


def forward(body: bytes, headers: dict[str, str]) -> tuple[int, str, bytes]:
    conn = UpstreamConnection()
    try:
        conn.request("POST", PATH, body=body, headers={**headers, "Host": UPSTREAM_HOST, "Connection": "close"})
        resp = conn.getresponse()
        data = resp.read(MAX_RESPONSE + 1)
        if len(data) > MAX_RESPONSE:
            raise OSError("phản hồi quá lớn")
        return resp.status, resp.getheader("content-type", "application/json"), data
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "pushrelay"
    sys_version = ""
    server: RelayServer

    def log_message(self, format: str, *args) -> None:  # noqa: A002 — tắt log mặc định (có cả dòng yêu cầu)
        return

    def _reply(self, status: int, body: bytes = b"", ctype: str = "application/json", reason: str = "") -> None:
        if reason:
            log(f"từ chối {status}: {reason}")
            self._drain()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)
        self.close_connection = True

    def _drain(self) -> None:
        """Đọc bỏ phần thân chưa đọc (≤ 64 KB) trước khi đóng: đóng khi còn dữ liệu chưa đọc làm kernel gửi RST và
        bên gọi mất luôn mã lỗi. Thân lớn hơn thì cứ đóng."""
        if self._body_read:
            return
        n = _num(self.headers.get("Content-Length"))
        if n is not None and 0 < n <= MAX_RESPONSE:
            try:
                self.rfile.read(n)
            except OSError:
                pass
        self._body_read = True

    def handle_one_request(self) -> None:
        self._body_read = False
        super().handle_one_request()

    def _deny_method(self) -> None:
        self._reply(405, reason=f"phương thức {self.command[:10]}")

    do_GET = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = do_CONNECT = do_TRACE = _deny_method

    def do_POST(self) -> None:
        if self.path != PATH:
            return self._reply(404, reason="sai đường dẫn")
        if len(self.headers) > MAX_HEADER_COUNT:
            return self._reply(431, reason="quá nhiều header")
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0].strip().lower() not in (UPSTREAM_HOST, f"{UPSTREAM_HOST}:443"):
            return self._reply(421, reason="sai Host")
        if self.headers.get("Transfer-Encoding"):
            return self._reply(411, reason="Transfer-Encoding")
        lengths = self.headers.get_all("Content-Length") or []
        n = _num(lengths[0]) if len(lengths) == 1 else None
        if n is None:
            return self._reply(411, reason="thiếu/sai Content-Length")
        if n < 1 or n > MAX_BODY:
            return self._reply(413, reason=f"nội dung {n} byte")
        if not (self.headers.get("Content-Type") or "").lower().startswith("application/json"):
            return self._reply(415, reason="không phải JSON")
        fwd = {}
        for name in FORWARD_HEADERS:
            values = self.headers.get_all(name) or []
            if len(values) > 1:
                return self._reply(400, reason=f"header lặp {name}")
            if values:
                if not header_ok(name, values[0]):
                    return self._reply(400, reason=f"header {name} sai dạng/quá dài")
                fwd[name] = values[0]
        if "authorization" not in fwd:
            return self._reply(401, reason="thiếu authorization")
        body = self.rfile.read(n)
        self._body_read = True
        if len(body) != n:
            return self._reply(400, reason="nội dung thiếu")
        if not body_ok(body):
            return self._reply(422, reason="nội dung không đúng khuôn yêu cầu thông báo")
        # trừ hạn mức sau khi yêu cầu hợp lệ: yêu cầu rác không làm cạn lượt của Gateway
        if not self.server.limiter.allow():
            return self._reply(429, reason="quá 10 lần/phút")
        try:
            status, ctype, data = forward(body, fwd)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            return self._reply(502, reason=f"máy chủ thật lỗi: {type(exc).__name__}")
        log(f"chuyển tiếp {n} byte → {status}")
        self._reply(status, data, ctype)


class RelayServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, sock: socket.socket, tls: ssl.SSLContext) -> None:
        super().__init__(sock.getsockname()[:2], Handler, bind_and_activate=False)
        self.socket.close()
        self.socket = sock
        self.tls = tls
        self.limiter = RateLimiter()
        self.slots = threading.BoundedSemaphore(MAX_CONCURRENT)

    def handle_error(self, request, client_address) -> None:
        # KHÔNG in traceback mặc định: có thể chứa giá trị header (token)
        log(f"lỗi xử lý yêu cầu: {type(sys.exc_info()[1]).__name__}")

    def process_request(self, request, client_address) -> None:
        if not self.slots.acquire(blocking=False):
            log("từ chối: quá nhiều kết nối")
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def finish_request(self, request, client_address) -> None:
        request.settimeout(CLIENT_TIMEOUT)
        # hạn chót tổng cho cả kết nối: hết giờ thì cắt socket (recv/send đang chờ sẽ lỗi ngay)
        watchdog = threading.Timer(CLIENT_DEADLINE, _cut, args=(request,))
        watchdog.daemon = True
        watchdog.start()
        try:
            try:
                tls_sock = self.tls.wrap_socket(request, server_side=True)
            except OSError as exc:
                log(f"bắt tay TLS lỗi: {type(exc).__name__}")
                return
            try:
                Handler(tls_sock, client_address, self)
            finally:
                try:
                    tls_sock.close()
                except OSError:
                    pass
        finally:
            watchdog.cancel()


def _cut(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def tls_context(cert: Path, key: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_alpn_protocols(["http/1.1"])
    ctx.load_cert_chain(str(cert), str(key))
    return ctx


def systemd_socket() -> socket.socket:
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise SystemExit("pushrelay: cần chạy qua central-brain-pushrelay.socket (hoặc --listen)")
    return socket.socket(fileno=3)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    p.add_argument("--listen", help="host:port (mặc định: socket systemd)")
    cred = Path(os.environ.get("CREDENTIALS_DIRECTORY", "/nonexistent"))
    p.add_argument("--cert", type=Path, default=cred / "cert")
    p.add_argument("--key", type=Path, default=cred / "key")
    args = p.parse_args(argv)
    if args.listen:
        host, _, port = args.listen.rpartition(":")
        sock = socket.create_server((host, int(port)))
    else:
        sock = systemd_socket()
    server = RelayServer(sock, tls_context(args.cert, args.key))
    log(f"nghe {sock.getsockname()[0]}:{sock.getsockname()[1]} → {UPSTREAM_HOST}{PATH}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
