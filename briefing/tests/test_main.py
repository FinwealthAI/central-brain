from __future__ import annotations

import pytest

from brain_briefing import main as cli
from brain_briefing.settings import Settings, load_env_file, parse_env_file


@pytest.fixture
def run(monkeypatch, env):
    for key in list(env) + ["BRIEFING_MODEL", "BRIEFING_OLLAMA_URL", "FW_TOKEN"]:
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    def _run(*argv):
        return cli.main(list(argv))
    return _run


def test_morning_dry_run_no_llm(run, servers_inproc, capsys):
    assert run("morning", "--dry-run", "--no-llm") == 0
    out = capsys.readouterr().out
    assert out.startswith("☀️ BẢN TIN SÁNG · ")
    assert "▸ Việc đến hạn" in out and "Gửi báo cáo quý" in out
    assert "— Nguồn: 3/5 mục lấy được." in out
    assert "• Danh mục (finwealth/get_portfolio_overview): chưa cấu hình URL/token" in out


def test_morning_llm_unreachable_falls_back(run, servers_inproc, capsys):
    # BRIEFING_OLLAMA_URL=127.0.0.1:9 không có gì nghe → vẫn gửi dữ liệu gốc, không chết
    assert run("morning", "--dry-run") == 0
    captured = capsys.readouterr()
    assert "LLM cục bộ lỗi" in captured.out and "Gửi báo cáo quý" in captured.out
    assert "LLM:" in captured.err


def test_morning_refuses_public_llm(run, servers_inproc, capsys, monkeypatch):
    monkeypatch.setenv("BRIEFING_OLLAMA_URL", "http://8.8.8.8:11434")
    assert run("morning", "--dry-run") == 0
    assert "máy/mạng riêng" in capsys.readouterr().out


def test_weekly_includes_memory_section(run, servers_inproc, capsys):
    assert run("guard") == 0
    assert run("weekly", "--dry-run", "--no-llm") == 0
    out = capsys.readouterr().out
    assert "📊 TỔNG KẾT TUẦN" in out and "🧠 BỘ NHỚ AGENT 7 NGÀY QUA" in out
    assert out.index("🧠") < out.index("— Nguồn")


def test_check_tokens_flags_write_tools(run, servers_inproc, capsys):
    assert run("check-tokens") == 1
    out = capsys.readouterr().out
    assert "✓ comm-radar: 3 tool, đều chỉ đọc; đủ 3 tool bản tin cần" in out
    assert "✗ private-finance: token mở 2 tool GHI: propose_transaction, rename_account" in out
    assert "– finwealth: chưa cấu hình, bỏ qua" in out


def test_check_tokens_expect(run, servers_inproc, capsys, monkeypatch):
    del servers_inproc["private-finance"]
    monkeypatch.delenv("PF_TOKEN")
    assert run("check-tokens", "--expect", "comm-radar") == 0
    assert run("check-tokens", "--expect", "finwealth") == 1
    assert "✗ finwealth: chưa cấu hình URL/token" in capsys.readouterr().out
    assert run("check-tokens", "--expect", "khong-co") == 1


def test_sources_error_exit_code(run, tmp_path, capsys):
    bad = tmp_path / "bad.toml"
    bad.write_text("[[morning]]\ntitle='x'\nserver='nope'\ntool='t'\n", encoding="utf-8")
    assert run("--sources", str(bad), "morning", "--dry-run") == 1
    assert "nope" in capsys.readouterr().err


def test_guard_sends_alert(run, monkeypatch, settings):
    sent = []

    async def fake_send(url, token, text, **kwargs):
        sent.append(text)
        return 1

    monkeypatch.setattr(cli.gateway, "send", fake_send)
    assert run("guard") == 0 and sent == []
    soul = settings.workspace / "SOUL.md"
    soul.unlink()
    soul.write_text("khác", encoding="utf-8")
    assert run("guard") == 0
    assert len(sent) == 1 and "SOUL.md" in sent[0]


def test_env_file_feeds_mcp_sources(run, servers_inproc, capsys, monkeypatch, tmp_path):
    monkeypatch.delenv("RADAR_TOKEN")
    env_file = tmp_path / ".env"
    env_file.write_text("RADAR_TOKEN=" + "z" * 32 + "\n", encoding="utf-8")
    assert run("--env-file", str(env_file), "morning", "--dry-run", "--no-llm") == 0
    out = capsys.readouterr().out
    assert "Gửi báo cáo quý" in out and "(comm-radar/list_tasks): chưa cấu hình" not in out
    monkeypatch.delenv("RADAR_TOKEN")  # load_env_file ghi vào os.environ thật: dọn


def test_env_file_loader(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# chú thích\nA=1\nexport B='hai ba'\nC=\"x=y\"\nA=đè\nRONG=\nkhông hợp lệ\n", encoding="utf-8")
    env = {"C": "biến shell", "D": "giữ"}
    load_env_file(path, env)  # dòng sau thắng, .env đè biến shell (như systemd)
    assert env == {"A": "đè", "B": "hai ba", "C": "x=y", "D": "giữ", "RONG": ""}
    assert parse_env_file(path)[1] == ["A"]


def test_settings_defaults_and_bounds():
    s = Settings.from_env({"CENTRAL_BRAIN_DIR": "/srv/brain", "BRIEFING_NUM_CTX": "999999999",
                           "BRIEFING_MAX_INPUT_CHARS": "abc"})
    assert str(s.workspace) == "/srv/brain/data/workspace" and str(s.workspace_git) == "/srv/brain/data/workspace.git"
    assert s.num_ctx == 131072 and s.max_input_chars == 24000
    assert s.ollama_url == "http://127.0.0.1:11434" and s.model == "qwen3:14b"
