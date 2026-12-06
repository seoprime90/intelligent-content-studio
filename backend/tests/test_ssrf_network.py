"""SSRF protection, DNS-pinning, TLS/SNI preservation, and redirect/proxy guard tests."""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import socket
import ssl
import tempfile
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from icpe.integrations.wordpress import WordPressRestAdapter
from icpe.security.network import (
    SSRFAsyncHTTPTransport,
    SSRFError,
    SSRFNetworkBackend,
    build_ssrf_safe_async_client,
    redact_sensitive_dict,
    resolve_and_validate_host,
    validate_ip_address,
    validate_outbound_url,
)


def _fake_addrinfo(ip: str, port: int = 443) -> list[Any]:
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
    return [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr)]


def _generate_self_signed_cert(hostname: str, tmp_dir: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(hostname)]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_dir / "cert.pem"
    key_path = tmp_dir / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def test_validate_outbound_url_rules() -> None:
    target = validate_outbound_url("https://Blog.Example.COM/wp/", icpe_env="production")
    assert target.scheme == "https"
    assert target.hostname == "blog.example.com"
    assert target.port == 443
    assert target.base_url == "https://blog.example.com/wp"

    # HTTP allowed in dev/test, forbidden in production
    dev_target = validate_outbound_url("http://wp.example.com/", icpe_env="development")
    assert dev_target.port == 80
    with pytest.raises(SSRFError, match="HTTPS is required"):
        validate_outbound_url("http://wp.example.com/", icpe_env="production")

    # Rejects embedded credentials, fragments, unsupported schemes, non-standard ports
    for bad_url in (
        "",
        "ftp://wp.example.com",
        "file:///etc/passwd",
        "https://user:pass@wp.example.com",
        "https://wp.example.com/#frag",
        "https://wp.example.com:8443",
        "http://127.0.0.1",
        "https://[::1]",
        "https://169.254.169.254",
    ):
        with pytest.raises(SSRFError):
            validate_outbound_url(bad_url, icpe_env="development")


@pytest.mark.parametrize(
    "blocked_ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.10",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "::1",
        "::",
        "fd12:3456::1",
        "fc00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "::ffff:10.0.0.5",
    ],
)
def test_validate_ip_address_blocks_non_public(blocked_ip: str) -> None:
    with pytest.raises(SSRFError):
        validate_ip_address(blocked_ip)


def test_validate_ip_address_allows_public_and_unwraps_mapped_public() -> None:
    assert validate_ip_address("93.184.216.34") == ipaddress.IPv4Address("93.184.216.34")
    assert validate_ip_address("::ffff:93.184.216.34") == ipaddress.IPv4Address("93.184.216.34")


def test_resolve_and_validate_host_blocks_mixed_and_rebinding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Mixed public + private IP in a single DNS response must be rejected
    def _mixed(*args: Any, **kwargs: Any) -> list[Any]:
        return _fake_addrinfo("93.184.216.34") + _fake_addrinfo("169.254.169.254")

    monkeypatch.setattr(socket, "getaddrinfo", _mixed)
    with pytest.raises(SSRFError, match="Blocked non-public IP"):
        resolve_and_validate_host("dual.example.com", 443)

    # Scoped IPv6 link-local must be rejected
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: _fake_addrinfo("fe80::1%eth0"))
    with pytest.raises(SSRFError, match="Scoped link-local"):
        resolve_and_validate_host("scoped.example.com", 443)


@pytest.mark.asyncio
async def test_dns_rebinding_blocked_at_connect_tcp(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def _rebinding_dns(*args: Any, **kwargs: Any) -> list[Any]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _fake_addrinfo("93.184.216.34")
        return _fake_addrinfo("127.0.0.1")

    monkeypatch.setattr(socket, "getaddrinfo", _rebinding_dns)

    client = build_ssrf_safe_async_client(
        base_url="https://rebinding.example.com",
        icpe_env="production",
        pre_resolve_dns=True,
    )
    async with client:
        with pytest.raises(SSRFError, match="Blocked non-public IP"):
            await client.get("/wp-json/wp/v2/types")
    assert calls == 2


@pytest.mark.asyncio
async def test_client_enforces_no_redirects_and_ignores_env_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: _fake_addrinfo("93.184.216.34"))

    client = build_ssrf_safe_async_client(
        base_url="https://wp.example.com",
        icpe_env="production",
    )
    assert client.follow_redirects is False
    assert client.trust_env is False
    await client.aclose()

    # Unix domain socket attempts must fail
    backend = SSRFNetworkBackend()
    with pytest.raises(SSRFError, match="Unix domain sockets"):
        await backend.connect_unix_socket("/var/run/docker.sock")


@pytest.mark.asyncio
async def test_explicit_egress_proxy_fails_closed() -> None:
    """Explicit proxy configuration must fail closed rather than bypassing SSRFNetworkBackend."""
    with pytest.raises(SSRFError, match="Explicit outbound HTTP proxies are disabled"):
        SSRFAsyncHTTPTransport(proxy="http://127.0.0.1:8888")

    with pytest.raises(SSRFError, match="Explicit outbound HTTP proxies are disabled"):
        SSRFAsyncHTTPTransport(proxy="https://proxy.example.com:443")

    with pytest.raises(SSRFError, match="WP_EGRESS_PROXY_URL"):
        build_ssrf_safe_async_client(
            base_url="https://wp.example.com",
            icpe_env="production",
            egress_proxy_url="https://proxy.example.com:443",
        )

    adapter = WordPressRestAdapter(
        base_url="https://wp.example.com",
        egress_proxy_url="https://proxy.example.com:443",
        icpe_env="production",
    )
    check = await adapter.test_connection()
    assert check.ok is False
    assert check.details["error_code"] == "ssrf_blocked"

    with pytest.raises(SSRFError, match="WP_EGRESS_PROXY_URL"):
        await adapter.discover_capabilities()


@pytest.mark.asyncio
async def test_real_tcp_and_tls_sni_destination_pinning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove TCP connects to the validated pinned IP while preserving TLS SNI & Host header."""
    hostname = "wp-pinned.example.com"
    pinned_public_ip = "93.184.216.34"

    with tempfile.TemporaryDirectory() as tmp:
        cert_path, key_path = _generate_self_signed_cert(hostname, Path(tmp))

        server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_ssl.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

        observed_sni: list[str | None] = []
        observed_request_lines: list[bytes] = []

        def _sni_callback(
            ssl_sock: ssl.SSLSocket, server_name: str | None, _ctx: ssl.SSLContext
        ) -> None:
            observed_sni.append(server_name)

        server_ssl.sni_callback = _sni_callback

        async def _handle_client(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                data = await reader.read(4096)
                observed_request_lines.append(data)
                body = b'{"ok":true}'
                writer.write(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
                    + body
                )
                await writer.drain()
            finally:
                writer.close()

        server = await asyncio.start_server(_handle_client, "127.0.0.1", 0, ssl=server_ssl)
        port = server.sockets[0].getsockname()[1]

        recorded_tcp_targets: list[tuple[str, int]] = []

        class _LocalRedirectDelegate(httpcore.AsyncNetworkBackend):
            def __init__(self) -> None:
                from httpcore._backends.auto import AutoBackend

                self._real = AutoBackend()

            async def connect_tcp(
                self,
                host: str,
                port: int,
                timeout: float | None = None,
                local_address: str | None = None,
                socket_options: Any = None,
            ) -> httpcore.AsyncNetworkStream:
                recorded_tcp_targets.append((host, port))
                # Redirect the already-pinned public IP to our local TLS test listener
                return await self._real.connect_tcp(
                    host="127.0.0.1",
                    port=port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )

            async def connect_unix_socket(
                self, path: str, timeout: float | None = None, socket_options: Any = None
            ) -> httpcore.AsyncNetworkStream:
                raise NotImplementedError

            async def sleep(self, seconds: float) -> None:
                await self._real.sleep(seconds)

        monkeypatch.setattr(
            socket, "getaddrinfo", lambda *a, **kw: _fake_addrinfo(pinned_public_ip, port)
        )

        client_ssl = ssl.create_default_context(cafile=str(cert_path))
        backend = SSRFNetworkBackend(
            delegate=_LocalRedirectDelegate(),
            allowed_ports=frozenset({port}),
        )
        transport = SSRFAsyncHTTPTransport(
            verify=client_ssl,
            network_backend=backend,
            allowed_ports=frozenset({port}),
        )

        try:
            async with httpx.AsyncClient(
                base_url=f"https://{hostname}:{port}",
                transport=transport,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                resp = await client.get("/wp-json/wp/v2/types")
                assert resp.status_code == 200
                assert resp.json() == {"ok": True}
        finally:
            server.close()
            await server.wait_closed()

        assert recorded_tcp_targets == [(pinned_public_ip, port)]
        assert backend.last_requested_host == hostname
        assert backend.last_connected_ip == pinned_public_ip
        assert observed_sni == [hostname]
        assert observed_request_lines
        raw_req = observed_request_lines[0].decode("latin1")
        assert f"host: {hostname}:{port}" in raw_req.lower()


def test_redact_sensitive_dict() -> None:
    cleaned = redact_sensitive_dict(
        {
            "Authorization": "Basic abc123",
            "app_password": "secret-password",
            "nested": {"Cookie": "sid=1", "ok": "value"},
            "safe": "visible",
        }
    )
    assert cleaned == {
        "Authorization": "[REDACTED]",
        "app_password": "[REDACTED]",
        "nested": {"Cookie": "[REDACTED]", "ok": "value"},
        "safe": "visible",
    }
