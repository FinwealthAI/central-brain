"""Gửi bản tin / cảnh báo trực tiếp vào App OpenClaw qua Gateway WebSocket (`chat.inject` trên loopback), rồi báo
iPhone (`push.test`).

Quy ước MỌI tin: có TIÊU ĐỀ riêng theo loại tin (`send(..., title=...)` bắt buộc, không có mặc định) — tiêu đề là
dòng đầu của tin trong chat và là tiêu đề thông báo iPhone; dưới tiêu đề thông báo là các từ đầu của tin (`preview`:
bỏ ký hiệu markdown, che dãy số dài như số tài khoản, ≤ 110 ký tự). Thêm loại tin mới = đặt tiêu đề mới cho nó.

Không dùng thư viện WebSocket ngoài; chỉ cho phép địa chỉ loopback (`127.0.0.1`, `localhost`, `::1`).
Token KHÔNG BAO GIỜ xuất hiện trong thông báo lỗi.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import struct
import sys
from datetime import datetime
from urllib.parse import urlparse

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
PROTOCOL_MIN = 3
PROTOCOL_MAX = 4


class GatewayError(RuntimeError):
    pass


def _parse_loopback_ws(url: str) -> tuple[str, int, str]:
    p = urlparse((url or "").strip())
    if p.scheme != "ws":
        raise GatewayError(f"OPENCLAW_GATEWAY_URL phải là ws:// cục bộ, nhận được scheme={p.scheme!r}")
    host = (p.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise GatewayError(f"OPENCLAW_GATEWAY_URL chỉ cho phép loopback, từ chối host={host!r}")
    port = p.port or 18789
    path = p.path or "/"
    if p.query:
        path = f"{path}?{p.query}"
    return host, port, path


async def _ws_send_frame(writer: asyncio.StreamWriter, opcode: int, data: bytes) -> None:
    mask = os.urandom(4)
    n = len(data)
    first = 0x80 | (opcode & 0x0F)
    if n < 126:
        header = bytes([first, 0x80 | n])
    elif n < 65536:
        header = struct.pack("!BBH", first, 0x80 | 126, n)
    else:
        header = struct.pack("!BBQ", first, 0x80 | 127, n)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    writer.write(header + mask + masked)
    await writer.drain()


async def _ws_recv_json(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> dict:
    chunks: list[bytes] = []
    while True:
        b1, b2 = await reader.readexactly(2)
        fin = bool(b1 & 0x80)
        opcode = b1 & 0x0F
        masked = bool(b2 & 0x80)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", await reader.readexactly(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", await reader.readexactly(8))[0]
        mask = await reader.readexactly(4) if masked else None
        payload = await reader.readexactly(length)
        if mask is not None:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))

        if opcode == 0x8:  # close
            code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1000
            reason = payload[2:].decode("utf-8", errors="replace") if len(payload) > 2 else ""
            raise GatewayError(f"Gateway đóng kết nối ({code}: {reason or 'closed'})")
        if opcode == 0x9:  # ping → pong
            await _ws_send_frame(writer, 0xA, payload)
            continue
        if opcode == 0xA:  # pong
            continue
        if opcode in (0x1, 0x0):
            chunks.append(payload)
            if fin:
                try:
                    return json.loads(b"".join(chunks).decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise GatewayError(f"Gateway trả JSON không hợp lệ: {exc}") from exc


async def _rpc_call(
    gateway_url: str,
    token: str,
    method: str,
    params: dict,
    *,
    timeout: float = 20.0,
) -> dict:
    host, port, path = _parse_loopback_ws(gateway_url)
    tok = (token or "").strip()
    if len(tok) < 16:
        raise GatewayError("OPENCLAW_GATEWAY_TOKEN thiếu hoặc quá ngắn")

    async def _run() -> dict:
        reader, writer = await asyncio.open_connection(host, port)
        try:
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {f'[{host}]' if ':' in host else host}:{port}\r\n"
                f"Upgrade: websocket\r\n"
                f"Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                f"Sec-WebSocket-Version: 13\r\n\r\n"
            )
            writer.write(req.encode("ascii"))
            await writer.drain()
            raw_hdr = await reader.readuntil(b"\r\n\r\n")
            status_line = raw_hdr.split(b"\r\n", 1)[0].decode("latin1", errors="replace")
            if " 101 " not in status_line:
                raise GatewayError(f"Bắt tay WebSocket thất bại: {status_line}")

            # Chờ connect.challenge từ OpenClaw Gateway
            first = await _ws_recv_json(reader, writer)
            if first.get("type") != "event" or first.get("event") != "connect.challenge":
                raise GatewayError(f"Khung mở đầu bất ngờ: {first.get('type')}/{first.get('event')}")

            connect_req = {
                "type": "req",
                "id": "c1",
                "method": "connect",
                "params": {
                    "minProtocol": PROTOCOL_MIN,
                    "maxProtocol": PROTOCOL_MAX,
                    "client": {
                        "id": "gateway-client",
                        "version": "1.0.0",
                        "platform": "linux",
                        "mode": "backend",
                    },
                    "role": "operator",
                    "scopes": ["operator.admin", "operator.write", "operator.read"],
                    "auth": {"token": tok},
                },
            }
            await _ws_send_frame(writer, 0x1, json.dumps(connect_req).encode("utf-8"))
            while True:
                msg = await _ws_recv_json(reader, writer)
                if msg.get("type") == "res" and msg.get("id") == "c1":
                    if not msg.get("ok"):
                        err = msg.get("error") or {}
                        raise GatewayError(f"Xác thực Gateway thất bại: {err.get('message', 'rejected')}")
                    break

            rpc_req = {"type": "req", "id": "r1", "method": method, "params": params}
            await _ws_send_frame(writer, 0x1, json.dumps(rpc_req).encode("utf-8"))
            while True:
                msg = await _ws_recv_json(reader, writer)
                if msg.get("type") == "res" and msg.get("id") == "r1":
                    if not msg.get("ok"):
                        err = msg.get("error") or {}
                        raise GatewayError(f"Gateway từ chối {method}: {err.get('message', 'error')}")
                    return msg.get("payload") or {}
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    try:
        return await asyncio.wait_for(_run(), timeout=timeout)
    except GatewayError:
        raise
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError) as exc:
        raise GatewayError(f"Không kết nối được Gateway {host}:{port} ({type(exc).__name__})") from exc


WEEKDAYS = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ nhật")


def headed(title: str, text: str, now: datetime | None = None) -> str:
    """Tách tin khỏi tin trước trong app: đường kẻ + tiêu đề có ngày giờ (app vẽ markdown)."""
    now = now or datetime.now()
    stamp = f"{WEEKDAYS[now.weekday()]} {now:%d/%m} · {now:%H:%M}"
    return f"---\n\n### {title} — {stamp}\n\n{text}"


PREVIEW_CHARS = 110
_MARKUP = re.compile(r"[*_`|]")
_LONG_DIGITS = re.compile(r"\d{6,}")  # số tài khoản / số thẻ: không đưa ra khỏi máy
# đầu dòng: biểu tượng, gạch đầu dòng, #, >, đường kẻ (tiêu đề thông báo đã có biểu tượng)
_LEAD = re.compile(r"^[^\w«\"(]+")


def _plain(line: str) -> str:
    return _LEAD.sub("", " ".join(_MARKUP.sub("", line or "").split()))


def preview(text: str, title: str = "", limit: int = PREVIEW_CHARS) -> str:
    """Các từ đầu của tin cho thông báo iPhone. Dòng đầu trùng tiêu đề thì bỏ (không lặp lại)."""
    lines = [_plain(ln) for ln in (text or "").strip().splitlines()]
    lines = [ln for ln in lines if ln]
    if len(lines) > 1 and title and lines[0].casefold().startswith(_plain(title).casefold()):
        lines = lines[1:]
    flat = _LONG_DIGITS.sub("•••", " ".join(lines))
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut[limit // 2:] else cut) + "…"


async def send(
    gateway_url: str,
    token: str,
    text: str,
    *,
    session_key: str = "agent:main:main",
    agent_id: str = "main",
    title: str,
    timeout: float = 20.0,
    alert: bool = True,
) -> int:
    """Đẩy nội dung vào phiên chat trên App OpenClaw bằng `chat.inject`, rồi (alert) báo iPhone: tiêu đề + các từ đầu
    của tin. Trả số tin đã gửi (1)."""
    body = (text or "").strip()
    if not body:
        return 0
    title = " ".join((title or "").split())[:100]
    if not title:
        raise ValueError("tin gửi App phải có tiêu đề (title)")
    # không dùng `label` của chat.inject (chỉ thêm "[nhãn]" chữ thường): tự đặt tiêu đề + đường kẻ cho dễ tách tin
    params = {
        "sessionKey": (session_key or "agent:main:main").strip(),
        "agentId": (agent_id or "main").strip(),
        "message": headed(title, body),
    }
    await _rpc_call(gateway_url, token, "chat.inject", params, timeout=timeout)
    if alert:
        await alert_phone(gateway_url, token, title, body=preview(body, title), timeout=timeout)
    return 1


# Tiêu đề các tin không thuộc nhắc chủ động (nhắc chủ động: `Rule.title` trong proactive/rules/). Tin mới → tiêu đề mới.
DIGEST_TITLE = "📒 Báo cáo cuối ngày"
GUARD_TITLE = "🛡 Cảnh báo guard"
SYSTEM_TITLE = "⚠️ Cảnh báo hệ thống"
HEALTH_TITLE = "❤️ Sức khoẻ"
REMIND_TITLE = "📡 Việc mới từ comm-radar"  # iPhone chưa nhận lệnh thêm lời nhắc: nhắc mở App
# tác vụ định kỳ OpenClaw (cronwatch): tiêu đề = tên tác vụ

ALERT_BODY = "Có tin mới — mở OpenClaw để xem."
CRON_ALERT_BODY = "Tác vụ định kỳ đã chạy xong — mở OpenClaw để xem."


async def alert_phone(gateway_url: str, token: str, title: str, *, body: str | None = None,
                      timeout: float = 20.0) -> int:
    """Báo iPhone có tin mới (APNs qua `push.test` → trạm chuyển tiếp cục bộ → relay OpenClaw → Apple).

    Tiêu đề = tiêu đề loại tin; `body` = các từ đầu của tin (`preview`: đã che dãy số dài) — phần này RỜI máy
    (relay OpenClaw → Apple), nên chỉ gửi đoạn đầu ngắn, không bao giờ cả tin. Không có `body` → câu chung chung.
    Không bao giờ ném lỗi — tin đã nằm trong chat; báo không được thì chỉ ghi log. Trả số máy đã báo.
    """
    try:
        nodes = (await _rpc_call(gateway_url, token, "node.list", {}, timeout=timeout)).get("nodes") or []
    except GatewayError as exc:
        _log(f"không lấy được danh sách thiết bị để báo iPhone: {exc}")
        return 0
    sent = 0
    for node in nodes:
        node_id = str(node.get("nodeId") or "")
        if not node_id or not str(node.get("platform") or "").lower().startswith(("ios", "ipados")):
            continue
        try:
            await _rpc_call(gateway_url, token, "push.test",
                            {"nodeId": node_id, "title": (title or "OpenClaw")[:60],
                             "body": _LONG_DIGITS.sub("•••", body or ALERT_BODY)[:120]},
                            timeout=timeout)
            sent += 1
        except GatewayError as exc:
            # tiện ích chia sẻ (OpenClaw Share) cũng là node iOS nhưng không đăng ký APNs: bỏ qua im lặng
            if "no APNs registration" not in str(exc):
                _log(f"không báo được iPhone ({node.get('displayName') or 'thiết bị'}): {exc}")
    return sent


def _log(msg: str) -> None:
    print(f"brain-briefing: {msg}", file=sys.stderr, flush=True)
