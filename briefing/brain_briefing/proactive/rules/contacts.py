"""Nhịp trả lời tin: người liên hệ theo dõi (khai bên comm-radar, `watched_contacts`) nhắn chờ chủ trả lời quá lâu.
comm-radar chưa khai ai thì không có gì để nhắc."""

from __future__ import annotations

from datetime import datetime, timedelta

from ... import sources
from ..core import Item, _dt
from ..engine import Ctx, Rule

BIG = 50_000
UNANSWERED_AFTER = timedelta(minutes=10)
UNANSWERED_KEEP = timedelta(hours=3)  # tin chờ quá lâu (vd giữ qua giờ yên lặng) thì thôi nhắc
CONTACT_HOURS = 12

CONTACTS = sources.Step("contacts", "comm-radar", "get_contact_activity", {"hours": CONTACT_HOURS}, BIG)


# ------------------------------------------------------------------ điều kiện (thuần, có test)

def unanswered_items(result: dict, now: datetime) -> list[Item]:
    """Tin của người liên hệ (comm-radar get_contact_activity) chờ chủ trả lời ≥ 10 phút trong cùng chat. Mỗi lượt chờ
    (tính từ tin chờ đầu tiên) báo một lần; trả lời rồi họ nhắn tiếp thì là lượt mới."""
    out = []
    for c in result.get("contacts") or []:
        if not isinstance(c, dict):
            continue
        for ch in c.get("chats") or []:
            waiting = [w for w in (ch.get("waiting") or []) if isinstance(w, dict)]
            if not waiting:
                continue
            first = _dt(str(waiting[0].get("time") or "").replace(" ", "T"), now.tzinfo)
            if first is None or now - first < UNANSWERED_AFTER:
                continue
            minutes = int((now - first).total_seconds() // 60)
            quotes = " / ".join(f"«{' '.join(str(w.get('text') or '').split())[:120]}»" for w in waiting[:3])
            kind = "nhóm " if ch.get("chat_type") == "group" else ""
            out.append(Item(
                key=f"unanswered:{c.get('name')}:{ch.get('platform')}:{ch.get('chat')}:{waiting[0].get('time')}",
                kind="unanswered", urgent=True, until=(first + UNANSWERED_KEEP).isoformat(),
                text=f"💬 {c.get('name')} nhắn {minutes} phút chưa trả lời ({ch.get('platform')} · {kind}"
                     f"{ch.get('chat')}, từ {first:%H:%M}" + (f", {len(waiting)} tin" if len(waiting) > 1 else "")
                     + f"): {quotes}"))
    return out


# ------------------------------------------------------------------ loại nhắc

async def _unanswered(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(CONTACTS)
    return None if data is None else unanswered_items(data, ctx.now)


RULES = [
    Rule("unanswered", "comm-radar", "mỗi lượt",
         "người liên hệ theo dõi (khai bên comm-radar) nhắn quá 10 phút chưa trả lời trong cùng chat — gấp",
         lambda ctx: [CONTACTS], _unanswered, ("comm-radar.get_contact_activity",),
         title="💬 Tin chưa trả lời"),
]

__all__ = ["RULES"]
