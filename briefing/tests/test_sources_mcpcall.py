from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest

from brain_briefing import mcpcall, sources
from brain_briefing.mcpcall import TransportError, check_transport, describe_error, is_write_tool

REPO_SOURCES = Path(__file__).resolve().parents[1] / "sources.toml"


def test_repo_sources_toml_is_valid():
    servers, briefs = sources.load(REPO_SOURCES, env={})
    assert set(servers) == {"comm-radar", "finwealth", "private-finance", "health", "thp", "thp-write",
                            "health-write", "private-finance-write", "phone"}
    # chỉ các server *-write được mở tool ghi, và chỉ đúng các tool này
    assert {n: sorted(s.write_tools) for n, s in servers.items() if s.write_tools} == {
        "thp-write": ["add_plan_order", "cancel_plan_order", "confirm_plan_order_done", "record_monthly_fees",
                      "run_daily_report", "run_msup_plan_image", "run_msup_report", "set_receive_date"],
        "health-write": ["commit_import", "discard_import", "extract_document", "prepare_import", "set_nutrition"],
        "private-finance-write": ["confirm_proposal", "discard_proposal", "propose_card_config",
                                  "propose_card_statement", "propose_delete_transactions", "propose_goal_breakdown",
                                  "propose_goal_entry", "propose_insurance_claim", "propose_insurance_value",
                                  "propose_transactions", "propose_update_transactions"],
    }
    # bảo hiểm chỉ ghi ở ví: Health không mở tool ghi bảo hiểm nào cho agent
    assert not {"set_insurance", "update_claim"} & set(servers["health-write"].write_tools)
    assert briefs["morning"] and briefs["weekly"]
    assert not any(s.configured for s in servers.values())  # không có token trong môi trường test


def test_load_reads_env_and_marks_unconfigured(sources_file, env):
    servers, briefs = sources.load(sources_file, env)
    assert servers["comm-radar"].configured and servers["private-finance"].url == "http://127.0.0.1:8090/mcp"
    assert not servers["finwealth"].configured  # thiếu FW_TOKEN
    assert "r" * 32 not in repr(servers["comm-radar"])  # token không lộ qua repr/log
    assert [s.tool for s in briefs["morning"]][:2] == ["list_tasks", "get_pending_requests"]
    assert briefs["morning"][0].args == {"status": "active", "limit": 5}


@pytest.mark.parametrize("bad, message", [
    ('[servers.a]\nurl="http://x"\n[[morning]]\ntitle="t"\nserver="b"\ntool="x"\n', "không có trong"),
    ('[servers.a]\nurl="http://x"\n[[morning]]\ntitle="t"\nserver="a"\ntool="x"\nargs=3\n', "args"),
    ('[servers.a]\nurl="http://x"\n[[morning]]\ntitle="t"\nserver="a"\ntool="x"\nmax_chars=10\n', "max_chars"),
    ('[servers.a]\nurl="http://x"\n[[morning]]\nserver="a"\ntool="x"\n', "title"),
    ("không phải toml [", "không đọc được"),
])
def test_load_rejects_bad_config(tmp_path, bad, message):
    path = tmp_path / "s.toml"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(sources.SourceError, match=message):
        sources.load(path, {})


def test_run_steps_in_process(servers_inproc, sources_file, env):
    servers, briefs = sources.load(sources_file, env)
    out = anyio.run(mcpcall.run_steps, servers, briefs["morning"])
    by_tool = {o.step.tool: o for o in out}
    assert [o.step.tool for o in out] == [s.tool for s in briefs["morning"]]  # giữ thứ tự
    assert by_tool["list_tasks"].ok and "Gửi báo cáo quý" in by_tool["list_tasks"].text
    assert by_tool["get_pending_requests"].ok
    assert not by_tool["get_radar_health"].ok and "bảo trì" in by_tool["get_radar_health"].error
    assert by_tool["get_upcoming"].ok and "Thẻ VIB" in by_tool["get_upcoming"].text
    assert by_tool["get_portfolio_overview"].error == "chưa cấu hình URL/token"


def test_connection_failure_marks_only_that_server(servers_inproc, sources_file, env):
    env = {**env, "FW_TOKEN": "f" * 32}  # finwealth cấu hình nhưng không kết nối được
    servers, briefs = sources.load(sources_file, env)
    out = anyio.run(mcpcall.run_steps, servers, briefs["morning"])
    fw = [o for o in out if o.step.server == "finwealth"][0]
    assert not fw.ok and fw.error.startswith("không kết nối được")
    assert "f" * 32 not in fw.error and "Bearer ***" in fw.error  # token bị che
    assert sum(o.ok for o in out) == 3


def test_clip_respects_max_chars(servers_inproc, sources_file, env):
    servers, briefs = sources.load(sources_file, env)
    step = briefs["morning"][0]
    step = sources.Step(step.title, step.server, step.tool, step.args, max_chars=200)
    out = anyio.run(mcpcall.run_steps, servers, [step])
    assert len(out[0].text) <= 200


def _tool(name, read_only=None, destructive=None):
    ann = None if read_only is None and destructive is None else SimpleNamespace(read_only_hint=read_only,
                                                                                 destructive_hint=destructive)
    return SimpleNamespace(name=name, annotations=ann)


@pytest.mark.parametrize("tool, expected", [
    (_tool("list_tasks", True), False),
    (_tool("get_upcoming"), True),  # thiếu annotations → coi là ghi (fail-closed)
    (_tool("get_upcoming", destructive=False), True),  # có annotations nhưng không nói chỉ-đọc
    (_tool("get_upcoming", True, destructive=True), True),
    (_tool("rename_account", False), True),
    (_tool("propose_transaction"), True),
    (_tool("set_nutrition", True), True),  # tự nhận chỉ đọc nhưng tên là ghi
    (_tool("Save_Note", True), True),
    (_tool("xoa_giao_dich", True), True),
    (_tool("audit_card_statement", True), False),
    (_tool("calculate", True), False),
])
def test_is_write_tool(tool, expected):
    assert is_write_tool(tool) is expected


def test_describe_error_redacts_bearer():
    msg = describe_error(RuntimeError("401 for Bearer abcdefghijkl at http://x"))
    assert "abcdefghijkl" not in msg and "Bearer ***" in msg
    group = BaseExceptionGroup("g", [TimeoutError()])
    assert describe_error(group) == "quá thời gian chờ"


@pytest.mark.parametrize("url", ["https://finwealth.vn/api/mcp/", "http://127.0.0.1:8710/mcp",
                                 "http://100.101.102.103:8090/mcp", "http://192.168.1.5/mcp"])
def test_transport_allowed(url):
    check_transport(url)


@pytest.mark.parametrize("url", ["http://8.8.8.8/mcp", "ftp://127.0.0.1/x", "https:///nohost"])
def test_transport_rejected(url):
    with pytest.raises(TransportError):
        check_transport(url)


def test_renamed_finwealth_token_falls_back_with_warning(tmp_path, capsys):
    from brain_briefing import sources
    f = tmp_path / "s.toml"
    f.write_text('[servers.finwealth]\nurl = "https://example.invalid/mcp"\ntoken_env = "FINWEALTH_VN_MCP_TOKEN"\n',
                 encoding="utf-8")
    servers, _ = sources.load(f, {"FINWEALTH_MCP_TOKEN": "cu"})
    assert servers["finwealth"].token == "cu"
    assert "FINWEALTH_MCP_TOKEN đã đổi tên" in capsys.readouterr().err
    servers, _ = sources.load(f, {"FINWEALTH_MCP_TOKEN": "cu", "FINWEALTH_VN_MCP_TOKEN": "moi"})
    assert servers["finwealth"].token == "moi"
    assert capsys.readouterr().err == ""


def test_renamed_wallet_env_falls_back_with_one_warning(tmp_path, capsys):
    """Ví đổi tên private_finance → home-wallet: PRIVATE_FINANCE_* còn nhận một phiên bản, cảnh báo mỗi tên một lần."""
    from brain_briefing import sources
    f = tmp_path / "s.toml"
    f.write_text('[servers.private-finance]\nurl_env = "WALLET_MCP_URL"\ntoken_env = "WALLET_MCP_TOKEN"\n'
                 '[servers.private-finance-write]\nurl_env = "WALLET_MCP_URL"\ntoken_env = "WALLET_WRITE_MCP_TOKEN"\n',
                 encoding="utf-8")
    old = {"PRIVATE_FINANCE_MCP_URL": "http://127.0.0.1:8090/mcp", "PRIVATE_FINANCE_MCP_TOKEN": "doc",
           "PRIVATE_FINANCE_WRITE_MCP_TOKEN": "ghi"}
    servers, _ = sources.load(f, old)
    assert servers["private-finance"].url == servers["private-finance-write"].url == "http://127.0.0.1:8090/mcp"
    assert (servers["private-finance"].token, servers["private-finance-write"].token) == ("doc", "ghi")
    err = capsys.readouterr().err
    assert err.count("PRIVATE_FINANCE_MCP_URL đã đổi tên thành WALLET_MCP_URL") == 1
    assert "PRIVATE_FINANCE_WRITE_MCP_TOKEN đã đổi tên thành WALLET_WRITE_MCP_TOKEN" in err
    servers, _ = sources.load(f, {**old, "WALLET_MCP_URL": "http://127.0.0.1:9/mcp", "WALLET_MCP_TOKEN": "moi",
                                  "WALLET_WRITE_MCP_TOKEN": "moi-ghi"})
    assert (servers["private-finance"].url, servers["private-finance"].token) == ("http://127.0.0.1:9/mcp", "moi")
    assert servers["private-finance-write"].token == "moi-ghi"
    assert capsys.readouterr().err == ""
