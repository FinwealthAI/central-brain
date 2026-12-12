"""Đọc sources.toml: các server MCP (URL/token từ biến môi trường) và danh sách bước cố định của từng loại bản tin."""

from __future__ import annotations

import os
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

KINDS = ("morning", "weekly")
DEFAULT_MAX_CHARS = 6000


class SourceError(ValueError):
    """sources.toml sai định dạng."""


@dataclass(frozen=True)
class Server:
    name: str
    url: str
    token: str = field(repr=False)
    # tool GHI được phép mở với token này (khai báo tường minh trong sources.toml: `write_tools = [...]`). Agent vẫn
    # chỉ thấy tool có trong toolFilter.include, và mỗi lần gọi tool ghi alias-guard hiện thẻ duyệt.
    write_tools: frozenset[str] = frozenset()

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)


@dataclass(frozen=True)
class Step:
    title: str
    server: str
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    max_chars: int = DEFAULT_MAX_CHARS


def _str(raw: Mapping[str, Any], key: str, where: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise SourceError(f"{where}: thiếu '{key}' (chuỗi)")
    return value.strip()


# Biến đã đổi tên: tên mới → tên cũ còn nhận trong một phiên bản (kèm cảnh báo).
# - FINWEALTH_MCP_TOKEN ở ví là token MCP của ví, ở đây từng là token finwealth.vn: đặt chung một file env là dễ gửi
#   nhầm token ví ra ngoài.
# - PRIVATE_FINANCE_* → WALLET_*: dự án ví đổi tên private_finance → home-wallet.
RENAMED_ENV = {
    "FINWEALTH_VN_MCP_TOKEN": "FINWEALTH_MCP_TOKEN",
    "WALLET_MCP_URL": "PRIVATE_FINANCE_MCP_URL",
    "WALLET_MCP_TOKEN": "PRIVATE_FINANCE_MCP_TOKEN",
    "WALLET_WRITE_MCP_TOKEN": "PRIVATE_FINANCE_WRITE_MCP_TOKEN",
}
RENAMED_TOKENS = RENAMED_ENV  # tên cũ của bảng, giữ cho mã/test đang dùng


def _env_value(env: Mapping[str, str], name: str, warned: set[str] | None = None) -> str:
    value = env.get(name, "")
    old = RENAMED_ENV.get(name)
    if not value.strip() and old and env.get(old, "").strip():
        if warned is None or old not in warned:
            print(f"! {old} đã đổi tên thành {name}: đổi trong .env (bản sau bỏ tên cũ)", file=sys.stderr)
            if warned is not None:
                warned.add(old)
        return env[old]
    return value


def _token(env: Mapping[str, str], name: str, warned: set[str] | None = None) -> str:
    return _env_value(env, name, warned)


def load(path: Path, env: Mapping[str, str] | None = None) -> tuple[dict[str, Server], dict[str, list[Step]]]:
    env = os.environ if env is None else env
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SourceError(f"không đọc được {path}: {exc}") from exc

    servers: dict[str, Server] = {}
    warned: set[str] = set()
    for name, raw in (data.get("servers") or {}).items():
        if not isinstance(raw, dict):
            raise SourceError(f"servers.{name} phải là bảng")
        url = raw.get("url") or _env_value(env, raw.get("url_env") or "", warned)
        token = _token(env, raw.get("token_env") or "", warned)
        if raw.get("enabled", True) is False:
            url = ""
        writes = raw.get("write_tools") or []
        if not isinstance(writes, list) or not all(isinstance(w, str) and w.strip() for w in writes):
            raise SourceError(f"servers.{name}.write_tools phải là danh sách tên tool")
        servers[name] = Server(name, str(url).strip(), str(token).strip(), frozenset(w.strip() for w in writes))

    briefs: dict[str, list[Step]] = {}
    for kind in KINDS:
        steps: list[Step] = []
        for i, raw in enumerate(data.get(kind) or [], 1):
            where = f"{kind}[{i}]"
            if not isinstance(raw, dict):
                raise SourceError(f"{where} phải là bảng")
            server = _str(raw, "server", where)
            if server not in servers:
                raise SourceError(f"{where}: server '{server}' không có trong [servers]")
            if _str(raw, "tool", where) in servers[server].write_tools:
                raise SourceError(f"{where}: bản tin không được gọi tool ghi '{raw['tool']}'")
            args = raw.get("args") or {}
            if not isinstance(args, dict):
                raise SourceError(f"{where}: args phải là bảng")
            max_chars = raw.get("max_chars", DEFAULT_MAX_CHARS)
            if not isinstance(max_chars, int) or not 200 <= max_chars <= 50_000:
                raise SourceError(f"{where}: max_chars phải là số 200–50000")
            steps.append(Step(_str(raw, "title", where), server, _str(raw, "tool", where), dict(args), max_chars))
        briefs[kind] = steps
    return servers, briefs
