"""Cài đặt nhắc chủ động sửa trên trang web của central-brain (`brain-briefing settings-serve`).

Lưu ở data/notify/proactive-settings.json (quyền 600). Đã lưu thì trang web thắng .env; bấm "Về mặc định" (xoá file)
thì quay lại các biến PROACTIVE_* trong .env. Lượt nhắc chủ động đọc file này mỗi lần chạy (`effective`), nên đổi trên
trang có hiệu lực từ lượt kế tiếp (≤ 5 phút), không cần khởi động lại.

Chỉ chứa lựa chọn của chủ (giờ yên lặng, số tin, loại nhắc tắt, nơi nhận) — không có token, tên người hay nội dung tin.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .core import ROUTES

FILE = "proactive-settings.json"
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
MAX_DAILY = 50


def path_of(notify_dir: Path) -> Path:
    return Path(notify_dir) / FILE


def _hhmm(value: Any, default: str) -> str:
    m = HHMM.match(str(value or "").strip())
    return f"{int(m[1]):02d}:{m[2]}" if m else default


def clean(raw: Mapping[str, Any], kinds: Iterable[str]) -> dict[str, Any]:
    """Dữ liệu từ form / file → bản sạch. Loại nhắc không có trong danh mục bị bỏ."""
    known = set(kinds)
    quiet_on = bool(raw.get("quiet_on", True))
    try:
        daily = int(raw.get("daily_max") or 8)
    except (TypeError, ValueError):
        daily = 8
    routes = raw.get("routes") if isinstance(raw.get("routes"), Mapping) else {}
    return {
        "quiet_on": quiet_on,
        "quiet_start": _hhmm(raw.get("quiet_start"), "22:00"),
        "quiet_end": _hhmm(raw.get("quiet_end"), "07:00"),
        "daily_max": max(1, min(MAX_DAILY, daily)),
        "disabled": sorted({str(k) for k in raw.get("disabled") or [] if str(k) in known}),
        "routes": {str(k): str(v) for k, v in sorted(routes.items()) if str(k) in known and str(v) in ROUTES},
    }


def load(path: Path) -> dict[str, Any] | None:
    """None = chưa lưu lần nào (hoặc file hỏng) → dùng .env."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def save(path: Path, data: dict[str, Any]) -> None:
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".settings.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def reset(path: Path) -> None:
    Path(path).unlink(missing_ok=True)


def effective(env: Mapping[str, str], saved: Mapping[str, Any] | None, kinds: Iterable[str]) -> dict[str, str]:
    """Biến môi trường cho lượt nhắc: .env, đè bằng cài đặt đã lưu trên web (nếu có)."""
    out = dict(env)
    if not saved:
        return out
    s = clean(saved, kinds)
    # giờ yên lặng tắt = khung rỗng (bắt đầu = kết thúc): Policy.quiet() không bao giờ đúng
    out["PROACTIVE_QUIET_HOURS"] = f"{s['quiet_start']}-{s['quiet_end']}" if s["quiet_on"] else "00:00-00:00"
    out["PROACTIVE_DAILY_MAX"] = str(s["daily_max"])
    out["PROACTIVE_DISABLE"] = ",".join(s["disabled"])
    out["PROACTIVE_ROUTES"] = ",".join(f"{k}={v}" for k, v in s["routes"].items())
    return out


def from_env(env: Mapping[str, str], rules: Iterable[Any]) -> dict[str, Any]:
    """Giá trị đang dùng khi chưa lưu trên web (để trang hiện đúng hiện trạng). rules: các Rule (kind, source, route)."""
    from .core import parse_routes

    rules = list(rules)
    known = [r.kind for r in rules]
    quiet = (env.get("PROACTIVE_QUIET_HOURS") or "").split("-")
    start, end = (quiet[0], quiet[1]) if len(quiet) == 2 else ("22:00", "07:00")
    off = {x.strip() for x in (env.get("PROACTIVE_DISABLE") or "").split(",") if x.strip()}
    routes = {r.kind: r.route for r in rules}
    routes.update({k: v for k, v in parse_routes(env.get("PROACTIVE_ROUTES")).items() if k in routes})
    data = clean({"quiet_start": start, "quiet_end": end, "daily_max": env.get("PROACTIVE_DAILY_MAX") or 8,
                  "disabled": [r.kind for r in rules if r.kind in off or r.source in off], "routes": routes}, known)
    data["quiet_on"] = data["quiet_start"] != data["quiet_end"]
    return data


__all__ = ["FILE", "clean", "effective", "from_env", "load", "path_of", "reset", "save"]
