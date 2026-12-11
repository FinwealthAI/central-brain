"""Gọi tool MCP qua Streamable HTTP với token Bearer. Mỗi server một phiên; bước nào lỗi chỉ hỏng bước đó."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import anyio

from .net import is_private_url
from .sources import Server, Step

TIMEOUT_S = 45.0
MAX_TOOL_PAGES = 20
# Tên tool có dạng ghi: tool tự nhận chỉ-đọc mà tên thế này vẫn bị coi là ghi (check-tokens)
# Cùng danh sách sinh mẫu chặn `tools.deny` của OpenClaw (deploy/hardening_check.py đòi config có đủ).
WRITE_VERBS = ("propose", "confirm", "discard", "commit", "prepare", "set", "update", "delete", "remove", "create", "add",
               "ghi", "import", "extract", "send", "write", "upload", "cancel", "approve", "reject", "mark", "edit",
               "modify", "patch", "save", "record", "rename", "transfer", "pay", "post", "put", "sync", "close",
               "archive", "move", "merge", "reset", "revoke", "grant", "xoa", "sua", "them", "tao", "luu", "chuyen")
WRITE_NAME = re.compile(r"^(" + "|".join(WRITE_VERBS) + r")(_|$)", re.IGNORECASE)


@dataclass
class Outcome:
    step: Step
    ok: bool
    text: str = ""
    error: str = ""


Connector = Callable[[Server, float], AbstractAsyncContextManager[Any]]


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def describe_error(exc: BaseException) -> str:
    """Lỗi ngắn gọn, KHÔNG lộ token (URL/header không bao giờ nằm trong thông điệp)."""
    if isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        return describe_error(exc.exceptions[0])
    if isinstance(exc, TimeoutError):
        return "quá thời gian chờ"
    name = type(exc).__name__
    msg = str(exc).replace("\n", " ").strip()
    msg = re.sub(r"(?i)bearer\s+\S+", "Bearer ***", msg)
    return clip(f"{name}: {msg}" if msg else name, 240)


def result_text(result: Any) -> str:
    """CallToolResult → văn bản: ưu tiên structured_content (JSON gọn), không có thì nối các khối text."""
    structured = getattr(result, "structured_content", None)
    if structured:
        return json.dumps(structured, ensure_ascii=False, separators=(",", ":"), default=str)
    parts = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
        else:
            parts.append(f"[{getattr(block, 'type', 'nội dung')} không phải văn bản]")
    return "\n".join(parts)


class TransportError(RuntimeError):
    pass


def check_transport(url: str) -> None:
    """Token Bearer chỉ đi qua HTTPS, hoặc HTTP trong máy/LAN/Tailscale (Tailscale đã mã hoá đường truyền)."""
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return
    if parts.scheme == "http" and is_private_url(url):
        return
    raise TransportError("URL phải là https://, hoặc http:// tới máy này/LAN/Tailscale (không gửi token qua http công khai)")


@asynccontextmanager
async def http_connect(server: Server, timeout: float) -> AsyncIterator[Any]:
    check_transport(server.url)
    import httpx2  # phụ thuộc của mcp 2.x
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {server.token}"}, timeout=timeout,
                              follow_redirects=False, trust_env=False)  # bỏ qua *_PROXY, SSL_CERT_FILE…
    async with http:
        async with Client(streamable_http_client(server.url, http_client=http), read_timeout_seconds=timeout) as client:
            yield client


async def run_steps(servers: dict[str, Server], steps: Sequence[Step], *, connect: Connector | None = None,
                    timeout: float = TIMEOUT_S, budget: float | None = None) -> list[Outcome]:
    """Gọi các bước; mỗi server một phiên, các server chạy SONG SONG (một server treo không làm chậm server khác).
    timeout: trần mỗi bước. budget: trần tổng cho một server (None = timeout × (số bước + 1))."""
    connect = connect or http_connect
    outcomes: dict[int, Outcome] = {}
    order: list[str] = []
    grouped: dict[str, list[tuple[int, Step]]] = {}
    for i, step in enumerate(steps):
        if step.server not in grouped:
            order.append(step.server)
            grouped[step.server] = []
        grouped[step.server].append((i, step))

    async def one(name: str) -> None:
        items = grouped[name]
        server = servers.get(name)
        if server is None or not server.configured:
            for i, step in items:
                outcomes[i] = Outcome(step, False, error="chưa cấu hình URL/token")
            return
        limit = timeout * (len(items) + 1)
        try:
            with anyio.fail_after(min(limit, budget) if budget else limit):
                async with connect(server, timeout) as client:
                    for i, step in items:
                        outcomes[i] = await _call(client, step, timeout)
        except Exception as exc:  # kết nối/đóng phiên hỏng: bước chưa chạy ghi lỗi, bước đã có kết quả giữ nguyên
            for i, step in items:
                outcomes.setdefault(i, Outcome(step, False, error=f"không kết nối được: {describe_error(exc)}"))

    async with anyio.create_task_group() as tg:
        for name in order:
            tg.start_soon(one, name)
    return [outcomes[i] for i in range(len(steps))]


async def _call(client: Any, step: Step, timeout: float) -> Outcome:
    try:
        with anyio.fail_after(timeout):
            result = await client.call_tool(step.tool, step.args)
    except Exception as exc:
        return Outcome(step, False, error=describe_error(exc))
    text = result_text(result)
    if getattr(result, "is_error", False):
        return Outcome(step, False, error=clip(text or "server báo lỗi", 300))
    return Outcome(step, True, text=clip(text, step.max_chars))


def is_write_tool(tool: Any) -> bool:
    """Đóng khi không chắc (fail-closed): chỉ coi là CHỈ ĐỌC khi tool gắn readOnlyHint=true, không gắn
    destructiveHint=true và tên không có dạng ghi. Thiếu annotations = coi là ghi (đặc tả MCP: không được suy ra
    chỉ-đọc). Mọi server nội bộ + finwealth đều gắn readOnlyHint cho tool đọc."""
    ann = getattr(tool, "annotations", None)
    if ann is None or getattr(ann, "read_only_hint", None) is not True:
        return True
    if getattr(ann, "destructive_hint", None) is True:
        return True
    return bool(WRITE_NAME.match(tool.name))


async def list_tools(server: Server, *, connect: Connector | None = None, timeout: float = TIMEOUT_S) -> list[Any]:
    connect = connect or http_connect
    with anyio.fail_after(timeout * 2):
        async with connect(server, timeout) as client:
            tools: list[Any] = []
            cursor = None
            for _ in range(MAX_TOOL_PAGES):  # đọc HẾT các trang: check-tokens phải thấy mọi tool (fail-closed)
                result = await client.list_tools(cursor=cursor) if cursor else await client.list_tools()
                tools.extend(getattr(result, "tools", None) or [])
                cursor = getattr(result, "next_cursor", None)
                if not cursor:
                    return tools
    raise RuntimeError(f"tools/list quá {MAX_TOOL_PAGES} trang — server bất thường")
