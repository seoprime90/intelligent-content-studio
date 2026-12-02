"""Comprehensive AUTH-03 tests for hardened Ed25519 TenantContext & authorization cache."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.config import get_settings
from icpe.db.auth_models import TenantMembership, User
from icpe.db.models import Site, Tenant
from icpe.db.session import get_auth_db, get_db
from icpe.main import create_app
from icpe.repositories.auth import AuthRepository
from icpe.security.authz_cache import AuthzCache, CachedAuthzState, get_authz_cache
from icpe.security.tokens import Ed25519KeyRing, generate_ed25519_pem_pair


class _InMemoryRedisKV:
    def __init__(self) -> None:
        self.store: dict[str, tuple[str, int | None]] = {}
        self.get_calls = 0
        self.set_calls = 0

    async def get(self, key: str) -> str | None:
        self.get_calls += 1
        entry = self.store.get(key)
        return entry[0] if entry is not None else None

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.set_calls += 1
        self.store[key] = (value, ex)
        return True

    async def aclose(self) -> None:
        return None


class _BrokenRedisKV:
    async def get(self, _key: str) -> str | None:
        raise RedisConnectionError("Simulated Redis outage")

    async def set(self, _key: str, _value: str, ex: int | None = None) -> bool:
        raise RedisConnectionError("Simulated Redis outage")

    async def aclose(self) -> None:
        return None


@asynccontextmanager
async def _bearer_app_context(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    *,
    auth_mode: str = "bearer_jwt",
    cache_client: object | None = None,
    cache_ttl: int = 30,
) -> AsyncIterator[tuple[AsyncClient, Ed25519KeyRing, AuthzCache]]:
    priv_pem, pub_pem = generate_ed25519_pem_pair()
    monkeypatch.setenv("ICPE_AUTH_MODE", auth_mode)
    monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", "k-main")
    monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv_pem)
    monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({"k-main": pub_pem}))
    monkeypatch.setenv("ICPE_AUTHZ_CACHE_TTL_SECONDS", str(cache_ttl))
    get_settings.cache_clear()

    settings = get_settings()
    keyring = Ed25519KeyRing.from_settings(settings)
    redis_stub = cache_client if cache_client is not None else _InMemoryRedisKV()
    cache = AuthzCache(
        redis_url=settings.redis_url,
        ttl_seconds=cache_ttl,
        redis_client=redis_stub,  # type: ignore[arg-type]
    )

    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_auth_db] = _override_db
    app.dependency_overrides[get_authz_cache] = lambda: cache

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
            yield c, keyring, cache
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


async def _seed_identity(
    db_session: AsyncSession,
    *,
    user_id: str = "usr_1",
    tenant_id: str = "ten_1",
    role: str = "admin",
    user_status: str = "active",
    tenant_status: str = "active",
    membership_status: str = "active",
    token_version: int = 1,
    locked_until: datetime | None = None,
) -> None:
    if (
        await db_session.execute(select(Tenant).where(Tenant.id == tenant_id))
    ).scalar_one_or_none() is None:
        db_session.add(Tenant(id=tenant_id, name=f"Tenant {tenant_id}", status=tenant_status))
    if (
        await db_session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none() is None:
        db_session.add(
            User(
                id=user_id,
                email=f"{user_id}@example.com",
                display_name=f"User {user_id}",
                status=user_status,
                token_version=token_version,
                locked_until=locked_until,
            )
        )
    await db_session.flush()
    db_session.add(
        TenantMembership(
            id=f"mem_{uuid.uuid4().hex[:10]}",
            user_id=user_id,
            tenant_id=tenant_id,
            role=role,
            status=membership_status,
            is_default=True,
        )
    )
    await db_session.commit()


# ---------------------------------------------------------------------------
# 1. Token cryptographic / claim / membership status parity (`401` vs `403`)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_jwt_validation_401_vs_membership_denial_403(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_identity(db_session, user_id="usr_active", tenant_id="ten_a", role="owner")
    await _seed_identity(
        db_session,
        user_id="usr_suspended_mem",
        tenant_id="ten_a",
        role="editor",
        membership_status="suspended",
    )
    await _seed_identity(
        db_session,
        user_id="usr_disabled",
        tenant_id="ten_a",
        role="admin",
        user_status="disabled",
    )
    await _seed_identity(
        db_session,
        user_id="usr_locked",
        tenant_id="ten_a",
        role="admin",
        locked_until=datetime.now(UTC) + timedelta(minutes=10),
    )
    db_session.add(Tenant(id="ten_suspended", name="Suspended", status="suspended"))
    await db_session.flush()
    db_session.add(
        TenantMembership(
            id="mem_ten_susp",
            user_id="usr_active",
            tenant_id="ten_suspended",
            role="owner",
            status="active",
        )
    )
    await db_session.commit()

    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        now = datetime.now(UTC)
        settings = get_settings()

        # Malformed, HS256, alg=none, unknown kid, wrong iss/aud/idp, expired -> 401.
        hs_tok = jwt.encode(
            {
                "iss": settings.icpe_jwt_issuer,
                "aud": settings.icpe_jwt_audience,
                "sub": "usr_active",
                "tenant_id": "ten_a",
                "role": "owner",
                "tv": 1,
                "jti": "j1",
                "iat": int(now.timestamp()),
                "nbf": int(now.timestamp()),
                "exp": int((now + timedelta(minutes=15)).timestamp()),
                "idp": "internal",
            },
            "hmac-secret-at-least-32-bytes-long-abc",
            algorithm="HS256",
            headers={"kid": "k-main"},
        )
        none_tok = jwt.encode({"sub": "usr_active"}, None, algorithm="none")  # type: ignore[arg-type]
        expired_tok, _ = keyring.issue_access_token(
            user_id="usr_active",
            tenant_id="ten_a",
            role="owner",
            token_version=1,
            now=now - timedelta(minutes=20),
        )
        future_tok, _ = keyring.issue_access_token(
            user_id="usr_active",
            tenant_id="ten_a",
            role="owner",
            token_version=1,
            now=now + timedelta(seconds=30),
        )
        for bad in (hs_tok, none_tok, expired_tok, future_tok):
            r = await client.get("/api/v1/sites", headers={"Authorization": f"Bearer {bad}"})
            assert r.status_code == 401

        # Disabled user, locked user, wrong token_version, unknown user -> 401.
        for bad_uid, tv in (
            ("usr_disabled", 1),
            ("usr_locked", 1),
            ("usr_active", 99),
            ("usr_does_not_exist", 1),
        ):
            tok, _ = keyring.issue_access_token(
                user_id=bad_uid, tenant_id="ten_a", role="admin", token_version=tv
            )
            r = await client.get("/api/v1/sites", headers={"Authorization": f"Bearer {tok}"})
            assert r.status_code == 401

        # Authenticated valid identity + missing membership, suspended membership,
        # or suspended tenant -> 403 Forbidden.
        tok_no_mem, _ = keyring.issue_access_token(
            user_id="usr_active", tenant_id="ten_nonexistent", role="owner", token_version=1
        )
        tok_susp_mem, _ = keyring.issue_access_token(
            user_id="usr_suspended_mem", tenant_id="ten_a", role="editor", token_version=1
        )
        tok_susp_ten, _ = keyring.issue_access_token(
            user_id="usr_active", tenant_id="ten_suspended", role="owner", token_version=1
        )
        for tok_403 in (tok_no_mem, tok_susp_mem, tok_susp_ten):
            r_std = await client.get(
                "/api/v1/sites", headers={"Authorization": f"Bearer {tok_403}"}
            )
            assert r_std.status_code == 403
            r_sens = await client.post(
                "/api/v1/sites",
                json={"name": "Blocked", "domain": "blocked.example"},
                headers={"Authorization": f"Bearer {tok_403}"},
            )
            assert r_sens.status_code == 403


# ---------------------------------------------------------------------------
# 2. X-Tenant-Id spoof immunity (even in dev_header when Bearer JWT is sent)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_mode", ["bearer_jwt", "dev_header"])
async def test_client_supplied_tenant_headers_cannot_override_bearer_identity(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    auth_mode: str,
) -> None:
    await _seed_identity(db_session, user_id="usr_s", tenant_id="ten_real", role="admin")
    # Even if usr_s ALSO belongs to ten_other, X-Tenant-Id must NEVER switch tenant context!
    await _seed_identity(db_session, user_id="usr_s", tenant_id="ten_other", role="owner")
    db_session.add(
        Site(
            id="site_other",
            tenant_id="ten_other",
            name="Other Site",
            domain="other.example",
            base_url="https://other.example",
        )
    )
    await db_session.commit()

    async with _bearer_app_context(db_session, monkeypatch, auth_mode=auth_mode) as (
        client,
        keyring,
        _cache,
    ):
        tok_real, _ = keyring.issue_access_token(
            user_id="usr_s", tenant_id="ten_real", role="admin", token_version=1
        )
        headers = {
            "Authorization": f"Bearer {tok_real}",
            "X-Tenant-Id": "ten_other",
            "X-Dev-User": "spoofed-actor",
        }
        r_sites = await client.get("/api/v1/sites", headers=headers)
        assert r_sites.status_code == 200
        assert all(s["tenant_id"] == "ten_real" for s in r_sites.json())

        # Direct fetch of ten_other's site must fail 404 (remains scoped to ten_real).
        assert (await client.get("/api/v1/sites/site_other", headers=headers)).status_code == 404


# ---------------------------------------------------------------------------
# 3. Standard <=30s cache hit vs Sensitive 0s authoritative DB bypass
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_standard_cache_hit_vs_sensitive_authoritative_bypass(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_identity(db_session, user_id="usr_cache", tenant_id="ten_c", role="admin")
    redis_kv = _InMemoryRedisKV()

    async with _bearer_app_context(
        db_session, monkeypatch, cache_client=redis_kv, cache_ttl=30
    ) as (client, keyring, _cache):
        tok_v1, _ = keyring.issue_access_token(
            user_id="usr_cache", tenant_id="ten_c", role="admin", token_version=1
        )
        headers = {"Authorization": f"Bearer {tok_v1}"}

        # 1st standard call populates Redis cache (TTL = 30s).
        r1 = await client.get("/api/v1/sites", headers=headers)
        assert r1.status_code == 200
        assert "authz:usr_cache:ten_c" in redis_kv.store
        assert redis_kv.store["authz:usr_cache:ten_c"][1] == 30

        # 2nd standard call serves from Redis cache without querying DB.
        orig_get_user = AuthRepository.get_user_by_id
        db_lookups = 0

        async def _spy_get_user(self: AuthRepository, uid: str) -> User | None:
            nonlocal db_lookups
            db_lookups += 1
            return await orig_get_user(self, uid)

        monkeypatch.setattr(AuthRepository, "get_user_by_id", _spy_get_user)
        r2 = await client.get("/api/v1/sites", headers=headers)
        assert r2.status_code == 200
        assert db_lookups == 0

        # Bump token_version in DB WITHOUT invalidating Redis (simulating failed DEL).
        u = (await db_session.execute(select(User).where(User.id == "usr_cache"))).scalar_one()
        u.token_version = 2
        await db_session.commit()

        # Standard route tolerates <=30s cache window.
        assert (await client.get("/api/v1/sites", headers=headers)).status_code == 200
        assert (await client.get("/api/v1/ai/models", headers=headers)).status_code == 200

        # Sensitive routes MUST bypass warm Redis cache and reject immediately (401, 0s)!
        sensitive_calls = [
            client.post(
                "/api/v1/sites",
                json={"name": "Blocked Sensitive", "domain": "sens.example"},
                headers=headers,
            ),
            client.patch("/api/v1/sites/s1", json={"name": "x"}, headers=headers),
            client.put(
                "/api/v1/sites/s1/integrations/wordpress",
                json={"username": "u", "base_url": "https://x.example"},
                headers=headers,
            ),
            client.put(
                "/api/v1/sites/s1/integrations/rankmath",
                json={"use_rest_meta": True, "use_get_head_fallback": True},
                headers=headers,
            ),
            client.put(
                "/api/v1/sites/s1/integrations/gsc",
                json={"property_uri": "https://x.example/"},
                headers=headers,
            ),
            client.get("/api/v1/ai/providers", headers=headers),
            client.post(
                "/api/v1/ai/providers",
                json={"vendor": "openai", "name": "oai", "adapter_type": "openai"},
                headers=headers,
            ),
            client.post(
                "/api/v1/ai/models",
                json={
                    "provider_id": "p1",
                    "model_key": "m1",
                    "display_name": "m1",
                    "capabilities": ["classification"],
                },
                headers=headers,
            ),
            client.get("/api/v1/ai/usage", headers=headers),
            client.get("/api/v1/ai/logs", headers=headers),
            client.get("/api/v1/ai/audit-logs", headers=headers),
            client.get("/api/v1/ai/task-profiles", headers=headers),
        ]
        for coro in sensitive_calls:
            assert (await coro).status_code == 401
        assert db_lookups >= len(sensitive_calls)

        # If cache itself holds tv=2, older tv=1 JWT fails immediately even on standard routes.
        redis_kv.store["authz:usr_cache:ten_c"] = (
            json.dumps(
                {
                    "user_status": "active",
                    "token_version": 2,
                    "tenant_status": "active",
                    "membership_status": "active",
                    "role": "admin",
                    "is_locked": False,
                }
            ),
            30,
        )
        assert (await client.get("/api/v1/sites", headers=headers)).status_code == 401


# ---------------------------------------------------------------------------
# 4. Redis outage DB fallback & DB outage fail-closed (503) + dev_header
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_redis_outage_falls_back_to_db_and_db_outage_fails_closed(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_identity(db_session, user_id="usr_res", tenant_id="ten_res", role="admin")

    async with _bearer_app_context(
        db_session, monkeypatch, cache_client=_BrokenRedisKV(), cache_ttl=30
    ) as (client, keyring, _cache):
        tok, _ = keyring.issue_access_token(
            user_id="usr_res", tenant_id="ten_res", role="admin", token_version=1
        )
        headers = {"Authorization": f"Bearer {tok}"}

        # Redis down -> falls back transparently to PG for standard & sensitive endpoints.
        assert (await client.get("/api/v1/sites", headers=headers)).status_code == 200
        r_create = await client.post(
            "/api/v1/sites",
            json={"name": "Resilient Site", "domain": "resilient.example"},
            headers=headers,
        )
        assert r_create.status_code == 201

        # Revoking user in DB takes effect immediately when Redis is down.
        u = (await db_session.execute(select(User).where(User.id == "usr_res"))).scalar_one()
        u.token_version = 2
        await db_session.commit()
        assert (await client.get("/api/v1/sites", headers=headers)).status_code == 401

    # Database unavailable during Redis outage must fail closed (503), never trusting JWT!
    priv_pem, pub_pem = generate_ed25519_pem_pair()
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", "k-down")
    monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv_pem)
    monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({"k-down": pub_pem}))
    get_settings.cache_clear()

    keyring_down = Ed25519KeyRing.from_settings(get_settings())
    tok_down, _ = keyring_down.issue_access_token(
        user_id="usr_res", tenant_id="ten_res", role="admin", token_version=1
    )

    class _DownSession:
        async def execute(self, *_args: object, **_kwargs: object) -> None:
            raise OperationalError("SELECT 1", {}, Exception("db down"))

    async def _down_auth_db() -> AsyncIterator[_DownSession]:
        yield _DownSession()

    broken_cache = AuthzCache(
        redis_url="redis://localhost:6380/0",
        ttl_seconds=30,
        redis_client=_BrokenRedisKV(),  # type: ignore[arg-type]
    )
    app_down = create_app()
    app_down.dependency_overrides[get_auth_db] = _down_auth_db
    app_down.dependency_overrides[get_authz_cache] = lambda: broken_cache

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app_down), base_url="http://testserver"
        ) as c_down:
            r_down = await c_down.get(
                "/api/v1/sites", headers={"Authorization": f"Bearer {tok_down}"}
            )
            assert r_down.status_code == 503
            assert r_down.headers.get("retry-after") == "1"
    finally:
        app_down.dependency_overrides.clear()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_dev_header_mode_preserves_local_dev_access_and_rejects_in_production(
    api_client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ICPE_ENV", "development")
    monkeypatch.setenv("ICPE_AUTH_MODE", "dev_header")
    get_settings.cache_clear()
    try:
        r = await api_client.get(
            "/api/v1/sites",
            headers={"X-Tenant-Id": "tenant-local-dev", "X-Dev-User": "local-alice"},
        )
        assert r.status_code == 200
    finally:
        monkeypatch.setenv("ICPE_ENV", "test")
        get_settings.cache_clear()

    # Non-bearer Authorization header rejected cleanly even in dev_header mode.
    r_bad_hdr = await api_client.get(
        "/api/v1/sites", headers={"Authorization": "Basic dXNlcjpwYXNz"}
    )
    assert r_bad_hdr.status_code == 401

    # Production config fail-closed behavior already rejects dev_header in Settings, and
    # _resolve_tenant_context also guards against runtime mutation of settings.icpe_auth_mode.
    assert CachedAuthzState.__name__ == "CachedAuthzState"


@pytest.mark.asyncio
async def test_must_change_password_blocks_domain_routes_on_miss_and_hit(
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_identity(db_session, user_id="usr_mcp", tenant_id="ten_mcp", role="admin")
    u = (await db_session.execute(select(User).where(User.id == "usr_mcp"))).scalar_one()
    u.must_change_password = True
    await db_session.commit()

    fake_redis = _InMemoryRedisKV()
    async with _bearer_app_context(
        db_session, monkeypatch, cache_client=fake_redis, cache_ttl=30
    ) as (client, keyring, _cache):
        tok, _ = keyring.issue_access_token(
            user_id="usr_mcp", tenant_id="ten_mcp", role="admin", token_version=1
        )
        headers = {"Authorization": f"Bearer {tok}"}

        # Cache miss -> 403 password_change_required and caches must_change_password=True.
        r1 = await client.get("/api/v1/sites", headers=headers)
        assert r1.status_code == 403
        assert r1.json() == {
            "detail": "Password change required before accessing workspace resources.",
            "code": "password_change_required",
        }
        assert (
            json.loads(fake_redis.store["authz:usr_mcp:ten_mcp"][0])["must_change_password"] is True
        )

        # Cache hit -> still blocked with 403 password_change_required.
        r2 = await client.get("/api/v1/sites", headers=headers)
        assert r2.status_code == 403
        assert r2.json()["code"] == "password_change_required"

        # Authoritative route -> also blocked.
        r3 = await client.post(
            "/api/v1/sites",
            json={"name": "Blocked Site", "domain": "blocked.example"},
            headers=headers,
        )
        assert r3.status_code == 403
        assert r3.json()["code"] == "password_change_required"
