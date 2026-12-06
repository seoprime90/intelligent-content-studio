# ADR-006: WordPress SSRF & Outbound Network Isolation Policy

- **Status:** Accepted (Implemented in CP04-PR1)
- **Date:** 2026-12-06

## Context
ICPE accepts tenant-configured WordPress `base_url` values and executes server-side HTTP requests from both FastAPI endpoints (connection testing, capability discovery) and background workers (draft creation, Rank Math sync). Without strict outbound network controls, a malicious or misconfigured `base_url` could trigger Server-Side Request Forgery (SSRF) against internal services (PostgreSQL, Redis, cloud metadata `169.254.169.254`, localhost) or bypass naive hostname checks via DNS rebinding or HTTP 3xx redirects.

## Decision
1. **Protocol & URL Validation:** Require `https://` when `ICPE_ENV=production` (HTTP permitted only in local/test environments). Reject URLs containing embedded credentials (`user:pass@host`) or non-standard ports unless explicitly allowlisted.
2. **DNS Resolution & IP Blocklist (Including IPv4-Mapped IPv6 & IPv6 ULA):** Resolve target hostnames via `socket.getaddrinfo` prior to connecting, unwrap any IPv4-mapped IPv6 address (`ip.ipv4_mapped`), and reject any resolved address that is private (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), IPv6 Unique Local (`fc00::/7`), loopback (`127.0.0.0/8`, `::1`), link-local (`169.254.0.0/16`, `fe80::/10`), multicast, unspecified, or reserved.
3. **DNS Pinning with Separated TCP & TLS Initialization (`httpx==0.29.0` / `httpcore==1.0.9`):** Override `httpcore.AsyncNetworkBackend.connect_tcp(host, port, ...)` inside a custom `httpx.AsyncHTTPTransport` so the TCP socket connects **directly to the validated pinned IP** (never re-resolving DNS). `httpcore` then initializes TLS on that connected `AsyncNetworkStream` via `start_tls(ssl_context=..., server_hostname=original_host)` (preserving TLS SNI certificate validation) and sends the original `Host` header.
4. **Redirect & Proxy Restrictions:** Set `follow_redirects=False` and `trust_env=False` on outbound `httpx.AsyncClient` instances so 3xx redirects and ambient environment proxies cannot bypass IP validation.
5. **Log & Audit Redaction:** Never log `Authorization` headers, Application Passwords, or raw response bodies containing credentials.

## Alternatives Considered
- **Controlled Egress Proxy Only:** Routing all WordPress traffic through a dedicated egress proxy (e.g., Squid/Envoy with private-CIDR ACLs). Stronger at the infrastructure layer, but adds operational infrastructure outside the current Modular Monolith + Redis stack. Recommended as an optional deployment-level enhancement (`settings.wp_egress_proxy_url`) rather than a mandatory V1 dependency.
- **Hostname-only regex validation:** Rejected because it is vulnerable to DNS rebinding and numeric/IPv6 representations.

## Consequences
- Eliminates SSRF and DNS-rebinding vectors against internal services and cloud metadata endpoints without adding external proxy infrastructure.
- Sites hosted on private RFC1918 networks cannot be targeted in production unless an explicit controlled egress allowlist is configured.

## Security & Testing Requirements
- Unit tests mocking `socket.getaddrinfo` for loopback, RFC1918, `169.254.169.254`, IPv6 ULA (`fc00::/7`, e.g. `fd12:3456::1`), IPv4-mapped IPv6 (`::ffff:127.0.0.1`, `::ffff:169.254.169.254`), DNS rebinding mismatch, and 3xx redirect rejection.
- **Actual TCP Destination Integration Test:** Start a local test listener / spy on `connect_tcp` proving the actual connected destination IP matches the validated pinned IP while preserving `Host` and TLS `server_hostname` (SNI), not merely mocked DNS resolution.
- Verify `follow_redirects=False` and `trust_env=False` on all WordPress/Rank Math HTTP clients.
