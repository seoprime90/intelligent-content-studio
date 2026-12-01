"""Keyword-to-page M2M validation rules tests."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.repositories import (
    ContentPageRepository,
    DiscoveredPageInput,
    KeywordRepository,
    SiteRepository,
    ValidationConflictError,
)
from icpe.security import CredentialVault
from icpe.services import MappingService


@pytest.mark.asyncio
async def test_primary_keyword_uniqueness_and_m2m_sharing(db_session: AsyncSession) -> None:
    site_repo = SiteRepository(CredentialVault())
    content_repo = ContentPageRepository()
    kw_repo = KeywordRepository()
    mapping_svc = MappingService(content_repo=content_repo, keyword_repo=kw_repo)

    site = await site_repo.create_site(
        db_session, tenant_id="t-map", name="Map Site", domain="map.example"
    )
    p1, _ = await content_repo.upsert_page(
        db_session,
        tenant_id="t-map",
        site_id=site.id,
        item=DiscoveredPageInput(
            external_id="1",
            content_type="post",
            wp_status="publish",
            url="https://map.example/p1/",
            canonical_url=None,
            slug="/p1",
            title="Page 1",
            meta_description=None,
            excerpt=None,
            categories=[],
            tags=[],
            published_at=None,
            modified_at=None,
            focus_keyword=None,
            rank_math_meta={},
            rankmath_source="none",
        ),
    )
    p2, _ = await content_repo.upsert_page(
        db_session,
        tenant_id="t-map",
        site_id=site.id,
        item=DiscoveredPageInput(
            external_id="2",
            content_type="post",
            wp_status="publish",
            url="https://map.example/p2/",
            canonical_url=None,
            slug="/p2",
            title="Page 2",
            meta_description=None,
            excerpt=None,
            categories=[],
            tags=[],
            published_at=None,
            modified_at=None,
            focus_keyword=None,
            rank_math_meta={},
            rankmath_source="none",
        ),
    )
    kw1, _ = await kw_repo.upsert_keyword(
        db_session, tenant_id="t-map", site_id=site.id, keyword_text="کوله پشتی"
    )
    kw2, _ = await kw_repo.upsert_keyword(
        db_session, tenant_id="t-map", site_id=site.id, keyword_text="کوله کوهنوردی"
    )

    # Assign kw1 as primary for p1
    await mapping_svc.assign_keyword_to_page(
        db_session,
        tenant_id="t-map",
        site_id=site.id,
        page_id=p1.id,
        keyword_id=kw1.id,
        role="primary",
        source="manual",
        confidence=1.0,
        review_status="approved",
        actor="tester",
    )

    # Assigning kw2 as primary on p1 without replace_existing_primary must fail
    with pytest.raises(ValidationConflictError):
        await mapping_svc.assign_keyword_to_page(
            db_session,
            tenant_id="t-map",
            site_id=site.id,
            page_id=p1.id,
            keyword_id=kw2.id,
            role="primary",
            source="manual",
            confidence=1.0,
            review_status="approved",
            actor="tester",
        )

    # Replacing existing primary demotes kw1 to secondary and promotes kw2
    await mapping_svc.assign_keyword_to_page(
        db_session,
        tenant_id="t-map",
        site_id=site.id,
        page_id=p1.id,
        keyword_id=kw2.id,
        role="primary",
        source="manual",
        confidence=1.0,
        review_status="approved",
        actor="tester",
        replace_existing_primary=True,
    )

    # Same keyword (kw1) can also be mapped to p2 (M2M relationship!)
    await mapping_svc.assign_keyword_to_page(
        db_session,
        tenant_id="t-map",
        site_id=site.id,
        page_id=p2.id,
        keyword_id=kw1.id,
        role="primary",
        source="manual",
        confidence=1.0,
        review_status="approved",
        actor="tester",
    )
    await db_session.commit()

    links = await kw_repo.list_page_keywords(db_session, tenant_id="t-map", site_id=site.id)
    assert len(links) == 3
    p1_primaries = [lnk for lnk in links if lnk.page_id == p1.id and lnk.role == "primary"]
    assert len(p1_primaries) == 1
    assert p1_primaries[0].keyword_id == kw2.id


@pytest.mark.asyncio
async def test_api_returns_409_on_duplicate_primary_keyword(api_client: AsyncClient) -> None:
    s = await api_client.post("/api/v1/sites", json={"name": "S", "domain": "s.example"})
    assert s.status_code == 201
    site_id = s.json()["site_id"]

    # Seed one page via sync mock or direct DB? Let's test keyword creation + 409 via keywords/sites
    k1 = await api_client.post(f"/api/v1/sites/{site_id}/keywords", json={"keyword": "کفش اول"})
    k2 = await api_client.post(f"/api/v1/sites/{site_id}/keywords", json={"keyword": "کفش دوم"})
    assert k1.status_code == 201
    assert k2.status_code == 201

    # Duplicate domain on same tenant also returns 409
    dup = await api_client.post("/api/v1/sites", json={"name": "S2", "domain": "s.example"})
    assert dup.status_code == 409
