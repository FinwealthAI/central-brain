"""Trạm chuyển tiếp thông báo iPhone (deploy/pushrelay.py): chỉ cho đúng một kiểu yêu cầu đi ra."""

from __future__ import annotations

import http.client
import importlib.util
import shutil
import socket
import ssl
import subprocess
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("pushrelay", ROOT / "deploy" / "pushrelay.py")
pushrelay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pushrelay)
HOST = pushrelay.UPSTREAM_HOST

GOOD = b'{"relayHandle":"h1","pushType":"alert","priority":10,"payload":{"aps":{"alert":{"title":"t","body":"b"}}}}'
pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="cần openssl")


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    d = tmp_path_factory.mktemp("pki")

    def sh(*args):
        subprocess.run(args, cwd=d, check=True, capture_output=True)

    sh("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "ca.key")
    sh("openssl", "req", "-x509", "-new", "-key", "ca.key", "-days", "2", "-subj", "/CN=t", "-out", "ca.crt",
       "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0", "-addext", "keyUsage=critical,keyCertSign",
       "-addext", f"nameConstraints=critical,permitted;DNS:{HOST}")
    sh("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", "leaf.key")
    sh("openssl", "req", "-new", "-key", "leaf.key", "-subj", f"/CN={HOST}", "-out", "leaf.csr")
    (d / "ext").write_text(f"subjectAltName=DNS:{HOST}\nextendedKeyUsage=serverAuth\n")
    sh("openssl", "x509", "-req", "-in", "leaf.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
       "-days", "2", "-extfile", "ext", "-out", "leaf.crt")
    return d


@pytest.fixture
def relay(certs, monkeypatch):
    forwarded: list[tuple[bytes, dict]] = []

    def fake_forward(body, headers):
        forwarded.append((body, headers))
        return 200, "application/json", b'{"ok":true}'

    monkeypatch.setattr(pushrelay, "forward", fake_forward)
    monkeypatch.setattr(pushrelay, "log", lambda msg: None)
    sock = socket.create_server(("127.0.0.1", 0))
    server = pushrelay.RelayServer(sock, pushrelay.tls_context(certs / "leaf.crt", certs / "leaf.key"))
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    ctx = ssl.create_default_context(cafile=str(certs / "ca.crt"))

    def call(method="POST", path=pushrelay.PATH, body=GOOD, headers=None, host=HOST):
        conn = http.client.HTTPSConnection("127.0.0.1", sock.getsockname()[1], context=ctx, timeout=5)
        conn.sock = ctx.wrap_socket(socket.create_connection(("127.0.0.1", sock.getsockname()[1])),
                                    server_hostname=HOST)
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        if host is not None:
            conn.putheader("Host", host)
        h = {"Content-Type": "application/json", "Authorization": "Bearer grant", **(headers or {})}
        if body is not None and "Content-Length" not in h:
            h["Content-Length"] = str(len(body))
        for k, v in h.items():
            conn.putheader(k, v)
        conn.endheaders(body)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    yield call, forwarded
    server.shutdown()
    server.server_close()


def test_forwards_only_allowlisted_headers(relay):
    call, forwarded = relay
    status, data = call(headers={"x-openclaw-gateway-signature": "sig", "x-openclaw-gateway-device-id": "dev",
                                 "x-openclaw-gateway-signed-at-ms": "1", "Cookie": "c=1", "X-Forwarded-For": "8.8.8.8"})
    assert (status, data) == (200, b'{"ok":true}')
    body, headers = forwarded[0]
    assert body == GOOD
    assert set(headers) == {"authorization", "content-type", "x-openclaw-gateway-signature",
                            "x-openclaw-gateway-device-id", "x-openclaw-gateway-signed-at-ms"}


@pytest.mark.parametrize("kwargs,status", [
    ({"path": "/v1/other"}, 404),
    ({"path": "/v1/push/send?x=1"}, 404),
    ({"method": "GET", "body": None}, 405),
    ({"method": "PUT"}, 405),
    ({"host": "evil.example.com"}, 421),
    ({"host": None}, 421),
    ({"body": b"x" * (8 * 1024 + 1)}, 413),
    ({"headers": {"Content-Type": "text/plain"}}, 415),
    ({"headers": {"Transfer-Encoding": "chunked"}}, 411),
    ({"headers": {"Content-Length": "\u00b2"}, "body": None}, 411),
    ({"body": b'{"a":1}'}, 422),
    ({"body": b'{"relayHandle":"h","pushType":"alert","payload":{},"extra":"x"}'}, 422),
    ({"body": b'{"relayHandle":"h","pushType":"other","payload":{}}'}, 422),
    ({"body": b"not json"}, 422),
    ({"headers": {"x-openclaw-gateway-signature": "s" * 2000}}, 400),
    ({"headers": {"x-openclaw-gateway-signed-at-ms": "12a"}}, 400),
])
def test_rejects_everything_else(relay, kwargs, status):
    call, forwarded = relay
    assert call(**kwargs)[0] == status
    assert forwarded == []


def test_invalid_requests_do_not_consume_rate_limit(relay):
    call, forwarded = relay
    for _ in range(pushrelay.RATE_LIMIT + 2):
        assert call(body=b'{"a":1}')[0] == 422
    assert call()[0] == 200


def test_rate_limit(relay):
    call, forwarded = relay
    codes = [call()[0] for _ in range(pushrelay.RATE_LIMIT + 2)]
    assert codes.count(200) == pushrelay.RATE_LIMIT and codes[-1] == 429
    assert len(forwarded) == pushrelay.RATE_LIMIT


def test_upstream_rejects_private_addresses(monkeypatch):
    monkeypatch.setattr(pushrelay.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.2", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.101.102.103", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.2", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("104.26.0.67", 443)),
    ])
    assert [a[3][0] for a in pushrelay.resolve_public(HOST, 443)] == ["104.26.0.67"]
