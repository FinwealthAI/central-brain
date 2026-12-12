"""Bí danh → tên hiển thị cho bản tin (chiều ngược của comm-radar/central-brain alias-guard).

Dữ liệu MCP đã ẩn danh (KH-A, Boss…); bản tin chỉ gửi cho CHỦ qua Telegram nên đổi lại tên cho dễ đọc.
Bảng: biến CENTRAL_BRAIN_ALIASES (systemd đặt), chạy tay thì BRAIN_ALIASES_FILE trong .env, mặc định
data/aliases/aliases.yaml — BẢN CHÉP của central-brain, lấy từ comm-radar qua API (sync_table, lệnh aliases-sync).
central-brain không đọc thẳng file của comm-radar (quy tắc: thành phần chỉ nói chuyện với nhau qua API/MCP).
Không đọc được bảng → giữ nguyên bí danh (an toàn: không chặn bản tin).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import yaml

DEFAULT_ALIASES_URL = "http://127.0.0.1:8710/internal/aliases"
HEADER = ("# BẢN CHÉP từ comm-radar (GET /internal/aliases) — brain-briefing aliases-sync ghi đè mỗi 2 phút.\n"
          "# Đừng sửa tay: sửa ở trang /aliases của comm-radar (bảng bí danh chung của cả 4 dự án).\n")


class SyncError(Exception):
    """Không chép được bảng; bản đang có (nếu có) được giữ nguyên."""


def _clean_table(data: object) -> list[dict]:
    """Kiểm dạng bảng nhận về (cùng luật parseTable của alias-guard); chỉ giữ các khoá đã biết."""
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise SyncError("comm-radar trả dữ liệu không đúng dạng (thiếu 'entries')")
    out = []
    for i, raw in enumerate(data["entries"], start=1):
        if not isinstance(raw, dict) or not isinstance(raw.get("alias"), str) or not raw["alias"].strip():
            raise SyncError(f"comm-radar trả mục {i} thiếu 'alias'")
        entry: dict = {"alias": raw["alias"].strip()}
        for key in ("names", "phones", "emails"):
            value = raw.get(key) or []
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                raise SyncError(f"comm-radar trả mục {i}: '{key}' không phải danh sách chữ")
            if value:
                entry[key] = value
        if isinstance(raw.get("display"), str) and raw["display"].strip():
            entry["display"] = raw["display"].strip()
        out.append(entry)
    return out


def sync_table(url: str, token: str, dest: Path, *, timeout: float = 10) -> bool:
    """Chép bảng bí danh từ comm-radar về dest (ghi nguyên tử, quyền 600). Trả True nếu file đổi.
    Bảng rỗng là bảng thật: chưa ai đặt bí danh thì tên được gửi nguyên văn (thứ tự che tên: bảng chung → tên thật; central-
    brain không có bảng riêng). Lỗi → SyncError, file cũ giữ nguyên (alias-guard vẫn dùng bản gần nhất; chưa từng có
    bản nào thì chặn gửi model, vì không biết chủ đã đặt bí danh gì)."""
    if not token:
        raise SyncError("chưa đặt COMM_RADAR_NAMES_TOKEN (cùng giá trị NAMES_TOKEN bên comm-radar)")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:  # noqa: S310 (địa chỉ nội bộ do .env đặt)
            data = json.loads(res.read(2_000_000))
    except urllib.error.HTTPError as exc:
        reason = {401: "token sai (COMM_RADAR_NAMES_TOKEN phải bằng NAMES_TOKEN bên comm-radar)",
                  404: "comm-radar chưa có bảng bí danh dùng được (aliases.yaml cũ lỗi cú pháp; mở trang /aliases bên comm-radar)",
                  503: "bảng bí danh bên comm-radar đang lỗi cú pháp (bản comm-radar cũ)"}.get(exc.code, f"HTTP {exc.code}")
        raise SyncError(f"comm-radar từ chối: {reason}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SyncError(f"không kết nối được comm-radar ({url}): {getattr(exc, 'reason', exc)}") from None
    except ValueError:
        raise SyncError("comm-radar trả JSON không hợp lệ") from None
    text = HEADER + yaml.safe_dump({"entries": _clean_table(data)}, allow_unicode=True, sort_keys=False)
    if dest.is_file() and dest.read_text(encoding="utf-8") == text:
        return False  # không đổi: giữ mtime để alias-guard khỏi nạp lại
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".aliases-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)  # thay cả file: alias-guard (gắn cả thư mục) thấy bản mới
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True

_W = r"[^\W]"  # chữ/số Unicode (gồm chữ có dấu)


def load_display_map(path: Path | None) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict[str, str] = {}
    for raw in data.get("entries") or []:
        if not isinstance(raw, dict):
            continue
        alias = str(raw.get("alias") or "").strip()
        names = [str(n).strip() for n in raw.get("names") or [] if str(n).strip()]
        display = str(raw.get("display") or "").strip() or (names[0] if names else alias)
        if alias and display != alias:
            out[alias] = display
    return out


def to_names(text: str, mapping: dict[str, str]) -> str:
    """Đúng hoa/thường, nguyên từ: "KH-A" → "Anh Hùng"; không đụng "boss" viết thường trong câu."""
    if not mapping or not text:
        return text
    pattern = re.compile(rf"(?<!{_W})(" + "|".join(re.escape(a) for a in sorted(mapping, key=len, reverse=True))
                         + rf")(?!{_W})")
    return pattern.sub(lambda m: mapping[m.group(1)], text)
