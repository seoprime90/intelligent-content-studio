"""Authentication, security, and health endpoint tests."""

from __future__ import annotations

import jwt
import pytest
from httpx import AsyncClient

from icpe.config import get_settings


@pytest.mark.asyncio
async def test_health_endpoint(api_client: AsyncClient) -> None:
    resp = await api_client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["database"] == "ok"
    assert body["service"] == "icpe-api"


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
