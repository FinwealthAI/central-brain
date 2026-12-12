"""Danh mục dữ liệu cần lưu (storeflows.py) + luật nhắc chủ động "store": chỉ luồng ghi CÓ THẬT, không gọi tool ghi."""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import anyio

from brain_briefing import mcpcall, sources, storeflows
from brain_briefing.proactive.rules import store

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fake_mcp  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "mcp"
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
TOKEN = "s" * 32
ENV = {"WALLET_MCP_URL": "http://127.0.0.1:18790/mcp", "WALLET_WRITE_MCP_TOKEN": "w" * 32,
       "HEALTH_MCP_URL": "http://127.0.0.1:18765/mcp", "HEALTH_WRITE_MCP_TOKEN": "h" * 32}


def _servers(env=ENV):
    servers, _ = sources.load(ROOT / "sources.toml", env)
    return servers


def _tool(name):
    return SimpleNamespace(name=name, annotations=SimpleNamespace(read_only_hint=False, destructive_hint=None))


def test_catalog_keeps_only_flows_with_real_write_tools():
    servers = _servers()
    full = {"private-finance-write": [_tool(n) for n in ("propose_transactions", "confirm_proposal",
                                                         "propose_card_statement")],
            "health-write": [_tool("prepare_import")]}                         # thiếu commit_import → bỏ phiếu khám
    keys = [k["key"] for k in storeflows.build_catalog(servers, full)]
    assert keys == ["wallet.transaction", "wallet.account_statement", "wallet.card_statement"]
    # thiếu tool chốt (confirm_proposal) → không có luồng nào của ví
    assert storeflows.build_catalog(servers, {"private-finance-write": [_tool("propose_transactions")]}) == []
    # sources.toml không cho phép tool đó → bỏ, dù server có khai báo
    narrow = dict(servers)
    narrow["private-finance-write"] = sources.Server("private-finance-write", "http://x", "t", frozenset({"confirm_proposal"}))
    assert storeflows.build_catalog(narrow, full) == []


def test_every_flow_names_a_write_tool_allowed_in_sources_toml():
    servers = _servers()
    for f in storeflows.FLOWS:
        assert {f.tool, f.confirm} <= servers[f.server].write_tools, f.key
        assert mcpcall.WRITE_NAME.match(f.tool) and mcpcall.WRITE_NAME.match(f.confirm)


def test_run_lists_tools_only_and_posts(monkeypatch):
    calls: list = []
    connect = fake_mcp.inproc_connector(fake_mcp.load_servers(FIXTURES, calls))
    posted: list = []

    def post(url, token, body):
        posted.append((url, token, body))
        return 200, {"ok": True}

    rc = anyio.run(lambda: storeflows.run({"COMM_RADAR_STORE_TOKEN": TOKEN}, _servers(), connect=connect, post=post))
    assert rc == 0
    [(url, token, body)] = posted
    assert url == storeflows.DEFAULT_CATALOG_URL and token == TOKEN
    assert [k["key"] for k in body["kinds"]] == [f.key for f in storeflows.FLOWS]
    assert all(c[1] != "call" for c in calls if isinstance(c, tuple)) and not any("propose" in str(c) for c in calls)


def test_run_without_health_token_drops_health_and_failed_listing_keeps_old(monkeypatch):
    connect = fake_mcp.inproc_connector(fake_mcp.load_servers(FIXTURES))
    posted: list = []
    env = {k: v for k, v in ENV.items() if k != "HEALTH_WRITE_MCP_TOKEN"}
    rc = anyio.run(lambda: storeflows.run({"COMM_RADAR_STORE_TOKEN": TOKEN}, _servers(env), connect=connect,
                                          post=lambda u, t, b: posted.append(b) or (200, {})))
    assert rc == 0 and all(k["target"] == "wallet" for k in posted[0]["kinds"])

    broken = fake_mcp.inproc_connector({})                                    # server tắt
    posted.clear()
    rc = anyio.run(lambda: storeflows.run({"COMM_RADAR_STORE_TOKEN": TOKEN}, _servers(), connect=broken,
                                          post=lambda u, t, b: posted.append(b) or (200, {})))
    assert rc == 1 and posted == []
    assert anyio.run(lambda: storeflows.run({}, _servers(), connect=broken)) == 0          # tắt khi thiếu token
    bad = {"COMM_RADAR_STORE_TOKEN": TOKEN, "COMM_RADAR_STORE_CATALOG_URL": "https://example.com/x"}
    assert anyio.run(lambda: storeflows.run(bad, _servers(), connect=broken)) == 1


# ------------------------------------------------------------------ luật nhắc chủ động
ROW = {"id": 7, "state": "ready", "kind": "wallet.transaction", "target": "wallet", "tool": "propose_transactions",
       "title": "Thanh toán tiền điện", "facts": [{"name": "amount", "value": "1.250.000 VND"}],
       "needs_document": False, "platform": "gmail", "chat": "NH-01", "time": "2026-12-05 09:15"}


def test_store_items_text_and_checks():
    now = datetime(2026, 12, 11, 9, 0, tzinfo=TZ)
    rows = [ROW,
            {**ROW, "id": 8, "tool": "propose_delete_transactions"},             # không khớp luồng → trả lại
            {**ROW, "id": 9, "kind": "wallet.loan"},
            {**ROW, "id": 10, "title": "[chưa ẩn danh xong — hỏi lại sau ít phút]"},  # lượt sau
            {**ROW, "id": 11, "kind": "health.medical_record", "target": "health", "tool": "prepare_import",
             "needs_document": True, "facts": []}]
    items, back = store.store_items(rows, now)
    assert back == [8, 9]
    assert [i.key for i in items] == ["store:7", "store:11"]
    assert "số tiền 1.250.000 VND" in items[0].text and "propose_transactions" in items[0].text
    assert not items[0].urgent and "#7" in items[0].text
    assert "hồ sơ sức khoẻ" in items[1].text and "gửi tệp" in items[1].text


def test_store_report_posts_and_skips_on_dry_run(monkeypatch):
    posted: list = []
    monkeypatch.setattr(store, "_post", lambda url, token, iid, state, note="": posted.append((iid, state)) or True)
    opts = {"store_url": "http://127.0.0.1:8710/internal/store-items", "store_token": TOKEN}
    anyio.run(store.report, opts, [7], [8])
    assert posted == [(7, "asked"), (8, "skipped")]
    posted.clear()
    anyio.run(store.report, {**opts, "dry_run": True}, [7], [8])
    anyio.run(store.report, {}, [7], [8])
    assert posted == []
