"""Tenant and site isolation tests across API and database."""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_tenant_and_site_isolation(api_client: AsyncClient) -> None:
    # Tenant A creates a site and a keyword
    r_a = await api_client.post(
        "/api/v1/sites",
        json={"name": "Tenant A Shop", "domain": "shop-a.example"},
        headers={"X-Tenant-Id": "tenant-a"},
    )
    assert r_a.status_code == 201
    site_a_id = r_a.json()["site_id"]

    kw_a = await api_client.post(
        f"/api/v1/sites/{site_a_id}/keywords",
        json={"keyword": "کفش کوهنوردی", "source_name": "manual"},
        headers={"X-Tenant-Id": "tenant-a"},
    )
    assert kw_a.status_code == 201

    # Tenant B creates its own site
    r_b = await api_client.post(
        "/api/v1/sites",
        json={"name": "Tenant B Blog", "domain": "blog-b.example"},
        headers={"X-Tenant-Id": "tenant-b"},
    )
    assert r_b.status_code == 201
    site_b_id = r_b.json()["site_id"]

    # Tenant B cannot list or access Tenant A's site or keywords
    list_b = await api_client.get("/api/v1/sites", headers={"X-Tenant-Id": "tenant-b"})
    assert [s["site_id"] for s in list_b.json()] == [site_b_id]

    cross_site = await api_client.get(
        f"/api/v1/sites/{site_a_id}", headers={"X-Tenant-Id": "tenant-b"}
    )
    assert cross_site.status_code == 404

    cross_kws = await api_client.get(
        f"/api/v1/sites/{site_a_id}/keywords", headers={"X-Tenant-Id": "tenant-b"}
    )
    assert cross_kws.status_code == 404

    # Site B within Tenant B has zero keywords from Site A
    own_kws = await api_client.get(
        f"/api/v1/sites/{site_b_id}/keywords", headers={"X-Tenant-Id": "tenant-b"}
    )
    assert own_kws.status_code == 200
    assert own_kws.json()["total"] == 0
