"""Dữ liệu mẫu (scripts/sample_data.py) + server MCP giả (scripts/fake_mcp.py): tất định, đúng schema của app, chạy được
bản tin / nhắc chủ động / check-tokens của chính repo."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
from contextlib import closing, redirect_stdout
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import anyio
import pytest

from brain_briefing import mcpcall, proactive, remind, sources
from brain_briefing.settings import Settings, parse_env_file

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fake_mcp  # noqa: E402
import sample_data  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "mcp"
TZ = ZoneInfo("Asia/Ho_Chi_Minh")


@pytest.fixture(scope="module")
def sample(tmp_path_factory) -> Path:
    return sample_data.build(tmp_path_factory.mktemp("mau") / "data-mau")


@pytest.fixture
def sample_env(sample, monkeypatch) -> dict[str, str]:
    env = parse_env_file(sample / "sample.env")[0] | {"CENTRAL_BRAIN_DIR": str(sample / "brain"),
                                                       "BRIEFING_SOURCES": str(ROOT / "sources.toml")}
    for key in ("TRADE_DIRECTIVE_INVESTOR", "PROACTIVE_CASH_CHATS"):
        monkeypatch.setenv(key, env[key])
    return env


def test_committed_fixtures_match_generator(tmp_path):
    """tests/fixtures/mcp là đầu ra của `python scripts/sample_data.py --fixtures tests/fixtures/mcp` (tất định)."""
    sample_data.write_fixtures(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(p.name for p in FIXTURES.glob("*.json"))
    for path in tmp_path.iterdir():
        assert path.read_text(encoding="utf-8") == (FIXTURES / path.name).read_text(encoding="utf-8"), path.name


def test_fixtures_cover_every_tool_the_code_calls():
    """Mọi tool bản tin (sources.toml) và nhắc chủ động cần đều có kết quả mẫu."""
    _, briefs = sources.load(ROOT / "sources.toml", {})
    needed: dict[str, set[str]] = {}
    for steps in briefs.values():
        for step in steps:
            needed.setdefault(step.server, set()).add(step.tool)
    for server, tools in proactive.required_tools(proactive.RULES).items():
        needed.setdefault(server, set()).update(tools)
    for server, tools in needed.items():
        have = set(json.loads((FIXTURES / f"{server}.json").read_text(encoding="utf-8"))["tools"])
        assert tools <= have, (server, tools - have)


def test_stores_use_app_schema(sample):
    q = remind.Queue(sample / "phone" / "remind.sqlite")  # mở bằng chính lớp của app
    assert [r["key"] for r in q.due(datetime(2026, 12, 14, 9, 30, tzinfo=TZ))] == ["comm-radar-201"]
    with closing(sqlite3.connect(sample / "phone" / "phone.sqlite")) as db:
        tables = {n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"snapshot", "health", "meta"}
    state = proactive.State.load(sample / "notify" / "proactive.json")
    assert state.day == "2026-12-13" and state.marks["leftover"] == "2026-12-13"


def test_phone_store_matches_fixture(sample):
    phone = pytest.importorskip("brain_briefing.phone", reason="cần icalendar/httpx")
    store = phone.Store(sample / "phone" / "phone.sqlite")
    now = datetime(2026, 12, 14, 9, 30, tzinfo=TZ)
    got = phone.agenda(store, phone.GoogleCalendar(()), now, 7)
    want = json.loads((FIXTURES / "phone.json").read_text(encoding="utf-8"))["tools"]["get_agenda"]["responses"][0]
    iphone_only = [e for e in want["result"]["calendar"] if e["source"] == "iPhone"]
    assert [e for e in got["calendar"] if e["source"] == "iPhone"] == iphone_only
    assert got["reminders"] == want["result"]["reminders"]
    with closing(sqlite3.connect(sample / "phone" / "phone.sqlite")) as db:
        ddl = sorted(r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE type='table'"))
    with closing(sqlite3.connect(phone.Store(sample / "x" / "p.sqlite").path)) as db:
        assert ddl == sorted(r[0] for r in db.execute("SELECT sql FROM sqlite_master WHERE type='table'"))


def test_briefing_steps_run_against_fake_servers(sample_env):
    servers, briefs = sources.load(ROOT / "sources.toml", sample_env)
    connect = fake_mcp.inproc_connector(fake_mcp.load_servers(FIXTURES))
    for kind in ("morning", "weekly"):
        out = anyio.run(lambda: mcpcall.run_steps(servers, briefs[kind], connect=connect))
        failed = {o.step.tool: o.error for o in out if not o.ok}
        assert set(failed) <= {"get_market_evaluation"}, failed  # lỗi giả có chủ ý để thử nhánh lỗi


def test_proactive_round_at_fixed_time(sample_env, tmp_path):
    log: list = []
    connect = fake_mcp.inproc_connector(fake_mcp.load_servers(FIXTURES, log))
    servers, _ = sources.load(ROOT / "sources.toml", sample_env)
    settings = Settings.from_env(sample_env | {"CENTRAL_BRAIN_NOTIFY_DIR": str(tmp_path)})
    now = datetime.combine(sample_data.BASE_DATE, time(9, 30), tzinfo=TZ)
    sent: list[tuple[str, str]] = []

    async def send(text, title):
        sent.append((title, text))

    n = anyio.run(lambda: proactive.run(servers, settings, now, proactive.Policy(), lambda t: t, connect=connect,
                                        send=send))
    titles = {t for t, _ in sent}
    assert n == len(sent) and {"⏰ Việc sắp tới hạn", "⚠️ Trùng lịch", "📈 Canh giá: lệnh MUA",
                                "📦 THP: CP phân bổ về TK"} <= titles
    assert all(not mcpcall.WRITE_NAME.match(tool) for _, tool, _ in log)  # nhắc chủ động không gọi tool ghi


def test_check_tokens_read_servers_pass(sample_env, monkeypatch):
    from brain_briefing import main as cli

    monkeypatch.setattr(mcpcall, "http_connect", fake_mcp.inproc_connector(fake_mcp.load_servers(FIXTURES)))
    for key, value in sample_env.items():
        monkeypatch.setenv(key, value)
    out = io.StringIO()
    with redirect_stdout(out):
        anyio.run(cli._check_tokens, Settings.from_env(sample_env), ["comm-radar"])
    lines = out.getvalue().splitlines()
    for name in ("comm-radar", "finwealth", "private-finance", "health", "thp", "phone"):
        assert any(line.startswith(f"✓ {name}:") for line in lines), (name, lines)
