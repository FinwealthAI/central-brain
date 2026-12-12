"""Bí danh → tên hiển thị cho bản tin (chiều ngược của comm-radar/central-brain alias-guard).

Dữ liệu MCP đã ẩn danh (KH-A, Boss…); bản tin chỉ gửi cho CHỦ qua Telegram nên đổi lại tên cho dễ đọc.
Bảng: biến CENTRAL_BRAIN_ALIASES (systemd đặt), chạy tay thì BRAIN_ALIASES_FILE trong .env — dùng chung
comm-radar/config/aliases.yaml.
Không đọc được bảng → giữ nguyên bí danh (an toàn: không chặn bản tin).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

_W = r"[^\W]"  # chữ/số Unicode (gồm chữ có dấu)


def load_display_map(path: Path | None) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict[str, str] = {}
    for raw in data.get("entries") or []:
        if not isinstance(raw, dict):
            continue
        alias = str(raw.get("alias") or "").strip()
        names = [str(n).strip() for n in raw.get("names") or [] if str(n).strip()]
        display = str(raw.get("display") or "").strip() or (names[0] if names else alias)
        if alias and display != alias:
            out[alias] = display
    return out


def to_names(text: str, mapping: dict[str, str]) -> str:
    """Đúng hoa/thường, nguyên từ: "KH-A" → "Anh Hùng"; không đụng "boss" viết thường trong câu."""
    if not mapping or not text:
        return text
    pattern = re.compile(rf"(?<!{_W})(" + "|".join(re.escape(a) for a in sorted(mapping, key=len, reverse=True))
                         + rf")(?!{_W})")
    return pattern.sub(lambda m: mapping[m.group(1)], text)
