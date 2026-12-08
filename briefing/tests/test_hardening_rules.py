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


# ------------------------------------------------------------------ model: Gemini + cục bộ, alias-guard bắt buộc
def _models_cfg(**over):
    cfg = {
        "models": {"providers": {
            "google": {"baseUrl": hc.GEMINI_BASE, "apiKey": "${BRAIN_GEMINI_KEY}"},
            "google-api": {"baseUrl": hc.GEMINI_BASE, "apiKey": "${BRAIN_GEMINI_KEY}"},
            "lmstudio": {"baseUrl": "http://127.0.0.1:1234/v1"},
        }},
        "agents": {"defaults": {
            "systemAgent": {"agentId": "main"},
            "model": {"primary": "google/gemini-4-hydrogen", "fallbacks": ["lmstudio/q"]},
            "utilityModel": {"primary": "lmstudio/q", "fallbacks": []},
            "compaction": {"model": "google/gemini-3.8-flash"},
            "modelPolicy": {"allow": ["google/gemini-4-hydrogen", "google/gemini-3.8-flash",
                                      "google-api/gemini-3.5-flash-lite", "lmstudio/*"]},
        }, "ownership": "explicit", "entries": {
            "main": {},
            "noibo": {"model": {"primary": "lmstudio/q", "fallbacks": []}, "utilityModel": {"primary": "lmstudio/q"},
                      "modelPolicy": {"allow": ["lmstudio/*"]}, "tools": {"deny": ["write", "edit"]}},
            "agy": {"runtime": {"type": "acp", "acp": {"agent": "agy", "backend": "acpx"}}, "tools": {"deny": ["*"]}},
        }},
        "acp": {"enabled": True, "backend": "acpx", "defaultAgent": "agy", "allowedAgents": ["agy"]},
        "bindings": [],
        "plugins": {"load": {"paths": [hc.ALIAS_PLUGIN_PATH]}, "entries": {
            "memory-core": {"config": {}},
            "alias-guard": {"enabled": True, "hooks": {"allowModelRequest": True, "allowConversationAccess": True}},
            "acpx": {"enabled": True, "config": {
                "permissionMode": "approve-reads",
                "nonInteractivePermissions": "deny",
                "openClawToolsMcpBridge": False,
                "pluginToolsMcpBridge": False,
                "nativeAgents": {"opencode": False, "qwen": False},
                "agentProcessEnvAllow": ["AGY_ACP_BRIDGE_TOKEN", "AGY_ACP_BRIDGE_PORT"],
                "agents": {"agy": {"command": hc.ACP_PROXY_CMD, "args": []}},
            }},
        }},
    }
    for path, value in over.items():
        node = cfg
        keys = path.split("__")
        for k in keys[:-1]:
            node = node[k]
        if value is None:
            node.pop(keys[-1])
        else:
            node[keys[-1]] = value
    return cfg


def _models_failed(cfg):
    rep = hc.Report()
    hc.check_models(rep, cfg)
    hc.check_acp(rep, cfg)
    return rep.failed


def test_models_gemini_with_alias_guard_ok():
    assert _models_failed(_models_cfg()) == 0


def test_models_local_only_ok():
    cfg = _models_cfg(models__providers={"lmstudio": {"baseUrl": "http://127.0.0.1:1234/v1"}})
    cfg["agents"]["defaults"].update(model={"primary": "lmstudio/q", "fallbacks": []}, modelPolicy={"allow": ["lmstudio/*"]})
    cfg["agents"]["defaults"].pop("compaction")
    cfg["agents"].pop("entries")
    cfg["plugins"]["entries"].pop("alias-guard")
    assert _models_failed(cfg) == 0


@pytest.mark.parametrize("over", [
    {"agents__defaults__utilityModel": "google/gemini-3.8-flash"},          # tác vụ phụ không qua hook
    {"agents__defaults__utilityModel": None},                                # trống → dùng model chính (Gemini)
    {"agents__defaults__model": {"primary": "google/gemini-4-hydrogen", "fallbacks": ["google/gemini-3.8-flash"]}},
    {"agents__defaults__modelPolicy": {"allow": ["google/*", "lmstudio/*"]}},
    {"plugins__entries__alias-guard": {"enabled": True, "hooks": {"allowModelRequest": False}}},
    {"plugins__load": {"paths": ["/tmp/x"]}},
    {"models__providers__google": {"baseUrl": "https://proxy.example/v1beta", "apiKey": "${BRAIN_GEMINI_KEY}"}},
    {"models__providers__google": {"baseUrl": hc.GEMINI_BASE, "apiKey": "AIzaLITERAL"}},
    {"models__providers__openai": {"baseUrl": "https://api.openai.com/v1"}},
    {"models__providers__lmstudio": {"baseUrl": "https://lmstudio.example.com/v1"}},
    {"plugins__entries__memory-core": {"hooks": {"allowConversationAccess": True}}},  # plugin khác đọc hội thoại
    # chia tầng / agent noibo
    {"agents__defaults__modelPolicy": {"allow": ["google/gemini-4-hydrogen", "lmstudio/*"]}},  # thiếu tầng nhanh
    {"agents__defaults__decisionModel": "google/gemini-decision-1"},
    {"agents__defaults__experimental": {"decisionAssistance": True}},
    {"agents__entries__noibo__model": {"primary": "lmstudio/q", "fallbacks": ["google/gemini-4-hydrogen"]}},
    {"agents__entries__noibo__model": {"primary": "google/gemini-4-hydrogen", "fallbacks": []}},
    {"agents__entries__noibo__model": "lmstudio/q"},
    {"agents__entries__noibo__modelPolicy": {"allow": ["lmstudio/*", "google/gemini-4-hydrogen"]}},
    {"agents__entries__noibo__utilityModel": None},
    {"agents__entries__noibo__tools": {"deny": ["write"]}},
    {"agents__entries__khac": {}},
    {"agents__ownership": None},
    {"agents__defaults__systemAgent": {"agentId": "noibo"}},
    {"bindings": [{"agentId": "noibo", "match": {"channel": "telegram", "accountId": "*"}}]},
    {"bindings": None},
    # ACP / agy isolation
    {"agents__entries__agy__tools": {"deny": ["write"]}},
    {"agents__entries__agy__runtime": {"type": "embedded"}},
    {"plugins__entries__acpx__config__openClawToolsMcpBridge": True},
    {"plugins__entries__acpx__config__permissionMode": "invalid"},
    {"plugins__entries__acpx__config__agentProcessEnvAllow": ["BRAIN_GEMINI_KEY"]},
    {"acp__allowedAgents": ["agy", "claude"]},
])
def test_models_violations_fail(over):
    assert _models_failed(_models_cfg(**over)) >= 1


def test_gemini_key_formats():
    ok = ["AIza" + "a" * 35, "AQ." + "Ab8RN6_x-" + "z" * 41]
    bad = ["AIza" + "a" * 34, "AQ.short", "ya29.token", "AQ." + "a" * 50 + " "]
    assert all(hc.GEMINI_KEY.fullmatch(k) for k in ok)
    assert not any(hc.GEMINI_KEY.fullmatch(k) for k in bad)


def test_router_fast_model_read_from_plugin():
    assert hc.router_fast_model() == "google-api/gemini-3.5-flash-lite"
