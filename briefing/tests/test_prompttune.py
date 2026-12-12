"""prompt-tune: đọc gói lỗi từ comm-radar giả, gọi "Gemini" giả qua địa chỉ trạm, gửi bản đề xuất về. Dữ liệu giả."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from brain_briefing import prompttune as pt

REQUIRED = ["{aliases}", "new_task", "title"]
OLD = "Trích việc từ tin nhắn. Bí danh: {aliases}. Loại: new_task. Trường: title. " + "Giải thích thêm. " * 60 + \
      'Không có thì trả {{"items": []}}.'
NEW = OLD.replace("Giải thích thêm.", "Nguyên tắc chung rõ hơn.", 5)
TOKEN = "t" * 32
KEY = "AIzaFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKEFAKE"


class Fake:
    def __init__(self) -> None:
        self.digest = {"wanted": True, "digest_id": "abc123", "prompt": OLD, "required": REQUIRED,
                       "limits": {"min_len": 100, "max_len": 16000},
                       "items": [{"pattern": "Lời chào bị coi là việc", "example": "Chào Bạn Giả A",
                                  "expected": "không có việc"}]}
        self.gemini_text = json.dumps({"prompt": NEW, "note": "gộp luật chào hỏi"})
        self.posted: list[dict] = []
        self.gemini_calls: list[dict] = []


@pytest.fixture
def fake():
    state = Fake()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # noqa: D401
            pass

        def _send(self, code: int, obj: object) -> None:
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/internal/prompt/digest":
                if self.headers.get("authorization") != f"Bearer {TOKEN}":
                    return self._send(401, {"error": "unauthorized"})
                return self._send(200, state.digest)
            self._send(404, {})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            if self.path == "/internal/prompt/candidates":
                assert self.headers.get("authorization") == f"Bearer {TOKEN}"
                state.posted.append(body)
                return self._send(200, {"ok": True, "id": 3})
            if self.path.startswith("/gemini/v1beta/models/gemini-3.8-flash:generateContent"):
                assert self.headers.get("x-goog-api-key") == KEY and "key=" not in self.path
                state.gemini_calls.append(body)
                return self._send(200, {"candidates": [{"content": {"parts": [{"text": state.gemini_text}]}}]})
            self._send(404, {})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{srv.server_port}"
    yield state
    srv.shutdown()


def _env(fake):
    return {"COMM_RADAR_PROMPT_TOKEN": TOKEN, "BRAIN_GEMINI_KEY": KEY, "COMM_RADAR_PROMPT_URL": fake.url,
            "BRAIN_MASK_PROXY_URL": fake.url}


def test_full_flow_posts_candidate(fake, tmp_path, capsys):
    assert pt.run(_env(fake), tmp_path) == 0
    assert fake.posted == [{"digest_id": "abc123", "prompt": NEW, "note": "gộp luật chào hỏi"}]
    req = fake.gemini_calls[0]
    sent = json.loads(req["contents"][0]["parts"][0]["text"])
    assert sent["prompt"] == OLD and sent["errors"][0]["pattern"] == "Lời chào bị coi là việc"
    assert "KHÔNG thêm luật riêng cho từng ví dụ" in req["systemInstruction"]["parts"][0]["text"]
    assert req["generationConfig"]["responseMimeType"] == "application/json"
    out = capsys.readouterr().out
    assert "Giải thích" not in out and "Chào Bạn Giả" not in out  # nhật ký không có nội dung
    # chạy lại cùng gói: không gọi Gemini nữa
    assert pt.run(_env(fake), tmp_path) == 0
    assert len(fake.gemini_calls) == 1


def test_nothing_wanted_or_disabled(fake, tmp_path):
    fake.digest = {"wanted": False}
    assert pt.run(_env(fake), tmp_path) == 0
    assert pt.run({**_env(fake), "COMM_RADAR_PROMPT_TOKEN": ""}, tmp_path) == 0
    assert pt.run({**_env(fake), "BRAIN_GEMINI_KEY": ""}, tmp_path) == 0
    assert not fake.gemini_calls


def test_bad_candidate_retries_then_gives_up(fake, tmp_path):
    fake.gemini_text = json.dumps({"prompt": NEW.replace("{aliases}", "bí danh"), "note": ""})
    assert pt.run(_env(fake), tmp_path) == 0      # lượt 1: thử lại sau
    assert pt.run(_env(fake), tmp_path) == 1      # lượt 2: hết lượt, báo lỗi
    assert pt.run(_env(fake), tmp_path) == 0      # gói này không thử nữa
    assert len(fake.gemini_calls) == 2 and not fake.posted
    fake.digest["digest_id"] = "def456"           # chủ bấm lại → gói mới, thử lại
    pt.run(_env(fake), tmp_path)
    assert len(fake.gemini_calls) == 3


def test_wrong_token_and_remote_urls(fake, tmp_path):
    assert pt.run({**_env(fake), "COMM_RADAR_PROMPT_TOKEN": "x" * 32}, tmp_path) == 1
    assert pt.run({**_env(fake), "BRAIN_MASK_PROXY_URL": "https://generativelanguage.googleapis.com"}, tmp_path) == 1
    assert pt.run({**_env(fake), "COMM_RADAR_PROMPT_URL": "http://10.0.0.5:8710"}, tmp_path) == 1
    assert not fake.gemini_calls


def test_check_candidate():
    lim = {"min_len": 100, "max_len": 16000}
    assert pt.check_candidate(NEW, OLD, REQUIRED, lim) == ""
    assert "thiếu" in pt.check_candidate(NEW.replace("new_task", "x"), OLD, REQUIRED, lim)
    assert "quá dài" in pt.check_candidate(NEW + "x" * len(OLD), OLD, REQUIRED, lim)
    assert "quá ngắn" in pt.check_candidate("{aliases} new_task title", OLD, REQUIRED, lim)
    assert "ngoặc" in pt.check_candidate(NEW.replace('{{"items"', '{"items"'), OLD, REQUIRED, lim)


def test_parse_gemini_rejects_odd_shapes():
    with pytest.raises(pt.TuneError):
        pt.parse_gemini({"candidates": []})
    with pytest.raises(pt.TuneError):
        pt.parse_gemini({"candidates": [{"content": {"parts": [{"text": "không phải json"}]}}]})
