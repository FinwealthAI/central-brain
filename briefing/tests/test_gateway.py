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
        anyio.run(lambda: gateway.send("ws://8.8.8.8:18789", "t" * 32, "hello", title="T"))
    with pytest.raises(gateway.GatewayError, match="ws://"):
        anyio.run(lambda: gateway.send("https://127.0.0.1:18789", "t" * 32, "hello", title="T"))
    with pytest.raises(gateway.GatewayError, match="OPENCLAW_GATEWAY_TOKEN"):
        anyio.run(lambda: gateway.send("ws://127.0.0.1:18789", "short", "hello", title="T"))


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
            n = await gateway.send(url, secret_token, "Bản tin sáng thử nghiệm", title="Bản tin sáng")
            assert n == 1
            inject = next(m for m in seen if m.get("method") == "chat.inject")
            assert inject["params"]["sessionKey"] == "agent:main:main"
            msg = inject["params"]["message"]
            assert "label" not in inject["params"]
            assert msg.startswith("---\n\n### Bản tin sáng — ") and msg.endswith("\n\nBản tin sáng thử nghiệm")
            # sau khi đẩy tin: hỏi danh sách thiết bị để báo iPhone (máy giả không có node → không push)
            assert seen[-1]["method"] == "node.list"

            bad_tok = "w" * 48
            with pytest.raises(gateway.GatewayError) as exc_info:
                await gateway.send(url, bad_tok, "x", title="T")
            assert bad_tok not in str(exc_info.value)
        finally:
            srv.close()
            await srv.wait_closed()

    asyncio.run(scenario())


def test_alert_phone_sends_generic_text_to_ios_nodes_only():
    calls: list[tuple[str, dict]] = []

    async def fake_rpc(url, token, method, params, *, timeout=20.0):
        calls.append((method, params))
        if method == "node.list":
            return {"nodes": [
                {"nodeId": "ip1", "displayName": "iPhone", "platform": "iOS 27.0.0"},
                {"nodeId": "share", "displayName": "OpenClaw Share", "platform": "iOS 27.0.0"},
                {"nodeId": "mac", "displayName": "Mac", "platform": "macOS 26"},
            ]}
        if params["nodeId"] == "share":
            raise gateway.GatewayError("Gateway từ chối push.test: node share has no APNs registration (connect iOS node first)")
        return {"ok": True}

    import pytest as _pytest

    mp = _pytest.MonkeyPatch()
    mp.setattr(gateway, "_rpc_call", fake_rpc)
    try:
        n = anyio.run(lambda: gateway.alert_phone("ws://127.0.0.1:1", "t" * 32, "📒 Báo cáo cuối ngày",
                                                  body="Bộ nhớ đổi 2 file, TK 0001234567"))
    finally:
        mp.undo()
    assert n == 1
    pushes = [p for m, p in calls if m == "push.test"]
    assert [p["nodeId"] for p in pushes] == ["ip1", "share"]
    assert pushes[0]["title"] == "📒 Báo cáo cuối ngày"
    assert pushes[0]["body"] == "Bộ nhớ đổi 2 file, TK •••"                    # số tài khoản không rời máy


def test_preview_first_words_without_title_markup_or_account_numbers():
    text = "📒 Báo cáo cuối ngày · 10/12\n🧠 **Bộ nhớ** (1 file):\n  M MEMORY.md\n" + "chữ " * 60
    out = gateway.preview(text, "📒 Báo cáo cuối ngày")
    assert out.startswith("Bộ nhớ (1 file): M MEMORY.md chữ") and out.endswith("…") and len(out) <= 110
    assert gateway.preview("💬 nhắn TK 012345678 nhé", "x") == "nhắn TK ••• nhé"
    assert gateway.preview("một dòng", "một dòng") == "một dòng"                 # chỉ một dòng: giữ


def test_send_requires_title_and_pushes_preview(monkeypatch):
    calls: list[tuple[str, dict]] = []

    async def fake_rpc(url, token, method, params, *, timeout=20.0):
        calls.append((method, params))
        return {"nodes": [{"nodeId": "ip1", "platform": "iOS 27"}]} if method == "node.list" else {"ok": True}

    monkeypatch.setattr(gateway, "_rpc_call", fake_rpc)
    with pytest.raises(ValueError):
        anyio.run(lambda: gateway.send("ws://127.0.0.1:1", "t" * 32, "tin", title=" "))
    anyio.run(lambda: gateway.send("ws://127.0.0.1:1", "t" * 32, "⚠️ Trùng lịch 10/12: 16:00 A ↔ 16:30 B",
                                   title="⚠️ Trùng lịch"))
    push = next(p for m, p in calls if m == "push.test")
    assert push["title"] == "⚠️ Trùng lịch" and push["body"] == "Trùng lịch 10/12: 16:00 A ↔ 16:30 B"
    inject = next(p for m, p in calls if m == "chat.inject")
    assert "### ⚠️ Trùng lịch — " in inject["message"]


def test_alert_phone_never_raises(monkeypatch):
    async def down(*a, **kw):
        raise gateway.GatewayError("Không kết nối được Gateway")

    monkeypatch.setattr(gateway, "_rpc_call", down)
    assert anyio.run(lambda: gateway.alert_phone("ws://127.0.0.1:1", "t" * 32, "x")) == 0


def test_send_alert_flag(monkeypatch):
    methods: list[str] = []

    async def fake_rpc(url, token, method, params, *, timeout=20.0):
        methods.append(method)
        return {"nodes": []} if method == "node.list" else {"ok": True}

    monkeypatch.setattr(gateway, "_rpc_call", fake_rpc)
    anyio.run(lambda: gateway.send("ws://127.0.0.1:1", "t" * 32, "tin", title="T", alert=False))
    assert methods == ["chat.inject"]
    anyio.run(lambda: gateway.send("ws://127.0.0.1:1", "t" * 32, "tin", title="T"))
    assert methods[1:] == ["chat.inject", "node.list"]


def test_headed_has_rule_title_and_vietnamese_date():
    from datetime import datetime
    out = gateway.headed("Báo cáo cuối ngày", "nội dung", datetime(2026, 12, 10, 21, 0))
    assert out == "---\n\n### Báo cáo cuối ngày — Thứ Năm 10/12 · 21:00\n\nnội dung"
