"""Server MCP GIẢ dựng từ fixture JSON (scripts/sample_data.py tạo) — để chạy bản tin, nhắc chủ động, check-tokens
mà không cần comm-radar / ví / Health / THP thật.

Mỗi file <server>.json: {"tools": {"<tool>": {"params": {...}, "write": bool, "responses": [...]}}}
  params     tham số tool nhận, giá trị là mặc định (quyết định kiểu); tham số lạ bị bỏ qua
  write      true → annotations readOnlyHint=false (check-tokens coi là tool GHI); mặc định chỉ đọc
  responses  thử lần lượt; mục đầu tiên có mọi cặp trong "match" bằng tham số của lần gọi thì trả "result"
             (hoặc báo lỗi "error"); mục không có "match" là mặc định

Dùng trong tiến trình (như tests/conftest.py):
    table = load_servers(Path(".../mcp"))
    connect = inproc_connector(table, calls)   # thay mcpcall.http_connect; calls ghi (server, tool, args)

Chạy HTTP thật trên 127.0.0.1 (để thử lệnh brain-briefing qua mạng nội bộ máy):
    python scripts/fake_mcp.py --fixtures /tmp/cb-sample/mcp --server comm-radar --port 8710 --token-env COMM_RADAR_MCP_TOKEN
  (token lấy từ biến môi trường tên đó; sai token → 401). Chỉ nghe 127.0.0.1.
"""

from __future__ import annotations

import argparse
import hmac
import inspect
import json
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False)
WRITES = ToolAnnotations(readOnlyHint=False)


def _tool(name: str, spec: dict, log: list | None, server: str):
    params = spec.get("params") or {}
    responses = spec.get("responses") or []

    def handler(**kwargs: Any) -> dict:
        if log is not None:
            log.append((server, name, dict(kwargs)))
        for resp in responses:
            if all(kwargs.get(k) == v for k, v in (resp.get("match") or {}).items()):
                if "error" in resp:
                    raise ToolError(str(resp["error"]))
                return resp.get("result") or {}
        raise ToolError(f"server giả: không có kết quả mẫu cho {name} {kwargs}")

    sig = [inspect.Parameter(k, inspect.Parameter.KEYWORD_ONLY, default=v,
                             annotation=type(v) if v is not None else Any) for k, v in params.items()]
    handler.__signature__ = inspect.Signature(sig, return_annotation=dict)  # type: ignore[attr-defined]
    handler.__annotations__ = {p.name: p.annotation for p in sig} | {"return": dict}
    handler.__name__ = name
    return handler


def build_server(name: str, data: dict, log: list | None = None) -> MCPServer:
    mcp = MCPServer(f"fake-{name}", instructions="Server MCP GIẢ — dữ liệu bịa để kiểm thử.")
    for tool, spec in (data.get("tools") or {}).items():
        mcp.add_tool(_tool(tool, spec, log, name), name=tool, description=f"(giả) {tool}",
                     annotations=WRITES if spec.get("write") else READ_ONLY)
    return mcp


def load_servers(fixtures: Path, log: list | None = None) -> dict[str, MCPServer]:
    """Mọi <server>.json trong thư mục → {tên server: MCPServer}."""
    out = {}
    for path in sorted(Path(fixtures).glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        out[data.get("server") or path.stem] = build_server(data.get("server") or path.stem, data, log)
    return out


def inproc_connector(table: dict[str, MCPServer]):
    """Connector cho mcpcall.run_steps / list_tools: nối theo tên server, không qua mạng. Server không có trong bảng →
    lỗi kết nối (như server tắt)."""

    @asynccontextmanager
    async def connect(server, timeout: float) -> AsyncIterator[Any]:
        if server.name not in table:
            raise ConnectionRefusedError(f"server giả không có {server.name}")
        async with Client(table[server.name], read_timeout_seconds=timeout) as client:
            yield client

    return connect


def http_app(mcp: MCPServer, token: str, port: int):
    from mcp.server.transport_security import TransportSecuritySettings

    inner = mcp.streamable_http_app(
        stateless_http=True, json_response=True, host="127.0.0.1",
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                                     allowed_hosts=[f"127.0.0.1:{port}", f"localhost:{port}"]))
    expected = f"Bearer {token}".encode()

    async def app(scope, receive, send):
        if scope["type"] == "http":
            header = dict(scope.get("headers") or []).get(b"authorization", b"")
            if not token or not hmac.compare_digest(header, expected):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await inner(scope, receive, send)

    return app


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--fixtures", type=Path, required=True, help="thư mục mcp/ do sample_data.py tạo")
    ap.add_argument("--server", required=True, help="tên server (= tên file .json)")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--token-env", required=True, help="tên biến môi trường chứa token Bearer phải khớp")
    ap.add_argument("--log", type=Path, help="ghi mỗi lần gọi tool (jsonl: tool, tham số)")
    args = ap.parse_args(argv)
    import uvicorn

    token = os.environ.get(args.token_env, "")
    if not token:
        print(f"thiếu biến {args.token_env}", file=sys.stderr)
        return 2
    data = json.loads((args.fixtures / f"{args.server}.json").read_text(encoding="utf-8"))
    calls: list = []
    mcp = build_server(args.server, data, calls)
    app = http_app(mcp, token, args.port)

    if args.log:
        log_path = args.log

        async def logged(scope, receive, send):
            await app(scope, receive, send)
            with log_path.open("a", encoding="utf-8") as fh:
                while calls:
                    _, tool, params = calls.pop(0)
                    fh.write(json.dumps({"tool": tool, "args": params}, ensure_ascii=False) + "\n")
        run_app = logged
    else:
        run_app = app

    @asynccontextmanager
    async def lifespan_app():
        async with mcp.session_manager.run():
            yield

    async def with_lifespan(scope, receive, send):
        if scope["type"] == "lifespan":
            async with lifespan_app():
                msg = await receive()
                await send({"type": "lifespan.startup.complete"})
                while msg["type"] != "lifespan.shutdown":
                    msg = await receive()
                await send({"type": "lifespan.shutdown.complete"})
            return
        await run_app(scope, receive, send)

    uvicorn.run(with_lifespan, host="127.0.0.1", port=args.port, access_log=False, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
