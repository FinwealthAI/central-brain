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
    timezone: str
    aliases_file: Path | None = None  # bản chép bảng bí danh của central-brain (lấy từ comm-radar qua API)
    aliases_url: str = "http://127.0.0.1:8710/internal/aliases"
    comm_radar_names_token: str = ""  # = NAMES_TOKEN bên comm-radar (alias-names + aliases)
    gateway_url: str = "ws://127.0.0.1:18789"
    gateway_token: str = ""
    briefing_session_key: str = "agent:main:main"
    taint_log: Path | None = None  # nhật ký của alias-guard: ghi bộ nhớ sau khi đọc dữ liệu người khác
    # dịch vụ phone (brain-briefing phone-serve): iPhone đẩy lịch/lời nhắc/sức khoẻ lên + đọc Google Calendar
    phone_db: Path | None = None
    phone_listen: str = "127.0.0.1:8720"
    phone_ingest_token: str = ""  # Phím tắt iPhone gửi (POST /ingest)
    phone_mcp_token: str = ""  # gateway đọc (/mcp)
    remind_token: str = ""  # comm-radar gửi việc vừa nhận (POST /remind) → lời nhắc iPhone; trống = tắt
    # báo comm-radar đã nhận việc tự nhận (POST /internal/handoff/{id}); token = HANDOFF_TOKEN bên comm-radar; trống = tắt
    handoff_url: str = "http://127.0.0.1:8710/internal/handoff"
    handoff_token: str = ""
    # báo comm-radar đã xếp hỏi chủ về một mục dữ liệu cần lưu (POST /internal/store-items/{id}); token = STORE_TOKEN
    # bên comm-radar; trống = tắt
    store_url: str = "http://127.0.0.1:8710/internal/store-items"
    store_token: str = ""
    google_ics_urls: tuple[str, ...] = ()  # "địa chỉ bí mật ở định dạng iCal" của Google Calendar
    notify_dir: Path = DEFAULT_DIR / "data" / "notify"  # mốc đã báo iPhone (cron-notify)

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
            timezone=env.get("BRIEFING_TZ", "").strip() or "Asia/Ho_Chi_Minh",
            # systemd đặt CENTRAL_BRAIN_ALIASES (từ BRAIN_ALIASES_FILE trong .env); chạy tay chỉ có .env → đọc thẳng
            # BRAIN_ALIASES_FILE, để mọi đường chạy dùng cùng một bảng. Mặc định: bản chép riêng trong data/ (aliases-sync
            # lấy từ comm-radar qua API) — không trỏ vào file của comm-radar.
            aliases_file=path("CENTRAL_BRAIN_ALIASES", path("BRAIN_ALIASES_FILE", data / "aliases" / "aliases.yaml")),
            aliases_url=env.get("COMM_RADAR_ALIASES_URL", "").strip() or "http://127.0.0.1:8710/internal/aliases",
            comm_radar_names_token=env.get("COMM_RADAR_NAMES_TOKEN", "").strip(),
            gateway_url=env.get("OPENCLAW_GATEWAY_URL", "").strip() or "ws://127.0.0.1:18789",
            gateway_token=env.get("OPENCLAW_GATEWAY_TOKEN", "").strip(),
            briefing_session_key=env.get("BRIEFING_SESSION_KEY", "").strip() or "agent:main:main",
            taint_log=path("CENTRAL_BRAIN_TAINT_LOG", data / "state" / "alias-guard" / "tainted-writes.jsonl"),
            phone_db=path("PHONE_DB", data / "phone" / "phone.sqlite"),
            phone_listen=env.get("PHONE_LISTEN", "").strip() or "127.0.0.1:8720",
            phone_ingest_token=env.get("PHONE_INGEST_TOKEN", "").strip(),
            phone_mcp_token=env.get("PHONE_MCP_TOKEN", "").strip(),
            remind_token=env.get("COMM_RADAR_REMIND_TOKEN", "").strip(),
            handoff_url=env.get("COMM_RADAR_HANDOFF_URL", "").strip() or "http://127.0.0.1:8710/internal/handoff",
            handoff_token=env.get("COMM_RADAR_HANDOFF_TOKEN", "").strip(),
            store_url=env.get("COMM_RADAR_STORE_URL", "").strip() or "http://127.0.0.1:8710/internal/store-items",
            store_token=env.get("COMM_RADAR_STORE_TOKEN", "").strip(),
            notify_dir=path("CENTRAL_BRAIN_NOTIFY_DIR", data / "notify"),
            google_ics_urls=tuple(u for u in re.split(r"[\s,]+", env.get("GOOGLE_CALENDAR_ICS_URLS", "")) if u),
        )
