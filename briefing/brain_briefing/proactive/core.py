"""Lõi nhắc chủ động: mục tin (Item), trạng thái (State), chính sách gửi (Policy, route, render) và tiện ích chung.

Không biết gì về dự án con: mọi điều kiện nằm trong `rules/`. Phần này chỉ quyết định GỬI thế nào: mỗi khoá báo một lần,
giờ yên lặng giữ tin gấp, trần tin gấp mỗi ngày, tin không gấp gộp lúc 21:00, tin hết hạn (`until`) thì bỏ.
Mỗi tin có TIÊU ĐỀ của loại nhắc (`Rule.title`): tin gấp cùng tiêu đề gộp một tin, khác tiêu đề thì tách tin; tin tối
21:00 là một tin tiêu đề BATCH_TITLE, bên trong chia mục theo tiêu đề.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

BATCH_HOUR = 21
KEEP_SENT_DAYS = 21
MAX_QUEUE = 60
LABEL = "Nhắc chủ động"
URGENT_TITLE = "🔔 Nhắc chủ động"  # tiêu đề dự phòng: mục cũ trong hàng chờ (trước khi có Item.title)
BATCH_TITLE = "🌙 Tin tối"
OWNER = "TÔI"  # comm-radar ghi người gửi là chủ nhân bằng chữ này (pseudonym.ME)
# tên trường cũ của State (trước khi có `marks`) → loại nhắc
LEGACY_MARKS = {"thp_day": "thp", "noon_day": "cash_noon", "evening_day": "leftover", "receive_at": "receive"}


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
    title: str = ""  # tiêu đề tin (trống = tiêu đề của loại nhắc, engine điền)
    # Lời nhắc thường có thể đi Lời nhắc iPhone thay vì phiên chat: {"key", "title", "due", "notes"} theo POST /remind
    # của dịch vụ phone (remind.parse_request). Trống = mục này chỉ đi phiên chat.
    reminder: dict | None = None


@dataclass
class State:
    day: str = ""
    count: int = 0
    sent: dict[str, str] = field(default_factory=dict)  # key → ngày ghi nhận (dọn sau KEEP_SENT_DAYS)
    held: list[dict] = field(default_factory=list)  # tin gấp đến trong giờ yên lặng / gửi lỗi
    batch: list[dict] = field(default_factory=list)  # tin gộp 21:00
    batch_day: str = ""
    # mốc riêng của từng loại nhắc (loại → chuỗi): "đã xét hôm nay" (ngày ISO) hoặc "lần hỏi cuối" (giờ ISO)
    marks: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> State:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("không phải bảng")
            state = cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})
            if not isinstance(state.marks, dict):
                state.marks = {}
            for old, kind in LEGACY_MARKS.items():
                if raw.get(old) and kind not in state.marks:
                    state.marks[kind] = str(raw[old])
            return state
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


# ------------------------------------------------------------------ nơi nhận tin của từng loại nhắc
# central-brain là nơi báo DUY NHẤT. Mỗi loại nhắc đi một trong hai nơi:
#   chat      phiên chat central-brain trong App OpenClaw (kèm thông báo iPhone) — mặc định, và luôn dùng cho tin có
#             nội dung gợi ý / câu gõ sẵn
#   reminder  Lời nhắc iPhone (qua dịch vụ phone, POST /remind) cho lời nhắc thường, nếu đã cấu hình
#             (COMM_RADAR_REMIND_TOKEN); chưa cấu hình, mục không có dữ liệu lời nhắc hay gửi lỗi thì đi phiên chat.
ROUTES = ("chat", "reminder")


def parse_routes(text: str | None) -> dict[str, str]:
    """PROACTIVE_ROUTES="deadline=chat,unanswered=reminder" → {loại: nơi}. Mục sai bỏ qua."""
    out: dict[str, str] = {}
    for part in (text or "").split(","):
        kind, _, where = part.partition("=")
        if kind.strip() and where.strip() in ROUTES:
            out[kind.strip()] = where.strip()
    return out


# ------------------------------------------------------------------ tiện ích đọc kết quả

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


def _iso_day(text: Any) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def _in(now: datetime, window: tuple[time, time]) -> bool:
    return window[0] <= now.time() < window[1]


def trading_day(day: date, thp: dict | None) -> bool:
    """Ngày giao dịch: T2–T6 trừ ngày nghỉ trong `trading_calendar` của THP (get_portfolio_assistant). THP không trả
    lịch / lịch không phủ năm đó → coi mọi ngày T2–T6 là ngày giao dịch."""
    if day.weekday() >= 5:
        return False
    cal = (thp or {}).get("trading_calendar")
    if not isinstance(cal, dict) or day.year not in (cal.get("years") or []):
        return True
    return day.isoformat() not in set(cal.get("non_trading_days") or [])


def first_trading_day_of_month(day: date, thp: dict | None) -> bool:
    if not trading_day(day, thp):
        return False
    return not any(trading_day(day.replace(day=d), thp) for d in range(1, day.day))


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
    for title, group in by_title(urgent_now):  # mỗi tiêu đề một tin; trần tính theo tin
        if state.count < policy.daily_max:
            state.count += 1
            outgoing.append((title, group))
        else:
            state.batch.extend(group)
    if not quiet and now.hour >= BATCH_HOUR and state.batch:
        outgoing.append((BATCH_TITLE, state.batch))
        state.batch, state.batch_day = [], today
    state.held = state.held[-MAX_QUEUE:]
    state.batch = state.batch[-MAX_QUEUE:]
    return outgoing


def title_of(raw: dict) -> str:
    return raw.get("title") or URGENT_TITLE


def by_title(items: list[dict]) -> list[tuple[str, list[dict]]]:
    groups: dict[str, list[dict]] = {}
    for raw in items:
        groups.setdefault(title_of(raw), []).append(raw)
    return list(groups.items())


def render(title: str, items: list[dict]) -> str:
    """Thân tin (tiêu đề do gateway đặt). Tin tối: mỗi tiêu đề một mục, việc tồn trước."""
    if title != BATCH_TITLE:
        return "\n".join(r["text"] for r in items)
    groups = sorted(by_title(items), key=lambda g: not any(r.get("kind") == "leftover" for r in g[1]))
    if len(groups) == 1:
        return "\n".join(r["text"] for r in groups[0][1])
    return "\n\n".join(f"**{t}**\n" + "\n".join(r["text"] for r in group) for t, group in groups)
