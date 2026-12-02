"""Authentication, security, and health endpoint tests."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.config import get_settings
from icpe.db.auth_models import TenantMembership, User
from icpe.db.models import Tenant
from icpe.db.session import get_db
from icpe.main import create_app
from icpe.security.tokens import Ed25519KeyRing, generate_ed25519_pem_pair


@pytest.mark.asyncio
async def test_liveness_endpoint(api_client: AsyncClient) -> None:
    resp = await api_client.get("/api/v1/health/live")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "alive"
    assert body["service"] == "icpe-api"


@pytest.mark.asyncio
async def test_health_endpoint(api_client: AsyncClient) -> None:
    for path in ("/api/v1/health", "/api/v1/health/ready"):
        resp = await api_client.get(path)
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["database"] == "ok"
        assert body["redis"] == "ok"
        assert body["service"] == "icpe-api"


@pytest.mark.asyncio
async def test_readiness_returns_503_when_redis_unavailable(
    api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    get_settings.cache_clear()
    try:
        live = await api_client.get("/api/v1/health/live")
        assert live.status_code == 200

        for path in ("/api/v1/health", "/api/v1/health/ready"):
            resp = await api_client.get(path)
            assert resp.status_code == 503
            body = resp.json()
            assert body["status"] == "degraded"
            assert body["database"] == "ok"
            assert body["redis"] == "unavailable"
    finally:
        monkeypatch.delenv("REDIS_URL", raising=False)
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_readiness_returns_503_when_database_unavailable() -> None:
    class _BrokenSession:
        async def execute(self, *_args: object, **_kwargs: object) -> None:
            raise RuntimeError("database connection lost")

    async def _broken_db() -> AsyncIterator[_BrokenSession]:
        yield _BrokenSession()

    get_settings.cache_clear()
    app = create_app()
    app.dependency_overrides[get_db] = _broken_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        live = await client.get("/api/v1/health/live")
        assert live.status_code == 200

        for path in ("/api/v1/health", "/api/v1/health/ready"):
            resp = await client.get(path)
            assert resp.status_code == 503
            body = resp.json()
            assert body["status"] == "degraded"
            assert body["database"] == "error"
            assert body["redis"] == "ok"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_bearer_jwt_required_when_configured(
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    priv_pem, pub_pem = generate_ed25519_pem_pair()
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", "test-k1")
    monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv_pem)
    monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({"test-k1": pub_pem}))
    get_settings.cache_clear()

    db_session.add(Tenant(id="tenant-jwt-01", name="JWT Tenant", status="active"))
    db_session.add(
        User(
            id="user-1",
            email="user1@example.com",
            display_name="User One",
            status="active",
            token_version=1,
        )
    )
    await db_session.flush()
    db_session.add(
        TenantMembership(
            id="mem-jwt-1",
            user_id="user-1",
            tenant_id="tenant-jwt-01",
            role="admin",
            status="active",
            is_default=True,
        )
    )
    await db_session.commit()

    unauth = await api_client.get("/api/v1/sites")
    assert unauth.status_code == 401
    assert (await api_client.get("/api/v1/ai/capabilities")).status_code == 401

    bad_token = await api_client.get(
        "/api/v1/sites", headers={"Authorization": "Bearer invalid.token.here"}
    )
    assert bad_token.status_code == 401

    keyring = Ed25519KeyRing.from_settings(get_settings())
    good_token, _ = keyring.issue_access_token(
        user_id="user-1",
        tenant_id="tenant-jwt-01",
        role="admin",
        token_version=1,
    )
    # Even if a client sends X-Tenant-Id for another tenant, JWT tenant_id must win
    ok_resp = await api_client.get(
        "/api/v1/sites",
        headers={"Authorization": f"Bearer {good_token}", "X-Tenant-Id": "tenant-spoofed"},
    )
    assert ok_resp.status_code == 200
    assert (
        await api_client.get(
            "/api/v1/ai/capabilities",
            headers={"Authorization": f"Bearer {good_token}"},
        )
    ).status_code == 200

    created = await api_client.post(
        "/api/v1/sites",
        json={"name": "JWT Site", "domain": "jwt.example"},
        headers={"Authorization": f"Bearer {good_token}", "X-Tenant-Id": "tenant-spoofed"},
    )
    assert created.status_code == 201
    assert created.json()["tenant_id"] == "tenant-jwt-01"
    get_settings.cache_clear()
