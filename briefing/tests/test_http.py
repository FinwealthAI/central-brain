"""Gọi MCP qua HTTP thật (uvicorn) có kiểm Bearer — đúng đường đi của http_connect khi chạy thật."""

from __future__ import annotations

import socket
import threading
import time

import anyio
import pytest
import uvicorn

from brain_briefing import mcpcall
from brain_briefing.sources import Server, Step

from .conftest import radar_server

TOKEN = "t" * 40


def _bearer_guard(app):
    async def guarded(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers") or [])
            if headers.get(b"authorization") != f"Bearer {TOKEN}".encode():
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await app(scope, receive, send)
    return guarded


@pytest.fixture(scope="module")
def mcp_url():
    app = radar_server().streamable_http_app(stateless_http=True, json_response=True, host="127.0.0.1")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(_bearer_guard(app), log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(5)


def test_http_with_valid_token(mcp_url, monkeypatch):
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")  # proxy chết: client phải bỏ qua (trust_env=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    servers = {"comm-radar": Server("comm-radar", mcp_url, TOKEN)}
    steps = [Step("Việc", "comm-radar", "list_tasks", {"limit": 3}), Step("Sức khoẻ", "comm-radar", "get_radar_health")]
    out = anyio.run(mcpcall.run_steps, servers, steps)
    assert out[0].ok and "Gửi báo cáo quý" in out[0].text
    assert not out[1].ok and "bảo trì" in out[1].error
    tools = anyio.run(mcpcall.list_tools, servers["comm-radar"])
    assert {t.name for t in tools} == {"list_tasks", "get_pending_requests", "get_radar_health"}
    assert not any(mcpcall.is_write_tool(t) for t in tools)


def test_http_with_wrong_token_fails_without_leaking(mcp_url):
    secret = "w" * 40
    servers = {"comm-radar": Server("comm-radar", mcp_url, secret)}
    out = anyio.run(lambda: mcpcall.run_steps(servers, [Step("Việc", "comm-radar", "list_tasks")], timeout=5))
    assert not out[0].ok
    assert secret not in out[0].error
