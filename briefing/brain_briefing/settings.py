"""Cấu hình từ biến môi trường (systemd EnvironmentFile=.env). Chạy tay: `--env-file .env` (đọc, KHÔNG source shell)."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path

# briefing/brain_briefing/settings.py → central-brain/
DEFAULT_DIR = Path(__file__).resolve().parents[2]
ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse_env_file(path: Path) -> tuple[dict[str, str], list[str]]:
    """KEY=VALUE mỗi dòng; bỏ dòng trống/chú thích; bỏ nháy bao ngoài. Khoá lặp: dòng SAU thắng (như systemd
    EnvironmentFile= và deploy/_env.sh). Trả (giá trị, danh sách khoá bị lặp)."""
    parsed: dict[str, str] = {}
    dups: list[str] = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = ENV_LINE.match(line)
        if not m:
            continue
        key, value = m.groups()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key in parsed and key not in dups:
            dups.append(key)
        parsed[key] = value
    return parsed, dups


def load_env_file(path: Path, env: MutableMapping[str, str]) -> None:
    """Nạp .env vào env, ĐÈ biến đã có (như systemd: EnvironmentFile= đè Environment=) — biến lạc trong shell
    (vd token của dự án khác) không thay được giá trị thật trong .env. Biến hệ thống bị cấm trong .env
    (deploy/hardening_check.py) nên đè không phá cấu hình an toàn."""
    env.update(parse_env_file(path)[0])


@dataclass(frozen=True)
class Settings:
    base_dir: Path
    workspace: Path
    workspace_git: Path
    persona_dir: Path
    guard_dir: Path
    sources: Path
    ollama_url: str
    llm_api: str
    model: str
    num_ctx: int
    max_input_chars: int
    bot_token: str
    owner_id: str
    timezone: str
    aliases_file: Path | None = None  # bảng bí danh dùng chung (comm-radar/config/aliases.yaml)
    gateway_url: str = "ws://127.0.0.1:18789"
    gateway_token: str = ""
    briefing_session_key: str = "agent:main:main"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env

        def path(key: str, default: Path) -> Path:
            value = env.get(key, "").strip()
            return Path(value).expanduser() if value else default

        base = path("CENTRAL_BRAIN_DIR", DEFAULT_DIR)
        data = base / "data"
        return cls(
            base_dir=base,
            workspace=path("CENTRAL_BRAIN_WORKSPACE", data / "workspace"),
            workspace_git=path("CENTRAL_BRAIN_WORKSPACE_GIT", data / "workspace.git"),
            persona_dir=path("CENTRAL_BRAIN_PERSONA", base / "persona"),
            guard_dir=path("CENTRAL_BRAIN_GUARD_DIR", data / "guard"),
            sources=path("BRIEFING_SOURCES", base / "briefing" / "sources.toml"),
            ollama_url=env.get("BRIEFING_LLM_URL", "").strip() or env.get("BRIEFING_OLLAMA_URL", "").strip() or "http://127.0.0.1:11434",
            llm_api=(env.get("BRIEFING_LLM_API", "").strip() or "ollama").lower(),
            model=env.get("BRIEFING_MODEL", "").strip() or "qwen3:14b",
            num_ctx=_int(env.get("BRIEFING_NUM_CTX"), 16384, 4096, 131072),
            max_input_chars=_int(env.get("BRIEFING_MAX_INPUT_CHARS"), 24000, 2000, 200000),
            bot_token=env.get("BRAIN_BOT_TOKEN", "").strip(),
            owner_id=env.get("OWNER_TELEGRAM_ID", "").strip(),
            timezone=env.get("BRIEFING_TZ", "").strip() or "Asia/Ho_Chi_Minh",
            aliases_file=path("CENTRAL_BRAIN_ALIASES", base.parent / "comm-radar" / "config" / "aliases.yaml"),
            gateway_url=env.get("OPENCLAW_GATEWAY_URL", "").strip() or "ws://127.0.0.1:18789",
            gateway_token=env.get("OPENCLAW_GATEWAY_TOKEN", "").strip(),
            briefing_session_key=env.get("BRIEFING_SESSION_KEY", "").strip() or "agent:main:main",
        )


def _int(raw: str | None, default: int, low: int, high: int) -> int:
    try:
        value = int(str(raw).strip()) if raw not in (None, "") else default
    except ValueError:
        return default
    return min(max(value, low), high)
