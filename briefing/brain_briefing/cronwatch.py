"""Báo iPhone khi một tác vụ định kỳ của OpenClaw (vd bản tin sáng) vừa chạy xong và đã gửi vào chat.

Tin của tác vụ định kỳ do OpenClaw tự gửi vào chat, không tạo thông báo iOS. Timer gọi `brain-briefing cron-notify`
mỗi vài phút: hỏi Gateway `cron.list` (loopback), so `lastRunAtMs` với mốc đã báo (data/notify/cron.json), lượt mới
mà gửi thành công thì báo iPhone bằng TÊN tác vụ — không kèm nội dung. Code thuần, không LLM.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from . import gateway

# lần chạy đầu (chưa có mốc): chỉ báo lượt chạy trong khoảng này, lượt cũ hơn coi như đã báo
FIRST_RUN_WINDOW_MS = 15 * 60 * 1000


def load_state(path: Path) -> dict[str, int] | None:
    """Mốc đã báo; None khi chưa có / hỏng (→ coi như lần đầu, không báo lượt cũ)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return {str(k): v for k, v in data.items() if type(v) is int}


def save_state(path: Path, state: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def due(jobs: list[dict], state: dict[str, int] | None, now_ms: int) -> tuple[list[str], dict[str, int]]:
    """(tên các tác vụ cần báo, mốc mới). state=None: chưa có mốc.

    Chỉ ghi mốc khi lượt chạy đã ngã ngũ: xong + đã gửi (→ báo), lỗi/bỏ qua/không gửi (→ không báo). Lượt đang chạy
    hoặc chưa rõ đã gửi chưa thì để lần sau xem lại — không mất thông báo.
    """
    new_state = dict(state or {})
    names = []
    for job in jobs:
        job_id = str(job.get("id") or "")
        st = job.get("state") or {}
        last = st.get("lastRunAtMs")
        if not job_id or type(last) is not int:
            continue
        seen = new_state.get(job_id)
        if seen is not None and last <= seen:
            continue
        if seen is None and state is None and now_ms - last > FIRST_RUN_WINDOW_MS:
            new_state[job_id] = last  # lần đầu: lượt cũ coi như đã báo
            continue
        status, delivered = st.get("lastRunStatus"), st.get("lastDelivered")
        if status == "ok" and delivered is None:
            continue  # chưa rõ đã gửi vào chat chưa
        new_state[job_id] = last
        if status == "ok" and delivered is True and job.get("enabled") is not False:
            names.append(str(job.get("name") or "Tác vụ định kỳ"))
    return names, new_state


async def run(gateway_url: str, token: str, state_file: Path, now_ms: int | None = None) -> list[str]:
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    jobs = (await gateway._rpc_call(gateway_url, token, "cron.list", {})).get("jobs") or []
    state = load_state(state_file)
    names, new_state = due(jobs, state, now_ms)
    # ghi mốc TRƯỚC khi báo: báo lỗi thì bỏ qua, không báo lặp mỗi 3 phút
    if new_state != state:
        save_state(state_file, new_state)
    for name in names:
        await gateway.alert_phone(gateway_url, token, name, body=gateway.CRON_ALERT_BODY)
    return names
