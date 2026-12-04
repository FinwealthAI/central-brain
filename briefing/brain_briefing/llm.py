"""Tóm tắt bằng LLM CỤC BỘ (Ollama /api/chat hoặc LM Studio / OpenAI /v1/chat/completions). Từ chối mọi địa chỉ công khai."""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit

import httpx

THINK = re.compile(r"<think>.*?</think>", re.S)


class LLMError(RuntimeError):
    pass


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


async def summarize(base_url: str, model: str, system: str, user: str, *, timeout: float = 300.0,
                    num_ctx: int = 16384, api: str = "ollama") -> str:
    base = base_url.rstrip("/")
    if not is_private_url(base):
        raise LLMError(f"LLM phải chạy trên máy/mạng riêng (localhost, LAN, Tailscale), không dùng: {base}")
    use_openai = api in ("openai", "lmstudio")
    if use_openai:
        endpoint = f"{base}/chat/completions" if base.endswith("/v1") else f"{base}/v1/chat/completions"
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "temperature": 0.2,
            "reasoning_effort": "none",
        }
    else:
        endpoint = f"{base}/api/chat"
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "think": False,
            "options": {"temperature": 0.2, "num_ctx": num_ctx},
        }
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False) as client:
            resp = await client.post(endpoint, json=body)
    except httpx.HTTPError as exc:
        raise LLMError(f"không gọi được LLM tại {base}: {type(exc).__name__}") from exc
    if resp.status_code != 200:
        raise LLMError(f"LLM trả HTTP {resp.status_code}: {resp.text[:200]}")
    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"] if use_openai else data["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        expected = "/v1/chat/completions" if use_openai else "/api/chat"
        raise LLMError(f"LLM trả dữ liệu không đúng dạng {expected}") from exc
    text = THINK.sub("", content or "").strip()
    if not text:
        raise LLMError("LLM trả về rỗng")
    return text
