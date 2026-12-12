"""brain-briefing — canh workspace / báo cáo cuối ngày / kiểm token / đẩy cảnh báo hệ thống.

Bản tin sáng KHÔNG ở đây: chạy bằng cron của OpenClaw trên agent main (config/morning-cron-prompt.txt).

  brain-briefing guard                               chụp workspace, khôi phục file quy tắc, cách ly file lạ
  brain-briefing digest [--dry-run]                  báo cáo cuối ngày: bộ nhớ/tính cách/ghi chú đã đổi (nguyên văn)
  brain-briefing check-tokens [--expect TÊN ...]     token MCP phải CHỈ ĐỌC và có đủ tool bản tin cần
  brain-briefing notify "<nội dung>"                 đẩy cảnh báo hệ thống vào App OpenClaw
  brain-briefing phone-serve                         nhận dữ liệu iPhone đẩy lên + MCP lịch/lời nhắc (chỉ đọc)
  brain-briefing cron-notify                         báo iPhone khi tác vụ định kỳ OpenClaw vừa gửi tin vào chat
  brain-briefing proactive [--dry-run | --list]      nhắc chủ động (code thuần) từ các dự án con; --list: danh mục
  brain-briefing aliases-sync                        chép bảng bí danh từ comm-radar (GET /internal/aliases) về bản riêng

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

from . import aliases, gateway, guard, mcpcall, sources
from .gitstore import GitError
from .settings import Settings, load_env_file


def log(msg: str) -> None:
    print(f"brain-briefing: {msg}", file=sys.stderr, flush=True)


def _to_names(settings: Settings, text: str) -> str:
    """Bí danh → tên cho tin gửi chủ. Bảng lỗi → giữ bí danh (an toàn, không chặn tin)."""
    try:
        return aliases.to_names(text, aliases.load_display_map(settings.aliases_file))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        log(f"bảng bí danh: {exc} — giữ nguyên bí danh")
        return text


def _push(settings: Settings, text: str, title: str) -> None:
    anyio.run(lambda: gateway.send(settings.gateway_url, settings.gateway_token, text,
                                   session_key=settings.briefing_session_key, title=title))


def _digest(settings: Settings, *, dry_run: bool) -> int:
    def send(text: str) -> None:
        text = _to_names(settings, text)
        if dry_run:
            print(text)
        else:
            _push(settings, text, gateway.DIGEST_TITLE)
    try:
        # xem thử (dry_run): chỉ đọc — không chạy guard, không dời mốc báo cáo
        text = guard.run_digest(settings, send, datetime.now(ZoneInfo(settings.timezone)), settings.taint_log,
                                dry_run=dry_run)
    except (OSError, GitError, subprocess.SubprocessError) as exc:
        log(f"báo cáo cuối ngày lỗi: {exc}")
        return 1
    except gateway.GatewayError as exc:
        log(f"không đẩy được báo cáo vào App OpenClaw (mai gửi gộp): {exc}")
        return 1
    log("báo cáo cuối ngày: " + ("đã gửi" if text and not dry_run else "không có thay đổi" if not text else "xem thử"))
    if dry_run and not text:
        print("(không có thay đổi từ lần báo cáo trước)")
    return 0


async def _check_tokens(settings: Settings, expect: list[str]) -> int:
    servers, briefs = sources.load(settings.sources)
    from . import proactive

    needed: dict[str, set[str]] = {}
    for steps in briefs.values():
        for step in steps:
            needed.setdefault(step.server, set()).add(step.tool)
    for server, tools in proactive.required_tools(proactive.RULES).items():  # nhắc chủ động (proactive --list)
        needed.setdefault(server, set()).update(tools)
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
        all_writes = sorted(t.name for t in tools if mcpcall.is_write_tool(t))
        writes = [w for w in all_writes if w not in server.write_tools]  # tool ghi KHÔNG khai báo trong sources.toml
        allowed = [w for w in all_writes if w in server.write_tools]
        missing = sorted(needed.get(name, set()) - names)
        if writes:
            print(f"✗ {name}: token mở {len(writes)} tool GHI: {', '.join(writes)} — cấp token chỉ đọc"
                  + (" (hoặc khai báo trong write_tools của sources.toml)" if server.write_tools else ""))
            failed = True
        if missing:
            print(f"✗ {name}: thiếu tool bản tin / nhắc chủ động cần: {', '.join(missing)}")
            failed = True
        if not writes and not missing:
            need = len(needed.get(name, ()))
            kind = (f"{len(allowed)} tool ghi đã khai báo ({', '.join(allowed)}), mỗi lần gọi hiện thẻ duyệt"
                    if allowed else "đều chỉ đọc")
            print(f"✓ {name}: {len(names)} tool, {kind}"
                  + (f"; đủ {need} tool bản tin / nhắc chủ động cần" if need else " (bản tin không dùng server này)"))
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
            lambda text: _push(settings, text, gateway.GUARD_TITLE),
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
            title=gateway.SYSTEM_TITLE,
        )
    except gateway.GatewayError as exc:
        log(f"không đẩy được cảnh báo vào App OpenClaw: {exc}")
        return 1
    return 0


async def _cron_notify(settings: Settings) -> int:
    from . import cronwatch

    try:
        names = await cronwatch.run(settings.gateway_url, settings.gateway_token, settings.notify_dir / "cron.json")
    except gateway.GatewayError as exc:
        # timer chạy mỗi 3 phút: Gateway tắt thì chỉ ghi log, không báo lỗi dồn dập
        log(f"cron-notify: {exc}")
        return 0
    except OSError as exc:
        log(f"cron-notify: không ghi được mốc: {exc}")
        return 1
    if names:
        log("cron-notify: đã báo iPhone — " + ", ".join(names))
    return 0


def _proactive_env(settings: Settings) -> dict[str, str]:
    from . import proactive
    from .proactive import config

    saved = config.load(config.path_of(settings.notify_dir))
    return config.effective(os.environ, saved, [r.kind for r in proactive.RULES])


async def _proactive(settings: Settings, dry_run: bool) -> int:
    from . import proactive

    servers, _ = sources.load(settings.sources)
    now = datetime.now(ZoneInfo(settings.timezone))
    try:
        env = _proactive_env(settings)  # .env, đè bằng cài đặt lưu trên trang cài đặt (nếu có)
        sent = await proactive.run(servers, settings, now, proactive.Policy.from_env(env),
                                   lambda text: _to_names(settings, text), dry_run=dry_run,
                                   rules=proactive.active_rules(env), env=env)
    except OSError as exc:
        log(f"proactive: không ghi được trạng thái: {exc}")
        return 1
    if sent:
        log(f"proactive: đã gửi {sent} tin")
    return 0


def _aliases_sync(settings: Settings) -> int:
    """Chép bảng bí danh từ comm-radar qua API. Lỗi: giữ bản cũ, mã thoát 1 (systemd báo qua OnFailure)."""
    if settings.aliases_file is None:
        log("aliases-sync: chưa có đường dẫn bảng bí danh")
        return 1
    try:
        changed = aliases.sync_table(settings.aliases_url, settings.comm_radar_names_token, settings.aliases_file)
    except aliases.SyncError as exc:
        kept = "giữ bản đang có" if settings.aliases_file.is_file() else "chưa có bản nào: alias-guard sẽ chặn gửi model"
        log(f"aliases-sync: {exc} — {kept}")
        return 1
    except OSError as exc:
        log(f"aliases-sync: không ghi được {settings.aliases_file}: {exc.strerror}")
        return 1
    if changed:
        log(f"aliases-sync: đã cập nhật {settings.aliases_file}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="brain-briefing", description=__doc__.split("\n", 1)[0])
    p.add_argument("--env-file", type=Path, help="đọc biến từ file .env (đè biến cùng tên trong môi trường, như systemd)")
    p.add_argument("--sources", type=Path, help="sources.toml (mặc định: $BRIEFING_SOURCES hoặc briefing/sources.toml)")
    sub = p.add_subparsers(dest="command", required=True)
    ct = sub.add_parser("check-tokens", help="token MCP chỉ đọc + đủ tool")
    ct.add_argument("--expect", action="append", default=[], metavar="SERVER",
                    help="server bắt buộc phải cấu hình (lặp lại được)")
    sub.add_parser("aliases-sync", help="chép bảng bí danh từ comm-radar (API) về bản riêng của central-brain")
    sub.add_parser("guard", help="canh workspace agent")
    dg = sub.add_parser("digest", help="báo cáo cuối ngày: bộ nhớ/tính cách đã đổi")
    dg.add_argument("--dry-run", action="store_true", help="in ra màn hình, không gửi, không dời mốc")
    nt = sub.add_parser("notify", help="đẩy cảnh báo hệ thống vào App OpenClaw")
    nt.add_argument("message", help="nội dung cảnh báo")
    sub.add_parser("phone-serve", help="nhận dữ liệu iPhone + MCP lịch/lời nhắc")
    sub.add_parser("settings-serve", help="trang cài đặt nhắc chủ động (127.0.0.1:8740, cần SETTINGS_WEB_PASSWORD)")
    sub.add_parser("cron-notify", help="báo iPhone khi tác vụ định kỳ OpenClaw vừa gửi tin")
    sub.add_parser("prompt-tune", help="nhờ Gemini (qua trạm che tên) đề xuất prompt trích việc cho comm-radar")
    sub.add_parser("store-catalog", help="gửi comm-radar danh mục luồng ghi có thật của ví / Health (dữ liệu cần lưu)")
    pa = sub.add_parser("proactive", help="nhắc chủ động từ các dự án con (danh mục: --list)")
    pa.add_argument("--dry-run", action="store_true", help="in các mục tìm được, không gửi, không ghi trạng thái")
    pa.add_argument("--list", action="store_true", help="in danh mục loại nhắc (nguồn, lịch xét, điều kiện) rồi thoát")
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
        if args.command == "phone-serve":
            from . import phone  # thư viện web/iCal chỉ nạp khi chạy dịch vụ này
            return phone.serve(settings)
        if args.command == "settings-serve":
            from . import settingsweb  # thư viện web chỉ nạp khi chạy dịch vụ này
            return settingsweb.serve(settings)
        if args.command == "aliases-sync":
            return _aliases_sync(settings)
        if args.command == "prompt-tune":
            from . import prompttune
            return prompttune.run(os.environ, settings.notify_dir)
        if args.command == "store-catalog":
            from . import storeflows
            servers, _ = sources.load(settings.sources)
            return anyio.run(storeflows.run, os.environ, servers)
        if args.command == "digest":
            return _digest(settings, dry_run=args.dry_run)
        if args.command == "check-tokens":
            return anyio.run(_check_tokens, settings, args.expect)
        if args.command == "cron-notify":
            return anyio.run(_cron_notify, settings)
        if args.command == "proactive" and args.list:
            from . import proactive
            print(proactive.describe(env=_proactive_env(settings)))
            return 0
        if args.command == "proactive":
            return anyio.run(_proactive, settings, args.dry_run)
        if args.command == "notify":
            return anyio.run(_notify, settings, args.message)
        return _guard(settings)
    except sources.SourceError as exc:
        log(str(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
