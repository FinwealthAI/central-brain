"""Kiểm địa chỉ thuộc máy này / mạng riêng (LAN, Tailscale) — dùng cho MCP http:// và hardening_check."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit


def _private_ip(addr: str) -> bool:
    ip = ipaddress.ip_address(addr)
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_private or ip.is_link_local:
        return True
    return ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10")  # Tailscale (CGNAT)


def is_private_url(url: str) -> bool:
    """Máy này, LAN hoặc Tailscale. Tên miền: MỌI địa chỉ phân giải ra phải là địa chỉ riêng."""
    parts = urlsplit(url)
    host = parts.hostname
    if parts.scheme not in ("http", "https") or not host:
        return False
    try:
        return _private_ip(host)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, parts.port or 80, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    addrs = {info[4][0] for info in infos}
    return bool(addrs) and all(_private_ip(a.split("%")[0]) for a in addrs)
