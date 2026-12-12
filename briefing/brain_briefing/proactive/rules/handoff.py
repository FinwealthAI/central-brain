"""Việc comm-radar tự nhận rồi giao central-brain chuẩn bị (chế độ duyệt "tự nhận" bên comm-radar).

comm-radar chỉ giao việc AN TOÀN: việc tiền / lệnh / xoá / ký luôn ở lại Chờ duyệt bên đó. Ở đây kiểm lại lần nữa bằng
từ khoá (code, không LLM): thấy dấu hiệu tiền hay lệnh thì trả việc về cho chủ (`skipped`), không gợi ý gì.

Mỗi việc nhận được: báo chủ một tin trong App kèm câu gõ sẵn cho trợ lý (soạn nháp / chuẩn bị ghi chú và lời nhắc),
rồi báo comm-radar `claimed` qua POST /internal/handoff/{id} (token riêng COMM_RADAR_HANDOFF_TOKEN, chỉ đổi trạng thái
giao việc, không đổi trạng thái việc). Nhắc chủ động KHÔNG gửi tin thay chủ, không trả tiền, không đặt lệnh: trợ lý soạn
nháp thì mọi hành động ghi vẫn qua thẻ duyệt trong App. Thiếu token → vẫn báo chủ, chỉ không báo lại comm-radar.
"""

from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from ... import sources
from ..core import Item, _dt, _hm, fold, log
from ..engine import Ctx, Rule

BIG = 50_000
URGENT_WITHIN = timedelta(hours=24)
NOTE_MAX = 300
STEP = sources.Step("handoff", "comm-radar", "list_handoff_tasks", {"state": "ready", "limit": 20}, BIG)
# so trên chữ đã bỏ dấu (fold)
RISKY = re.compile(
    r"\b(chuyen (tien|khoan)|thanh toan|tra tien|nop tien|rut tien|giai ngan|dat lenh|vao lenh|huy lenh|sua lenh|"
    r"margin|ky hop dong|xoa|transfer|payment|withdraw|delete)\b")
# "mua"/"bán" giữ nguyên dấu (khác "mùa", "bạn") và chỉ tính khi đi với số lượng hay mã viết hoa (FPT, HPG)
TRADE = re.compile(r"(?<!\w)(?i:mua|bán)\s+(\d|[A-Z]{3}\b)")


def risky(task: dict) -> bool:
    text = f"{task.get('title') or ''}\n{task.get('quote') or ''}"
    return bool(RISKY.search(fold(text)) or TRADE.search(text))


def handoff_items(tasks: list[dict], now: datetime) -> tuple[list[Item], list[int]]:
    """→ (tin báo chủ, id việc trả lại vì có dấu hiệu tiền / lệnh). Mỗi việc chỉ báo một lần (khoá theo id)."""
    items: list[Item] = []
    back: list[int] = []
    for t in tasks:
        tid = t.get("id")
        if not isinstance(tid, int) or t.get("handoff") not in (None, "ready"):
            continue
        if risky(t) or t.get("assignee_uncertain"):
            back.append(tid)
            continue
        title = t.get("title") or "(không tên)"
        whom = "việc bạn đã hứa" if t.get("kind") == "self_commitment" else f"{t.get('requester') or 'người khác'} nhờ"
        where = " · ".join(str(x) for x in (t.get("platform"), t.get("chat")) if x)
        deadline = _dt(t.get("deadline"), now.tzinfo)
        due = f", hạn {_hm(deadline)}" if deadline else ""
        if t.get("handoff_kind") == "draft":
            ask = f"Soạn nháp trả lời cho việc #{tid} trên comm-radar, để tôi xem rồi tự gửi"
        else:
            ask = f"Chuẩn bị ghi chú và lời nhắc cho việc #{tid} trên comm-radar"
        urgent = t.get("urgency") in ("high", "urgent") or (deadline is not None and deadline <= now + URGENT_WITHIN)
        items.append(Item(
            key=f"handoff:{tid}", kind="handoff", urgent=urgent,
            until=deadline.isoformat() if deadline and deadline > now else None,
            text=f"🤝 {title} ({whom}{due}" + (f", {where}" if where else "") + f").\nGõ cho trợ lý: «{ask}»"))
    return items, back


def _post(url: str, token: str, task_id: int, state: str, note: str = "", timeout: float = 5) -> bool:
    body = json.dumps({"state": state, "note": note[:NOTE_MAX]}).encode()
    req = urllib.request.Request(f"{url.rstrip('/')}/{task_id}", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310 (địa chỉ nội bộ do .env đặt)
            return 200 <= res.status < 300
    except urllib.error.HTTPError as exc:
        if exc.code != 409:  # 409 = đã đổi trạng thái (chủ trả về / lượt trước đã nhận): bỏ qua lặng lẽ
            log(f"handoff: comm-radar từ chối việc {task_id} (HTTP {exc.code})")
        return False
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log(f"handoff: không báo được comm-radar ({type(exc).__name__})")
        return False


async def report(options: dict[str, Any], claimed: list[int], back: list[int]) -> None:
    url, token = options.get("handoff_url") or "", options.get("handoff_token") or ""
    if not (url and token):
        return
    for tid in claimed:
        await asyncio.to_thread(_post, url, token, tid, "claimed", "central-brain đã báo chủ, chờ chủ gõ cho trợ lý")
    for tid in back:
        await asyncio.to_thread(_post, url, token, tid, "skipped", "có dấu hiệu tiền/lệnh/ký: để chủ tự xử lý")


async def _check(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(STEP)
    if data is None:
        return None
    items, back = handoff_items(data.get("tasks") or [], ctx.now)
    await report(ctx.options, [int(it.key.split(":")[1]) for it in items], back)
    return items


RULES = [
    Rule("handoff", "comm-radar", "mỗi lượt",
         "việc comm-radar tự nhận và giao central-brain chuẩn bị → câu gõ sẵn cho trợ lý (gấp khi hạn ≤ 24 giờ)",
         lambda ctx: [STEP], _check, ("comm-radar.list_handoff_tasks",), title="🤝 Việc giao trợ lý"),
]
