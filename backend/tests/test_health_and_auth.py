"""Authentication, security, and health endpoint tests."""

from __future__ import annotations

from collections.abc import AsyncIterator

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from icpe.config import get_settings
from icpe.db.session import get_db
from icpe.main import create_app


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
    api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_JWT_SECRET", "super-secret-jwt-key-at-least-32-bytes")
    get_settings.cache_clear()

    unauth = await api_client.get("/api/v1/sites")
    assert unauth.status_code == 401

    bad_token = await api_client.get(
        "/api/v1/sites", headers={"Authorization": "Bearer invalid.token.here"}
    )
    assert bad_token.status_code == 401

    good_token = jwt.encode(
        {"sub": "user-1", "tenant_id": "tenant-jwt-01", "role": "admin"},
        "super-secret-jwt-key-at-least-32-bytes",
        algorithm="HS256",
    )
    # Even if a client sends X-Tenant-Id for another tenant, JWT tenant_id must win
    ok_resp = await api_client.get(
        "/api/v1/sites",
        headers={"Authorization": f"Bearer {good_token}", "X-Tenant-Id": "tenant-spoofed"},
    )
    assert ok_resp.status_code == 200

    created = await api_client.post(
        "/api/v1/sites",
        json={"name": "JWT Site", "domain": "jwt.example"},
        headers={"Authorization": f"Bearer {good_token}", "X-Tenant-Id": "tenant-spoofed"},
    )
    assert created.status_code == 201
    assert created.json()["tenant_id"] == "tenant-jwt-01"
    get_settings.cache_clear()
