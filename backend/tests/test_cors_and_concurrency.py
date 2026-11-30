"""CORS and concurrent first-load regression tests for localhost & 127.0.0.1."""

from __future__ import annotations

import asyncio

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
)
async def test_cors_allows_localhost_and_loopback_origins(
    api_client: AsyncClient, origin: str
) -> None:
    preflight = await api_client.options(
        "/api/v1/ai/providers",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers.get("access-control-allow-origin") == origin

    get_resp = await api_client.get(
        "/api/v1/ai/providers",
        headers={"Origin": origin, "X-Tenant-Id": "tenant-cors"},
    )
    assert get_resp.status_code == 200
    assert get_resp.headers.get("access-control-allow-origin") == origin


@pytest.mark.asyncio
async def test_concurrent_integrations_page_bootstrap_has_no_race_500(
    api_client: AsyncClient,
) -> None:
    headers = {"Origin": "http://127.0.0.1:3000", "X-Tenant-Id": "tenant-concurrent-fresh"}
    r1, r2, r3, r4 = await asyncio.gather(
        api_client.get("/api/v1/ai/providers", headers=headers),
        api_client.get("/api/v1/ai/task-profiles", headers=headers),
        api_client.get("/api/v1/ai/usage?days=30", headers=headers),
        api_client.get("/api/v1/ai/logs?limit=30", headers=headers),
    )
    for resp in (r1, r2, r3, r4):
        assert resp.status_code == 200
        assert resp.headers.get("access-control-allow-origin") == "http://127.0.0.1:3000"
