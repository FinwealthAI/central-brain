"""Nhịp trả lời tin: người hoặc chat chủ chọn theo dõi bên comm-radar (web › Nhắc tin chưa trả lời) nhắn chờ chủ trả lời
quá số phút đặt bên đó (`alert_minutes`, mặc định 10). comm-radar chưa chọn ai thì không có gì để nhắc."""

from __future__ import annotations

from datetime import datetime, timedelta

from ... import sources
from ..core import Item, _dt
from ..engine import Ctx, Rule

BIG = 50_000
UNANSWERED_AFTER = timedelta(minutes=10)  # comm-radar bản cũ không gửi alert_minutes
UNANSWERED_KEEP = timedelta(hours=3)  # tin chờ quá lâu (vd giữ qua giờ yên lặng) thì thôi nhắc
CONTACT_HOURS = 12

CONTACTS = sources.Step("contacts", "comm-radar", "get_contact_activity", {"hours": CONTACT_HOURS}, BIG)


def _after(*sources_: dict) -> timedelta:
    for src in sources_:
        try:
            minutes = int(src.get("alert_minutes"))
        except (TypeError, ValueError):
            continue
        if minutes > 0:
            return timedelta(minutes=minutes)
    return UNANSWERED_AFTER


# ------------------------------------------------------------------ điều kiện (thuần, có test)

def unanswered_items(result: dict, now: datetime) -> list[Item]:
    """Tin của người / chat theo dõi (comm-radar get_contact_activity) chờ chủ trả lời quá `alert_minutes` phút trong
    cùng chat. Mỗi lượt chờ (tính từ tin chờ đầu tiên) báo một lần; trả lời rồi họ nhắn tiếp thì là lượt mới."""
    out = []
    for c in result.get("contacts") or []:
        if not isinstance(c, dict):
            continue
        for ch in c.get("chats") or []:
            if not isinstance(ch, dict):
                continue
            waiting = [w for w in (ch.get("waiting") or []) if isinstance(w, dict)]
            if not waiting:
                continue
            first = _dt(str(waiting[0].get("time") or "").replace(" ", "T"), now.tzinfo)
            if first is None or now - first < _after(ch, c):
                continue
            minutes = int((now - first).total_seconds() // 60)
            quotes = " / ".join(f"«{' '.join(str(w.get('text') or '').split())[:120]}»" for w in waiting[:3])
            kind = "nhóm " if ch.get("chat_type") == "group" else ""
            who = f"Chat {c.get('name')} có tin" if c.get("kind") == "chat" else f"{c.get('name')} nhắn"
            out.append(Item(
                key=f"unanswered:{c.get('name')}:{ch.get('platform')}:{ch.get('chat')}:{waiting[0].get('time')}",
                kind="unanswered", urgent=True, until=(first + UNANSWERED_KEEP).isoformat(),
                text=f"💬 {who} {minutes} phút chưa trả lời ({ch.get('platform')} · {kind}"
                     f"{ch.get('chat')}, từ {first:%H:%M}" + (f", {len(waiting)} tin" if len(waiting) > 1 else "")
                     + f"): {quotes}"))
    return out


# ------------------------------------------------------------------ loại nhắc

async def _unanswered(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(CONTACTS)
    return None if data is None else unanswered_items(data, ctx.now)


RULES = [
    Rule("unanswered", "comm-radar", "mỗi lượt",
         "người hoặc chat chủ chọn theo dõi bên comm-radar (web › Nhắc tin chưa trả lời) nhắn quá số phút đặt bên đó "
         "(mặc định 10) chưa trả lời — gấp",
         lambda ctx: [CONTACTS], _unanswered, ("comm-radar.get_contact_activity",),
         title="💬 Tin chưa trả lời"),
]

__all__ = ["RULES"]
