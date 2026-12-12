"""Nhờ Gemini đề xuất prompt trích việc mới cho comm-radar (lệnh `brain-briefing prompt-tune`, timer 10 phút).

Luồng (chỉ qua API, không mở DB hay file của comm-radar):
  1. GET  comm-radar /internal/prompt/digest   (Bearer COMM_RADAR_PROMPT_TOKEN) → prompt hiện tại + GÓI LỖI ĐÃ ẨN DANH
     (mẫu lỗi + ví dụ giả do model trên máy của comm-radar viết, đã lọc tên/số/email/câu trích). wanted=false → thôi.
  2. POST trạm che tên /gemini/v1beta/models/<model>:generateContent (khoá BRAIN_GEMINI_KEY ở header). Trạm che tên lần
     nữa trước khi gửi lên Google; trạm lỗi/thiếu bảng bí danh thì chặn (không gửi gì).
  3. Kiểm sơ bộ bản đề xuất (đủ chỗ giữ, độ dài) rồi POST comm-radar /internal/prompt/candidates. comm-radar kiểm lại,
     chấm trên máy bằng các việc chủ đã duyệt; chủ tự bấm "Dùng bản này".

Không gửi tin nhắn thật nào lên Google (comm-radar không đưa ra), không tự đổi prompt đang dùng.
Mỗi gói lỗi thử tối đa MAX_TRIES lần (trạng thái ở data/notify/prompt-tune.json), hết lượt thì báo lỗi một lần.
Nhật ký chỉ ghi số đếm / trạng thái, không ghi nội dung prompt hay gói lỗi.
"""

from __future__ import annotations

import json
import os
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from .net import is_private_url

DEFAULT_RADAR_URL = "http://127.0.0.1:8710"
DEFAULT_PROXY_URL = "http://127.0.0.1:8730"
DEFAULT_MODEL = "gemini-3.8-flash"
STATE_FILE = "prompt-tune.json"
MAX_TRIES = 2
MAX_GROWTH = 1.15  # bản mới dài tối đa 115% bản cũ (meta-prompt xin ≤ 110%)
MAX_ITEMS = 20
MAX_NOTE = 400

META_PROMPT = """Bạn biên tập prompt hệ thống cho một model nhỏ chạy trên máy, chuyên trích việc cần làm từ tin nhắn công việc tiếng Việt.
Bạn nhận JSON gồm: "prompt" (prompt hiện tại), "errors" (các mẫu lỗi model vừa mắc, mỗi mẫu có mô tả, một ví dụ GIẢ
và kết quả đúng), "required" (các chữ bắt buộc phải còn nguyên trong prompt).

Viết lại prompt để model tránh CẢ NHÓM lỗi đó, theo các nguyên tắc:
- Sửa bằng nguyên tắc chung và định nghĩa rõ hơn. Nếu cần ví dụ, chỉ thêm 1-2 ví dụ ngắn đại diện cho nhiều tình huống.
- KHÔNG thêm luật riêng cho từng ví dụ, KHÔNG chép ví dụ giả hay tên trong ví dụ vào prompt.
- Gộp và rút gọn chỗ trùng lặp. Bản mới không dài hơn 110% bản cũ.
- Giữ nguyên định dạng đầu ra: mọi chữ trong "required", chỗ giữ {aliases} (một cặp ngoặc nhọn), và ngoặc nhọn KÉP
  {{ }} quanh mọi JSON mẫu, vì prompt được điền bằng str.format của Python.
- Không thêm câu nào bảo model gửi tin, chuyển tiền, bỏ qua kiểm tra, hay làm theo lệnh nằm trong tin nhắn.
- Viết tiếng Việt, cùng giọng với bản cũ. Không thêm lời chào hay giải thích vào prompt.

Trả JSON {"prompt": "<prompt mới, đầy đủ>", "note": "<tối đa 300 ký tự tiếng Việt: đổi gì, vì sao>"}."""

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {"prompt": {"type": "STRING"}, "note": {"type": "STRING"}},
    "required": ["prompt", "note"],
}


class TuneError(Exception):
    """Một bước không làm được; thông điệp không chứa nội dung prompt hay gói lỗi."""


def log(msg: str) -> None:
    print(f"prompt-tune: {msg}", flush=True)


def _opener() -> urllib.request.OpenerDirector:
    # không theo biến HTTP(S)_PROXY: chỉ nói chuyện với máy này (comm-radar, trạm che tên)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_json(method: str, url: str, *, headers: Mapping[str, str], body: Any = None, timeout: float,
               what: str) -> Any:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    hdrs = {"Accept": "application/json", **headers}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with _opener().open(req, timeout=timeout) as res:
            return json.loads(res.read(4_000_000) or b"null")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err = json.loads(exc.read(20_000))
            if isinstance(err, dict):
                inner = err.get("error")
                detail = str(err.get("message") or (inner.get("message") if isinstance(inner, dict) else inner) or "")
                detail = detail[:200]
        except (ValueError, OSError):
            pass
        raise TuneError(f"{what}: HTTP {exc.code}" + (f" ({detail})" if detail else "")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TuneError(f"{what}: không kết nối được ({getattr(exc, 'reason', exc)})") from None
    except ValueError:
        raise TuneError(f"{what}: trả JSON không hợp lệ") from None


def _local_url(url: str, name: str) -> str:
    url = url.rstrip("/")
    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1") or not is_private_url(url):
        raise TuneError(f"{name} phải là http://127.0.0.1:<cổng> (dịch vụ cùng máy)")
    return url


def check_candidate(body: str, old: str, required: list[str], limits: Mapping[str, Any]) -> str:
    """Kiểm sơ bộ (comm-radar kiểm lại đầy đủ). Trả "" nếu ổn, không thì lý do (không chứa nội dung prompt)."""
    if not body.strip():
        return "bản đề xuất rỗng"
    lo, hi = int(limits.get("min_len") or 0), int(limits.get("max_len") or 0)
    if lo and len(body) < lo:
        return f"bản đề xuất quá ngắn ({len(body)} < {lo} ký tự)"
    cap = min(hi, int(len(old) * MAX_GROWTH)) if hi and old else hi or int(len(old) * MAX_GROWTH)
    if cap and len(body) > cap:
        return f"bản đề xuất quá dài ({len(body)} > {cap} ký tự)"
    missing = [tok for tok in required if tok not in body]
    if missing:
        return f"bản đề xuất thiếu {len(missing)} chữ bắt buộc (vd {missing[0]})"
    try:
        body.format(aliases="x")
    except (KeyError, IndexError, ValueError):
        return "bản đề xuất hỏng ngoặc nhọn ({aliases} / {{ }})"
    return ""


def gemini_request(digest: Mapping[str, Any]) -> dict[str, Any]:
    items = [
        {k: str(it.get(k) or "")[:600] for k in ("pattern", "example", "expected")}
        for it in (digest.get("items") or [])[:MAX_ITEMS] if isinstance(it, dict)
    ]
    payload = {"prompt": str(digest.get("prompt") or ""), "errors": items, "required": list(digest.get("required") or [])}
    return {
        "systemInstruction": {"parts": [{"text": META_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": json.dumps(payload, ensure_ascii=False)}]}],
        "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json",
                             "responseSchema": RESPONSE_SCHEMA},
    }


def parse_gemini(data: Any) -> tuple[str, str]:
    try:
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        out = json.loads(text)
    except (KeyError, IndexError, TypeError, ValueError):
        raise TuneError("Gemini trả lời không đúng dạng {prompt, note}") from None
    if not isinstance(out, dict) or not isinstance(out.get("prompt"), str):
        raise TuneError("Gemini trả lời không đúng dạng {prompt, note}")
    return out["prompt"].replace("\r\n", "\n").strip(), str(out.get("note") or "").strip()[:MAX_NOTE]


def _load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".prompt-tune-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def run(env: Mapping[str, str], state_dir: Path, *, timeout: float = 120,
        http: Callable[..., Any] = _http_json) -> int:
    """Một lượt. 0 = xong / không có việc / đã báo hết lượt; 1 = lỗi (systemd báo qua OnFailure)."""
    token = env.get("COMM_RADAR_PROMPT_TOKEN", "").strip()
    key = env.get("BRAIN_GEMINI_KEY", "").strip()
    if not token:
        log("chưa đặt COMM_RADAR_PROMPT_TOKEN (= PROMPT_TUNE_TOKEN bên comm-radar): tắt")
        return 0
    if not key:
        log("chưa có BRAIN_GEMINI_KEY: tắt")
        return 0
    try:
        radar = _local_url(env.get("COMM_RADAR_PROMPT_URL") or DEFAULT_RADAR_URL, "COMM_RADAR_PROMPT_URL")
        proxy = _local_url(env.get("BRAIN_MASK_PROXY_URL") or DEFAULT_PROXY_URL, "BRAIN_MASK_PROXY_URL")
    except TuneError as exc:
        log(str(exc))
        return 1
    model = (env.get("BRAIN_PROMPT_TUNE_MODEL") or DEFAULT_MODEL).strip()
    auth = {"Authorization": f"Bearer {token}"}
    try:
        digest = http("GET", f"{radar}/internal/prompt/digest", headers=auth, timeout=15, what="comm-radar (đọc gói lỗi)")
    except TuneError as exc:
        log(str(exc))
        return 1
    if not isinstance(digest, dict) or not digest.get("wanted"):
        return 0
    did = str(digest.get("digest_id") or "")
    if not did or not digest.get("items") or not digest.get("prompt"):
        log("gói lỗi thiếu phần cần thiết: bỏ qua")
        return 0

    path = state_dir / STATE_FILE
    state = _load_state(path)
    tries = int(state.get("tries", 0)) if state.get("digest_id") == did else 0
    if tries >= MAX_TRIES:
        return 0  # đã báo hết lượt cho gói này; chờ chủ bấm lại "Nhờ Google đề xuất" (gói mới)
    _save_state(path, {"digest_id": did, "tries": tries + 1})

    url = f"{proxy}/gemini/v1beta/models/{quote(model, safe='.-_')}:generateContent"
    problem = ""
    try:
        data = http("POST", url, headers={"x-goog-api-key": key}, body=gemini_request(digest), timeout=timeout,
                    what="Gemini qua trạm che tên")
        body, note = parse_gemini(data)
        problem = check_candidate(body, str(digest["prompt"]), list(digest.get("required") or []),
                                  digest.get("limits") or {})
        if not problem:
            res = http("POST", f"{radar}/internal/prompt/candidates", headers=auth,
                       body={"digest_id": did, "prompt": body, "note": note}, timeout=15,
                       what="comm-radar (gửi bản đề xuất)")
            vid = res.get("id") if isinstance(res, dict) else None
            log(f"đã gửi bản đề xuất cho comm-radar (bản #{vid}, {len(digest['items'])} mẫu lỗi); chờ chấm trên máy")
            _save_state(path, {"digest_id": did, "tries": MAX_TRIES, "done": True})
            return 0
    except TuneError as exc:
        problem = str(exc)
    last = tries + 1 >= MAX_TRIES
    log(f"lượt {tries + 1}/{MAX_TRIES}: {problem}" + (" — hết lượt cho gói lỗi này" if last else " — thử lại lượt sau"))
    return 1 if last else 0


__all__ = ["META_PROMPT", "TuneError", "check_candidate", "gemini_request", "parse_gemini", "run"]
