"""Đọc sources.toml: các server MCP (URL/token từ biến môi trường) và danh sách bước cố định của từng loại bản tin."""

from __future__ import annotations

import os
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


def load(path: Path, env: Mapping[str, str] | None = None) -> tuple[dict[str, Server], dict[str, list[Step]]]:
    env = os.environ if env is None else env
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise SourceError(f"không đọc được {path}: {exc}") from exc

    servers: dict[str, Server] = {}
    for name, raw in (data.get("servers") or {}).items():
        if not isinstance(raw, dict):
            raise SourceError(f"servers.{name} phải là bảng")
        url = raw.get("url") or env.get(raw.get("url_env") or "", "")
        token = env.get(raw.get("token_env") or "", "")
        if raw.get("enabled", True) is False:
            url = ""
        servers[name] = Server(name, str(url).strip(), str(token).strip())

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
            args = raw.get("args") or {}
            if not isinstance(args, dict):
                raise SourceError(f"{where}: args phải là bảng")
            max_chars = raw.get("max_chars", DEFAULT_MAX_CHARS)
            if not isinstance(max_chars, int) or not 200 <= max_chars <= 50_000:
                raise SourceError(f"{where}: max_chars phải là số 200–50000")
            steps.append(Step(_str(raw, "title", where), server, _str(raw, "tool", where), dict(args), max_chars))
        briefs[kind] = steps
    return servers, briefs
