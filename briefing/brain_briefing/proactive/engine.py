"""Bộ máy chạy danh mục loại nhắc: gom bước đọc của mọi loại → gọi MCP một lần (trùng thì gọi một lần) → mỗi loại tự xét
→ xếp gửi theo chính sách chung. Một loại nhắc hỏng (MCP lỗi, ngoại lệ) không làm hỏng các loại khác.

Một loại nhắc (Rule) gồm:
  kind    tên loại = Item.kind = khoá mốc trong State.marks
  source  dự án con cung cấp dữ liệu (tên server trong sources.toml), để liệt kê / tắt theo nguồn
  title   TIÊU ĐỀ tin (bắt buộc, duy nhất): dòng đầu tin trong App + tiêu đề thông báo iPhone (dưới là các từ đầu
          của tin). Loại nhắc mới = tiêu đề mới.
  when    lịch xét, viết cho người đọc (`brain-briefing proactive --list`)
  what    điều kiện báo, viết cho người đọc
  needs   ctx → các bước đọc MCP lượt này ([] = chưa tới giờ / hôm nay đã xét xong → không gọi, không xét)
  check   async ctx → list[Item] (đã xét) hoặc None (chưa đủ dữ liệu, lượt sau thử lại). Đọc kết quả bằng ctx.data(step);
          cần vòng hỏi thứ hai thì `await ctx.fetch([...])`.
Mọi bước đều là tool CHỈ ĐỌC (sources.toml cấm tool ghi trong bản tin); không bao giờ ghi gì vào dự án con.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import urllib.request
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from .. import gateway, mcpcall, sources
from .core import BATCH_TITLE, MAX_QUEUE, Item, Policy, State, log, parse_routes, render, route

# Một lượt phải xong trong TimeoutStartSec của unit (4 phút): mỗi bước ≤ 20 s, mỗi server ≤ 60 s mỗi vòng hỏi,
# các server chạy song song; tối đa 2 vòng hỏi + 2 tin gửi (20 s/tin) ≈ 160 s.
STEP_TIMEOUT_S = 20.0
SERVER_BUDGET_S = 60.0


@dataclass(frozen=True)
class Rule:
    kind: str
    source: str
    when: str
    what: str
    needs: Callable[[Ctx], list[sources.Step]]
    check: Callable[[Ctx], Awaitable[list[Item] | None]]
    tools: tuple[str, ...] = ()  # mọi "server.tool" loại nhắc có thể gọi (cả vòng hỏi thêm) — make tokens kiểm
    title: str = ""  # tiêu đề tin — bắt buộc (rules/__init__ kiểm khi nạp)
    route: str = "chat"  # nơi nhận mặc định (core.ROUTES); PROACTIVE_ROUTES ghi đè


def required_tools(rules: Iterable[Rule]) -> dict[str, set[str]]:
    """server → tool mà các loại nhắc cần (để check-tokens báo khi server đổi tên / token chưa mở tool)."""
    out: dict[str, set[str]] = {}
    for rule in rules:
        for ref in rule.tools:
            server, tool = ref.split(".", 1)
            out.setdefault(server, set()).add(tool)
    return out


def step_key(step: sources.Step) -> tuple[str, str, str]:
    return step.server, step.tool, json.dumps(step.args, sort_keys=True, ensure_ascii=False)


def parse(outcome: mcpcall.Outcome) -> dict | None:
    if not outcome.ok:
        log(f"{outcome.step.server}.{outcome.step.tool}: {outcome.error}")
        return None
    try:
        data = json.loads(outcome.text)
    except ValueError:
        log(f"{outcome.step.server}.{outcome.step.tool}: kết quả không phải JSON")
        return None
    return data if isinstance(data, dict) else None


@dataclass
class Ctx:
    now: datetime
    state: State
    servers: dict[str, sources.Server] = field(default_factory=dict)
    connect: Any = None
    options: dict[str, Any] = field(default_factory=dict)
    results: dict[tuple[str, str, str], dict | None] = field(default_factory=dict)

    @property
    def today(self) -> date:
        return self.now.date()

    @property
    def weekday(self) -> bool:
        return self.now.weekday() < 5

    # mốc riêng của loại nhắc
    def done_today(self, kind: str) -> bool:
        return self.state.marks.get(kind) == self.today.isoformat()

    def mark_today(self, kind: str) -> None:
        self.state.marks[kind] = self.today.isoformat()

    def mark(self, kind: str) -> str | None:
        return self.state.marks.get(kind)

    def set_mark(self, kind: str, value: str) -> None:
        self.state.marks[kind] = value

    # dữ liệu
    def data(self, step: sources.Step) -> dict | None:
        return self.results.get(step_key(step))

    async def fetch(self, steps: list[sources.Step]) -> list[dict | None]:
        """Vòng hỏi thêm (sau khi đã xem kết quả vòng đầu). Bước đã có kết quả thì dùng lại."""
        todo = [s for s in steps if step_key(s) not in self.results]
        if todo:
            for outcome in await mcpcall.run_steps(self.servers, _unique(todo), connect=self.connect,
                                                   timeout=STEP_TIMEOUT_S, budget=SERVER_BUDGET_S):
                self.results[step_key(outcome.step)] = parse(outcome)
        return [self.results.get(step_key(s)) for s in steps]


def _unique(steps: Iterable[sources.Step]) -> list[sources.Step]:
    seen: set[tuple[str, str, str]] = set()
    return [s for s in steps if not (step_key(s) in seen or seen.add(step_key(s)))]


def plan(ctx: Ctx, rules: list[Rule]) -> list[tuple[Rule, list[sources.Step]]]:
    out = []
    for rule in rules:
        try:
            out.append((rule, rule.needs(ctx)))
        except Exception as exc:  # noqa: BLE001 — loại nhắc lỗi không chặn loại khác
            log(f"{rule.kind}: lỗi khi lập bước đọc ({type(exc).__name__}: {exc})")
    return out


async def collect(servers: dict[str, sources.Server], now: datetime, state: State, rules: list[Rule], *,
                  connect=None, options: dict[str, Any] | None = None) -> list[Item]:
    ctx = Ctx(now, state, servers, connect, options or {})
    active = [(rule, steps) for rule, steps in plan(ctx, rules) if steps]
    await ctx.fetch(_unique(s for _, steps in active for s in steps))
    items: list[Item] = []
    for rule, _ in active:
        try:
            found = await rule.check(ctx)
        except Exception as exc:  # noqa: BLE001
            log(f"{rule.kind}: lỗi khi xét ({type(exc).__name__}: {exc})")
            continue
        for it in found or []:
            it.title = it.title or rule.title
            items.append(it)
    seen: set[str] = set()
    return [it for it in items if not (it.key in seen or seen.add(it.key))]


def enabled(rules: list[Rule], env: dict[str, str] | os._Environ[str]) -> list[Rule]:
    """PROACTIVE_DISABLE="unanswered,phone" — tắt theo loại nhắc hoặc theo nguồn (tên server)."""
    off = {x.strip() for x in (env.get("PROACTIVE_DISABLE") or "").split(",") if x.strip()}
    return [r for r in rules if r.kind not in off and r.source not in off]


def routes(rules: Iterable[Rule], env: dict[str, str] | os._Environ[str]) -> dict[str, str]:
    """loại nhắc → nơi nhận: mặc định của Rule, PROACTIVE_ROUTES ghi đè."""
    out = {r.kind: r.route for r in rules}
    out.update({k: v for k, v in parse_routes(env.get("PROACTIVE_ROUTES")).items() if k in out})
    return out


def remind_sender(settings: Any):
    """Gửi một lời nhắc sang dịch vụ phone (POST /remind trên máy này). None = chưa cấu hình Lời nhắc iPhone."""
    token = getattr(settings, "remind_token", "") or ""
    listen = getattr(settings, "phone_listen", "") or ""
    if not token or not listen:
        return None
    url = f"http://{listen}/remind"

    def post(payload: dict) -> None:
        req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode(), method="POST",
                                     headers={"authorization": f"Bearer {token}", "content-type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # chỉ 127.0.0.1, không qua proxy
        with opener.open(req, timeout=15) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"HTTP {resp.status}")

    async def send(payload: dict) -> None:
        await asyncio.to_thread(post, payload)

    return send


async def to_reminders(state: State, items: list[Item], kinds: dict[str, str], remind, to_names,
                       now: datetime) -> list[Item]:
    """Mục của loại nhắc đi Lời nhắc iPhone: gửi sang dịch vụ phone, ghi đã báo. Trả các mục còn lại (đi phiên chat):
    loại nhắc đi chat, mục không có dữ liệu lời nhắc, chưa cấu hình, hoặc gửi lỗi (lỗi thì vẫn báo qua chat)."""
    if remind is None:
        return items
    rest: list[Item] = []
    today = now.date().isoformat()
    for it in items:
        if kinds.get(it.kind) != "reminder" or not it.reminder or it.key in state.sent:
            rest.append(it)
            continue
        payload = {**it.reminder, "title": to_names(str(it.reminder.get("title") or "")),
                   "notes": to_names(str(it.reminder.get("notes") or ""))}
        try:
            await remind(payload)
        except Exception as exc:  # noqa: BLE001 — Lời nhắc iPhone lỗi: báo qua phiên chat thay vì mất tin
            log(f"{it.kind}: không tạo được lời nhắc iPhone ({type(exc).__name__}) — gửi phiên chat")
            rest.append(it)
            continue
        state.sent[it.key] = today
    return rest


async def run(servers: dict[str, sources.Server], settings: Any, now: datetime, policy: Policy, to_names, rules,
              *, connect=None, send=None, dry_run: bool = False, options: dict[str, Any] | None = None,
              remind=None, env: dict[str, str] | None = None) -> int:
    """Một lượt: thu thập → xếp → gửi. Gửi lỗi thì đưa mục trở lại hàng chờ (lượt sau gửi lại). Trả số tin đã gửi.
    dry_run: in mọi mục tìm được (kể cả đã báo), không gửi, không ghi trạng thái.
    Lượt thật giữ khoá proactive.lock: lượt khác đang chạy (timer + chạy tay) thì bỏ lượt này, không gửi trùng.
    remind: hàm gửi Lời nhắc iPhone (mặc định theo settings: remind_token + phone_listen; không có = mọi tin đi chat)."""
    path = settings.notify_dir / "proactive.json"
    kinds = routes(rules, os.environ if env is None else env)
    remind = remind if remind is not None else remind_sender(settings)
    extra = (kinds, remind)
    if dry_run:
        return await _run(path, servers, settings, now, policy, to_names, rules, connect, send, True, options, extra)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path.with_suffix(".lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("một lượt nhắc chủ động khác đang chạy — bỏ lượt này")
            return 0
        return await _run(path, servers, settings, now, policy, to_names, rules, connect, send, False, options, extra)


async def _run(path, servers, settings, now, policy, to_names, rules, connect, send, dry_run, options, extra) -> int:
    kinds, remind = extra
    state = State.load(path)
    state.marks["_remind"] = "on" if remind is not None else "off"  # cho trang cài đặt biết Lời nhắc iPhone đã cấu hình chưa
    # loại nhắc báo lại dự án con (vd store) xem dry_run để không đổi trạng thái bên đó khi chỉ xem thử
    items = await collect(servers, now, state, rules, connect=connect, options={**(options or {}), "dry_run": dry_run})
    if dry_run:
        for it in items:
            mark = "đã báo" if it.key in state.sent else "gấp" if it.urgent else "gộp 21:00"
            if kinds.get(it.kind) == "reminder" and it.reminder and remind is not None:
                mark += " · Lời nhắc iPhone"
            print(f"[{it.kind} · {mark}] {it.title}\n  {to_names(it.text)}")
        print(f"({len(items)} mục; hôm nay đã gửi {state.count if state.day == now.date().isoformat() else 0} tin gấp, "
              f"{len(state.held)} đang giữ, {len(state.batch)} chờ gộp)")
        return 0
    items = await to_reminders(state, items, kinds, remind, to_names, now)
    outgoing = route(state, items, now, policy)
    send = send or (lambda text, title: gateway.send(settings.gateway_url, settings.gateway_token, text,
                                                     session_key=settings.briefing_session_key, title=title))
    # chưa gửi được thì vẫn nằm trong hàng chờ: lưu trạng thái NGAY sau mỗi tin, tiến trình bị ngắt giữa chừng
    # cũng không gửi lại tin đã tới máy, không mất tin chưa gửi.
    def queue(title: str) -> str:
        return "batch" if title == BATCH_TITLE else "held"

    for title, batch in outgoing:
        getattr(state, queue(title)).extend(batch)
        if title != BATCH_TITLE:
            state.count = max(0, state.count - 1)  # chỉ tính vào giới hạn ngày khi đã tới máy
    state.held, state.batch = state.held[-MAX_QUEUE:], state.batch[-MAX_QUEUE:]
    state.save(path)
    sent = 0
    for title, batch in outgoing:
        try:
            await send(to_names(render(title, batch)), title)
        except Exception as exc:  # noqa: BLE001 — mọi lỗi gửi: giữ trong hàng chờ cho lượt sau
            log(f"không gửi được ({type(exc).__name__}: {exc}) — giữ lại cho lượt sau")
            continue
        sent += 1
        done = {id(r) for r in batch}
        setattr(state, queue(title), [r for r in getattr(state, queue(title)) if id(r) not in done])
        if title != BATCH_TITLE:
            state.count += 1
        state.save(path)
    return sent


__all__ = ["BATCH_TITLE", "Ctx", "Rule", "collect", "enabled", "parse", "plan", "remind_sender", "required_tools",
           "routes", "run", "step_key", "to_reminders"]
