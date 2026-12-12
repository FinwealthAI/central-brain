"""Nhắc chủ động — code thuần, KHÔNG LLM. Timer chạy mỗi 5 phút, đọc các MCP CHỈ ĐỌC của các dự án con rồi đẩy vào
App OpenClaw (gateway.send: chat.inject + thông báo iPhone = tiêu đề loại nhắc + các từ đầu của tin).

Bố cục (quy hoạch cho nhiều dự án con):
  core.py     Item / State / Policy / route / render — chính sách gửi chung, không biết gì về dự án con
  engine.py   Rule + Ctx: gom bước đọc của mọi loại nhắc → gọi MCP một lần (bước trùng gọi một lần) → mỗi loại tự xét
  rules/      một module cho mỗi dự án con, mỗi module một danh sách RULES:
                personal.py  việc & lịch cá nhân (comm-radar, phone)
                handoff.py   việc comm-radar tự nhận, giao trợ lý chuẩn bị (comm-radar)
                store.py     dữ liệu cần lưu từ thư → hỏi chủ có ghi vào ví / Health (comm-radar)
                contacts.py  tin chưa trả lời: người / chat chọn trên web comm-radar (comm-radar)
                thp.py       THP (thp_mcp)
                msup.py      nhà đầu tư riêng: chỉ đạo mua, bản tin sáng (comm-radar + lịch giao dịch THP)
Xem danh mục đang chạy: `brain-briefing proactive --list`. Tắt bớt: PROACTIVE_DISABLE="unanswered,thp" (theo loại nhắc
hoặc theo nguồn).

Thêm một loại nhắc / một dự án con:
  1. Dự án con cấp một tool MCP CHỈ ĐỌC trả JSON đã ẩn danh (không số TK / SĐT…), khai báo server trong sources.toml.
  2. Viết hàm thuần `xxx_items(data, now) -> list[Item]` (có test), khoá `Item.key` ổn định: mỗi khoá chỉ báo một lần
     (21 ngày); điều kiện đổi (giá, hạn…) thì đưa vào khoá để báo lại. `urgent=True` gửi ngay (giờ yên lặng thì giữ),
     False thì gộp vào tin 21:00; `until` = mốc tin hết ý nghĩa.
  3. Thêm `Rule(kind, source, when, what, needs, check, tools, title=...)` vào RULES của module — `title` BẮT BUỘC và
     không trùng loại khác (biểu tượng + tên ngắn ≤ 30 ký tự, vd "📈 Canh giá: lệnh MUA"): là tiêu đề tin trong App và
     tiêu đề thông báo iPhone; `tools` = mọi "server.tool" loại nhắc gọi (make tokens kiểm) (dự án con mới: module mới + nối vào
     rules/__init__.py). `needs` trả [] ngoài giờ / khi hôm nay đã xét (ctx.done_today) để khỏi gọi MCP thừa; `check`
     trả None khi chưa đủ dữ liệu (lượt sau thử lại), xét xong thì ctx.mark_today(kind) nếu chỉ xét một lần mỗi ngày.
  4. Nếu cần chủ làm gì, tin ghi sẵn câu để chủ gõ; mọi lệnh ghi đi qua agent + thẻ duyệt, nhắc chủ động không ghi.

Nơi nhận (central-brain là nơi báo duy nhất): mỗi loại nhắc đi phiên chat (mặc định, luôn dùng cho tin có gợi ý /
câu gõ sẵn) hoặc Lời nhắc iPhone (lời nhắc thường, vd việc sắp tới hạn) nếu đã cấu hình COMM_RADAR_REMIND_TOKEN; chưa
cấu hình hoặc gửi lỗi thì đi phiên chat. Đổi: PROACTIVE_ROUTES="deadline=chat".

Hạn chế làm phiền: giờ yên lặng (mặc định 22:00–07:00) giữ tin gấp tới hết giờ yên lặng rồi gửi một tin gộp; tối đa
N tin gấp mỗi ngày (mặc định 8; mỗi lượt các mục cùng tiêu đề gộp một tin, khác tiêu đề thì tách tin), quá thì dồn
vào tin gộp 21:00 (tiêu đề "🌙 Tin tối", bên trong chia mục theo tiêu đề). Tin tối chỉ
gửi khi có ít nhất một mục.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from .. import sources
from . import engine
from .core import (BATCH_HOUR, BATCH_TITLE, KEEP_SENT_DAYS, LABEL, MAX_QUEUE, OWNER, URGENT_TITLE, Item, Policy,
                   State, first_trading_day_of_month, fold, render, route, trading_day)
from .engine import Ctx, Rule, required_tools
from .rules import ALL as RULES
from .rules.contacts import UNANSWERED_AFTER, unanswered_items
from .rules.msup import CONTACT, DIRECTIVE_HOURS, MORNING_WINDOW, directive_items, morning_bulletin_items
from .rules.personal import (CLAIM_QUERIES, DEADLINE_AHEAD, EVENING_WINDOW, SPECIAL_AHEAD_DAYS, claim_items,
                             conflict_items, deadline_items, leftover_items, special_items)
from .rules.thp import (DAILY_REPORT_WINDOW, DEFAULT_CASH_CHATS, MONTHLY_FEES_WINDOW, NOON_WINDOW, PRICE_WATCH_WINDOW,
                        RECEIVE_DAYS, RECEIVE_EVERY, RECEIVE_EX_SLACK, THP_WINDOW, cash_noon_items, cash_today,
                        daily_report_items, handled_codes, monthly_fees_items, parse_cash_chats, price_watch_items,
                        receive_items, thp_items)


def active_rules(env: Any = None) -> list[Rule]:
    return engine.enabled(RULES, os.environ if env is None else env)


def steps(now: datetime, state: State, rules: list[Rule] | None = None) -> list[sources.Step]:
    """Các bước đọc MCP lượt này (đã bỏ trùng) — để xem / kiểm tra lịch."""
    ctx = Ctx(now, state)
    return engine._unique(s for _, found in engine.plan(ctx, RULES if rules is None else rules) for s in found)


async def collect(servers: dict[str, sources.Server], now: datetime, state: State, *, connect=None,
                  cash_chats: str | None = None, rules: list[Rule] | None = None) -> list[Item]:
    return await engine.collect(servers, now, state, RULES if rules is None else rules, connect=connect,
                                options={"cash_chats": cash_chats})


async def run(servers: dict[str, sources.Server], settings: Any, now: datetime, policy: Policy, to_names, *,
              connect=None, send=None, dry_run: bool = False, rules: list[Rule] | None = None, remind=None,
              env: dict[str, str] | None = None) -> int:
    """Một lượt: thu thập → xếp → gửi. Trả số tin đã gửi (xem engine.run)."""
    return await engine.run(servers, settings, now, policy, to_names, active_rules() if rules is None else rules,
                            connect=connect, send=send, dry_run=dry_run, remind=remind, env=env,
                            options={"cash_chats": os.environ.get("PROACTIVE_CASH_CHATS"),
                                     "handoff_url": getattr(settings, "handoff_url", ""),
                                     "handoff_token": getattr(settings, "handoff_token", ""),
                                     "store_url": getattr(settings, "store_url", ""),
                                     "store_token": getattr(settings, "store_token", "")})


def describe(rules: list[Rule] | None = None, env: Any = None) -> str:
    """Bảng danh mục loại nhắc (lệnh `brain-briefing proactive --list`). env: .env đã đè bằng trang cài đặt."""
    rules = RULES if rules is None else rules
    env = os.environ if env is None else env
    on = {r.kind for r in active_rules(env)}
    where = engine.routes(rules, env)
    rows = [f"{'loại':<17} {'nguồn':<11} {'tiêu đề':<28} {'nơi nhận':<9} {'lịch xét':<47} điều kiện"]
    for r in rules:
        rows.append(f"{r.kind + ('' if r.kind in on else ' (tắt)'):<17} {r.source:<11} {r.title:<28} "
                    f"{where.get(r.kind, r.route):<9} {r.when:<47} {r.what}")
    return "\n".join(rows)


__all__ = [
    "required_tools",
    "BATCH_HOUR", "BATCH_TITLE", "CLAIM_QUERIES", "CONTACT", "DAILY_REPORT_WINDOW", "DEADLINE_AHEAD",
    "DEFAULT_CASH_CHATS", "DIRECTIVE_HOURS", "EVENING_WINDOW", "KEEP_SENT_DAYS", "LABEL", "MAX_QUEUE",
    "MONTHLY_FEES_WINDOW", "MORNING_WINDOW", "NOON_WINDOW", "OWNER", "PRICE_WATCH_WINDOW", "RECEIVE_DAYS",
    "RECEIVE_EVERY", "RECEIVE_EX_SLACK", "RULES", "SPECIAL_AHEAD_DAYS", "THP_WINDOW", "UNANSWERED_AFTER",
    "URGENT_TITLE", "Ctx", "Item", "Policy", "Rule", "State", "active_rules", "cash_noon_items", "cash_today",
    "claim_items", "collect", "conflict_items", "daily_report_items", "deadline_items", "describe", "directive_items",
    "first_trading_day_of_month", "fold", "handled_codes", "leftover_items", "monthly_fees_items",
    "morning_bulletin_items", "parse_cash_chats", "price_watch_items", "receive_items", "render", "route", "run",
    "special_items", "steps", "thp_items", "trading_day", "unanswered_items",
]
