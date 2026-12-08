"""Gửi bản tin / cảnh báo trực tiếp vào App OpenClaw qua Gateway WebSocket (`chat.inject` trên loopback).

Không dùng thư viện WebSocket ngoài; chỉ cho phép địa chỉ loopback (`127.0.0.1`, `localhost`, `::1`).
Token KHÔNG BAO GIỜ xuất hiện trong thông báo lỗi.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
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
                f"Host: {host}:{port}\r\n"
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


async def send(
    gateway_url: str,
    token: str,
    text: str,
    *,
    session_key: str = "agent:main:main",
    agent_id: str = "main",
    label: str = "Bản tin",
    timeout: float = 20.0,
) -> int:
    """Đẩy nội dung vào phiên chat trên App OpenClaw bằng `chat.inject`. Trả số tin đã gửi (1)."""
    body = (text or "").strip()
    if not body:
        return 0
    params = {
        "sessionKey": (session_key or "agent:main:main").strip(),
        "agentId": (agent_id or "main").strip(),
        "message": body,
        "label": (label or "Bản tin")[:100],
    }
    await _rpc_call(gateway_url, token, "chat.inject", params, timeout=timeout)
    return 1
