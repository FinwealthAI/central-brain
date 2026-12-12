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


def test_write_tools_in_include_must_be_declared(tmp_path):
    cfg = {"mcp": {"servers": {"a": {"url": "${A_MCP_URL}", "headers": {"Authorization": "Bearer ${A_TOKEN}"},
                                     "toolFilter": {"include": ["get_x", "set_receive_date", "run_daily_report"]}}}}}
    base = '[servers.a]\nurl_env = "A_MCP_URL"\ntoken_env = "A_TOKEN"\n'
    assert _run(cfg, _sources(tmp_path, base)) == 1                                   # set_ chưa khai báo
    assert _run(cfg, _sources(tmp_path, base + 'write_tools = ["set_receive_date", "run_daily_report"]\n')) == 0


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
    assert hc.mcp_url_vars(cfg) >= {"WALLET_MCP_URL", "HEALTH_MCP_URL", "THP_MCP_URL"}


def test_repo_config_has_no_write_verb_deny_list():
    """Đã bỏ 90 mẫu chặn theo động từ: toolFilter.include là danh sách trắng, hành động đi qua thẻ duyệt alias-guard."""
    text = (ROOT / "config" / "openclaw.json").read_text(encoding="utf-8")
    assert not re.findall(r'"\*__[a-z]+', text)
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
            "google": {"baseUrl": hc.PROXY_GEMINI_BASE, "apiKey": "${BRAIN_GEMINI_KEY}"},
            "google-api": {"baseUrl": hc.PROXY_GEMINI_BASE, "apiKey": "${BRAIN_GEMINI_KEY}"},
            "lmstudio": {"baseUrl": hc.PROXY_LOCAL_PREFIX + "lmstudio/v1"},
        }},
        "agents": {"defaults": {
            "systemAgent": {"agentId": "main"},
            "model": {"primary": "google/gemini-4-hydrogen", "fallbacks": ["lmstudio/q"]},
            "utilityModel": {"primary": "lmstudio/q", "fallbacks": []},
            "compaction": {"model": "google/gemini-3.8-flash"},
            "modelPolicy": {"allow": ["google/gemini-4-hydrogen", "google/gemini-3.8-flash", "lmstudio/*"]},
        }, "ownership": "explicit", "entries": {"main": {}}},
        "acp": {"enabled": False},
        "bindings": [],
        "plugins": {"load": {"paths": [hc.ALIAS_PLUGIN_PATH]}, "entries": {
            "memory-core": {"config": {}},
            "alias-guard": {"enabled": True, "hooks": {"allowModelRequest": True, "allowConversationAccess": True}},
            "acpx": {"enabled": False},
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
    return rep.failed


def test_models_gemini_with_alias_guard_ok():
    assert _models_failed(_models_cfg()) == 0


def test_models_local_only_ok():
    cfg = _models_cfg(models__providers={"lmstudio": {"baseUrl": hc.PROXY_LOCAL_PREFIX + "lmstudio/v1"}})
    cfg["agents"]["defaults"].update(model={"primary": "lmstudio/q", "fallbacks": []}, modelPolicy={"allow": ["lmstudio/*"]})
    cfg["agents"]["defaults"].pop("compaction")
    cfg["agents"].pop("entries")
    assert _models_failed(cfg) == 0


def test_models_utility_gemini_ok_through_proxy():
    """Tác vụ phụ không qua hook alias-guard nhưng vẫn qua trạm che tên (Gemini bắt buộc trỏ vào trạm)."""
    assert _models_failed(_models_cfg(agents__defaults__utilityModel="google/gemini-3.8-flash")) == 0


@pytest.mark.parametrize("over", [
    {"agents__defaults__utilityModel": None},                                # trống → dùng model chính (Gemini)
    {"agents__defaults__model": {"primary": "google/gemini-4-hydrogen", "fallbacks": ["google/gemini-3.8-flash"]}},
    {"agents__defaults__modelPolicy": {"allow": ["google/*", "lmstudio/*"]}},
    {"plugins__entries__alias-guard": {"enabled": True, "hooks": {"allowModelRequest": False}}},
    {"plugins__entries__alias-guard": {"enabled": False}},                   # không còn thẻ duyệt hành động
    {"plugins__load": {"paths": ["/tmp/x"]}},
    {"models__providers__google": {"baseUrl": "https://proxy.example/v1beta", "apiKey": "${BRAIN_GEMINI_KEY}"}},
    {"models__providers__google": {"baseUrl": hc.GEMINI_BASE, "apiKey": "${BRAIN_GEMINI_KEY}"}},  # bỏ qua trạm
    {"models__providers__google": {"baseUrl": hc.PROXY_GEMINI_BASE, "apiKey": "AIzaLITERAL"}},
    {"models__providers__lmstudio": {"baseUrl": "http://127.0.0.1:1234/v1"}},  # model trên máy bỏ qua trạm
    {"models__providers__lmstudio": {"baseUrl": hc.PROXY_LOCAL_PREFIX + "ollama/v1"}},  # tuyến của provider khác
    {"models__providers__openai": {"baseUrl": "https://api.openai.com/v1"}},
    {"models__providers__lmstudio": {"baseUrl": "https://lmstudio.example.com/v1"}},
    {"plugins__entries__memory-core": {"hooks": {"allowConversationAccess": True}}},  # plugin khác đọc hội thoại
    {"agents__defaults__decisionModel": "google/gemini-decision-1"},
    {"agents__defaults__experimental": {"decisionAssistance": True}},
    # một agent duy nhất, không ACP
    {"agents__entries__noibo": {"model": {"primary": "lmstudio/q", "fallbacks": []}}},
    {"agents__entries__main": {"utilityModel": "google/gemini-3.8-flash"}},
    {"bindings": [{"agentId": "main", "match": {"channel": "telegram", "accountId": "*"}}]},
    {"plugins__entries__acpx": {"enabled": True}},
])
def test_models_violations_fail(over):
    assert _models_failed(_models_cfg(**over)) >= 1


def test_gemini_key_formats():
    ok = ["AIza" + "a" * 35, "AQ." + "Ab8RN6_x-" + "z" * 41]
    bad = ["AIza" + "a" * 34, "AQ.short", "ya29.token", "AQ." + "a" * 50 + " "]
    assert all(hc.GEMINI_KEY.fullmatch(k) for k in ok)
    assert not any(hc.GEMINI_KEY.fullmatch(k) for k in bad)
