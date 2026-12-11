"""Nhắc chủ động — code thuần, KHÔNG LLM. Timer chạy mỗi 5 phút, đọc các MCP chỉ đọc rồi đẩy vào App OpenClaw.

Điều kiện do code kiểm tra; chỉ khi có điều kiện thật mới gửi:
  deadline   việc comm-radar có hạn trong 5 giờ tới (cả việc tự hứa lẫn việc người khác nhờ)     gửi ngay
  conflict   hai lịch hẹn trùng giờ (iPhone + Google) — nhắc đừng nhận thêm lịch vào khung đó      gửi ngay
  cash_noon  12:00 ngày thường: tiền cổ tức về hôm nay mà chưa thấy nhắn xử lý (Zalo Linh, Viber
             nhóm THP Team Cu li — PROACTIVE_CASH_CHATS)                                         gửi ngay
  thp        15:00 ngày thường: tiền/CP cổ tức về hôm nay, đã về mà DB THP chưa ghi              gửi ngay
  receive    comm-radar (LLM trên máy đọc thư CTCK) báo CP cổ tức / thưởng / quyền mua đã phân bổ về TK, khớp lô
             THP đang chờ ngày về (receive_pending) → hỏi chủ ghi date_receive (agent gọi MCP ghi THP,
             thẻ duyệt)                                                                             gửi ngay
  leftover   21:00: việc tồn hôm nay (comm-radar có hạn tới hết hôm nay, lời nhắc iPhone tới hạn)  tin tối
  special    sinh nhật / giỗ / kỷ niệm trong lịch, trước 3 ngày                                    tin tối
  claim      tin/mail duyệt bồi thường bảo hiểm → gợi ý ghi vào private-finance                   tin tối
Tin tối (21:00) chỉ gửi khi có ít nhất một mục — không có gì thì im lặng.

Hạn chế làm phiền: giờ yên lặng (mặc định 22:00–07:00) giữ tin gấp tới hết giờ yên lặng rồi gửi một tin gộp; tối đa
N tin gấp mỗi ngày (mặc định 8, mỗi lượt chạy gộp mọi mục thành MỘT tin), quá thì dồn vào tin gộp 21:00.
Mọi tin đi qua gateway.send: chat.inject + thông báo iPhone chung chung (không kèm nội dung).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from . import gateway, mcpcall, sources

DEADLINE_AHEAD = timedelta(hours=5)
SPECIAL_AHEAD_DAYS = 3
BATCH_HOUR = 21
THP_WINDOW = (time(15, 0), time(16, 0))
NOON_WINDOW = (time(12, 0), time(13, 0))
EVENING_WINDOW = (time(21, 0), time(22, 0))
# dấu hiệu đã xử lý tiền về: tin trong chat xử lý chứng từ có mã CP hoặc một trong các từ này (so không dấu)
CASH_ACTION_WORDS = ("rut", "chung tu", "phieu", "co tuc")
DEFAULT_CASH_CHATS = "zalo:Linh,viber:THP Team Cu li"
KEEP_SENT_DAYS = 21
MAX_QUEUE = 60
LABEL = "Nhắc chủ động"
URGENT_TITLE = "🔔 Nhắc chủ động"
BATCH_TITLE = "🌙 Tin tối"

# "giỗ", "cưới" chỉ so có dấu: bỏ dấu thì trùng "9 giờ", "cuối năm"
SPECIAL_ACCENTED = ("giỗ", "cưới")
SPECIAL_FOLDED = re.compile(r"\b(sinh nhat|birthday|ky niem|anniversary|thoi noi|day thang|mung tho)\b")
CLAIM_APPROVED = re.compile(r"(duyet|chap thuan|chi tra|thanh toan|approved|da giai quyet|ket qua giai quyet)")
CLAIM_QUERIES = ("bồi thường", "claim")
OWNER = "TÔI"  # comm-radar ghi người gửi là chủ nhân bằng chữ này (pseudonym.ME)
# Sự kiện "CP đã phân bổ về TK" do comm-radar trích (LLM trên máy, không phụ thuộc người gửi / tiêu đề thư)
RECEIVE_DAYS = 3          # sự kiện có ngày hiệu lực trong 3 ngày gần nhất
RECEIVE_EX_SLACK = 7      # GDKHQ (ngày ghi dòng CP trong DB THP) trước ĐKCC 1 ngày làm việc; cho dư lễ / cuối tuần
RECEIVE_EVERY = timedelta(hours=1)  # có sự kiện thì hỏi THP tối đa mỗi giờ một lần


def log(msg: str) -> None:
    print(f"brain-briefing proactive: {msg}", file=sys.stderr, flush=True)


def fold(text: str) -> str:
    """Bỏ dấu + chữ thường (đ → d) để so từ khoá."""
    text = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(c for c in text if unicodedata.category(c) != "Mn").casefold()


@dataclass
class Item:
    key: str
    kind: str
    text: str
    urgent: bool
    until: str | None = None  # ISO: quá mốc này thì tin không còn ý nghĩa (bỏ khỏi hàng chờ)


@dataclass
class State:
    day: str = ""
    count: int = 0
    sent: dict[str, str] = field(default_factory=dict)  # key → ngày ghi nhận (dọn sau KEEP_SENT_DAYS)
    held: list[dict] = field(default_factory=list)  # tin gấp đến trong giờ yên lặng / gửi lỗi
    batch: list[dict] = field(default_factory=list)  # tin gộp 21:00
    batch_day: str = ""
    thp_day: str = ""
    noon_day: str = ""
    evening_day: str = ""
    receive_at: str = ""  # lần cuối hỏi THP lô CP chờ ngày về (ISO)

    @classmethod
    def load(cls, path: Path) -> State:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError, TypeError) as exc:
            log(f"trạng thái hỏng ({type(exc).__name__}) — làm lại từ đầu")
            return cls()

    def save(self, path: Path) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".proactive.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(asdict(self), fh, ensure_ascii=False)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


@dataclass(frozen=True)
class Policy:
    quiet_start: time = time(22, 0)
    quiet_end: time = time(7, 0)
    daily_max: int = 8

    @classmethod
    def from_env(cls, env: dict[str, str] | os._Environ[str]) -> Policy:
        def hhmm(value: str, default: time) -> time:
            try:
                h, _, m = value.strip().partition(":")
                return time(int(h), int(m or 0))
            except ValueError:
                return default
        quiet = (env.get("PROACTIVE_QUIET_HOURS") or "").split("-")
        try:
            daily_max = max(1, int(env.get("PROACTIVE_DAILY_MAX") or 8))
        except ValueError:
            daily_max = 8
        if len(quiet) == 2:
            return cls(hhmm(quiet[0], cls.quiet_start), hhmm(quiet[1], cls.quiet_end), daily_max)
        return cls(daily_max=daily_max)

    def quiet(self, now: datetime) -> bool:
        t = now.time()
        if self.quiet_start <= self.quiet_end:
            return self.quiet_start <= t < self.quiet_end
        return t >= self.quiet_start or t < self.quiet_end


# ------------------------------------------------------------------ đọc kết quả MCP

def _dt(text: str | None, tz) -> datetime | None:
    if not text:
        return None
    try:
        value = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return value.replace(tzinfo=tz) if value.tzinfo is None else value.astimezone(tz)


def _hm(value: datetime) -> str:
    return f"{value:%H:%M %d/%m}"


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
                 f" — {whom}" + (f" ({where})" if where else "")))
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
    """Tin/mail người khác gửi nói đã duyệt / chi trả bồi thường bảo hiểm."""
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
                 f"): «{snippet}». Muốn ghi vào private-finance thì mở chat gõ: \"Ghi hồ sơ bồi thường bảo hiểm từ tin "
                 f"{m.get('time')}\"."))
    return out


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
    return [Item(key=f"thp:{today}", kind="thp", urgent=True,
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
    """"zalo:Linh,viber:THP Team Cu li" → [("zalo", "Linh"), ("viber", "THP Team Cu li")]; thiếu nền tảng = mọi nền tảng."""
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


def _iso_day(text: Any) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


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


# ------------------------------------------------------------------ chính sách gửi

def route(state: State, items: list[Item], now: datetime, policy: Policy) -> list[tuple[str, list[dict]]]:
    """Cập nhật state; trả các tin cần gửi NGAY dạng (tiêu đề, mục). Không gửi gì ở đây."""
    today = now.date().isoformat()
    if state.day != today:
        state.day, state.count = today, 0
    cutoff = (now.date() - timedelta(days=KEEP_SENT_DAYS)).isoformat()
    state.sent = {k: v for k, v in state.sent.items() if v >= cutoff}
    fresh = [it for it in items if it.key not in state.sent]
    for it in fresh:
        state.sent[it.key] = today

    def alive(raw: dict) -> bool:
        until = _dt(raw.get("until"), now.tzinfo)
        return until is None or until > now

    state.held = [r for r in state.held if alive(r)]
    state.batch = [r for r in state.batch if alive(r)]
    quiet = policy.quiet(now)
    outgoing: list[tuple[str, list[dict]]] = []
    urgent_now: list[dict] = []
    for it in fresh:
        raw = asdict(it)
        if not it.urgent:
            state.batch.append(raw)
        elif quiet:
            state.held.append(raw)
        else:
            urgent_now.append(raw)
    if not quiet and state.held:
        urgent_now = state.held + urgent_now
        state.held = []
    if urgent_now:
        if state.count < policy.daily_max:
            state.count += 1
            outgoing.append((URGENT_TITLE, urgent_now))
        else:
            state.batch.extend(urgent_now)
    if not quiet and now.hour >= BATCH_HOUR and state.batch:
        outgoing.append((BATCH_TITLE, state.batch))
        state.batch, state.batch_day = [], today
    state.held = state.held[-MAX_QUEUE:]
    state.batch = state.batch[-MAX_QUEUE:]
    return outgoing


def render(title: str, items: list[dict]) -> str:
    if title != BATCH_TITLE:
        return title + "\n" + "\n".join(r["text"] for r in items)
    left = [r["text"] for r in items if r.get("kind") == "leftover"]
    other = [r["text"] for r in items if r.get("kind") != "leftover"]
    parts = [title]
    if left:
        parts.append("Việc tồn hôm nay:\n" + "\n".join(left))
    if other:
        parts.append(("Khác:\n" if left else "") + "\n".join(other))
    return "\n".join(parts)


# ------------------------------------------------------------------ chạy

def _json(outcome: mcpcall.Outcome) -> dict | None:
    if not outcome.ok:
        log(f"{outcome.step.server}.{outcome.step.tool}: {outcome.error}")
        return None
    try:
        data = json.loads(outcome.text)
    except ValueError:
        log(f"{outcome.step.server}.{outcome.step.tool}: kết quả không phải JSON")
        return None
    return data if isinstance(data, dict) else None


def _in(now: datetime, window: tuple[time, time]) -> bool:
    return window[0] <= now.time() < window[1]


def steps(now: datetime, state: State) -> list[sources.Step]:
    big = 50_000
    today = now.date().isoformat()
    out = [
        sources.Step("deadline", "comm-radar", "list_tasks",
                     {"status": "active", "due_within_hours": int(DEADLINE_AHEAD.total_seconds() // 3600), "limit": 100},
                     big),
        sources.Step("agenda", "phone", "get_agenda", {"days": 7}, big),
    ]
    out += [sources.Step(f"claim:{q}", "comm-radar", "search_recent_discussions", {"query": q, "days": 3, "limit": 50},
                         big) for q in CLAIM_QUERIES]
    if now.weekday() < 5 and _in(now, THP_WINDOW) and state.thp_day != today:
        out.append(sources.Step("thp", "thp", "get_portfolio_assistant", {"days": 7}, big))
    if now.weekday() < 5 and _in(now, NOON_WINDOW) and state.noon_day != today:
        out.append(sources.Step("noon", "thp", "get_portfolio_assistant", {"days": 1}, big))
    out.append(sources.Step("receive", "comm-radar", "list_broker_events",
                            {"kind": "share_allocation", "days": RECEIVE_DAYS}, big))
    if _in(now, EVENING_WINDOW) and state.evening_day != today:
        hours = int((datetime.combine(now.date(), time(23, 59), tzinfo=now.tzinfo) - now).total_seconds() // 3600) + 1
        out.append(sources.Step("leftover", "comm-radar", "list_tasks",
                                {"status": "active", "due_within_hours": hours, "limit": 100}, big))
    return out


async def _cash_noon(servers, now: datetime, result: dict, chats: list[tuple[str, str]], *, connect) -> list[Item] | None:
    """Vòng 2 lúc 12:00: dò tin hôm nay trong chat xử lý chứng từ. None = không dò được (lượt sau thử lại)."""
    cash = cash_today(result, now.date())
    if not cash:
        return []
    codes = [c["code"] for c in cash]
    plan = [sources.Step(f"{platform}|{name}", "comm-radar", "search_recent_discussions",
                         {"query": q, "chat_name": name, "days": 1, "limit": 50}, 50_000)
            for platform, name in chats for q in (*codes, "rút", "chứng từ", "phiếu", "cổ tức")]
    named, generic = set(), False
    for outcome in await mcpcall.run_steps(servers, plan, connect=connect):
        data = _json(outcome)
        if data is None:
            return None
        platform = outcome.step.title.split("|", 1)[0]
        n, g = handled_codes(data.get("messages") or [], codes, platform, now.date())
        named |= n
        generic = generic or g
    return cash_noon_items(cash, named, generic, chats, now.date())


async def _receive(servers, now: datetime, state: State, events: list[dict], *, connect) -> list[Item] | None:
    """Vòng 2 khi comm-radar có sự kiện phân bổ CP: hỏi THP lô chờ ngày về (tối đa mỗi giờ một lần).
    None = chưa tới lượt hỏi / không hỏi được."""
    last = _dt(state.receive_at, now.tzinfo)
    if last is not None and now - last < RECEIVE_EVERY:
        return None
    [outcome] = await mcpcall.run_steps(servers, [sources.Step("receive_thp", "thp", "get_portfolio_assistant",
                                                               {"days": 1}, 50_000)], connect=connect)
    data = _json(outcome)
    if data is None:
        return None
    state.receive_at = now.isoformat()
    pending = [p for p in data.get("receive_pending") or [] if isinstance(p, dict) and p.get("symbol")]
    return receive_items(events, pending) if pending else []


async def collect(servers: dict[str, sources.Server], now: datetime, state: State, *, connect=None,
                  cash_chats: list[tuple[str, str]] | None = None) -> list[Item]:
    plan = steps(now, state)
    outcomes = await mcpcall.run_steps(servers, plan, connect=connect)
    items: list[Item] = []
    reminders: list[dict] | None = None
    leftover_tasks: list[dict] | None = None
    for outcome in outcomes:
        data = _json(outcome)
        if data is None:
            continue
        title = outcome.step.title
        if title == "deadline":
            items += deadline_items(data.get("tasks") or [], now)
        elif title == "agenda":
            events = data.get("calendar") or []
            reminders = data.get("reminders") or []
            items += conflict_items(events, now)
            items += special_items(events, now.date())
        elif title.startswith("claim:"):
            items += claim_items(data.get("messages") or [])
        elif title == "thp":
            state.thp_day = now.date().isoformat()  # đọc được thì không hỏi lại trong ngày (kể cả khi không có gì)
            items += thp_items(data, now.date())
        elif title == "noon":
            chats = parse_cash_chats(DEFAULT_CASH_CHATS) if cash_chats is None else cash_chats
            found = await _cash_noon(servers, now, data, chats, connect=connect)
            if found is not None:
                state.noon_day = now.date().isoformat()
                items += found
        elif title == "leftover":
            leftover_tasks = data.get("tasks") or []
        elif title == "receive":
            events = [e for e in data.get("events") or [] if isinstance(e, dict)]
            if events:
                items += await _receive(servers, now, state, events, connect=connect) or []
    if leftover_tasks is not None and reminders is not None:  # đủ cả hai nguồn mới chốt (thiếu thì lượt sau thử lại)
        state.evening_day = now.date().isoformat()
        items += leftover_items(leftover_tasks, reminders, now)
    seen: set[str] = set()
    return [it for it in items if not (it.key in seen or seen.add(it.key))]


async def run(servers: dict[str, sources.Server], settings: Any, now: datetime, policy: Policy, to_names, *,
              connect=None, send=None, dry_run: bool = False) -> int:
    """Một lượt: thu thập → xếp → gửi. Gửi lỗi thì đưa mục trở lại hàng chờ (lượt sau gửi lại). Trả số tin đã gửi.
    dry_run: in mọi mục tìm được (kể cả đã báo), không gửi, không ghi trạng thái."""
    path = settings.notify_dir / "proactive.json"
    state = State.load(path)
    raw_chats = os.environ.get("PROACTIVE_CASH_CHATS")
    items = await collect(servers, now, state, connect=connect,
                          cash_chats=parse_cash_chats(raw_chats) if raw_chats is not None else None)
    if dry_run:
        for it in items:
            mark = "đã báo" if it.key in state.sent else "gấp" if it.urgent else "gộp 21:00"
            print(f"[{it.kind} · {mark}] {to_names(it.text)}")
        print(f"({len(items)} mục; hôm nay đã gửi {state.count if state.day == now.date().isoformat() else 0} tin gấp, "
              f"{len(state.held)} đang giữ, {len(state.batch)} chờ gộp)")
        return 0
    outgoing = route(state, items, now, policy)
    send = send or (lambda text: gateway.send(settings.gateway_url, settings.gateway_token, text,
                                              session_key=settings.briefing_session_key, label=LABEL))
    sent = 0
    for title, batch in outgoing:
        try:
            await send(to_names(render(title, batch)))
            sent += 1
        except gateway.GatewayError as exc:
            log(f"không gửi được ({exc}) — giữ lại cho lượt sau")
            if title == URGENT_TITLE:
                state.count = max(0, state.count - 1)  # chưa tới máy thì không tính vào giới hạn ngày
                state.held.extend(batch)
            else:
                state.batch.extend(batch)
    state.save(path)
    return sent
