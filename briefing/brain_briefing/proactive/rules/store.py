"""Dữ liệu cần lưu: comm-radar trích từ thư số liệu nên ghi vào ví / hồ sơ sức khoẻ (sao kê, biến động số dư, kết quả
xét nghiệm…). Đây không phải việc của chủ mà là dữ liệu để trợ lý tự xử lý, nhưng CHỈ khi chủ đồng ý.

comm-radar chỉ trích các loại có trong danh mục central-brain gửi (storeflows.py, lấy từ tool ghi mà ví / Health thật sự
khai báo). Ở đây kiểm lại lần nữa: kind phải có trong storeflows.FLOWS và tool phải khớp, sai thì trả mục về `skipped`.

Mỗi mục: báo chủ một tin (gộp vào tin tối 21:00) kèm câu gõ sẵn cho trợ lý; trợ lý đọc mục qua MCP comm-radar
list_store_items, đề xuất ghi qua MCP của ví / Health (propose_… / prepare_import) và chỉ chốt khi chủ duyệt thẻ. Nhắc
chủ động KHÔNG ghi gì. Báo comm-radar `asked` qua POST /internal/store-items/{id} (token riêng COMM_RADAR_STORE_TOKEN,
chỉ đổi trạng thái mục). Thiếu token → vẫn báo chủ, chỉ không báo lại comm-radar (mục sẽ hiện lại mỗi lượt nhưng khoá
store:{id} chỉ báo một lần).
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any

from ... import sources, storeflows
from ..core import Item, log
from ..engine import Ctx, Rule

BIG = 50_000
NOTE_MAX = 300
PENDING_MARK = "[chưa ẩn danh xong"
STEP = sources.Step("store", "comm-radar", "list_store_items", {"state": "ready", "limit": 20}, BIG)
TARGET_LABEL = {"wallet": "ví", "health": "hồ sơ sức khoẻ"}
FIELD_LABEL = {
    "date": "ngày", "amount": "số tiền", "direction": "chiều", "account": "tài khoản", "merchant": "nơi giao dịch",
    "description": "nội dung", "period": "kỳ", "opening_balance": "số dư đầu", "closing_balance": "số dư cuối",
    "card": "thẻ", "statement_balance": "dư nợ sao kê", "minimum_payment": "tối thiểu", "due_date": "hạn trả",
    "policy": "hợp đồng", "value": "giá trị", "claim": "hồ sơ", "status": "trạng thái", "facility": "nơi khám",
    "test_name": "loại xét nghiệm",
}


def _pending(item: dict) -> bool:
    texts = [item.get("title") or "", item.get("chat") or ""] + [str(f.get("value") or "") for f in item.get("facts") or []]
    return any(PENDING_MARK in t for t in texts)


def store_items(rows: list[dict], now: datetime) -> tuple[list[Item], list[int]]:
    """→ (tin báo chủ, id mục trả lại vì không khớp luồng ghi nào). Mục chưa ẩn danh xong: lượt sau xét lại."""
    items: list[Item] = []
    back: list[int] = []
    for r in rows:
        iid = r.get("id")
        if not isinstance(iid, int) or r.get("state") not in (None, "ready"):
            continue
        flow = storeflows.FLOW_BY_KEY.get(r.get("kind") or "")
        if flow is None or flow.tool != r.get("tool") or flow.target != r.get("target"):
            back.append(iid)
            continue
        if _pending(r):
            continue
        facts = " · ".join(f"{FIELD_LABEL.get(f.get('name'), f.get('name'))} {f.get('value')}"
                           for f in r.get("facts") or [] if f.get("value"))
        where = " · ".join(str(x) for x in (r.get("platform"), r.get("chat"), r.get("time")) if x)
        target = TARGET_LABEL[flow.target]
        ask = (f"Đọc mục dữ liệu #{iid} của comm-radar (list_store_items), đề xuất ghi vào {target} bằng {flow.tool}, "
               "chờ tôi duyệt")
        text = f"🗂 {r.get('title') or flow.label} ({flow.label}" + (f": {facts}" if facts else "") + \
               (f"; {where}" if where else "") + f").\nGõ cho trợ lý nếu muốn ghi: «{ask}»"
        if r.get("needs_document"):
            text += "\nSố liệu nằm trong tệp đính kèm của thư: gửi tệp vào chat cùng câu trên."
        items.append(Item(key=f"store:{iid}", kind="store", urgent=False, text=text))
    return items, back


def _post(url: str, token: str, item_id: int, state: str, note: str = "", timeout: float = 5) -> bool:
    body = json.dumps({"state": state, "note": note[:NOTE_MAX]}).encode()
    req = urllib.request.Request(f"{url.rstrip('/')}/{item_id}", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310 (địa chỉ nội bộ do .env đặt)
            return 200 <= res.status < 300
    except urllib.error.HTTPError as exc:
        if exc.code != 409:  # 409 = mục đã đổi trạng thái (chủ bỏ ở web / lượt trước đã báo)
            log(f"store: comm-radar từ chối mục {item_id} (HTTP {exc.code})")
        return False
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log(f"store: không báo được comm-radar ({type(exc).__name__})")
        return False


async def report(options: dict[str, Any], asked: list[int], back: list[int]) -> None:
    url, token = options.get("store_url") or "", options.get("store_token") or ""
    if not (url and token) or options.get("dry_run"):
        return
    for iid in asked:
        await asyncio.to_thread(_post, url, token, iid, "asked", "central-brain đã xếp hỏi chủ trong App")
    for iid in back:
        await asyncio.to_thread(_post, url, token, iid, "skipped", "không khớp luồng ghi nào của ví / Health")


async def _check(ctx: Ctx) -> list[Item] | None:
    data = ctx.data(STEP)
    if data is None:
        return None
    items, back = store_items(data.get("items") or [], ctx.now)
    await report(ctx.options, [int(it.key.split(":")[1]) for it in items], back)
    return items


RULES = [
    Rule("store", "comm-radar", "mỗi lượt",
         "dữ liệu cần lưu comm-radar trích từ thư (sao kê, biến động số dư, kết quả khám) → hỏi chủ có ghi vào ví / "
         "Health không, kèm câu gõ sẵn (gộp tin tối)",
         lambda ctx: [STEP], _check, ("comm-radar.list_store_items",), title="🗂 Dữ liệu cần lưu"),
]
