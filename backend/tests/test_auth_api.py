"""Real PostgreSQL 17 integration, concurrency, outage, and proxy-IP tests for AUTH-02."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from icpe.api.deps import get_auth_rate_limiter, get_password_hasher
from icpe.config import derive_sync_database_url, get_settings, validate_test_database_url
from icpe.db.auth_models import (
    AuthSecurityEvent,
    RefreshToken,
    TenantInvitation,
    TenantMembership,
    User,
)
from icpe.db.base import Base
from icpe.db.models import Tenant
from icpe.db.session import dispose_engine, get_auth_db
from icpe.main import create_app
from icpe.security.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, REFRESH_COOKIE_NAME
from icpe.security.passwords import BoundedArgon2idHasher
from icpe.security.rate_limit import AuthRateLimiter
from icpe.security.tokens import generate_ed25519_pem_pair, sha256_hex

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_TEST_ORIGIN = "http://testserver"
_DEFAULT_UA = "ICPE-Pytest/1.0"


class _HealthyInMemoryRedis:
    """Thread/async-safe deterministic Redis stub matching our Lua fixed-window eval API."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}
        self.deleted_patterns: list[str] = []

    async def eval(self, _script: str, _numkeys: int, key: str, window_raw: str) -> list[int]:
        nxt = self.counts.get(key, 0) + 1
        self.counts[key] = nxt
        return [nxt, int(window_raw)]

    async def scan_iter(self, match: str = "*", count: int = 100) -> AsyncIterator[str]:
        self.deleted_patterns.append(match)
        if False:  # pragma: no cover
            yield ""

    async def delete(self, *_keys: str) -> int:
        return 0

    async def aclose(self) -> None:
        return None


class _BrokenRedis:
    """Simulates a hard Redis outage across eval, scan_iter, and delete."""

    async def eval(self, *_args: object, **_kwargs: object) -> object:
        raise RedisConnectionError("Simulated Redis outage")

    async def scan_iter(self, **_kwargs: object) -> AsyncIterator[str]:
        raise RedisConnectionError("Simulated Redis outage")
        yield ""  # pragma: no cover

    async def delete(self, *_keys: object) -> int:
        raise RedisConnectionError("Simulated Redis outage")

    async def aclose(self) -> None:
        return None


@asynccontextmanager
async def _multi_session_pg_app(
    test_db_url: str,
    *,
    redis_client: object | None = None,
    enable_lru_fallback: bool = False,
    login_ip_limit: int = 100,
    login_email_limit: int = 100,
    max_hash_concurrency: int = 4,
    hash_queue_timeout: float = 2.0,
) -> AsyncIterator[
    tuple[
        AsyncEngine,
        async_sessionmaker[AsyncSession],
        BoundedArgon2idHasher,
        AuthRateLimiter,
        FastAPI,
    ]
]:
    """Create an isolated schema + multi-session PG17 AsyncEngine wired to FastAPI."""
    safe_url = validate_test_database_url(test_db_url)
    engine = create_async_engine(safe_url, pool_size=10, max_overflow=10, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    hasher = BoundedArgon2idHasher(
        memory_cost_kib=19456,
        time_cost=2,
        parallelism=1,
        max_concurrency=max_hash_concurrency,
        queue_timeout_seconds=hash_queue_timeout,
    )
    stub_redis = redis_client if redis_client is not None else _HealthyInMemoryRedis()
    limiter = AuthRateLimiter(
        redis_url="redis://localhost:6380/0",
        redis_client=stub_redis,  # type: ignore[arg-type]
        enable_lru_fallback=enable_lru_fallback,
        login_ip_limit=login_ip_limit,
        login_email_limit=login_email_limit,
    )

    get_settings.cache_clear()
    app = create_app()

    async def _override_auth_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_auth_db] = _override_auth_db
    app.dependency_overrides[get_password_hasher] = lambda: hasher
    app.dependency_overrides[get_auth_rate_limiter] = lambda: limiter

    try:
        yield engine, factory, hasher, limiter, app
    finally:
        app.dependency_overrides.clear()
        await limiter.aclose()
        hasher.close()
        await engine.dispose()
        get_settings.cache_clear()


@asynccontextmanager
async def _isolated_0004_auth_login_db(
    base_test_url: str,
) -> AsyncIterator[tuple[str, str]]:
    """Isolated 0004-migrated PG17 DB + ephemeral `icpe_auth_login` principal for full workflow."""
    parsed = make_url(validate_test_database_url(base_test_url))
    base_db = parsed.database or "icpe_test"
    suffix = uuid.uuid4().hex[:8]
    isolated_db = f"{base_db}_auth02api_{suffix}_test"
    login_role = f"icpe_auth_login_api_{suffix}"
    login_pw = f"AuthApi_{uuid.uuid4().hex}!"

    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    mig_async_url = parsed.set(database=isolated_db).render_as_string(hide_password=False)
    mig_sync_url = derive_sync_database_url(mig_async_url)
    auth_async_url = parsed.set(
        database=isolated_db, username=login_role, password=login_pw
    ).render_as_string(hide_password=False)

    def _setup() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {isolated_db}")

        prev_url = os.environ.get("DATABASE_URL")
        prev_sync = os.environ.get("DATABASE_URL_SYNC")
        try:
            os.environ["DATABASE_URL"] = mig_async_url
            os.environ["DATABASE_URL_SYNC"] = mig_sync_url
            get_settings.cache_clear()
            cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
            cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
            command.upgrade(cfg, "head")
        finally:
            if prev_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev_url
            if prev_sync is None:
                os.environ.pop("DATABASE_URL_SYNC", None)
            else:
                os.environ["DATABASE_URL_SYNC"] = prev_sync
            get_settings.cache_clear()

        mig_raw_sync = mig_sync_url.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(mig_raw_sync) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    CREATE ROLE {login_role}
                        LOGIN PASSWORD '{login_pw}'
                        NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS INHERIT;
                    GRANT CONNECT ON DATABASE {isolated_db} TO {login_role};
                    GRANT icpe_auth_lookup TO {login_role}
                        WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;
                    INSERT INTO tenants (id, name, status)
                    VALUES ('ten_one', 'Workspace One', 'active'),
                           ('ten_two', 'Workspace Two', 'active');
                    INSERT INTO users (
                        id, email, display_name, status, is_platform_admin,
                        must_change_password, token_version, failed_login_attempts
                    )
                    VALUES (
                        'usr_inviter', 'owner@example.com', 'Owner User', 'active',
                        FALSE, FALSE, 1, 0
                    );
                    INSERT INTO tenant_memberships (
                        id, user_id, tenant_id, role, status, is_default
                    )
                    VALUES ('mem_owner_1', 'usr_inviter', 'ten_one', 'owner', 'active', TRUE);
                    """
                )
            conn.commit()

    def _teardown() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
            conn.execute(f"DROP ROLE IF EXISTS {login_role}")

    await asyncio.to_thread(_setup)
    try:
        yield mig_async_url, auth_async_url
    finally:
        await asyncio.to_thread(_teardown)


# ---------------------------------------------------------------------------
# 1. Full end-to-end AUTH-02 lifecycle directly over `icpe_auth_login` role
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_full_auth_lifecycle_via_icpe_auth_login_and_prohibited_routes(
    test_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _isolated_0004_auth_login_db(test_db_url) as (admin_url, auth_login_url):
        admin_engine = create_async_engine(admin_url, future=True)
        invite_token = "invite-secret-token-256-bits-clean"
        now = datetime.now(UTC)

        # Seed a pending invitation row as migration owner.
        async with async_sessionmaker(admin_engine, expire_on_commit=False)() as seed_sess:
            seed_sess.add(
                TenantInvitation(
                    id="inv_new_1",
                    tenant_id="ten_one",
                    user_id=None,
                    email="invitee@example.com",
                    role="editor",
                    token_hash=sha256_hex(invite_token),
                    invited_by="usr_inviter",
                    expires_at=now + timedelta(hours=24),
                )
            )
            await seed_sess.commit()

        await dispose_engine()
        monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", auth_login_url)
        get_settings.cache_clear()

        stub_redis = _HealthyInMemoryRedis()
        limiter = AuthRateLimiter(
            redis_url="redis://localhost:6380/0",
            redis_client=stub_redis,  # type: ignore[arg-type]
        )
        app = create_app()
        app.dependency_overrides[get_auth_rate_limiter] = lambda: limiter

        try:
            transport = ASGITransport(app=app, client=("203.0.113.25", 12345))
            async with AsyncClient(
                transport=transport,
                base_url=_TEST_ORIGIN,
                headers={"User-Agent": _DEFAULT_UA},
            ) as client:
                # Absent public registration / self-service reset endpoints return 404.
                for absent_path in (
                    "/api/v1/auth/register",
                    "/api/v1/auth/password/forgot",
                    "/api/v1/auth/password/reset",
                ):
                    r_absent = await client.post(absent_path, json={})
                    assert r_absent.status_code == 404

                # Invitation rejects <12 and >128 char passwords before DB lock.
                r_weak = await client.post(
                    "/api/v1/auth/invitations/accept",
                    json={"token": invite_token, "display_name": "Invitee", "password": "short"},
                )
                assert r_weak.status_code == 422

                # Redeem invitation cleanly as icpe_auth_login (201, no session cookies issued).
                r_accept = await client.post(
                    "/api/v1/auth/invitations/accept",
                    json={
                        "token": invite_token,
                        "display_name": "New Editor",
                        "password": "StrongInitialPassword!23",
                    },
                )
                assert r_accept.status_code == 201
                assert r_accept.json()["tenant_id"] == "ten_one"
                assert r_accept.json()["role"] == "editor"
                assert REFRESH_COOKIE_NAME not in r_accept.cookies

                user_id = r_accept.json()["user"]["id"]
                # Grant membership in ten_two for switch-tenant check.
                async with async_sessionmaker(admin_engine, expire_on_commit=False)() as adm:
                    adm.add(
                        TenantMembership(
                            id="mem_switch_2",
                            user_id=user_id,
                            tenant_id="ten_two",
                            role="admin",
                            status="active",
                            is_default=False,
                        )
                    )
                    await adm.commit()

                # Login requires Origin or Referer fallback (403 when both missing).
                r_no_origin = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "invitee@example.com", "password": "StrongInitialPassword!23"},
                )
                assert r_no_origin.status_code == 403

                # Referer fallback works only when Origin is absent.
                r_login = await client.post(
                    "/api/v1/auth/login",
                    headers={"Referer": f"{_TEST_ORIGIN}/login"},
                    json={"email": "invitee@example.com", "password": "StrongInitialPassword!23"},
                )
                assert r_login.status_code == 200
                body = r_login.json()
                assert body["active_tenant"]["id"] == "ten_one"
                assert body["active_tenant"]["role"] == "editor"
                access_1 = body["access_token"]
                csrf_1 = body["csrf_token"]
                refresh_1 = client.cookies.get(REFRESH_COOKIE_NAME)
                assert refresh_1 and csrf_1

                # GET /me requires valid Bearer token.
                assert (await client.get("/api/v1/auth/me")).status_code == 401
                r_me = await client.get(
                    "/api/v1/auth/me", headers={"Authorization": f"Bearer {access_1}"}
                )
                assert r_me.status_code == 200
                assert r_me.json()["user"]["email"] == "invitee@example.com"

                # POST /refresh enforces double-submit CSRF (403 without header).
                r_ref_nocsrf = await client.post(
                    "/api/v1/auth/refresh", headers={"Origin": _TEST_ORIGIN}
                )
                assert r_ref_nocsrf.status_code == 403

                r_ref = await client.post(
                    "/api/v1/auth/refresh",
                    headers={"Origin": _TEST_ORIGIN, CSRF_HEADER_NAME: csrf_1},
                )
                assert r_ref.status_code == 200
                access_2 = r_ref.json()["access_token"]
                csrf_2 = r_ref.json()["csrf_token"]
                assert csrf_2 != csrf_1
                assert client.cookies.get(REFRESH_COOKIE_NAME) != refresh_1

                # Switch tenant to authorized ten_two (200) vs unauthorized ten_unknown (403).
                r_sw_bad = await client.post(
                    "/api/v1/auth/switch-tenant",
                    headers={
                        "Authorization": f"Bearer {access_2}",
                        "Origin": _TEST_ORIGIN,
                        CSRF_HEADER_NAME: csrf_2,
                    },
                    json={"tenant_id": "ten_unknown"},
                )
                assert r_sw_bad.status_code == 403

                r_sw = await client.post(
                    "/api/v1/auth/switch-tenant",
                    headers={
                        "Authorization": f"Bearer {access_2}",
                        "Origin": _TEST_ORIGIN,
                        CSRF_HEADER_NAME: csrf_2,
                    },
                    json={"tenant_id": "ten_two"},
                )
                assert r_sw.status_code == 200
                assert r_sw.json()["active_tenant"]["id"] == "ten_two"
                assert r_sw.json()["active_tenant"]["role"] == "admin"
                access_3 = r_sw.json()["access_token"]
                assert r_sw.json()["csrf_token"] != csrf_2

                # Password change rejects new == current (422) and updates cleanly (204).
                r_pw_same = await client.post(
                    "/api/v1/auth/password/change",
                    headers={"Authorization": f"Bearer {access_3}"},
                    json={
                        "current_password": "StrongInitialPassword!23",
                        "new_password": "StrongInitialPassword!23",
                    },
                )
                assert r_pw_same.status_code == 422

                r_pw = await client.post(
                    "/api/v1/auth/password/change",
                    headers={"Authorization": f"Bearer {access_3}"},
                    json={
                        "current_password": "StrongInitialPassword!23",
                        "new_password": "RotatedStrongPassword!99",
                    },
                )
                assert r_pw.status_code == 204
                # token_version incremented -> prior access_3 token is immediately rejected.
                assert (
                    await client.get(
                        "/api/v1/auth/me", headers={"Authorization": f"Bearer {access_3}"}
                    )
                ).status_code == 401

                # Re-login with rotated password & test logout + logout-all.
                r_relogin = await client.post(
                    "/api/v1/auth/login",
                    headers={"Origin": _TEST_ORIGIN},
                    json={
                        "email": "invitee@example.com",
                        "password": "RotatedStrongPassword!99",
                    },
                )
                assert r_relogin.status_code == 200
                csrf_4 = r_relogin.json()["csrf_token"]
                access_4 = r_relogin.json()["access_token"]

                r_lo_all = await client.post(
                    "/api/v1/auth/logout-all", headers={"Authorization": f"Bearer {access_4}"}
                )
                assert r_lo_all.status_code == 204
                assert (
                    await client.get(
                        "/api/v1/auth/me", headers={"Authorization": f"Bearer {access_4}"}
                    )
                ).status_code == 401

                # Fresh login then single-session logout.
                r_relogin2 = await client.post(
                    "/api/v1/auth/login",
                    headers={"Origin": _TEST_ORIGIN},
                    json={
                        "email": "invitee@example.com",
                        "password": "RotatedStrongPassword!99",
                    },
                )
                assert r_relogin2.status_code == 200
                r_lo = await client.post(
                    "/api/v1/auth/logout",
                    headers={
                        "Origin": _TEST_ORIGIN,
                        CSRF_HEADER_NAME: r_relogin2.json()["csrf_token"],
                    },
                )
                assert r_lo.status_code == 204
                assert csrf_4  # sanity check unused var

                # Zero plaintext secrets in auth_security_events.
                async with async_sessionmaker(admin_engine, expire_on_commit=False)() as check:
                    events = (await check.execute(select(AuthSecurityEvent))).scalars().all()
                    assert len(events) >= 5
                    serialized = json.dumps(
                        [
                            {
                                "type": e.event_type,
                                "email_hash": e.email_hash,
                                "ip_prefix": e.ip_prefix,
                                "details": e.details_json,
                            }
                            for e in events
                        ]
                    )
                    for secret in (
                        invite_token,
                        "StrongInitialPassword!23",
                        "RotatedStrongPassword!99",
                        refresh_1,
                        csrf_1,
                    ):
                        assert secret not in serialized
        finally:
            await limiter.aclose()
            await dispose_engine()
            await admin_engine.dispose()
            get_settings.cache_clear()


# ---------------------------------------------------------------------------
# 2. Login non-enumeration, legacy <12 password, timing parity & overload
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("redis_down", [False, True])
async def test_login_non_enumeration_uniform_argon2_work_and_legacy_password(
    test_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    redis_down: bool,
) -> None:
    redis_obj: object = _BrokenRedis() if redis_down else _HealthyInMemoryRedis()
    async with _multi_session_pg_app(test_db_url, redis_client=redis_obj) as (
        _engine,
        factory,
        hasher,
        _limiter,
        app,
    ):
        now = datetime.now(UTC)
        legacy_hash = hasher._hasher.hash("legacy8!")
        strong_hash = hasher._hasher.hash("StrongUserPass!123")

        async with factory() as seed:
            seed.add(Tenant(id="ten_main", name="Main Workspace", status="active"))
            seed.add_all(
                [
                    User(
                        id="usr_legacy",
                        email="legacy@example.com",
                        display_name="Legacy",
                        password_hash=legacy_hash,
                        status="active",
                    ),
                    User(
                        id="usr_locked",
                        email="locked@example.com",
                        display_name="Locked",
                        password_hash=strong_hash,
                        status="active",
                        failed_login_attempts=5,
                        locked_until=now + timedelta(minutes=10),
                    ),
                    User(
                        id="usr_disabled",
                        email="disabled@example.com",
                        display_name="Disabled",
                        password_hash=strong_hash,
                        status="disabled",
                    ),
                    User(
                        id="usr_nomem",
                        email="nomem@example.com",
                        display_name="No Membership",
                        password_hash=strong_hash,
                        status="active",
                    ),
                ]
            )
            await seed.flush()
            seed.add_all(
                [
                    TenantMembership(
                        id="mem_leg",
                        user_id="usr_legacy",
                        tenant_id="ten_main",
                        role="editor",
                        status="active",
                        is_default=True,
                    ),
                    TenantMembership(
                        id="mem_lock",
                        user_id="usr_locked",
                        tenant_id="ten_main",
                        role="editor",
                        status="active",
                        is_default=True,
                    ),
                    TenantMembership(
                        id="mem_dis",
                        user_id="usr_disabled",
                        tenant_id="ten_main",
                        role="editor",
                        status="active",
                        is_default=True,
                    ),
                ]
            )
            await seed.commit()

        verify_calls = 0
        orig_verify = hasher._verify_sync

        def counted_verify(h: str, p: str) -> bool:
            nonlocal verify_calls
            verify_calls += 1
            return orig_verify(h, p)

        monkeypatch.setattr(hasher, "_verify_sync", counted_verify)

        transport = ASGITransport(app=app, client=("203.0.113.10", 5000))
        async with AsyncClient(
            transport=transport,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
        ) as client:
            # All non-auth failures return identical 401 + 1 Argon2id call each.
            cases = [
                ("unknown@example.com", "AnyPassword!123"),
                ("legacy@example.com", "wrong-password"),
                ("locked@example.com", "StrongUserPass!123"),  # valid password while locked
                ("locked@example.com", "wrong-password"),
                ("disabled@example.com", "StrongUserPass!123"),  # valid password while disabled
                ("disabled@example.com", "wrong-password"),
            ]
            latencies_ms: list[float] = []
            for email, pw in cases:
                before = verify_calls
                t0 = time.perf_counter()
                resp = await client.post(
                    "/api/v1/auth/login", json={"email": email, "password": pw}
                )
                latencies_ms.append((time.perf_counter() - t0) * 1000.0)
                assert resp.status_code == 401
                assert resp.json() == {"detail": "Invalid email or password"}
                assert REFRESH_COOKIE_NAME not in resp.cookies
                assert verify_calls == before + 1

            # Ensure no fast short-circuit occurred (min latency is real Argon2id work).
            assert min(latencies_ms) >= 5.0

            # Locked account lockout fields remained untouched.
            async with factory() as chk:
                u_locked = (
                    await chk.execute(select(User).where(User.id == "usr_locked"))
                ).scalar_one()
                assert u_locked.failed_login_attempts == 5
                assert u_locked.locked_until is not None

            # Authenticated no-membership returns 403 ONLY on valid password (401 on wrong pw).
            r_nomem_bad = await client.post(
                "/api/v1/auth/login",
                json={"email": "nomem@example.com", "password": "wrong-password"},
            )
            assert r_nomem_bad.status_code == 401
            r_nomem_ok = await client.post(
                "/api/v1/auth/login",
                json={"email": "nomem@example.com", "password": "StrongUserPass!123"},
            )
            assert r_nomem_ok.status_code == 403

            # >128 char password rejected pre-hash with 0 Argon2id calls.
            before_oversized = verify_calls
            r_big = await client.post(
                "/api/v1/auth/login",
                json={"email": "legacy@example.com", "password": "x" * 129},
            )
            assert r_big.status_code == 422
            assert verify_calls == before_oversized

            # Legacy <12-char password still signs in (200) and upgrades via /password/change.
            r_leg_ok = await client.post(
                "/api/v1/auth/login",
                json={"email": "legacy@example.com", "password": "legacy8!"},
            )
            assert r_leg_ok.status_code == 200
            if not redis_down:
                tok = r_leg_ok.json()["access_token"]
                r_upgrade = await client.post(
                    "/api/v1/auth/password/change",
                    headers={"Authorization": f"Bearer {tok}"},
                    json={
                        "current_password": "legacy8!",
                        "new_password": "UpgradedStrongPass!23",
                    },
                )
                assert r_upgrade.status_code == 204


@pytest.mark.asyncio
async def test_login_flood_during_redis_outage_returns_uniform_503(
    test_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exceeded Argon2id semaphore returns uniform 503 Retry-After: 1 for all account states."""
    async with _multi_session_pg_app(
        test_db_url,
        redis_client=_BrokenRedis(),
        max_hash_concurrency=1,
        hash_queue_timeout=0.05,
    ) as (_engine, factory, hasher, _limiter, app):
        strong_hash = hasher._hasher.hash("StrongUserPass!123")
        now = datetime.now(UTC)
        async with factory() as seed:
            seed.add_all(
                [
                    User(
                        id="usr_ok_f",
                        email="ok@example.com",
                        display_name="OK",
                        password_hash=strong_hash,
                        status="active",
                    ),
                    User(
                        id="usr_lock_f",
                        email="lockf@example.com",
                        display_name="Locked",
                        password_hash=strong_hash,
                        status="active",
                        failed_login_attempts=5,
                        locked_until=now + timedelta(minutes=5),
                    ),
                    User(
                        id="usr_dis_f",
                        email="disf@example.com",
                        display_name="Disabled",
                        password_hash=strong_hash,
                        status="disabled",
                    ),
                ]
            )
            await seed.commit()

        first_entered = threading.Event()
        release_verify = threading.Event()

        def slow_verify(_h: str, _p: str) -> bool:
            first_entered.set()
            release_verify.wait(timeout=5.0)
            return True

        monkeypatch.setattr(hasher, "_verify_sync", slow_verify)

        transport = ASGITransport(app=app, client=("203.0.113.10", 5000))
        async with AsyncClient(
            transport=transport,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
        ) as client:
            # First request holds the 1 Argon2id slot deterministically; concurrent callers
            # across active, locked, and disabled account states all hit 503 uniformly.
            holder_task = asyncio.create_task(
                client.post(
                    "/api/v1/auth/login",
                    json={"email": "unknown@example.com", "password": "wrong"},
                )
            )
            assert await asyncio.to_thread(first_entered.wait, 5.0)
            try:
                flood_resps = await asyncio.gather(
                    client.post(
                        "/api/v1/auth/login",
                        json={"email": "ok@example.com", "password": "StrongUserPass!123"},
                    ),
                    client.post(
                        "/api/v1/auth/login",
                        json={"email": "lockf@example.com", "password": "StrongUserPass!123"},
                    ),
                    client.post(
                        "/api/v1/auth/login",
                        json={"email": "disf@example.com", "password": "StrongUserPass!123"},
                    ),
                )
            finally:
                release_verify.set()
            holder_resp = await holder_task
            resps = [holder_resp, *flood_resps]
            statuses = [r.status_code for r in resps]
            assert statuses.count(503) >= 3
            for r in resps:
                if r.status_code == 503:
                    assert r.headers.get("retry-after") == "1"
                assert r.status_code != 200


# ---------------------------------------------------------------------------
# 3. Concurrent failed logins & atomic progressive lockout (PG17)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_failed_logins_atomic_lockout_thresholds(test_db_url: str) -> None:
    async with _multi_session_pg_app(test_db_url) as (_engine, factory, hasher, _limiter, app):
        strong_hash = hasher._hasher.hash("CorrectPassword!123")
        async with factory() as seed:
            seed.add(Tenant(id="ten_c", name="Concurrent Tenant", status="active"))
            seed.add(
                User(
                    id="usr_conc",
                    email="conc@example.com",
                    display_name="Conc User",
                    password_hash=strong_hash,
                    status="active",
                )
            )
            await seed.flush()
            seed.add(
                TenantMembership(
                    id="mem_c",
                    user_id="usr_conc",
                    tenant_id="ten_c",
                    role="editor",
                    status="active",
                    is_default=True,
                )
            )
            await seed.commit()

        transport = ASGITransport(app=app, client=("203.0.113.10", 5000))
        async with AsyncClient(
            transport=transport,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
        ) as client:
            # Wave 1: 5 concurrent wrong-password logins across independent PG17 sessions.
            wave1 = await asyncio.gather(
                *(
                    client.post(
                        "/api/v1/auth/login",
                        json={"email": "conc@example.com", "password": f"WrongPass!{i}"},
                    )
                    for i in range(5)
                )
            )
            assert all(r.status_code == 401 for r in wave1)

            async with factory() as chk1:
                u1 = (await chk1.execute(select(User).where(User.id == "usr_conc"))).scalar_one()
                assert u1.failed_login_attempts == 5
                assert u1.locked_until is not None
                assert u1.locked_until >= datetime.now(UTC) + timedelta(minutes=4, seconds=30)

                # Expire lock window (simulating >5m elapsed without resetting counter) -> reach 10.
                u1.locked_until = datetime.now(UTC) - timedelta(seconds=1)
                await chk1.commit()

            wave2 = await asyncio.gather(
                *(
                    client.post(
                        "/api/v1/auth/login",
                        json={"email": "conc@example.com", "password": f"WrongPass2!{i}"},
                    )
                    for i in range(5)
                )
            )
            assert all(r.status_code == 401 for r in wave2)

            async with factory() as chk2:
                u2 = (await chk2.execute(select(User).where(User.id == "usr_conc"))).scalar_one()
                assert u2.failed_login_attempts == 10
                assert u2.locked_until is not None
                assert u2.locked_until >= datetime.now(UTC) + timedelta(minutes=29, seconds=30)

                lock_events = (
                    (
                        await chk2.execute(
                            select(AuthSecurityEvent).where(
                                AuthSecurityEvent.event_type == "auth.account.locked"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert len(lock_events) == 2


# ---------------------------------------------------------------------------
# 4. Concurrent /refresh 409 grace window, replay revocation, and outage flood
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refresh_concurrency_409_grace_replay_and_redis_outage(test_db_url: str) -> None:
    async with _multi_session_pg_app(test_db_url, redis_client=_BrokenRedis()) as (
        _engine,
        factory,
        hasher,
        _limiter,
        app,
    ):
        strong_hash = hasher._hasher.hash("StrongPassword!123")
        async with factory() as seed:
            seed.add(Tenant(id="ten_r", name="Refresh Tenant", status="active"))
            seed.add(
                User(
                    id="usr_ref",
                    email="ref@example.com",
                    display_name="Refresh User",
                    password_hash=strong_hash,
                    status="active",
                )
            )
            await seed.flush()
            seed.add(
                TenantMembership(
                    id="mem_r",
                    user_id="usr_ref",
                    tenant_id="ten_r",
                    role="owner",
                    status="active",
                    is_default=True,
                )
            )
            await seed.commit()

        transport = ASGITransport(app=app, client=("203.0.113.10", 5000))
        async with AsyncClient(
            transport=transport,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
        ) as login_client:
            r_login = await login_client.post(
                "/api/v1/auth/login",
                json={"email": "ref@example.com", "password": "StrongPassword!123"},
            )
            assert r_login.status_code == 200
            rt_1 = login_client.cookies.get(REFRESH_COOKIE_NAME)
            csrf_1 = login_client.cookies.get(CSRF_COOKIE_NAME)
            access_1 = r_login.json()["access_token"]
            assert rt_1 and csrf_1

        # Fire two concurrent /refresh calls with identical rt_1 cookie + CSRF + UA + IP
        # across separate AsyncClients (so client cookies do not mutate each other).
        async def _send_refresh(token_val: str, csrf_val: str) -> httpx.Response:
            async with AsyncClient(
                transport=transport,
                base_url=_TEST_ORIGIN,
                headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
                cookies={REFRESH_COOKIE_NAME: token_val, CSRF_COOKIE_NAME: csrf_val},
            ) as c:
                return await c.post(
                    "/api/v1/auth/refresh",
                    headers={CSRF_HEADER_NAME: csrf_val},
                )

        # Missing CSRF rejected 403 pre-DB even during Redis outage.
        async with AsyncClient(
            transport=transport,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
            cookies={REFRESH_COOKIE_NAME: rt_1, CSRF_COOKIE_NAME: csrf_1},
        ) as bad_c:
            r_no_csrf = await bad_c.post("/api/v1/auth/refresh")
            assert r_no_csrf.status_code == 403

        r_a, r_b = await asyncio.gather(
            _send_refresh(rt_1, csrf_1),
            _send_refresh(rt_1, csrf_1),
        )
        statuses = sorted([r_a.status_code, r_b.status_code])
        assert statuses == [200, 409]
        winner = r_a if r_a.status_code == 200 else r_b
        racer = r_b if r_a.status_code == 200 else r_a

        assert racer.json()["code"] == "refresh_race_retry"
        assert REFRESH_COOKIE_NAME not in racer.cookies  # cookies untouched on 409

        rt_2 = winner.cookies.get(REFRESH_COOKIE_NAME)
        csrf_2 = winner.cookies.get(CSRF_COOKIE_NAME)
        assert rt_2 and csrf_2 and rt_2 != rt_1

        # Surviving child rt_2 rotates cleanly (200) -> grace did NOT revoke family_id!
        r_child_ok = await _send_refresh(rt_2, csrf_2)
        assert r_child_ok.status_code == 200
        rt_3 = r_child_ok.cookies.get(REFRESH_COOKIE_NAME)
        csrf_3 = r_child_ok.cookies.get(CSRF_COOKIE_NAME)
        assert rt_3 and csrf_3

        # Replaying old rt_1 again (grace already consumed / beyond 1st grace) revokes family_id!
        r_replay = await _send_refresh(rt_1, csrf_1)
        assert r_replay.status_code == 401
        assert any(
            REFRESH_COOKIE_NAME in hdr and "Max-Age=0" in hdr
            for hdr in r_replay.headers.get_list("set-cookie")
        )

        # Surviving child rt_3 and old Bearer access_1 are rejected (family revoked + tv bumped).
        r_child_after = await _send_refresh(rt_3, csrf_3)
        assert r_child_after.status_code == 401
        async with AsyncClient(transport=transport, base_url=_TEST_ORIGIN) as api_c:
            assert (
                await api_c.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access_1}"})
            ).status_code == 401

        async with factory() as chk:
            tokens = (await chk.execute(select(RefreshToken))).scalars().all()
            assert all(t.revoked_at is not None for t in tokens)
            reuse_evs = (
                (
                    await chk.execute(
                        select(AuthSecurityEvent).where(
                            AuthSecurityEvent.event_type == "auth.refresh_reuse_detected"
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(reuse_evs) >= 1


# ---------------------------------------------------------------------------
# 5. Concurrent invitation race & fail-closed Redis outage endpoints
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_invitation_accept_and_redis_outage_503(test_db_url: str) -> None:
    async with _multi_session_pg_app(test_db_url) as (_engine, factory, hasher, _limiter, app):
        invite_tok = "concurrent-invite-token-xyz"
        async with factory() as seed:
            seed.add(Tenant(id="ten_inv", name="Invite Tenant", status="active"))
            await seed.flush()
            seed.add(
                TenantInvitation(
                    id="inv_race",
                    tenant_id="ten_inv",
                    user_id=None,
                    email="racer@example.com",
                    role="viewer",
                    token_hash=sha256_hex(invite_tok),
                    expires_at=datetime.now(UTC) + timedelta(hours=12),
                )
            )
            seed.add(
                User(
                    id="usr_pw_out",
                    email="pwout@example.com",
                    display_name="PW Outage",
                    password_hash=hasher._hasher.hash("StrongPass!123"),
                    status="active",
                )
            )
            await seed.flush()
            seed.add(
                TenantMembership(
                    id="mem_pw_out",
                    user_id="usr_pw_out",
                    tenant_id="ten_inv",
                    role="editor",
                    status="active",
                    is_default=True,
                )
            )
            await seed.commit()

        transport = ASGITransport(app=app, client=("203.0.113.10", 5000))
        async with (
            AsyncClient(
                transport=transport,
                base_url=_TEST_ORIGIN,
                headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
            ) as c1,
            AsyncClient(
                transport=transport,
                base_url=_TEST_ORIGIN,
                headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
            ) as c2,
        ):
            r1, r2 = await asyncio.gather(
                c1.post(
                    "/api/v1/auth/invitations/accept",
                    json={
                        "token": invite_tok,
                        "display_name": "Racer A",
                        "password": "StrongInvitePass!123",
                    },
                ),
                c2.post(
                    "/api/v1/auth/invitations/accept",
                    json={
                        "token": invite_tok,
                        "display_name": "Racer B",
                        "password": "StrongInvitePass!456",
                    },
                ),
            )
            assert sorted([r1.status_code, r2.status_code]) == [201, 409]

            # Switch app limiter to broken Redis and confirm /invitations/accept & /password/change
            # fail closed (503) while /logout-all still succeeds post-commit.
            r_login = await c1.post(
                "/api/v1/auth/login",
                json={"email": "pwout@example.com", "password": "StrongPass!123"},
            )
            assert r_login.status_code == 200
            bearer = r_login.json()["access_token"]

            broken_limiter = AuthRateLimiter(
                redis_url="redis://localhost:6380/0",
                redis_client=_BrokenRedis(),  # type: ignore[arg-type]
            )
            app.dependency_overrides[get_auth_rate_limiter] = lambda: broken_limiter

            r_inv_503 = await c1.post(
                "/api/v1/auth/invitations/accept",
                json={
                    "token": "another-token",
                    "display_name": "Nobody",
                    "password": "StrongInvitePass!123",
                },
            )
            assert r_inv_503.status_code == 503
            assert r_inv_503.headers.get("retry-after") == "1"

            r_pw_503 = await c1.post(
                "/api/v1/auth/password/change",
                headers={"Authorization": f"Bearer {bearer}"},
                json={
                    "current_password": "StrongPass!123",
                    "new_password": "EvenStrongerPass!999",
                },
            )
            assert r_pw_503.status_code == 503
            assert r_pw_503.headers.get("retry-after") == "1"

            r_lo_all = await c1.post(
                "/api/v1/auth/logout-all",
                headers={"Authorization": f"Bearer {bearer}"},
            )
            assert r_lo_all.status_code == 204


# ---------------------------------------------------------------------------
# 6. Trusted proxy IP extraction, spoofed headers, and production CORS headers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_spoofed_proxy_headers_cannot_bypass_rate_limit_or_poison_ip_prefix(
    test_db_url: str,
) -> None:
    async with _multi_session_pg_app(
        test_db_url,
        login_ip_limit=2,
        login_email_limit=50,
    ) as (_engine, factory, _hasher, _limiter, app):
        # Test A: direct untrusted peer sends spoofed X-Forwarded-For, X-Real-IP, Forwarded.
        untrusted_transport = ASGITransport(app=app, client=("203.0.113.10", 5000))
        async with AsyncClient(
            transport=untrusted_transport,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
        ) as client:
            r1 = await client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "198.51.100.1, 10.0.0.1"},
                json={"email": "u1@example.com", "password": "wrong-password"},
            )
            assert r1.status_code == 401

            r2 = await client.post(
                "/api/v1/auth/login",
                headers={
                    "X-Forwarded-For": "198.51.100.2",
                    "X-Real-IP": "127.0.0.1",
                    "Forwarded": "for=192.0.2.55;proto=https",
                },
                json={"email": "u2@example.com", "password": "wrong-password"},
            )
            assert r2.status_code == 401

            # 3rd request hits 429 on true peer 203.0.113.0/24 despite fresh spoofed headers.
            r3 = await client.post(
                "/api/v1/auth/login",
                headers={
                    "X-Forwarded-For": "198.51.100.99",
                    "X-Real-IP": "10.0.0.99",
                    "Forwarded": "for=192.0.2.99",
                },
                json={"email": "u3@example.com", "password": "wrong-password"},
            )
            assert r3.status_code == 429

        async with factory() as chk:
            prefixes = (await chk.execute(select(AuthSecurityEvent.ip_prefix))).scalars().all()
            assert prefixes == ["203.0.113.0/24", "203.0.113.0/24"]

        # Test B: explicit trusted proxy (`10.10.0.5`) takes right-most untrusted hop,
        # ignoring attacker-prepended `1.2.3.4`; untrusted peer (`192.0.2.88`) cannot inject XFF.
        proxy_wrapped = ProxyHeadersMiddleware(app, trusted_hosts=["10.10.0.5"])  # type: ignore[arg-type]
        trusted_proxy_transport = ASGITransport(app=proxy_wrapped, client=("10.10.0.5", 443))  # type: ignore[arg-type]
        async with AsyncClient(
            transport=trusted_proxy_transport,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
        ) as proxied_client:
            r_prox = await proxied_client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.77"},
                json={"email": "prox@example.com", "password": "wrong-password"},
            )
            assert r_prox.status_code == 401

        untrusted_to_proxy = ASGITransport(app=proxy_wrapped, client=("192.0.2.88", 443))  # type: ignore[arg-type]
        async with AsyncClient(
            transport=untrusted_to_proxy,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
        ) as spoofed_client:
            r_sp = await spoofed_client.post(
                "/api/v1/auth/login",
                headers={"X-Forwarded-For": "1.2.3.4, 198.51.100.77"},
                json={"email": "spoof@example.com", "password": "wrong-password"},
            )
            assert r_sp.status_code == 401

        async with factory() as chk2:
            rows = (
                (
                    await chk2.execute(
                        text("SELECT ip_prefix FROM auth_security_events ORDER BY created_at ASC")
                    )
                )
                .scalars()
                .all()
            )
            assert rows[-2:] == ["198.51.100.0/24", "192.0.2.0/24"]


@pytest.mark.asyncio
async def test_production_cors_hardens_allowed_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.fernet import Fernet

    priv_pem, pub_pem = generate_ed25519_pem_pair()
    monkeypatch.setenv("ICPE_ENV", "production")
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_CORS_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("REDIS_URL", "rediss://redis.internal:6380/0")
    monkeypatch.setenv("ICPE_CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode("utf-8"))
    monkeypatch.setenv(
        "ICPE_AUTH_DATABASE_URL",
        "postgresql+asyncpg://icpe_auth_login:strong-prod-pass-123@db:5432/icpe_prod",
    )
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://icpe_app_runtime:strong-runtime-pass-456@db:5432/icpe_prod",
    )
    monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", "prod-k1")
    monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv_pem)
    monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({"prod-k1": pub_pem}))
    monkeypatch.setenv("MINIO_ENDPOINT", "minio.internal:9000")
    monkeypatch.setenv("MINIO_USE_SSL", "true")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "prod-minio-access-key")
    monkeypatch.setenv("MINIO_SECRET_KEY", "prod-minio-secret-key-123")
    get_settings.cache_clear()
    try:
        prod_app = create_app()
        async with AsyncClient(
            transport=ASGITransport(app=prod_app),
            base_url="https://app.example.com",
        ) as client:
            res = await client.options(
                "/api/v1/auth/login",
                headers={
                    "Origin": "https://app.example.com",
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "Authorization, X-CSRF-Token, X-Dev-User",
                },
            )
            allowed = res.headers.get("access-control-allow-headers", "")
            assert "Authorization" in allowed
            assert "X-CSRF-Token" in allowed
            assert "X-Dev-User" not in allowed
            assert "X-Tenant-Id" not in allowed
    finally:
        monkeypatch.setenv("ICPE_ENV", "test")
        monkeypatch.setenv("ICPE_AUTH_MODE", "dev_header")
        for var in (
            "ICPE_CORS_ORIGINS",
            "REDIS_URL",
            "ICPE_CREDENTIAL_ENCRYPTION_KEY",
            "ICPE_AUTH_DATABASE_URL",
            "DATABASE_URL",
            "ICPE_JWT_ACTIVE_KID",
            "ICPE_JWT_PRIVATE_KEY_PEM",
            "ICPE_JWT_VERIFICATION_KEYS",
        ):
            monkeypatch.delenv(var, raising=False)
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_refresh_outside_grace_window_or_ua_mismatch_revokes_family_and_expired_invite_404(
    test_db_url: str,
) -> None:
    async with _multi_session_pg_app(test_db_url) as (_engine, factory, hasher, _limiter, app):
        strong_hash = hasher._hasher.hash("StrongPassword!123")
        async with factory() as seed:
            seed.add(Tenant(id="ten_g", name="Grace Tenant", status="active"))
            seed.add(
                User(
                    id="usr_grace",
                    email="grace@example.com",
                    display_name="Grace User",
                    password_hash=strong_hash,
                    status="active",
                )
            )
            await seed.flush()
            seed.add(
                TenantMembership(
                    id="mem_g",
                    user_id="usr_grace",
                    tenant_id="ten_g",
                    role="editor",
                    status="active",
                    is_default=True,
                )
            )
            seed.add(
                TenantInvitation(
                    id="inv_exp",
                    tenant_id="ten_g",
                    user_id=None,
                    email="expired@example.com",
                    role="editor",
                    token_hash=sha256_hex("expired-invite-tok"),
                    expires_at=datetime.now(UTC) - timedelta(minutes=1),
                )
            )
            await seed.commit()

        transport = ASGITransport(app=app, client=("203.0.113.10", 5000))
        async with AsyncClient(
            transport=transport,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
        ) as client:
            r_exp = await client.post(
                "/api/v1/auth/invitations/accept",
                json={
                    "token": "expired-invite-tok",
                    "display_name": "Late",
                    "password": "StrongPassword!123",
                },
            )
            assert r_exp.status_code == 404

            r_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "grace@example.com", "password": "StrongPassword!123"},
            )
            assert r_login.status_code == 200
            rt_1 = client.cookies.get(REFRESH_COOKIE_NAME)
            csrf_1 = client.cookies.get(CSRF_COOKIE_NAME)
            assert rt_1 and csrf_1

            # Rotate cleanly -> rt_2.
            r_rot = await client.post("/api/v1/auth/refresh", headers={CSRF_HEADER_NAME: csrf_1})
            assert r_rot.status_code == 200
            rt_2 = client.cookies.get(REFRESH_COOKIE_NAME)
            csrf_2 = client.cookies.get(CSRF_COOKIE_NAME)
            assert rt_2 and csrf_2

            # Presenting rt_1 within 5s BUT from a different User-Agent triggers replay revocation!
            async with AsyncClient(
                transport=transport,
                base_url=_TEST_ORIGIN,
                headers={"Origin": _TEST_ORIGIN, "User-Agent": "AttackerBrowser/9.0"},
                cookies={REFRESH_COOKIE_NAME: rt_1, CSRF_COOKIE_NAME: csrf_1},
            ) as evil_client:
                r_replay = await evil_client.post(
                    "/api/v1/auth/refresh",
                    headers={CSRF_HEADER_NAME: csrf_1},
                )
                assert r_replay.status_code == 401

            # Surviving child rt_2 was revoked because the mismatched-UA replay revoked family_id.
            r_rt2_after = await client.post(
                "/api/v1/auth/refresh", headers={CSRF_HEADER_NAME: csrf_2}
            )
            assert r_rt2_after.status_code == 401


@pytest.mark.asyncio
async def test_must_change_password_enforcement_exceptions_and_cache_invalidation(
    test_db_url: str,
) -> None:
    async with _multi_session_pg_app(test_db_url) as (_engine, factory, hasher, _limiter, app):
        strong_hash = hasher._hasher.hash("TempPassword!123")
        async with factory() as seed:
            seed.add_all(
                [
                    Tenant(id="ten_mcp_1", name="MCP Tenant 1", status="active"),
                    Tenant(id="ten_mcp_2", name="MCP Tenant 2", status="active"),
                    Tenant(id="ten_mcp_3", name="MCP Tenant 3", status="active"),
                ]
            )
            seed.add(
                User(
                    id="usr_mcp_api",
                    email="mcp@example.com",
                    display_name="MCP User",
                    password_hash=strong_hash,
                    status="active",
                    must_change_password=True,
                )
            )
            await seed.flush()
            seed.add_all(
                [
                    TenantMembership(
                        id="mem_mcp_1",
                        user_id="usr_mcp_api",
                        tenant_id="ten_mcp_1",
                        role="owner",
                        status="active",
                        is_default=True,
                    ),
                    TenantMembership(
                        id="mem_mcp_2",
                        user_id="usr_mcp_api",
                        tenant_id="ten_mcp_2",
                        role="editor",
                        status="active",
                        is_default=False,
                    ),
                    TenantInvitation(
                        id="inv_mcp_3",
                        tenant_id="ten_mcp_3",
                        user_id="usr_mcp_api",
                        email="mcp@example.com",
                        role="viewer",
                        token_hash=sha256_hex("mcp-invite-tok"),
                        expires_at=datetime.now(UTC) + timedelta(hours=1),
                    ),
                ]
            )
            await seed.commit()

        transport = ASGITransport(app=app, client=("203.0.113.25", 5000))
        async with AsyncClient(
            transport=transport,
            base_url=_TEST_ORIGIN,
            headers={"Origin": _TEST_ORIGIN, "User-Agent": _DEFAULT_UA},
        ) as client:
            r_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "mcp@example.com", "password": "TempPassword!123"},
            )
            assert r_login.status_code == 200
            login_body = r_login.json()
            assert login_body["user"]["must_change_password"] is True
            access_tok = login_body["access_token"]
            csrf_tok = client.cookies.get(CSRF_COOKIE_NAME)
            assert csrf_tok

            auth_headers = {"Authorization": f"Bearer {access_tok}"}

            # Blocked endpoints (cache miss + cache hit + AuthService routes).
            for _ in range(2):
                r_sites = await client.get("/api/v1/sites", headers=auth_headers)
                assert r_sites.status_code == 403
                assert r_sites.json()["code"] == "password_change_required"

            r_switch = await client.post(
                "/api/v1/auth/switch-tenant",
                json={"tenant_id": "ten_mcp_2"},
                headers={**auth_headers, CSRF_HEADER_NAME: csrf_tok},
            )
            assert r_switch.status_code == 403
            assert r_switch.json()["code"] == "password_change_required"

            r_invites = await client.get("/api/v1/auth/invitations", headers=auth_headers)
            assert r_invites.status_code == 403
            assert r_invites.json()["code"] == "password_change_required"

            r_accept = await client.post(
                "/api/v1/tenants/invitations/inv_mcp_3/accept",
                headers=auth_headers,
            )
            assert r_accept.status_code == 403
            assert r_accept.json()["code"] == "password_change_required"

            # Allowlisted endpoints remain accessible while must_change_password=True.
            assert (await client.get("/api/v1/health")).status_code == 200
            r_me = await client.get("/api/v1/auth/me", headers=auth_headers)
            assert r_me.status_code == 200
            assert r_me.json()["user"]["must_change_password"] is True

            r_ref = await client.post("/api/v1/auth/refresh", headers={CSRF_HEADER_NAME: csrf_tok})
            assert r_ref.status_code == 200
            ref_tok = r_ref.json()["access_token"]
            csrf_tok_2 = client.cookies.get(CSRF_COOKIE_NAME)
            assert csrf_tok_2

            # Logout and logout-all also remain allowed.
            r_logout = await client.post(
                "/api/v1/auth/logout",
                headers={CSRF_HEADER_NAME: csrf_tok_2},
            )
            assert r_logout.status_code == 204

            r_logout_all = await client.post(
                "/api/v1/auth/logout-all",
                headers={"Authorization": f"Bearer {ref_tok}"},
            )
            assert r_logout_all.status_code == 204

            # Re-login, populate cache with must_change_password=True, then change password.
            r_login_2 = await client.post(
                "/api/v1/auth/login",
                json={"email": "mcp@example.com", "password": "TempPassword!123"},
            )
            assert r_login_2.status_code == 200
            tok_2 = r_login_2.json()["access_token"]
            assert (
                await client.get("/api/v1/sites", headers={"Authorization": f"Bearer {tok_2}"})
            ).status_code == 403

            r_pw = await client.post(
                "/api/v1/auth/password/change",
                json={
                    "current_password": "TempPassword!123",
                    "new_password": "NewStrongPassword!456",
                },
                headers={"Authorization": f"Bearer {tok_2}"},
            )
            assert r_pw.status_code == 204

            # Login with new password -> cache invalidated & workspace access restored.
            r_login_3 = await client.post(
                "/api/v1/auth/login",
                json={"email": "mcp@example.com", "password": "NewStrongPassword!456"},
            )
            assert r_login_3.status_code == 200
            assert r_login_3.json()["user"]["must_change_password"] is False
            tok_3 = r_login_3.json()["access_token"]
            csrf_tok_3 = client.cookies.get(CSRF_COOKIE_NAME)
            assert csrf_tok_3

            assert (
                await client.get("/api/v1/sites", headers={"Authorization": f"Bearer {tok_3}"})
            ).status_code == 200
            r_switch_ok = await client.post(
                "/api/v1/auth/switch-tenant",
                json={"tenant_id": "ten_mcp_2"},
                headers={
                    "Authorization": f"Bearer {tok_3}",
                    CSRF_HEADER_NAME: csrf_tok_3,
                },
            )
            assert r_switch_ok.status_code == 200
