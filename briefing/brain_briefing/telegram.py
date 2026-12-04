"""Gửi văn bản thuần cho chủ qua Brain Bot (Bot API). Không parse_mode (tránh chèn định dạng), không link preview."""

from __future__ import annotations

import asyncio
import re

import httpx

LIMIT = 3900  # Telegram giới hạn 4096 ký tự/tin
TOKEN = re.compile(r"^\d+:[A-Za-z0-9_-]{20,}$")


class TelegramError(RuntimeError):
    pass


def chunks(text: str, limit: int = LIMIT) -> list[str]:
    """Gom dòng thành tin ≤ limit ký tự; dòng quá dài mới cắt cứng. Giữ nguyên dòng trống giữa các đoạn."""
    lines: list[str] = []
    for line in text.split("\n"):
        while len(line) > limit:
            lines.append(line[:limit])
            line = line[limit:]
        lines.append(line)
    out: list[str] = []
    current: str | None = None
    for line in lines:
        candidate = line if current is None else f"{current}\n{line}"
        if len(candidate) <= limit:
            current = candidate
        else:
            out.append(current or "")
            current = line
    if current is not None:
        out.append(current)
    out = [c.strip("\n") for c in out if c.strip()]
    return out or [""]


def _json(resp: httpx.Response) -> dict:
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def send(token: str, chat_id: str, text: str, *, base: str = "https://api.telegram.org") -> int:
    if not TOKEN.match(token or ""):
        raise TelegramError("BRAIN_BOT_TOKEN sai định dạng")
    if not re.fullmatch(r"-?\d+", chat_id or ""):
        raise TelegramError("OWNER_TELEGRAM_ID phải là số")
    sent = 0
    async with httpx.AsyncClient(timeout=30, follow_redirects=False, trust_env=False) as client:
        for part in chunks(text):
            for attempt in range(3):
                try:
                    resp = await client.post(f"{base}/bot{token}/sendMessage", json={
                        "chat_id": chat_id, "text": part, "disable_web_page_preview": True})
                except httpx.HTTPError as exc:  # thông điệp lỗi httpx có thể chứa URL (có token) → chỉ lấy tên lớp
                    if attempt == 2:
                        raise TelegramError(f"không gửi được: {type(exc).__name__}") from None
                    await asyncio.sleep(2 ** attempt)
                    continue
                body = _json(resp)
                if resp.status_code == 429 and attempt < 2:
                    retry = (body.get("parameters") or {}).get("retry_after", 5)
                    try:
                        delay = min(max(float(retry), 1.0), 60.0)
                    except (TypeError, ValueError):
                        delay = 5.0
                    await asyncio.sleep(delay)
                    continue
                if resp.status_code >= 500 and attempt < 2:  # lỗi tạm của Telegram: thử lại
                    await asyncio.sleep(2 ** attempt)
                    continue
                if resp.status_code != 200:
                    desc = str(body.get("description", ""))
                    raise TelegramError(f"Bot API HTTP {resp.status_code}: {desc[:200]}")
                sent += 1
                break
    return sent
