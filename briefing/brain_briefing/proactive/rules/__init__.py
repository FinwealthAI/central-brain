"""Danh mục loại nhắc chủ động, xếp theo dự án con. Thêm dự án con mới = thêm một module ở đây với `RULES = [...]`
rồi nối vào ALL bên dưới (xem hướng dẫn trong proactive/__init__.py)."""

from __future__ import annotations

from . import msup, personal, thp

ALL = [*personal.RULES, *thp.RULES, *msup.RULES]

kinds = [r.kind for r in ALL]
if len(set(kinds)) != len(kinds):  # khoá mốc / Item.kind phải duy nhất
    raise RuntimeError(f"loại nhắc trùng tên: {kinds}")
