"""brain-briefing — bản tin sáng / tổng kết tuần / kiểm token / canh workspace.

  brain-briefing morning  [--dry-run] [--no-llm]     gọi tool cố định → LLM cục bộ tóm tắt → gửi Brain Bot
  brain-briefing weekly   [--dry-run] [--no-llm]     như trên + thay đổi bộ nhớ agent trong tuần (nguyên văn)
  brain-briefing check-tokens [--expect TÊN ...]     token MCP phải CHỈ ĐỌC và có đủ tool bản tin cần
  brain-briefing guard                               chụp workspace, khôi phục nhân cách, cách ly file lạ, báo bộ nhớ đổi

Tuỳ chọn chung: --env-file .env (đọc KEY=VALUE, không chạy shell), --sources sources.toml.
Mã thoát: 0 xong; 1 lỗi (gửi không được, token có quyền ghi, cấu hình sai); 2 sai cách dùng.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import anyio
import yaml

from . import aliases, compose, gateway, guard, llm, mcpcall, sources
from .gitstore import GitError, GitStore
from .settings import Settings, load_env_file


def log(msg: str) -> None:
    print(f"brain-briefing: {msg}", file=sys.stderr, flush=True)


async def _briefing(settings: Settings, kind: str, *, dry_run: bool, no_llm: bool) -> int:
    servers, briefs = sources.load(settings.sources)
    outcomes = await mcpcall.run_steps(servers, briefs[kind])
    for o in outcomes:
        if not o.ok:
            log(f"{o.step.server}/{o.step.tool}: {o.error}")
    now = datetime.now(ZoneInfo(settings.timezone))

    if no_llm:
        body = compose.fallback_body(outcomes, "chạy với --no-llm")
    elif not any(o.ok for o in outcomes):
        body = "(Không lấy được nguồn dữ liệu nào.)"
    else:
        prompt = compose.build_prompt(kind, outcomes, now, settings.max_input_chars)
        try:
            text = await llm.summarize(settings.ollama_url, settings.model, compose.SYSTEM_PROMPTS[kind], prompt,
                                       num_ctx=settings.num_ctx, api=settings.llm_api)
            body = compose.clean_llm(text)
        except llm.LLMError as exc:
            log(f"LLM: {exc}")
            body = compose.fallback_body(outcomes, f"LLM cục bộ lỗi ({exc})")

    extra = []
    if kind == "weekly":
        extra.append(compose.memory_section(GitStore(settings.workspace_git, settings.workspace)))
    message = compose.assemble(kind, now, body, outcomes, extra)
    try:  # dữ liệu MCP đã ẩn danh; bản tin chỉ gửi chủ → đổi bí danh về tên. Bảng lỗi → giữ bí danh.
        message = aliases.to_names(message, aliases.load_display_map(settings.aliases_file))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        log(f"bảng bí danh: {exc} — giữ nguyên bí danh")

    if dry_run:
        print(message)
        return 0
    label = "Bản tin sáng" if kind == "morning" else "Tổng kết tuần"
    try:
        parts = await gateway.send(
            settings.gateway_url,
            settings.gateway_token,
            message,
            session_key=settings.briefing_session_key,
            label=label,
        )
    except gateway.GatewayError as exc:
        log(f"đẩy vào App OpenClaw lỗi: {exc}")
        return 1
    log(f"đã đẩy {kind} vào App OpenClaw: {parts} tin, {sum(o.ok for o in outcomes)}/{len(outcomes)} nguồn")
    return 0


async def _check_tokens(settings: Settings, expect: list[str]) -> int:
    servers, briefs = sources.load(settings.sources)
    needed: dict[str, set[str]] = {}
    for steps in briefs.values():
        for step in steps:
            needed.setdefault(step.server, set()).add(step.tool)
    unknown = sorted(set(expect) - set(servers))
    if unknown:
        print(f"✗ --expect: không có server {', '.join(unknown)} trong {settings.sources}")
        return 1

    failed = False
    for name, server in servers.items():
        if not server.configured:
            if name in expect:
                print(f"✗ {name}: chưa cấu hình URL/token")
                failed = True
            else:
                print(f"– {name}: chưa cấu hình, bỏ qua")
            continue
        try:
            tools = await mcpcall.list_tools(server)
        except Exception as exc:
            print(f"✗ {name}: không liệt kê được tool — {mcpcall.describe_error(exc)}")
            failed = True
            continue
        names = {t.name for t in tools}
        writes = sorted(t.name for t in tools if mcpcall.is_write_tool(t))
        missing = sorted(needed.get(name, set()) - names)
        if writes:
            print(f"✗ {name}: token mở {len(writes)} tool GHI: {', '.join(writes)} — cấp token chỉ đọc")
            failed = True
        if missing:
            print(f"✗ {name}: thiếu tool bản tin cần: {', '.join(missing)}")
            failed = True
        if not writes and not missing:
            need = len(needed.get(name, ()))
            print(f"✓ {name}: {len(names)} tool, đều chỉ đọc"
                  + (f"; đủ {need} tool bản tin cần" if need else " (bản tin không dùng server này)"))
    return 1 if failed else 0


def _guard(settings: Settings) -> int:
    try:
        report = guard.run_guard(settings, datetime.now(ZoneInfo(settings.timezone)))
    except (OSError, GitError, subprocess.SubprocessError) as exc:
        log(f"guard lỗi: {exc}")
        return 1
    alert = report.alert_text()
    if alert:
        log(alert.replace("\n", " | ")[:500])
    try:
        guard.deliver_alert(
            settings,
            alert,
            lambda text: anyio.run(
                lambda: gateway.send(
                    settings.gateway_url,
                    settings.gateway_token,
                    text,
                    session_key=settings.briefing_session_key,
                    label="Cảnh báo guard",
                )
            ),
        )
    except gateway.GatewayError as exc:
        log(f"không đẩy được cảnh báo guard vào App OpenClaw (đã lưu, lần sau gửi bù): {exc}")
        return 1
    except OSError as exc:
        log(f"guard: lỗi hàng đợi cảnh báo: {exc}")
        return 1
    return 1 if report.git_error else 0


async def _notify(settings: Settings, text: str) -> int:
    try:
        await gateway.send(
            settings.gateway_url,
            settings.gateway_token,
            text,
            session_key=settings.briefing_session_key,
            label="Cảnh báo hệ thống",
        )
    except gateway.GatewayError as exc:
        log(f"không đẩy được cảnh báo vào App OpenClaw: {exc}")
        return 1
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="brain-briefing", description=__doc__.split("\n", 1)[0])
    p.add_argument("--env-file", type=Path, help="đọc biến từ file .env (đè biến cùng tên trong môi trường, như systemd)")
    p.add_argument("--sources", type=Path, help="sources.toml (mặc định: $BRIEFING_SOURCES hoặc briefing/sources.toml)")
    sub = p.add_subparsers(dest="command", required=True)
    for kind in sources.KINDS:
        sp = sub.add_parser(kind, help="bản tin sáng" if kind == "morning" else "tổng kết tuần")
        sp.add_argument("--dry-run", action="store_true", help="in ra màn hình, không gửi")
        sp.add_argument("--no-llm", action="store_true", help="không gọi LLM, gửi dữ liệu gốc rút gọn")
    ct = sub.add_parser("check-tokens", help="token MCP chỉ đọc + đủ tool")
    ct.add_argument("--expect", action="append", default=[], metavar="SERVER",
                    help="server bắt buộc phải cấu hình (lặp lại được)")
    sub.add_parser("guard", help="canh workspace agent")
    nt = sub.add_parser("notify", help="đẩy cảnh báo hệ thống vào App OpenClaw")
    nt.add_argument("message", help="nội dung cảnh báo")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.env_file:
        try:
            # vào thẳng os.environ (không đè biến đã có): sources.load đọc URL/token MCP từ đó
            load_env_file(args.env_file, os.environ)
        except OSError as exc:
            log(f"không đọc được {args.env_file}: {exc.strerror}")
            return 2
    settings = Settings.from_env()
    if args.sources:
        settings = Settings(**{**settings.__dict__, "sources": args.sources})

    try:
        if args.command in sources.KINDS:
            return anyio.run(lambda: _briefing(settings, args.command, dry_run=args.dry_run, no_llm=args.no_llm))
        if args.command == "check-tokens":
            return anyio.run(_check_tokens, settings, args.expect)
        if args.command == "notify":
            return anyio.run(_notify, settings, args.message)
        return _guard(settings)
    except sources.SourceError as exc:
        log(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
