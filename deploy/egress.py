"""Sinh drop-in systemd giới hạn mạng cho MỌI unit central-brain-*.service (gateway, bản tin, guard, sao lưu).

Chỉ cho phép: máy này (LM Studio/Ollama, comm-radar, MCP nội bộ), Tailscale, máy chủ DNS, Telegram Bot API, các tên miền
HTTPS trong --hosts (EGRESS_HOSTS, mặc định không có) (+ EGRESS_EXTRA). Mọi địa chỉ khác bị kernel chặn (IPAddressDeny=any) —
kể cả khi OpenClaw có lỗi/bị lừa gọi ra ngoài.

Gemini API KHÔNG nằm trong drop-in chung: chỉ trạm che tên (central-brain-maskproxy) được ra Google, bằng drop-in riêng
sinh bởi --gemini-dropin (IPAddressAllow cộng dồn với drop-in chung). Gateway muốn tới Gemini phải đi qua trạm.

  python3 -I deploy/egress.py [--hosts api.vi-du.com] [--extra 192.168.1.20/32,...] > 10-egress.conf
  python3 -I deploy/egress.py --gemini-dropin > central-brain-maskproxy.service.d/20-egress-gemini.conf

Chạy lại khi IP một tên miền trong --hosts đổi (`make hardening` sẽ báo) hoặc Telegram thêm dải mới.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import socket
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

TELEGRAM_CIDR_URL = "https://core.telegram.org/resources/cidr.txt"
# bản chép từ cidr.txt ngày 04/12/2026, dùng khi không tải được danh sách
TELEGRAM_FALLBACK = [
    "91.105.192.0/23", "91.108.4.0/22", "91.108.8.0/22", "91.108.12.0/22", "91.108.16.0/22", "91.108.20.0/22",
    "91.108.56.0/22", "149.154.160.0/20", "185.76.151.0/24",
    "2001:67c:4e8::/48", "2001:b28:f23c::/48", "2001:b28:f23d::/48", "2001:b28:f23f::/48", "2a0a:f280::/32",
]
TAILSCALE = ["100.64.0.0/10", "fd7a:115c:a1e0::/48"]
# Gemini API: IP đổi liên tục trong dải của Google → dùng danh sách dải IP Google công bố (không gồm IP khách Google Cloud)
GOOGLE_RANGES_URL = "https://www.gstatic.com/ipranges/goog.json"
GEMINI_HOST = "generativelanguage.googleapis.com"
Net = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_networks(lines: list[str]) -> list[Net]:
    nets = []
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if line:
            nets.append(ipaddress.ip_network(line, strict=False))
    return nets


def telegram_networks(offline: bool) -> tuple[list[Net], str]:
    if not offline:
        try:
            with urllib.request.urlopen(TELEGRAM_CIDR_URL, timeout=15) as resp:  # noqa: S310 — URL cố định https
                nets = parse_networks(resp.read(65536).decode("ascii", "replace").splitlines())
            api = ipaddress.ip_address("149.154.166.110")
            # danh sách tải về bị sửa (vd 0.0.0.0/0) sẽ vô hiệu IPAddressDeny → dải rộng bất thường thì bỏ, dùng dự phòng
            sane = all(n.prefixlen >= (16 if n.version == 4 else 29) and n.is_global for n in nets)
            if sane and len(nets) >= 5 and any(api in n for n in nets if n.version == 4):
                return nets, TELEGRAM_CIDR_URL
        except (OSError, ValueError):
            pass
    return parse_networks(TELEGRAM_FALLBACK), "danh sách dự phòng trong egress.py"


def google_networks(offline: bool) -> tuple[list[Net], str]:
    """Dải IP Google cho Gemini API. Tải lỗi/bất thường → chỉ IP đang phân giải (hẹp; `make hardening` báo khi đổi)."""
    resolved = host_networks([GEMINI_HOST])
    if not offline:
        try:
            with urllib.request.urlopen(GOOGLE_RANGES_URL, timeout=15) as resp:  # noqa: S310 — URL cố định https
                data = json.loads(resp.read(1 << 20).decode("utf-8"))
            nets = [ipaddress.ip_network(p.get("ipv4Prefix") or p.get("ipv6Prefix"), strict=False)
                    for p in data.get("prefixes", []) if p.get("ipv4Prefix") or p.get("ipv6Prefix")]
            # danh sách bị sửa (vd 0.0.0.0/0) sẽ vô hiệu IPAddressDeny → dải quá rộng / không chứa IP Gemini thì bỏ
            sane = all(n.is_global and n.prefixlen >= (8 if n.version == 4 else 16) for n in nets)
            covers = all(any(r.subnet_of(n) for n in nets if n.version == r.version) for r in resolved)
            if sane and len(nets) >= 20 and covers:
                return sorted(set(nets), key=lambda n: (n.version, n)), GOOGLE_RANGES_URL
        except (OSError, ValueError, TypeError):
            pass
    return resolved, f"IP đang phân giải của {GEMINI_HOST} (không tải được {GOOGLE_RANGES_URL})"


def host_networks(hosts: list[str]) -> list[Net]:
    nets: set[Net] = set()
    for host in hosts:
        try:
            infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
        except OSError as exc:
            raise SystemExit(f"LỖI: không phân giải được {host}: {exc}") from None
        for info in infos:
            nets.add(ipaddress.ip_network(info[4][0].split("%")[0]))
    return sorted(nets, key=lambda n: (n.version, n))


def nameservers(path: Path = Path("/etc/resolv.conf")) -> list[Net]:
    out = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == "nameserver":
                ip = ipaddress.ip_address(parts[1].split("%")[0])
                if not ip.is_loopback:
                    out.append(ipaddress.ip_network(ip))
    except (OSError, ValueError):
        pass
    return out


def render(telegram: list[Net] | None, source: str, hosts: dict[str, list[Net]], dns: list[Net], extra: list[Net],
           google: tuple[list[Net], str] | None = None) -> str:
    lines = [
        "# Sinh bởi central-brain/deploy/egress.py lúc " + datetime.now().strftime("%Y-%m-%d %H:%M"),
        "# Áp cho mọi central-brain-*.service. Sửa bằng cách chạy lại deploy/install-units.sh, không sửa tay.",
        "[Service]",
        "IPAddressDeny=any",
        "IPAddressAllow=localhost",
        "# Tailscale (MCP nội bộ qua tailnet, MagicDNS 100.100.100.100)",
        "IPAddressAllow=" + " ".join(TAILSCALE),
    ]
    if dns:
        lines += ["# máy chủ DNS trong /etc/resolv.conf", "IPAddressAllow=" + " ".join(map(str, dns))]
    if telegram is not None:
        lines += [f"# Telegram Bot API ({source})", "IPAddressAllow=" + " ".join(map(str, telegram))]
    for host, nets in hosts.items():
        lines += [f"# {host}", "IPAddressAllow=" + " ".join(map(str, nets))]
    if google is not None:
        lines += [f"# Gemini API ({google[1]})", "IPAddressAllow=" + " ".join(map(str, google[0]))]
    if extra:
        lines += ["# EGRESS_EXTRA", "IPAddressAllow=" + " ".join(map(str, extra))]
    return "\n".join(lines) + "\n"


def render_gemini_dropin(google: tuple[list[Net], str]) -> str:
    return "\n".join([
        "# Sinh bởi central-brain/deploy/egress.py lúc " + datetime.now().strftime("%Y-%m-%d %H:%M"),
        "# CHỈ cho trạm che tên: cộng thêm dải IP Google vào drop-in chung. Sửa bằng cách chạy lại deploy/install-units.sh.",
        "[Service]",
        f"# Gemini API ({google[1]})",
        "IPAddressAllow=" + " ".join(map(str, google[0])),
    ]) + "\n"


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    p.add_argument("--hosts", default="", help="tên miền HTTPS được gọi, cách nhau dấu phẩy")
    p.add_argument("--extra", default="", help="dải IP thêm (CIDR), cách nhau dấu phẩy")
    p.add_argument("--offline", action="store_true", help="không tải danh sách Telegram/Google, dùng bản dự phòng")
    p.add_argument("--gemini", action="store_true",
                   help="cho phép Gemini API (dải IP Google) trong drop-in chung — KHÔNG dùng: Gemini chỉ qua trạm che tên")
    p.add_argument("--gemini-dropin", action="store_true",
                   help="chỉ in drop-in riêng của trạm che tên: dải IP Google (cộng thêm vào drop-in chung)")
    p.add_argument("--telegram", action="store_true", help="cho phép Telegram Bot API (mặc định tắt — chỉ dùng App OpenClaw)")
    args = p.parse_args(argv)
    if args.gemini_dropin:
        sys.stdout.write(render_gemini_dropin(google_networks(args.offline)))
        return 0
    hosts = [h.strip() for h in args.hosts.split(",") if h.strip()]
    try:
        extra = parse_networks(args.extra.replace(",", "\n").splitlines())
    except ValueError as exc:
        print(f"LỖI: --extra: {exc}", file=sys.stderr)
        return 2
    for net in extra:
        if net.num_addresses > 65536 and not net.is_private:
            print(f"LỖI: --extra {net} quá rộng cho địa chỉ công khai", file=sys.stderr)
            return 2
    telegram, source = telegram_networks(args.offline) if args.telegram else (None, "")
    google = google_networks(args.offline) if args.gemini else None
    sys.stdout.write(render(telegram, source, {h: host_networks([h]) for h in hosts}, nameservers(), extra, google))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
