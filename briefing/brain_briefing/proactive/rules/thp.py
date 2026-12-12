"""THP (thp_mcp chỉ đọc, đọc bản dữ liệu Trợ lý danh mục + canh giá) — một số loại hỏi thêm comm-radar."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

from ... import sources
from ..core import Item, _dt, _iso_day, _in, first_trading_day_of_month, fold, trading_day
from ..engine import Ctx, Rule

BIG = 50_000
THP_WINDOW = (time(15, 0), time(16, 0))
NOON_WINDOW = (time(12, 0), time(13, 0))
PRICE_WATCH_WINDOW = (time(9, 0), time(15, 0))
MONTHLY_FEES_WINDOW = (time(8, 30), time(16, 0))
DAILY_REPORT_WINDOW = (time(16, 0), time(21, 0))
CASH_ACTION_WORDS = ("rut", "chung tu", "phieu", "co tuc")
DEFAULT_CASH_CHATS = ""  # chat xử lý chứng từ: cấu hình riêng PROACTIVE_CASH_CHATS (.env); trống = tắt nhắc 12:00
RECEIVE_DAYS = 3          # sự kiện có ngày hiệu lực trong 3 ngày gần nhất
RECEIVE_EX_SLACK = 7      # GDKHQ (ngày ghi dòng CP trong DB THP) trước ĐKCC 1 ngày làm việc; cho dư lễ / cuối tuần
RECEIVE_EVERY = timedelta(hours=1)  # có sự kiện thì hỏi THP tối đa mỗi giờ một lần

THP_WEEK = sources.Step("thp", "thp", "get_portfolio_assistant", {"days": 7}, BIG)
# bản dữ liệu Trợ lý ngắn: tiền về hôm nay, lô chờ ngày về, lịch nghỉ GD, ngày chạy báo cáo, phí tháng (dùng chung)
THP_DAY = sources.Step("thp_day", "thp", "get_portfolio_assistant", {"days": 1}, BIG)
PRICE_WATCH = sources.Step("price_watch", "thp", "get_price_watch", {}, BIG)
RECEIVE_EVENTS = sources.Step("receive", "comm-radar", "list_broker_events",
                              {"kind": "share_allocation", "days": RECEIVE_DAYS}, BIG)


# ------------------------------------------------------------------ điều kiện (thuần, có test)

def thp_items(result: dict, today: date) -> list[Item]:
    """15:00: tiền/CP cổ tức về hôm nay + đã về mà DB THP chưa ghi — trước khi chạy báo cáo ngày."""
    cash = result.get("cash_in") or {}
    lines = []
    for c in cash.get("today") or []:
        what = "Tiền cổ tức" if c.get("kind") == "cash" else (c.get("label") or "CP cổ tức")
        mark = " — DB chưa ghi/lệch" if c.get("recorded") is False else " — DB đã ghi" if c.get("recorded") else ""
        lines.append(f"• {what} {c.get('code')} về hôm nay: {c.get('accounts')} TK · nhận ≈ {c.get('receive')}{mark}")
    for c in cash.get("unrecorded") or []:
        if c in (cash.get("today") or []):
            continue
        lines.append(f"• {c.get('code')} đã về {str(c.get('pay'))[8:10]}/{str(c.get('pay'))[5:7]} nhưng DB chưa ghi/lệch"
                     + (f": {c.get('record_issue')}" if c.get("record_issue") else ""))
    if not lines:
        return []
    note = f" (dữ liệu THP ngày {result.get('data_date')})" if result.get("stale") else ""
    return [Item(key=f"thp:{today}", kind="thp", urgent=True, until=datetime.combine(today, time(23, 59)).isoformat(),
                 text="💰 THP — kiểm tra trước khi chạy báo cáo" + note + ":\n" + "\n".join(lines))]


def cash_today(result: dict, today: date) -> list[dict]:
    """Khoản tiền cổ tức về hôm nay. THP cũ (chưa có cash_in) thì đọc sự kiện "Tiền cổ tức XXX về" trong events."""
    cash = result.get("cash_in")
    if isinstance(cash, dict):
        return [c for c in cash.get("today") or [] if c.get("kind") == "cash" and c.get("code")]
    out = []
    for e in result.get("events") or []:
        m = re.match(r"Tiền cổ tức (\S+) về", str(e.get("title") or ""))
        if m and str(e.get("date")) == today.isoformat():
            out.append({"code": m.group(1), "kind": "cash", "detail": e.get("detail")})
    return out


def parse_cash_chats(raw: str) -> list[tuple[str, str]]:
    """"zalo:Lan,viber:Nhóm chứng từ" → [("zalo", "Lan"), ("viber", "Nhóm chứng từ")]; thiếu nền tảng = mọi nền tảng."""
    out = []
    for part in raw.split(","):
        platform, _, name = part.strip().rpartition(":")
        if name.strip():
            out.append((platform.strip().lower(), name.strip()))
    return out


def handled_codes(messages: list[dict], codes: list[str], platform: str, today: date) -> tuple[set[str], bool]:
    """(mã đã được nhắc tên, có tin xử lý chung chung) trong tin HÔM NAY ở chat xử lý chứng từ."""
    named, generic = set(), False
    for m in messages:
        if platform and m.get("platform") != platform:
            continue
        if not str(m.get("time") or "").startswith(today.isoformat()):
            continue
        text = str(m.get("text") or "")
        upper, folded = text.upper(), fold(text)
        hits = {c for c in codes if re.search(rf"(?<![A-Z0-9]){re.escape(c.upper())}(?![A-Z0-9])", upper)}
        named |= hits
        if not hits and any(w in folded for w in CASH_ACTION_WORDS):
            generic = True
    return named, generic


def cash_noon_items(cash: list[dict], named: set[str], generic: bool, chats: list[tuple[str, str]],
                    today: date) -> list[Item]:
    """12:00: khoản về hôm nay chưa thấy động thái. Có tin xử lý chung (không nêu mã) khi chỉ có MỘT khoản → coi là đã
    xử lý; nhiều khoản thì chỉ tin có nêu mã mới tính."""
    pending = [c for c in cash if c["code"] not in named and not (generic and len(cash) == 1)]
    if not pending:
        return []
    where = " / ".join(f"{name} ({p.capitalize()})" if p else name for p, name in chats)
    lines = [f"• {c['code']}" + (f": {c['accounts']} TK · nhận ≈ {c['receive']}" if c.get("receive") else "")
             for c in pending]
    return [Item(key=f"cash_noon:{today}", kind="cash_noon", urgent=True,
                 until=datetime.combine(today, time(17, 0)).isoformat(),
                 text="💸 Tiền cổ tức về hôm nay nhưng chưa thấy nhắn soạn chứng từ rút"
                      + (f" ({where})" if where else "") + ":\n" + "\n".join(lines))]


def receive_items(events: list[dict], pending: list[dict]) -> list[Item]:
    """Lô CP THP chờ ngày về (receive_pending) khớp sự kiện share_allocation của comm-radar: cùng mã, ngày về ≥ GDKHQ
    và ĐKCC trong [GDKHQ, GDKHQ + 7 ngày]. Sự kiện không có ĐKCC chỉ khớp khi mã đó có MỘT lô đang chờ.
    Một tin cho mỗi ngày về; tin ghi sẵn câu lệnh để chủ gõ (agent gọi MCP ghi THP, có thẻ duyệt)."""
    by_day: dict[date, list[str]] = {}
    keys: dict[date, list[str]] = {}
    asks: dict[date, list[str]] = {}
    for p in pending:
        sym = str(p.get("symbol") or "").upper()
        ex = _iso_day(p.get("ex_date"))
        if not sym or ex is None:
            continue
        lots = sum(str(q.get("symbol") or "").upper() == sym for q in pending)
        cands = []
        for e in events:
            day, record = _iso_day(e.get("effective_date")), _iso_day(e.get("record_date"))
            if str(e.get("symbol") or "").upper() != sym or day is None or day < ex:
                continue
            if record is not None and not ex <= record <= ex + timedelta(days=RECEIVE_EX_SLACK):
                continue
            if record is None and lots != 1:
                continue
            cands.append((day, record, e))
        if not cands:
            continue
        day, record, e = min(cands, key=lambda c: c[0])  # lần phân bổ sớm nhất sau GDKHQ
        accounts = p.get("accounts") or []
        kind = "CP quyền mua" if p.get("rights") else "CP cổ tức/thưởng"
        try:
            qty = f"{int(p.get('qty') or 0):,}".replace(",", ".")
        except (TypeError, ValueError):
            qty = str(p.get("qty"))
        detail = " ".join(str(e.get("detail") or "").split())[:90]
        by_day.setdefault(day, []).append(
            f"• {sym} — {kind}, GDKHQ {ex:%d/%m/%Y}: {qty} CP · {len(accounts)} TK"
            + (f" ({', '.join(map(str, accounts))})" if accounts else "")
            + (f" — ĐKCC {record:%d/%m}" if record else "") + (f": {detail}" if detail else ""))
        keys.setdefault(day, []).append(f"{sym}:{ex}")
        asks.setdefault(day, []).append(f"{sym} GDKHQ {ex:%d/%m/%Y}")
    return [Item(key=f"receive:{day}:" + ",".join(sorted(keys[day])), kind="receive", urgent=True,
                 until=datetime.combine(day + timedelta(days=7), time(23, 59)).isoformat(),
                 text=f"📦 CTCK báo đã phân bổ CP về TK ngày {day:%d/%m/%Y} (comm-radar đọc từ thư). Lô THP đang chờ "
                      f"ngày về:\n" + "\n".join(lines) + "\nĐúng thì nhắn: \"Ghi ngày về THP "
                      + "; ".join(asks[day]) + f" = {day:%d/%m/%Y}\" (có thẻ duyệt trước khi ghi).")
            for day, lines in sorted(by_day.items())]


def price_watch_items(result: dict, today: date) -> list[Item]:
    """Lệnh MUA đã đạt / sắp chạm giá chỉ đạo trong lượt canh giá HÔM NAY (bỏ lượt bấm tay trên dashboard: chủ đang
    xem rồi). Khoá theo (ngày, kế hoạch, mã, TK, giá chỉ đạo, đạt/sắp chạm): mỗi trạng thái báo một lần trong ngày."""
    if str(result.get("data_date") or "") != today.isoformat() or result.get("stale"):
        return []
    if str(result.get("trigger") or "") == "manual":
        return []
    trigger = str(result.get("trigger") or "")
    when = trigger.split(":", 1)[1] if trigger.startswith("auto:") else (str(result.get("updated_at") or "")[11:16]
                                                                         or "?")
    label = result.get("as_of_label") or ""
    out = []
    for o in result.get("near_orders") or []:
        if not isinstance(o, dict) or fold(str(o.get("side") or "")) not in ("mua", "buy"):
            continue
        if o.get("completed") or not (o.get("met") or o.get("near")):
            continue
        met = bool(o.get("met"))
        acc = str(o.get("account") or "")
        key = "pw:" + ":".join(str(x) for x in (today, o.get("portfolio"), o.get("symbol"), acc, o.get("guide"),
                                                 "met" if met else "near"))
        out.append(Item(
            key=key, kind="price_watch", urgent=True, until=datetime.combine(today, time(23, 59)).isoformat(),
            text=f"📈 {o.get('portfolio') or ''} · MUA {o.get('symbol')} {'ĐẠT giá' if met else 'sắp chạm giá'}: "
                 f"{o.get('price')} (chỉ đạo {o.get('guide')}"
                 + (f", {o.get('gap_label')}" if o.get("gap_label") and not met else "") + ")"
                 + (f" · {o.get('size')}" if o.get("size") else "") + (f" · {acc}" if acc else "")
                 + f" — canh giá {when}" + (f" ({label})" if label else "")
                 + (f" ⚠ {o.get('buy_limit_warn')}" if o.get("buy_limit_warn") else "")))
    return out


def _made_at(result: dict, tz) -> str:
    """Giờ tạo bản dữ liệu THP theo giờ địa phương (THP có thể ghi giờ UTC)."""
    made = _dt(result.get("generated_at"), tz)
    return f"{made:%H:%M %d/%m}" if made else str(result.get("data_date") or "?")


def monthly_fees_items(result: dict, today: date, tz=None) -> list[Item]:
    """Ngày giao dịch đầu tiên của tháng: tháng trước (hoặc cũ hơn, trong 3 tháng) chưa nhập đủ lãi margin / phí lưu ký
    THP (monthly_fees của THP, cùng quy tắc mục Việc cần làm trên dashboard). Mỗi tháng báo một lần."""
    if not first_trading_day_of_month(today, result):
        return []
    rows = [m for m in result.get("monthly_fees") or [] if isinstance(m, dict) and m.get("month")]
    rows = [m for m in rows if str(m["month"]) < f"{today:%Y-%m}"]
    if not rows:
        return []
    lines = [f"• Tháng {m.get('month_label') or m['month']}: " + "; ".join(str(p) for p in m.get("problems") or ["chưa đủ"])
             for m in rows]
    return [Item(key="monthly_fees:" + ",".join(sorted(str(m["month"]) for m in rows)), kind="monthly_fees",
                 urgent=True, until=datetime.combine(today, time(23, 59)).isoformat(),
                 text=f"🧾 THP đầu tháng — chưa nhập đủ lãi margin / phí lưu ký (theo dữ liệu Trợ lý {_made_at(result, tz)}):\n"
                      + "\n".join(lines)
                      + "\nNhập ở dashboard THP › Trợ lý › Lãi margin & phí lưu ký, hoặc nhắn số liệu cho tôi ghi "
                        "(có thẻ duyệt).")]


def daily_report_items(result: dict, today: date) -> list[Item]:
    """16:00 ngày giao dịch: bản dữ liệu Trợ lý mới nhất chưa thấy báo cáo THP hôm nay (daily_report.date). Bản dữ
    liệu không có trường này (THP cũ) thì không báo."""
    report = result.get("daily_report")
    if not isinstance(report, dict) or not trading_day(today, result):
        return []
    last = _iso_day(report.get("date"))
    if last == today:
        return []
    when = f"lần gần nhất {last:%d/%m}" if last else "chưa thấy lần nào"
    return [Item(key=f"daily_report:{today}", kind="daily_report", urgent=True,
                 until=datetime.combine(today, time(23, 59)).isoformat(),
                 text=f"📊 16:00 chưa chạy báo cáo THP hôm nay ({when}). Chạy trên dashboard THP › Chạy báo cáo THP, "
                      "hoặc gửi file khớp lệnh vào chat rồi nhắn \"Chạy báo cáo THP\" (có thẻ duyệt).")]


# ------------------------------------------------------------------ loại nhắc

def _weekday_window(ctx: Ctx, kind: str, window: tuple[time, time], step: sources.Step) -> list[sources.Step]:
    return [step] if ctx.weekday and _in(ctx.now, window) and not ctx.done_today(kind) else []


async def _thp(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(THP_WEEK)
    if data is None:
        return None
    ctx.mark_today("thp")  # đọc được thì không hỏi lại trong ngày (kể cả khi không có gì)
    return thp_items(data, ctx.today)


def cash_chats(ctx: Ctx) -> list[tuple[str, str]]:
    raw = ctx.options.get("cash_chats")
    return parse_cash_chats(DEFAULT_CASH_CHATS if raw is None else raw)


def _cash_noon_needs(ctx: Ctx) -> list[sources.Step]:
    """Chưa đặt chat xử lý chứng từ (PROACTIVE_CASH_CHATS) thì loại nhắc này tắt, không đọc THP."""
    return _weekday_window(ctx, "cash_noon", NOON_WINDOW, THP_DAY) if cash_chats(ctx) else []


async def _cash_noon(ctx: Ctx) -> list[Item] | None:
    """Vòng 2 lúc 12:00: dò tin hôm nay trong chat xử lý chứng từ. None = không dò được (lượt sau thử lại)."""
    data = ctx.data(THP_DAY)
    if data is None:
        return None
    chats = cash_chats(ctx)
    if not chats:
        return []
    cash = cash_today(data, ctx.today)
    if not cash:
        ctx.mark_today("cash_noon")
        return []
    codes = [c["code"] for c in cash]
    plan = [sources.Step(f"{platform}|{name}", "comm-radar", "search_recent_discussions",
                         {"query": q, "chat_name": name, "days": 1, "limit": 50}, BIG)
            for platform, name in chats for q in (*codes, "rút", "chứng từ", "phiếu", "cổ tức")]
    named, generic = set(), False
    for step, found in zip(plan, await ctx.fetch(plan)):
        if found is None:
            return None
        platform = step.title.split("|", 1)[0]
        n, g = handled_codes(found.get("messages") or [], codes, platform, ctx.today)
        named |= n
        generic = generic or g
    ctx.mark_today("cash_noon")
    return cash_noon_items(cash, named, generic, chats, ctx.today)


async def _receive(ctx: Ctx) -> list[Item] | None:
    """Vòng 2 khi comm-radar có sự kiện phân bổ CP: hỏi THP lô chờ ngày về (tối đa mỗi giờ một lần)."""
    data = ctx.data(RECEIVE_EVENTS)
    events = [e for e in (data or {}).get("events") or [] if isinstance(e, dict)]
    if not events:
        return [] if data is not None else None
    last = _dt(ctx.mark("receive"), ctx.now.tzinfo)
    if last is not None and ctx.now - last < RECEIVE_EVERY:
        return []
    [thp] = await ctx.fetch([THP_DAY])
    if thp is None:
        return None
    ctx.set_mark("receive", ctx.now.isoformat())
    pending = [p for p in thp.get("receive_pending") or [] if isinstance(p, dict) and p.get("symbol")]
    return receive_items(events, pending) if pending else []


async def _price_watch(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(PRICE_WATCH)
    return None if data is None else price_watch_items(data, ctx.today)


async def _monthly_fees(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(THP_DAY)
    if data is None:
        return None
    ctx.mark_today("monthly_fees")
    return monthly_fees_items(data, ctx.today, ctx.now.tzinfo)


async def _daily_report(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(THP_DAY)
    if data is None:
        return None
    ctx.mark_today("daily_report")
    return daily_report_items(data, ctx.today)


def _price_watch_needs(ctx: Ctx) -> list[sources.Step]:
    return [PRICE_WATCH] if ctx.weekday and _in(ctx.now, PRICE_WATCH_WINDOW) else []


RULES = [
    Rule("thp", "thp", "T2–T6 15:00–16:00, một lần",
         "tiền / CP cổ tức về hôm nay, đã về mà DB THP chưa ghi — gấp",
         lambda ctx: _weekday_window(ctx, "thp", THP_WINDOW, THP_WEEK), _thp, ("thp.get_portfolio_assistant",),
         title="💰 THP: cổ tức về hôm nay"),
    Rule("cash_noon", "thp", "T2–T6 12:00–13:00, một lần",
         "tiền cổ tức về hôm nay mà chưa thấy nhắn soạn chứng từ rút (comm-radar: các chat đặt trong "
         "PROACTIVE_CASH_CHATS; để trống thì tắt) — gấp",
         _cash_noon_needs, _cash_noon,
         ("thp.get_portfolio_assistant", "comm-radar.search_recent_discussions"), title="💸 THP: rút tiền cổ tức"),
    Rule("receive", "comm-radar", "mỗi lượt (hỏi THP tối đa mỗi giờ)",
         "CTCK báo đã phân bổ CP về TK khớp lô THP chờ ngày về → hỏi ghi date_receive — gấp",
         lambda ctx: [RECEIVE_EVENTS], _receive, ("comm-radar.list_broker_events", "thp.get_portfolio_assistant"),
         title="📦 THP: CP phân bổ về TK"),
    Rule("price_watch", "thp", "T2–T6 09:00–15:00, mỗi lượt",
         "lệnh MUA kế hoạch THP / nhà đầu tư riêng đạt hoặc sắp chạm giá chỉ đạo (lượt canh giá tự động) — gấp",
         _price_watch_needs, _price_watch, ("thp.get_price_watch",), title="📈 Canh giá: lệnh MUA"),
    Rule("monthly_fees", "thp", "ngày GD đầu tiên của tháng, từ 08:30 (một lần)",
         "tháng trước chưa nhập đủ lãi margin / phí lưu ký THP — gấp",
         lambda ctx: _weekday_window(ctx, "monthly_fees", MONTHLY_FEES_WINDOW, THP_DAY), _monthly_fees,
         ("thp.get_portfolio_assistant",), title="🧾 THP: phí tháng chưa nhập"),
    Rule("daily_report", "thp", "ngày GD, 16:00 (một lần)",
         "16:00 mà chưa chạy báo cáo THP hôm nay — gấp",
         lambda ctx: _weekday_window(ctx, "daily_report", DAILY_REPORT_WINDOW, THP_DAY), _daily_report,
         ("thp.get_portfolio_assistant",), title="📊 THP: chưa chạy báo cáo"),
]

__all__ = ["RULES", "THP_DAY"]
