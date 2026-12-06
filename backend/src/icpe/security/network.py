"""Outbound SSRF protection, DNS pinning, and TLS/SNI-preserving HTTP transport."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx
from httpcore._backends.auto import AutoBackend

DEFAULT_ALLOWED_PORTS: frozenset[int] = frozenset({80, 443})

_BLOCKED_NETWORKS: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
    ipaddress.ip_network("2001:db8::/32"),
)

_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "app_password",
        "password",
        "secret",
        "token",
        "api_key",
        "x-wp-nonce",
    }
)


class SSRFError(ValueError):
    """Raised when an outbound URL or resolved IP violates SSRF policy."""


@dataclass(frozen=True, slots=True)
class ValidatedTarget:
    """Normalized outbound HTTP target validated against protocol and port rules."""

    scheme: str
    hostname: str
    port: int
    base_url: str


def validate_ip_address(
    raw_ip: str | ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Validate an IP address, unwrapping IPv4-mapped IPv6 addresses first."""
    try:
        candidate = raw_ip if not isinstance(raw_ip, str) else ipaddress.ip_address(raw_ip)
    except ValueError as exc:
        raise SSRFError(f"Invalid IP address: {raw_ip!r}") from exc

    if isinstance(candidate, ipaddress.IPv6Address) and candidate.ipv4_mapped is not None:
        candidate = candidate.ipv4_mapped

    if (
        candidate.is_private
        or candidate.is_loopback
        or candidate.is_link_local
        or candidate.is_multicast
        or candidate.is_unspecified
        or candidate.is_reserved
        or not candidate.is_global
        or any(candidate in net for net in _BLOCKED_NETWORKS)
    ):
        raise SSRFError(f"Blocked non-public IP address: {candidate}")

    return candidate


def validate_outbound_url(
    url: str,
    *,
    icpe_env: str = "development",
    allowed_ports: frozenset[int] = DEFAULT_ALLOWED_PORTS,
) -> ValidatedTarget:
    """Validate protocol, credentials, hostname, and port of an outbound URL."""
    cleaned = url.strip()
    if not cleaned:
        raise SSRFError("Outbound URL must not be empty.")

    try:
        parsed = urlsplit(cleaned)
    except ValueError as exc:
        raise SSRFError("Invalid outbound URL.") from exc

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise SSRFError(f"Unsupported URL scheme: {scheme or '<missing>'}")

    if icpe_env == "production" and scheme != "https":
        raise SSRFError("HTTPS is required for outbound WordPress connections in production.")

    if parsed.username is not None or parsed.password is not None:
        raise SSRFError("Embedded credentials in URLs are forbidden.")

    if parsed.fragment:
        raise SSRFError("URL fragments are not permitted for outbound API base URLs.")

    raw_host = parsed.hostname
    if not raw_host:
        raise SSRFError("Outbound URL must include a valid hostname.")

    hostname = raw_host.strip(".").lower()
    if not hostname:
        raise SSRFError("Outbound URL must include a valid hostname.")

    try:
        port = parsed.port
    except ValueError as exc:
        raise SSRFError("Invalid port in outbound URL.") from exc

    effective_port = port if port is not None else (443 if scheme == "https" else 80)
    if effective_port not in allowed_ports:
        raise SSRFError(f"Port {effective_port} is not in the allowed outbound port set.")

    # If the host is a literal IP, validate it immediately as well.
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        validate_ip_address(hostname)

    netloc_host = f"[{hostname}]" if ":" in hostname else hostname
    port_suffix = "" if (port is None) else f":{effective_port}"
    path = parsed.path.rstrip("/")
    normalized_base = f"{scheme}://{netloc_host}{port_suffix}{path}"
    return ValidatedTarget(
        scheme=scheme,
        hostname=hostname,
        port=effective_port,
        base_url=normalized_base,
    )


def resolve_and_validate_host(hostname: str, port: int) -> list[str]:
    """Resolve hostname via DNS and validate every returned IP address."""
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError(f"DNS resolution failed for host {hostname!r}: {exc}") from exc

    if not addr_infos:
        raise SSRFError(f"DNS resolution returned no addresses for host {hostname!r}.")

    validated_ips: list[str] = []
    seen: set[str] = set()
    for info in addr_infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0])
        if "%" in raw_ip:
            raise SSRFError(f"Scoped link-local IPv6 address is forbidden: {raw_ip}")
        validated = validate_ip_address(raw_ip)
        ip_str = str(validated)
        if ip_str not in seen:
            seen.add(ip_str)
            validated_ips.append(ip_str)

    if not validated_ips:
        raise SSRFError(f"No valid public IP addresses resolved for host {hostname!r}.")
    return validated_ips


class SSRFNetworkBackend(httpcore.AsyncNetworkBackend):
    """httpcore network backend that pins TCP connections to SSRF-validated IPs.

    `httpcore.AsyncHTTPConnection._connect` calls `connect_tcp(host=original_host, ...)`
    and subsequently calls `stream.start_tls(ssl_context=..., server_hostname=original_host)`.
    By resolving and pinning the IP inside `connect_tcp` while leaving `origin.host` intact,
    the TCP socket connects strictly to the validated IP while TLS SNI and the HTTP `Host`
    header preserve the original hostname.
    """

    def __init__(
        self,
        *,
        delegate: httpcore.AsyncNetworkBackend | None = None,
        allowed_ports: frozenset[int] = DEFAULT_ALLOWED_PORTS,
        pinned_host_ips: Mapping[str, str] | None = None,
    ) -> None:
        self._delegate = delegate or AutoBackend()
        self._allowed_ports = allowed_ports
        self._pinned_host_ips = {k.lower(): v for k, v in (pinned_host_ips or {}).items()}
        self.last_connected_ip: str | None = None
        self.last_requested_host: str | None = None

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if port not in self._allowed_ports:
            raise SSRFError(f"Port {port} is not in the allowed outbound port set.")

        normalized_host = host.strip("[]").lower()
        self.last_requested_host = normalized_host

        if normalized_host in self._pinned_host_ips:
            pinned_ip = str(validate_ip_address(self._pinned_host_ips[normalized_host]))
        else:
            resolved_ips = resolve_and_validate_host(normalized_host, port)
            pinned_ip = resolved_ips[0]

        self.last_connected_ip = pinned_ip
        return await self._delegate.connect_tcp(
            host=pinned_ip,
            port=port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise SSRFError("Unix domain sockets are forbidden for outbound WordPress connections.")

    async def sleep(self, seconds: float) -> None:
        await self._delegate.sleep(seconds)


class SSRFAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    """HTTPX async transport using `SSRFNetworkBackend` for DNS-pinned TCP connections."""

    def __init__(
        self,
        *,
        verify: ssl.SSLContext | str | bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: httpx.Limits | None = None,
        proxy: httpx._types.ProxyTypes | None = None,
        retries: int = 0,
        network_backend: SSRFNetworkBackend | None = None,
        allowed_ports: frozenset[int] = DEFAULT_ALLOWED_PORTS,
    ) -> None:
        effective_limits = limits or httpx.Limits(
            max_connections=100, max_keepalive_connections=20
        )
        if proxy is not None:
            raise SSRFError(
                "Explicit outbound HTTP proxies are disabled: fail-closed SSRF policy "
                "requires verified proxy-side private-CIDR ACL enforcement."
            )
        self.network_backend = network_backend or SSRFNetworkBackend(allowed_ports=allowed_ports)
        super().__init__(
            verify=verify,
            trust_env=False,
            http1=http1,
            http2=http2,
            limits=effective_limits,
            proxy=None,
            retries=retries,
        )
        ssl_context = httpx.create_ssl_context(verify=verify, trust_env=False)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context,
            max_connections=effective_limits.max_connections,
            max_keepalive_connections=effective_limits.max_keepalive_connections,
            keepalive_expiry=effective_limits.keepalive_expiry,
            http1=http1,
            http2=http2,
            retries=retries,
            network_backend=self.network_backend,
        )


def build_ssrf_safe_async_client(
    *,
    base_url: str,
    icpe_env: str = "development",
    auth: httpx.Auth | tuple[str, str] | None = None,
    verify_ssl: ssl.SSLContext | bool = True,
    timeout_seconds: float = 20.0,
    headers: Mapping[str, str] | None = None,
    egress_proxy_url: str = "",
    allowed_ports: frozenset[int] = DEFAULT_ALLOWED_PORTS,
    pre_resolve_dns: bool = True,
    network_backend: SSRFNetworkBackend | None = None,
) -> httpx.AsyncClient:
    """Construct an `httpx.AsyncClient` with SSRF, DNS-pinning, redirect, and proxy guards."""
    target = validate_outbound_url(base_url, icpe_env=icpe_env, allowed_ports=allowed_ports)

    if egress_proxy_url.strip():
        raise SSRFError(
            "Explicit outbound HTTP proxies (WP_EGRESS_PROXY_URL) are disabled: "
            "fail-closed SSRF policy does not allow unverified proxy egress."
        )

    if pre_resolve_dns and network_backend is None:
        resolve_and_validate_host(target.hostname, target.port)

    transport = SSRFAsyncHTTPTransport(
        verify=verify_ssl,
        proxy=None,
        network_backend=network_backend,
        allowed_ports=allowed_ports,
    )
    return httpx.AsyncClient(
        base_url=target.base_url,
        auth=auth,
        timeout=timeout_seconds,
        headers=dict(headers) if headers else None,
        transport=transport,
        follow_redirects=False,
        trust_env=False,
    )


def redact_sensitive_dict(data: Mapping[str, Any]) -> dict[str, Any]:
    """Return a shallow-redacted copy of headers or metadata for safe logging/auditing."""
    redacted: dict[str, Any] = {}
    for key, value in data.items():
        if key.lower() in _SENSITIVE_KEYS:
            redacted[key] = "[REDACTED]"
        elif isinstance(value, Mapping):
            redacted[key] = redact_sensitive_dict(value)
        else:
            redacted[key] = value
    return redacted
