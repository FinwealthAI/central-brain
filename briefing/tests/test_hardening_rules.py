"""Quy tắc tĩnh của deploy/hardening_check.py (không cần Node/OpenClaw): đồng bộ config ↔ sources.toml ↔ WRITE_VERBS."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy"))
import hardening_check as hc  # noqa: E402

from brain_briefing import mcpcall, sources  # noqa: E402

CFG = {"mcp": {"servers": {
    "a": {"url": "${A_MCP_URL}", "headers": {"Authorization": "Bearer ${A_TOKEN}"}},
    "b": {"url": "http://127.0.0.1:8710/mcp", "headers": {"Authorization": "Bearer ${B_TOKEN}"}},
}}}


def _sources(tmp_path, text):
    p = tmp_path / "sources.toml"
    p.write_text(text, encoding="utf-8")
    return p


def _run(cfg, path):
    rep = hc.Report()
    hc.check_sources_match(rep, cfg, path)
    return rep.failed


def test_sources_match_ok(tmp_path, capsys):
    p = _sources(tmp_path, '[servers.a]\nurl_env = "A_MCP_URL"\ntoken_env = "A_TOKEN"\n'
                           '[servers.b]\nurl = "http://127.0.0.1:8710/mcp"\ntoken_env = "B_TOKEN"\n')
    assert _run(CFG, p) == 0


@pytest.mark.parametrize("text", [
    '[servers.a]\nurl_env = "A_MCP_URL"\ntoken_env = "A_TOKEN"\n',  # thiếu b → check-tokens không kiểm
    '[servers.a]\nurl_env = "A_MCP_URL"\ntoken_env = "A_FULL_TOKEN"\n'  # OpenClaw gửi token khác token được kiểm
    '[servers.b]\nurl = "http://127.0.0.1:8710/mcp"\ntoken_env = "B_TOKEN"\n',
    '[servers.a]\nurl_env = "A_MCP_URL"\ntoken_env = "A_TOKEN"\n'
    '[servers.b]\nurl = "http://127.0.0.1:9999/mcp"\ntoken_env = "B_TOKEN"\n',  # khác URL
])
def test_sources_mismatch_fails(tmp_path, text):
    assert _run(CFG, _sources(tmp_path, text)) >= 1


def test_repo_config_matches_repo_sources():
    """openclaw.json thật (JSON5 → đọc thô các khối server) khớp sources.toml thật."""
    text = (ROOT / "config" / "openclaw.json").read_text(encoding="utf-8")
    block = text[text.index("servers: {"):]
    names = re.findall(r'^\s{6}"?([a-z][a-z-]*)"?: \{\s*$', block, re.M)
    urls = re.findall(r'^\s{8}url: "([^"]+)"', block, re.M)
    auths = re.findall(r'Authorization: "Bearer \$\{([A-Z0-9_]+)\}"', block)
    assert len(names) == len(urls) == len(auths) >= 5
    cfg = {"mcp": {"servers": {n: {"url": u, "headers": {"Authorization": f"Bearer ${{{a}}}"}}
                               for n, u, a in zip(names, urls, auths)}}}
    assert _run(cfg, ROOT / "briefing" / "sources.toml") == 0
    assert hc.mcp_url_vars(cfg) >= {"PRIVATE_FINANCE_MCP_URL", "HEALTH_MCP_URL", "THP_MCP_URL"}


def test_deny_patterns_cover_every_write_verb():
    text = (ROOT / "config" / "openclaw.json").read_text(encoding="utf-8")
    deny = set(re.findall(r'"(\*__[a-z]+(?:_\*)?)"', text))
    assert hc.MCP_WRITE_DENY <= deny
    assert {"*__approve_*", "*__approve", "*__write"} <= hc.MCP_WRITE_DENY
    assert all(mcpcall.WRITE_NAME.match(f"{v}_x") and mcpcall.WRITE_NAME.match(v) for v in mcpcall.WRITE_VERBS)


def test_list_tools_reads_every_page():
    pages = {None: (["t1", "t2"], "c1"), "c1": (["propose_x"], "c2"), "c2": (["t3"], None)}

    class FakeClient:
        async def list_tools(self, cursor=None):
            names, nxt = pages[cursor]
            return SimpleNamespace(tools=[SimpleNamespace(name=n) for n in names], next_cursor=nxt)

    class Ctx:
        async def __aenter__(self):
            return FakeClient()

        async def __aexit__(self, *exc):
            return False

    server = sources.Server("x", "http://127.0.0.1:1/mcp", "t" * 32)
    tools = anyio.run(lambda: mcpcall.list_tools(server, connect=lambda s, t: Ctx()))
    assert [t.name for t in tools] == ["t1", "t2", "propose_x", "t3"]  # tool ghi ở trang 2 vẫn bị thấy

    pages.clear()
    pages.update({None: (["a"], "loop"), "loop": (["a"], "loop")})
    with pytest.raises(RuntimeError, match="quá"):
        anyio.run(lambda: mcpcall.list_tools(server, connect=lambda s, t: Ctx()))
