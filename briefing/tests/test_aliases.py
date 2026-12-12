from pathlib import Path

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import yaml

from brain_briefing import main as cli
from brain_briefing.aliases import SyncError, load_display_map, sync_table, to_names

TOKEN = "n" * 32


def test_display_map_and_reverse(tmp_path: Path):
    p = tmp_path / "aliases.yaml"
    p.write_text('entries:\n  - {alias: KH-A, names: ["Anh Hùng", "Hùng"]}\n'
                 '  - {alias: Boss, names: ["Tài"], display: "anh"}\n  - {alias: TÔI, names: []}\n', encoding="utf-8")
    m = load_display_map(p)
    assert m == {"KH-A": "Anh Hùng", "Boss": "anh"}
    assert to_names("• KH-A nhờ Boss gửi báo cáo (boss khác, KH-AB giữ nguyên)", m) == \
        "• Anh Hùng nhờ anh gửi báo cáo (boss khác, KH-AB giữ nguyên)"
    assert to_names("[SĐT KH-A]", m) == "[SĐT Anh Hùng]"


def test_missing_table_keeps_aliases(tmp_path: Path):
    assert load_display_map(tmp_path / "khong-co.yaml") == {}
    assert load_display_map(None) == {}
    assert to_names("KH-A", {}) == "KH-A"


class _FakeCommRadar:
    """GET /internal/aliases của comm-radar (giả): trả self.status + self.body."""

    def __init__(self):
        self.status, self.body, self.seen = 200, {"entries": []}, []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                fake.seen.append((self.path, self.headers.get("Authorization")))
                raw = json.dumps(fake.body, ensure_ascii=False).encode()
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    self.send_response(401)
                    self.end_headers()
                    return
                self.send_response(fake.status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/internal/aliases"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def radar():
    fake = _FakeCommRadar()
    yield fake
    fake.server.shutdown()


def test_sync_copies_table_over_api_and_keeps_old_copy_on_error(tmp_path: Path, radar):
    dest = tmp_path / "data" / "aliases" / "aliases.yaml"
    radar.body = {"entries": [{"alias": "KH-A", "names": ["Anh Hùng"], "phones": ["0901234567"], "emails": []},
                              {"alias": "Boss", "names": ["anh Nam"], "display": "Nam", "la": "bỏ"}]}
    assert sync_table(radar.url, TOKEN, dest) is True
    assert radar.seen[-1] == ("/internal/aliases", f"Bearer {TOKEN}")
    assert oct(dest.stat().st_mode & 0o777) == "0o600"
    assert load_display_map(dest) == {"KH-A": "Anh Hùng", "Boss": "Nam"}
    assert "la:" not in dest.read_text(encoding="utf-8")  # chỉ giữ khoá đã biết
    mtime = dest.stat().st_mtime_ns
    assert sync_table(radar.url, TOKEN, dest) is False and dest.stat().st_mtime_ns == mtime  # không đổi: không ghi lại
    before = dest.read_text(encoding="utf-8")
    for status, words in ((503, "lỗi cú pháp"), (404, "chưa có")):
        radar.status = status
        with pytest.raises(SyncError, match=words):
            sync_table(radar.url, TOKEN, dest)
        assert dest.read_text(encoding="utf-8") == before
    radar.status = 200
    with pytest.raises(SyncError, match="token sai"):
        sync_table(radar.url, "x" * 32, dest)
    with pytest.raises(SyncError, match="COMM_RADAR_NAMES_TOKEN"):
        sync_table(radar.url, "", dest)
    radar.body = {"entries": [{"names": ["thiếu alias"]}]}
    with pytest.raises(SyncError, match="thiếu 'alias'"):
        sync_table(radar.url, TOKEN, dest)
    with pytest.raises(SyncError, match="không kết nối"):
        sync_table("http://127.0.0.1:9/internal/aliases", TOKEN, dest, timeout=2)
    assert dest.read_text(encoding="utf-8") == before


def test_empty_table_is_a_real_table_names_go_as_is(tmp_path: Path, radar):
    """Chưa ai đặt bí danh: comm-radar trả bảng rỗng → chép về bảng rỗng (alias-guard gửi tên nguyên văn, vẫn che SĐT…).
    comm-radar không trả lời được và chưa từng có bản chép → không tạo file (alias-guard chặn gửi model)."""
    dest = tmp_path / "aliases.yaml"
    with pytest.raises(SyncError, match="không kết nối"):
        sync_table("http://127.0.0.1:9/internal/aliases", TOKEN, dest, timeout=2)
    assert not dest.exists()
    radar.body = {"entries": [], "version": 0}
    assert sync_table(radar.url, TOKEN, dest) is True
    assert yaml.safe_load(dest.read_text(encoding="utf-8")) == {"entries": []}
    assert load_display_map(dest) == {}


def test_aliases_sync_command(tmp_path: Path, radar, monkeypatch, capsys):
    dest = tmp_path / "a" / "aliases.yaml"
    radar.body = {"entries": [{"alias": "KH-A", "names": ["Anh Hùng"]}]}
    env = {"CENTRAL_BRAIN_DIR": str(tmp_path), "CENTRAL_BRAIN_ALIASES": str(dest), "COMM_RADAR_ALIASES_URL": radar.url,
           "COMM_RADAR_NAMES_TOKEN": TOKEN}
    monkeypatch.setattr(os, "environ", {**os.environ, **env})
    assert cli.main(["aliases-sync"]) == 0 and dest.is_file()
    radar.status = 503
    assert cli.main(["aliases-sync"]) == 1
    err = capsys.readouterr().err + capsys.readouterr().out
    assert "giữ bản đang có" in err and "Anh Hùng" not in err
