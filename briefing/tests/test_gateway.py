from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct

import anyio
import pytest

from brain_briefing import gateway

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


async def _read_client_frame(reader: asyncio.StreamReader) -> dict:
    b1, b2 = await reader.readexactly(2)
    assert (b1 & 0x0F) == 1
    assert (b2 & 0x80) != 0
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    mask = await reader.readexactly(4)
    data = await reader.readexactly(length)
    unmasked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
    return json.loads(unmasked.decode("utf-8"))


async def _write_server_frame(writer: asyncio.StreamWriter, obj: dict) -> None:
    data = json.dumps(obj).encode("utf-8")
    n = len(data)
    if n < 126:
        head = bytes([0x81, n])
    elif n < 65536:
        head = struct.pack("!BBH", 0x81, 126, n)
    else:
        head = struct.pack("!BBQ", 0x81, 127, n)
    writer.write(head + data)
    await writer.drain()


def test_gateway_refuses_non_loopback_and_short_token():
    with pytest.raises(gateway.GatewayError, match="loopback"):
        anyio.run(lambda: gateway.send("ws://8.8.8.8:18789", "t" * 32, "hello"))
    with pytest.raises(gateway.GatewayError, match="ws://"):
        anyio.run(lambda: gateway.send("https://127.0.0.1:18789", "t" * 32, "hello"))
    with pytest.raises(gateway.GatewayError, match="OPENCLAW_GATEWAY_TOKEN"):
        anyio.run(lambda: gateway.send("ws://127.0.0.1:18789", "short", "hello"))


def test_gateway_inject_roundtrip_and_token_redaction():
    seen: list[dict] = []
    secret_token = "s" * 48

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            raw = await reader.readuntil(b"\r\n\r\n")
            headers = {}
            for line in raw.decode("latin1").split("\r\n")[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            accept = base64.b64encode(
                hashlib.sha1((headers["sec-websocket-key"] + WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            writer.write(
                f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode("ascii")
            )
            await writer.drain()

            await _write_server_frame(writer, {"type": "event", "event": "connect.challenge", "payload": {"nonce": "n1"}})
            conn = await _read_client_frame(reader)
            seen.append(conn)
            tok = conn["params"]["auth"]["token"]
            if tok != secret_token:
                await _write_server_frame(writer, {"type": "res", "id": conn["id"], "ok": False, "error": {"message": "bad token"}})
                return
            await _write_server_frame(writer, {"type": "res", "id": conn["id"], "ok": True, "payload": {"protocol": 3}})
            req = await _read_client_frame(reader)
            seen.append(req)
            await _write_server_frame(writer, {"type": "res", "id": req["id"], "ok": True, "payload": {"ok": True, "messageId": "m1"}})
        finally:
            writer.close()

    async def scenario():
        srv = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        url = f"ws://127.0.0.1:{port}"
        try:
            n = await gateway.send(url, secret_token, "Bản tin sáng thử nghiệm", label="Bản tin sáng")
            assert n == 1
            assert seen[-1]["method"] == "chat.inject"
            assert seen[-1]["params"]["sessionKey"] == "agent:main:main"
            assert seen[-1]["params"]["label"] == "Bản tin sáng"

            bad_tok = "w" * 48
            with pytest.raises(gateway.GatewayError) as exc_info:
                await gateway.send(url, bad_tok, "x")
            assert bad_tok not in str(exc_info.value)
        finally:
            srv.close()
            await srv.wait_closed()

    asyncio.run(scenario())
