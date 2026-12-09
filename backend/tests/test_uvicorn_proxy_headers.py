"""End-to-end Uvicorn TCP/HTTP validation for `--forwarded-allow-ips` proxy header handling.

Note: These tests exercise Uvicorn's real TCP socket + `ProxyHeadersMiddleware` behavior
against FastAPI, PostgreSQL 17, and Redis 7. They do not validate external production
reverse-proxy topology or invent production trusted proxy CIDRs.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
import redis.asyncio as aioredis
import uvicorn
from fastapi import FastAPI, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from icpe.api.deps import get_auth_rate_limiter, get_password_hasher
from icpe.config import get_settings, validate_test_database_url
from icpe.db.auth_models import AuthSecurityEvent
from icpe.db.base import Base
from icpe.db.session import get_auth_db
from icpe.main import create_app
from icpe.security.passwords import BoundedArgon2idHasher
from icpe.security.rate_limit import AuthRateLimiter

_TEST_ORIGIN = "http://localhost:3000"
_DEFAULT_UA = "icpe-uvicorn-proxy-e2e/1.0"


async def _clear_login_rate_limit_keys(redis_client: aioredis.Redis) -> None:
    keys = [key async for key in redis_client.scan_iter(match="rl:auth:login:*", count=100)]
    if keys:
        await redis_client.delete(*keys)


@asynccontextmanager
async def _isolated_proxy_test_app(
    test_db_url: str,
    *,
    login_ip_limit: int = 2,
    login_email_limit: int = 50,
) -> AsyncIterator[tuple[async_sessionmaker[AsyncSession], FastAPI]]:
    """Create an isolated PG17 + Redis 7 FastAPI app with a read-only ASGI probe route."""
    safe_url = validate_test_database_url(test_db_url)
    engine: AsyncEngine = create_async_engine(safe_url, pool_size=5, max_overflow=5, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    hasher = BoundedArgon2idHasher(
        memory_cost_kib=19456,
        time_cost=2,
        parallelism=1,
        max_concurrency=4,
        queue_timeout_seconds=2.0,
    )

    get_settings.cache_clear()
    settings = get_settings()
    redis_client = aioredis.from_url(
        settings.redis_url,
        socket_connect_timeout=1.0,
        socket_timeout=1.0,
        decode_responses=True,
    )
    await _clear_login_rate_limit_keys(redis_client)

    limiter = AuthRateLimiter(
        redis_url=settings.redis_url,
        redis_client=redis_client,
        enable_lru_fallback=False,
        login_ip_limit=login_ip_limit,
        login_email_limit=login_email_limit,
    )

    app = create_app()

    @app.get("/_test/proxy-probe")
    async def _proxy_probe(request: Request) -> dict[str, str | None]:
        return {
            "client_host": request.client.host if request.client is not None else None,
            "scheme": request.url.scheme,
        }

    async def _override_auth_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_auth_db] = _override_auth_db
    app.dependency_overrides[get_password_hasher] = lambda: hasher
    app.dependency_overrides[get_auth_rate_limiter] = lambda: limiter

    try:
        yield factory, app
    finally:
        app.dependency_overrides.clear()
        await _clear_login_rate_limit_keys(redis_client)
        await limiter.aclose()
        await redis_client.aclose()
        hasher.close()
        await engine.dispose()
        get_settings.cache_clear()


@asynccontextmanager
async def _running_uvicorn_server(
    app: FastAPI,
    *,
    forwarded_allow_ips: str,
) -> AsyncIterator[str]:
    """Start a real Uvicorn server on an ephemeral loopback port with explicit Config."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]

    config = uvicorn.Config(
        app=app,
        host="127.0.0.1",
        port=port,
        proxy_headers=True,
        forwarded_allow_ips=forwarded_allow_ips,
        lifespan="on",
        log_level="warning",
        access_log=False,
        server_header=False,
        date_header=True,
        timeout_graceful_shutdown=2,
    )
    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve(sockets=[sock]))

    try:
        deadline = asyncio.get_running_loop().time() + 5.0
        while not server.started:
            if server_task.done():
                await server_task
                raise RuntimeError("Uvicorn server exited before becoming ready.")
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("Timed out waiting for ephemeral Uvicorn server startup.")
            await asyncio.sleep(0.01)

        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        try:
            await asyncio.wait_for(server_task, timeout=5.0)
        except TimeoutError:
            server_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await server_task
        with contextlib.suppress(OSError):
            sock.close()


@pytest.mark.asyncio
async def test_uvicorn_trusted_proxy_extracts_client_ip_and_isolates_rate_limits(
    test_db_url: str,
) -> None:
    async with _isolated_proxy_test_app(test_db_url, login_ip_limit=2) as (factory, app):
        async with (
            _running_uvicorn_server(app, forwarded_allow_ips="127.0.0.1") as base_url,
            httpx.AsyncClient(
                base_url=base_url,
                headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
            ) as client,
        ):
            probe = await client.get(
                "/_test/proxy-probe",
                headers={"X-Forwarded-For": "198.51.100.42"},
            )
            assert probe.status_code == 200
            assert probe.json() == {"client_host": "198.51.100.42", "scheme": "http"}

            # Client A exhausts its per-IP login bucket through the trusted proxy.
            r1 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "198.51.100.10"},
                json={"email": "client-a1@example.com", "password": "wrong-password"},
            )
            r2 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "198.51.100.10"},
                json={"email": "client-a2@example.com", "password": "wrong-password"},
            )
            r3 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "198.51.100.10"},
                json={"email": "client-a3@example.com", "password": "wrong-password"},
            )
            assert r1.status_code == 401
            assert r2.status_code == 401
            assert r3.status_code == 429
            assert "Retry-After" in r3.headers

            # Client B behind the same trusted proxy keeps an independent rate-limit bucket.
            r_other = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "203.0.113.20"},
                json={"email": "client-b@example.com", "password": "wrong-password"},
            )
            assert r_other.status_code == 401

        async with factory() as session:
            prefixes = (
                (
                    await session.execute(
                        select(AuthSecurityEvent.ip_prefix).order_by(
                            AuthSecurityEvent.created_at.asc()
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert prefixes == [
                "198.51.100.0/24",
                "198.51.100.0/24",
                "203.0.113.0/24",
            ]


@pytest.mark.asyncio
async def test_uvicorn_trusted_proxy_cidr_uses_rightmost_untrusted_hop_against_spoofed_prefix(
    test_db_url: str,
) -> None:
    async with _isolated_proxy_test_app(test_db_url, login_ip_limit=2) as (factory, app):
        async with (
            _running_uvicorn_server(
                app, forwarded_allow_ips="127.0.0.0/8, 10.10.0.0/24"
            ) as base_url,
            httpx.AsyncClient(
                base_url=base_url,
                headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
            ) as client,
        ):
            probe = await client.get(
                "/_test/proxy-probe",
                headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.77, 10.10.0.5"},
            )
            assert probe.status_code == 200
            assert probe.json() == {"client_host": "198.51.100.77", "scheme": "http"}

            # Rotating spoofed left-hand hops cannot bypass the right-most untrusted hop bucket.
            r1 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.77, 10.10.0.5"},
                json={"email": "hop1@example.com", "password": "wrong-password"},
            )
            r2 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "5.6.7.8, 198.51.100.77, 10.10.0.5"},
                json={"email": "hop2@example.com", "password": "wrong-password"},
            )
            r3 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "9.10.11.12, 198.51.100.77, 10.10.0.5"},
                json={"email": "hop3@example.com", "password": "wrong-password"},
            )
            assert r1.status_code == 401
            assert r2.status_code == 401
            assert r3.status_code == 429

        async with factory() as session:
            prefixes = (
                (
                    await session.execute(
                        select(AuthSecurityEvent.ip_prefix).order_by(
                            AuthSecurityEvent.created_at.asc()
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert prefixes == ["198.51.100.0/24", "198.51.100.0/24"]


@pytest.mark.asyncio
async def test_uvicorn_untrusted_peer_rejects_spoofed_headers_and_rate_limits_true_peer(
    test_db_url: str,
) -> None:
    async with _isolated_proxy_test_app(test_db_url, login_ip_limit=2) as (factory, app):
        async with (
            _running_uvicorn_server(app, forwarded_allow_ips="10.254.0.0/24") as base_url,
            httpx.AsyncClient(
                base_url=base_url,
                headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
            ) as client,
        ):
            probe = await client.get(
                "/_test/proxy-probe",
                headers={
                    "X-Forwarded-For": "198.51.100.1",
                    "X-Real-IP": "10.0.0.1",
                    "Forwarded": "for=192.0.2.55;proto=https",
                    "X-Forwarded-Proto": "https",
                },
            )
            assert probe.status_code == 200
            assert probe.json() == {"client_host": "127.0.0.1", "scheme": "http"}

            r1 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "198.51.100.11"},
                json={"email": "untrusted1@example.com", "password": "wrong-password"},
            )
            r2 = await client.post(
                "/api/v1/auth/login",
                headers={
                    "X-Forwarded-For": "198.51.100.22",
                    "X-Real-IP": "10.0.0.22",
                    "Forwarded": "for=192.0.2.22;proto=https",
                },
                json={"email": "untrusted2@example.com", "password": "wrong-password"},
            )
            r3 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "198.51.100.33"},
                json={"email": "untrusted3@example.com", "password": "wrong-password"},
            )
            assert r1.status_code == 401
            assert r2.status_code == 401
            assert r3.status_code == 429

        async with factory() as session:
            prefixes = (
                (
                    await session.execute(
                        select(AuthSecurityEvent.ip_prefix).order_by(
                            AuthSecurityEvent.created_at.asc()
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert prefixes == ["127.0.0.0/24", "127.0.0.0/24"]


@pytest.mark.asyncio
async def test_uvicorn_forwarded_proto_trusted_vs_untrusted(test_db_url: str) -> None:
    async with _isolated_proxy_test_app(test_db_url) as (_factory, app):
        async with (
            _running_uvicorn_server(app, forwarded_allow_ips="127.0.0.1") as trusted_url,
            httpx.AsyncClient(base_url=trusted_url) as trusted_client,
        ):
            trusted_resp = await trusted_client.get(
                "/_test/proxy-probe",
                headers={"X-Forwarded-Proto": "https"},
            )
            assert trusted_resp.status_code == 200
            assert trusted_resp.json() == {"client_host": "127.0.0.1", "scheme": "https"}

        async with (
            _running_uvicorn_server(app, forwarded_allow_ips="10.254.0.0/24") as untrusted_url,
            httpx.AsyncClient(base_url=untrusted_url) as untrusted_client,
        ):
            untrusted_resp = await untrusted_client.get(
                "/_test/proxy-probe",
                headers={"X-Forwarded-Proto": "https"},
            )
            assert untrusted_resp.status_code == 200
            assert untrusted_resp.json() == {"client_host": "127.0.0.1", "scheme": "http"}
