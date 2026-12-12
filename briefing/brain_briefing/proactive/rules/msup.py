"""Nhà đầu tư riêng (một kế hoạch trong THP): chỉ đạo mua, bản tin sáng, nhịp trả lời tin.
Dữ liệu từ comm-radar (LLM / đếm giờ trên máy); lịch nghỉ giao dịch từ THP.

Tên và mã kế hoạch là cấu hình riêng (.env), không viết trong code — đặt GIỐNG bên comm-radar:
    TRADE_DIRECTIVE_INVESTOR   tên người liên hệ trong comm-radar (get_contact_activity), hiện trong tin nhắc
    TRADE_DIRECTIVE_PORTFOLIO  mã kế hoạch của chỉ đạo (mặc định "msup")
Chỉ đạo mua và tin chưa trả lời tự bật/tắt theo comm-radar: comm-radar chưa khai người chỉ đạo
(msup_directive_senders) / người liên hệ theo dõi thì không có gì để nhắc, nên hai loại này luôn chạy như trước. Riêng
bản tin sáng cần tên: bỏ trống TRADE_DIRECTIVE_INVESTOR thì loại đó tắt (không hỏi comm-radar).
Biến môi trường đọc lúc chạy (không phải lúc nạp module), đổi .env rồi khởi động lại là đủ."""

from __future__ import annotations

import os
from datetime import datetime, time, timedelta

from ... import sources
from ..core import Item, _dt, _in, trading_day
from ..engine import Ctx, Rule
from .thp import THP_DAY

BIG = 50_000
CONTACT = "nhà đầu tư"   # tên hiển thị khi chưa cấu hình (loại nhắc khi đó cũng tắt)
PORTFOLIO = "msup"       # mã kế hoạch mặc định của chỉ đạo


def investor() -> str:
    """Tên người liên hệ trong comm-radar (TRADE_DIRECTIVE_INVESTOR); trống = tính năng tắt."""
    return os.environ.get("TRADE_DIRECTIVE_INVESTOR", "").strip()


def contact_name() -> str:
    return investor() or CONTACT


def portfolio() -> str:
    return os.environ.get("TRADE_DIRECTIVE_PORTFOLIO", "").strip() or PORTFOLIO
DIRECTIVE_HOURS = 24
MORNING_WINDOW = (time(8, 0), time(11, 0))
UNANSWERED_AFTER = timedelta(minutes=10)
UNANSWERED_KEEP = timedelta(hours=3)  # tin chờ quá lâu (vd giữ qua giờ yên lặng) thì thôi nhắc
CONTACT_HOURS = 12

DIRECTIVES = sources.Step("directive", "comm-radar", "list_trade_directives", {"hours": DIRECTIVE_HOURS}, BIG)
CONTACTS = sources.Step("contacts", "comm-radar", "get_contact_activity", {"hours": CONTACT_HOURS}, BIG)


# ------------------------------------------------------------------ điều kiện (thuần, có test)

def directive_items(directives: list[dict], now: datetime) -> list[Item]:
    """Chỉ đạo MUA của nhà đầu tư (comm-radar) → hỏi chủ thêm vào kế hoạch của họ + chạy lại kế hoạch. Mỗi chỉ đạo
    một lần. Không tự ghi: chủ gõ câu lệnh, agent gọi MCP ghi THP, mỗi bước ghi có thẻ duyệt."""
    out, name, plan = [], contact_name(), portfolio()
    for d in directives:
        sym = str(d.get("symbol") or "").upper()
        price = d.get("price")
        if not sym or not price or d.get("id") is None or d.get("portfolio", plan) != plan:
            continue
        sent = _dt(str(d.get("time") or "").replace(" ", "T"), now.tzinfo)
        amount = d.get("plan_amount") or d.get("amount")
        if d.get("action") == "change_price":
            what = f"đổi giá MUA {sym}" + (f" {d.get('old_price')} →" if d.get("old_price") else " thành") + f" {price}"
            ask = (f"Kế hoạch {name}: đổi giá mua {sym}" + (f" từ {d.get('old_price')}" if d.get("old_price") else "")
                   + f" thành {price}, rồi chạy lại kế hoạch {name}")
        else:
            what = f"MUA {sym} giá ≤ {price}" + (f" · {amount}" if amount else " · giá trị chưa rõ")
            ask = (f"Thêm vào kế hoạch {name}: mua {sym} giá {price}" + (f" giá trị {amount}" if amount else "")
                   + f", rồi chạy lại kế hoạch {name}")
        quote = " ".join(str(d.get("quote") or "").split())[:200]
        where = ", ".join(str(x) for x in (d.get("time"), d.get("chat")) if x)
        out.append(Item(
            key=f"directive:{d.get('id')}", kind="directive", urgent=True,
            until=((sent or now) + timedelta(days=1)).isoformat(),
            text=f"📝 {name} chỉ đạo ({where}): «{quote}» → {what}.\nĐồng ý thì nhắn: \"{ask}\" "
                 "(thẻ duyệt từng bước; chạy xong báo luôn lệnh mua nào đã thỏa giá)."))
    return out


def _contact(result: dict, name: str) -> dict | None:
    """Người liên hệ tên `name`. Không thấy tên mà comm-radar chỉ theo dõi đúng một người thì dùng người đó (tên đặt bên
    comm-radar và bên này lệch nhau không làm mất nhắc bản tin sáng)."""
    contacts = [c for c in result.get("contacts") or [] if isinstance(c, dict)]
    for c in contacts:
        if c.get("name") == name:
            return c
    return contacts[0] if len(contacts) == 1 else None


def morning_bulletin_items(result: dict, thp: dict | None, now: datetime, name: str | None = None) -> list[Item]:
    """08:00 ngày giao dịch: hôm nay chủ chưa gửi tin nào vào các chat có nhà đầu tư (bản tin sáng gửi ~07:55)."""
    name = name or contact_name()
    contact = _contact(result, name)
    if contact is None or not contact.get("chats") or not trading_day(now.date(), thp):
        return []
    if contact.get("my_first_today"):
        return []
    where = ", ".join(sorted({f"{ch.get('platform')} · {ch.get('chat')}" for ch in contact["chats"]
                              if isinstance(ch, dict)}))
    return [Item(key=f"morning_bulletin:{name}:{now.date()}", kind="morning_bulletin", urgent=True,
                 until=datetime.combine(now.date(), time(11, 30), tzinfo=now.tzinfo).isoformat(),
                 text=f"📰 {now:%H:%M} chưa thấy gửi bản tin sáng cho {name} — hôm nay chưa có tin nào của bạn"
                      + (f" ({where})" if where else "") + ".")]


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

async def _directive(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(DIRECTIVES)
    if data is None:
        return None
    return directive_items([d for d in data.get("directives") or [] if isinstance(d, dict)], ctx.now)


def _morning_needs(ctx: Ctx) -> list[sources.Step]:
    if not investor() or not ctx.weekday or not _in(ctx.now, MORNING_WINDOW) or ctx.done_today("morning_bulletin"):
        return []
    return [CONTACTS, THP_DAY]


async def _morning(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(CONTACTS)
    if data is None:
        return None
    ctx.mark_today("morning_bulletin")
    return morning_bulletin_items(data, ctx.data(THP_DAY), ctx.now)  # THP lỗi → coi T2–T6 là ngày giao dịch


async def _unanswered(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(CONTACTS)
    return None if data is None else unanswered_items(data, ctx.now)


RULES = [
    Rule("directive", "comm-radar", "mỗi lượt",
         "nhà đầu tư riêng chỉ đạo MUA / đổi giá mua → hỏi thêm vào kế hoạch của họ và chạy lại (thẻ duyệt); "
         "comm-radar chưa khai người chỉ đạo thì không có gì — gấp",
         lambda ctx: [DIRECTIVES], _directive, ("comm-radar.list_trade_directives",),
         title="📝 Nhà đầu tư riêng: chỉ đạo"),
    Rule("morning_bulletin", "comm-radar", "ngày GD, 08:00 (một lần)",
         "chưa gửi bản tin sáng cho nhà đầu tư riêng (hôm nay chưa có tin nào của chủ trong chat có họ); "
         "trống TRADE_DIRECTIVE_INVESTOR thì tắt — gấp",
         _morning_needs, _morning, ("comm-radar.get_contact_activity", "thp.get_portfolio_assistant"),
         title="📰 Nhà đầu tư riêng: bản tin sáng"),
    Rule("unanswered", "comm-radar", "mỗi lượt",
         "người liên hệ theo dõi (khai bên comm-radar) nhắn quá 10 phút chưa trả lời trong cùng chat — gấp",
         lambda ctx: [CONTACTS], _unanswered, ("comm-radar.get_contact_activity",),
         title="💬 Nhà đầu tư riêng: chưa trả lời"),
]

__all__ = ["RULES"]
