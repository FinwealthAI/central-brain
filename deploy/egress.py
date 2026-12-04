"""Sinh drop-in systemd giới hạn mạng cho MỌI unit central-brain-*.service (gateway, bản tin, guard, sao lưu).

Chỉ cho phép: máy này (Ollama, comm-radar, MCP nội bộ), Tailscale, máy chủ DNS, Telegram Bot API, finwealth.vn
(+ EGRESS_EXTRA). Mọi địa chỉ khác bị kernel chặn (IPAddressDeny=any) — kể cả khi OpenClaw có lỗi/bị lừa gọi ra ngoài.

  python3 -I deploy/egress.py [--hosts finwealth.vn] [--extra 192.168.1.20/32,...] > 10-egress.conf

Chạy lại khi IP finwealth đổi (`make hardening` sẽ báo) hoặc Telegram thêm dải mới.
"""

from __future__ import annotations

import argparse
import ipaddress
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


def render(telegram: list[Net], source: str, hosts: dict[str, list[Net]], dns: list[Net], extra: list[Net]) -> str:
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
    lines += [f"# Telegram Bot API ({source})", "IPAddressAllow=" + " ".join(map(str, telegram))]
    for host, nets in hosts.items():
        lines += [f"# {host}", "IPAddressAllow=" + " ".join(map(str, nets))]
    if extra:
        lines += ["# EGRESS_EXTRA", "IPAddressAllow=" + " ".join(map(str, extra))]
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    p.add_argument("--hosts", default="finwealth.vn", help="tên miền HTTPS được gọi, cách nhau dấu phẩy")
    p.add_argument("--extra", default="", help="dải IP thêm (CIDR), cách nhau dấu phẩy")
    p.add_argument("--offline", action="store_true", help="không tải danh sách Telegram, dùng bản dự phòng")
    args = p.parse_args(argv)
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
    telegram, source = telegram_networks(args.offline)
    sys.stdout.write(render(telegram, source, {h: host_networks([h]) for h in hosts}, nameservers(), extra))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
