"""Việc & lịch cá nhân: comm-radar (việc, tin) + phone (lịch iPhone/Google, lời nhắc)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date, datetime, time, timedelta

from ... import sources
from ..core import OWNER, Item, _dt, _hm, _in, fold
from ..engine import Ctx, Rule

DEADLINE_AHEAD = timedelta(hours=5)
SPECIAL_AHEAD_DAYS = 3
EVENING_WINDOW = (time(21, 0), time(22, 0))
SPECIAL_ACCENTED = ("giỗ", "cưới")
SPECIAL_FOLDED = re.compile(r"\b(sinh nhat|birthday|ky niem|anniversary|thoi noi|day thang|mung tho)\b")
CLAIM_APPROVED = re.compile(r"(duyet|chap thuan|chi tra|thanh toan|approved|da giai quyet|ket qua giai quyet)")
CLAIM_QUERIES = ("bồi thường", "claim")
BIG = 50_000

DEADLINE_STEP = sources.Step("deadline", "comm-radar", "list_tasks",
                             {"status": "active", "due_within_hours": int(DEADLINE_AHEAD.total_seconds() // 3600),
                              "limit": 100}, BIG)
AGENDA_STEP = sources.Step("agenda", "phone", "get_agenda", {"days": 7}, BIG)
CLAIM_STEPS = [sources.Step(f"claim:{q}", "comm-radar", "search_recent_discussions",
                            {"query": q, "days": 3, "limit": 50}, BIG) for q in CLAIM_QUERIES]


# ------------------------------------------------------------------ điều kiện (thuần, có test)

def deadline_items(tasks: list[dict], now: datetime) -> list[Item]:
    """Việc có hạn trong 5 giờ tới (chưa quá hạn). Mỗi (việc, hạn) nhắc đúng một lần; dời hạn thì nhắc lại."""
    out = []
    for t in tasks:
        deadline = _dt(t.get("deadline"), now.tzinfo)
        if deadline is None or t.get("status") == "likely_done" or not now < deadline <= now + DEADLINE_AHEAD:
            continue
        left = deadline - now
        hours, minutes = divmod(int(left.total_seconds()) // 60, 60)
        whom = "việc bạn đã hứa" if t.get("kind") == "self_commitment" else f"{t.get('requester') or 'người khác'} nhờ"
        where = " · ".join(str(x) for x in (t.get("platform"), t.get("chat")) if x)
        out.append(Item(
            key=f"deadline:{t.get('id')}:{t.get('deadline')}", kind="deadline", urgent=True, until=deadline.isoformat(),
            text=f"⏰ Còn {hours} giờ {minutes:02d} phút (hạn {_hm(deadline)}): {t.get('title') or '(không tên)'}"
                 f" — {whom}" + (f" ({where})" if where else ""),
            # cùng mã với lời nhắc comm-radar tạo khi nhận việc (iphone.py): đã có thì dịch vụ phone không tạo thêm
            reminder={"key": f"comm-radar-{t.get('id')}", "title": str(t.get("title") or "(không tên)"),
                      "due": deadline.isoformat(timespec="seconds"), "notes": " · ".join(x for x in (whom, where) if x)}))
    return out


def _event_span(event: dict, tz) -> tuple[datetime, datetime] | None:
    if event.get("all_day"):
        return None
    start = _dt(str(event.get("start") or "").replace(" ", "T"), tz)
    if start is None:
        return None
    end_text = str(event.get("end") or "")
    if re.fullmatch(r"\d{1,2}:\d{2}", end_text):
        h, m = map(int, end_text.split(":"))
        end = start.replace(hour=h, minute=m)
    else:
        end = _dt(end_text.replace(" ", "T"), tz) or start
    return start, max(end, start)


def conflict_items(events: list[dict], now: datetime) -> list[Item]:
    """Hai lịch có giờ (không phải cả ngày) chồng lên nhau và chưa kết thúc."""
    spans = []
    for e in events:
        span = _event_span(e, now.tzinfo)
        if span and span[1] > now and span[1] > span[0]:
            spans.append((span[0], span[1], str(e.get("title") or "(không tên)")))
    spans.sort()
    out = []
    for i, (s1, e1, t1) in enumerate(spans):
        for s2, e2, t2 in spans[i + 1:]:
            if s2 >= e1:
                break
            if fold(t1) == fold(t2):
                continue  # cùng một lịch nằm ở hai nguồn
            key = "conflict:" + hashlib.sha256(f"{s1}|{e1}|{t1}|{s2}|{e2}|{t2}".encode()).hexdigest()[:16]
            out.append(Item(
                key=key, kind="conflict", urgent=True, until=min(e1, e2).isoformat(),
                text=f"⚠️ Trùng lịch {s1:%d/%m}: {s1:%H:%M}–{e1:%H:%M} {t1} ↔ {s2:%H:%M}–{e2:%H:%M} {t2}. "
                     "Đừng nhận thêm lịch vào khung này; nên dời hoặc từ chối một lịch."))
    return out


def special_items(events: list[dict], today: date) -> list[Item]:
    """Sinh nhật / giỗ / kỷ niệm… trong 0–3 ngày tới (lịch đồng bộ trễ vẫn báo một lần)."""
    out = []
    for e in events:
        title = str(e.get("title") or "")
        start = str(e.get("start") or "")[:10]
        try:
            day = date.fromisoformat(start)
        except ValueError:
            continue
        lowered = unicodedata.normalize("NFC", title).casefold()
        special = SPECIAL_FOLDED.search(fold(title)) or any(w in lowered for w in SPECIAL_ACCENTED)
        if not 0 <= (day - today).days <= SPECIAL_AHEAD_DAYS or not special:
            continue
        left = (day - today).days
        when = "hôm nay" if left == 0 else "ngày mai" if left == 1 else f"còn {left} ngày"
        out.append(Item(key=f"special:{day}:{fold(title)}", kind="special", urgent=False,
                        until=datetime.combine(day, time(23, 59)).isoformat(),
                        text=f"🎂 {title} — {day:%d/%m} ({when}). Chuẩn bị quà/lời chúc hoặc sắp xếp thời gian."))
    return out


def claim_items(messages: list[dict]) -> list[Item]:
    """Tin/mail người khác gửi nói đã duyệt / chi trả bồi thường bảo hiểm. Bảo hiểm chỉ ghi ở ví
    (propose_insurance_claim, sources.toml); Health tự nhập từ ví qua MCP, không ghi bảo hiểm."""
    out = []
    for m in messages:
        text = str(m.get("text") or "")
        folded = fold(text)
        if m.get("sender") == OWNER:
            continue  # chính chủ gửi (vd hỏi hãng bảo hiểm) không phải tin duyệt
        if "boi thuong" not in folded and "claim" not in folded:
            continue
        if not CLAIM_APPROVED.search(folded):
            continue
        key = "claim:" + hashlib.sha256(f"{m.get('time')}|{m.get('chat')}|{text[:200]}".encode()).hexdigest()[:16]
        snippet = " ".join(text.split())[:160]
        out.append(Item(
            key=key, kind="claim", urgent=False,
            text=f"🧾 Có tin duyệt bồi thường bảo hiểm ({m.get('time')}, {m.get('platform') or ''} {m.get('chat') or ''}"
                 f"): «{snippet}». Muốn ghi hồ sơ bồi thường vào ví thì mở chat gõ: \"Ghi hồ sơ bồi thường bảo hiểm từ tin "
                 f"{m.get('time')}\" (Health tự nhập lại từ ví)."))
    return out


def leftover_items(tasks: list[dict], reminders: list[dict], now: datetime) -> list[Item]:
    """21:00: việc có hạn tới hết hôm nay (kể cả quá hạn) chưa xong + lời nhắc iPhone tới hạn chưa hoàn thành."""
    end = datetime.combine(now.date(), time(23, 59, 59), tzinfo=now.tzinfo)
    out = []
    for t in tasks:
        deadline = _dt(t.get("deadline"), now.tzinfo)
        if deadline is None or deadline > end or t.get("status") == "likely_done":
            continue
        when = f"quá hạn từ {_hm(deadline)}" if deadline.date() < now.date() else f"hạn {_hm(deadline)}"
        whom = "tự hứa" if t.get("kind") == "self_commitment" else f"{t.get('requester') or 'người khác'} nhờ"
        out.append(Item(key=f"leftover:{now.date()}:task:{t.get('id')}", kind="leftover", urgent=False,
                        text=f"⏳ {t.get('title') or '(không tên)'} — {when} ({whom})"))
    for r in reminders:
        due = _dt(str(r.get("due") or "").replace(" ", "T"), now.tzinfo)
        if due is None or due > end:
            continue
        when = "quá hạn từ " if due.date() < now.date() else ""
        key = hashlib.sha256(f"{r.get('due')}|{r.get('title')}".encode()).hexdigest()[:12]
        out.append(Item(key=f"leftover:{now.date()}:rem:{key}", kind="leftover", urgent=False,
                        text=f"⏳ {r.get('title') or '(không tên)'} — lời nhắc iPhone {when}{_hm(due)}"))
    return out


# ------------------------------------------------------------------ loại nhắc

async def _deadline(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(DEADLINE_STEP)
    return None if data is None else deadline_items(data.get("tasks") or [], ctx.now)


async def _conflict(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(AGENDA_STEP)
    return None if data is None else conflict_items(data.get("calendar") or [], ctx.now)


async def _special(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(AGENDA_STEP)
    return None if data is None else special_items(data.get("calendar") or [], ctx.today)


async def _claim(ctx: Ctx) -> list[Item] | None:
    out: list[Item] = []
    for step in CLAIM_STEPS:
        data = ctx.data(step)
        if data is not None:
            out += claim_items(data.get("messages") or [])
    return out


def _leftover_step(ctx: Ctx) -> sources.Step:
    end = datetime.combine(ctx.today, time(23, 59), tzinfo=ctx.now.tzinfo)
    hours = int((end - ctx.now).total_seconds() // 3600) + 1
    return sources.Step("leftover", "comm-radar", "list_tasks",
                        {"status": "active", "due_within_hours": hours, "limit": 100}, BIG)


def _leftover_needs(ctx: Ctx) -> list[sources.Step]:
    if not _in(ctx.now, EVENING_WINDOW) or ctx.done_today("leftover"):
        return []
    return [_leftover_step(ctx), AGENDA_STEP]


async def _leftover(ctx: Ctx) -> list[Item] | None:
    tasks, agenda = ctx.data(_leftover_step(ctx)), ctx.data(AGENDA_STEP)
    if tasks is None or agenda is None:  # đủ cả hai nguồn mới chốt (thiếu thì lượt sau thử lại)
        return None
    ctx.mark_today("leftover")
    return leftover_items(tasks.get("tasks") or [], agenda.get("reminders") or [], ctx.now)


RULES = [
    Rule("deadline", "comm-radar", "mỗi lượt", "việc (tự hứa / người khác nhờ) có hạn trong 5 giờ tới — gấp",
         lambda ctx: [DEADLINE_STEP], _deadline, ("comm-radar.list_tasks",), title="⏰ Việc sắp tới hạn",
         route="reminder"),
    Rule("conflict", "phone", "mỗi lượt", "hai lịch hẹn có giờ trùng nhau (iPhone + Google) — gấp",
         lambda ctx: [AGENDA_STEP], _conflict, ("phone.get_agenda",), title="⚠️ Trùng lịch"),
    Rule("special", "phone", "mỗi lượt", "sinh nhật / giỗ / kỷ niệm trong lịch, trước 3 ngày — tin tối",
         lambda ctx: [AGENDA_STEP], _special, ("phone.get_agenda",), title="🎂 Ngày đặc biệt"),
    Rule("claim", "comm-radar", "mỗi lượt", "tin/mail duyệt bồi thường bảo hiểm → gợi ý ghi hồ sơ bồi thường ở ví — tin tối",
         lambda ctx: list(CLAIM_STEPS), _claim, ("comm-radar.search_recent_discussions",),
         title="🧾 Bồi thường bảo hiểm"),
    Rule("leftover", "comm-radar", "21:00–22:00, một lần",
         "việc tồn hôm nay (comm-radar) + lời nhắc iPhone tới hạn chưa xong — tin tối",
         _leftover_needs, _leftover, ("comm-radar.list_tasks", "phone.get_agenda"), title="⏳ Việc tồn hôm nay"),
]
