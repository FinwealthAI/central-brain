"""Danh mục loại nhắc chủ động, xếp theo dự án con. Thêm dự án con mới = thêm một module ở đây với `RULES = [...]`
rồi nối vào ALL bên dưới (xem hướng dẫn trong proactive/__init__.py)."""

from __future__ import annotations

from . import contacts, handoff, msup, personal, store, thp

ALL = [*personal.RULES, *handoff.RULES, *store.RULES, *contacts.RULES, *thp.RULES, *msup.RULES]

kinds = [r.kind for r in ALL]
if len(set(kinds)) != len(kinds):  # khoá mốc / Item.kind phải duy nhất
    raise RuntimeError(f"loại nhắc trùng tên: {kinds}")
titles = [r.title for r in ALL]
if not all(t.strip() for t in titles) or len(set(titles)) != len(titles):  # mỗi loại nhắc một tiêu đề riêng
    raise RuntimeError(f"loại nhắc thiếu tiêu đề hoặc trùng tiêu đề: {titles}")
