"""Search intent classification and human review endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import (
    get_content_repo,
    get_intel_repo,
    get_intent_service,
    get_keyword_repo,
    get_site_repo,
)
from icpe.db import SearchIntentRecord
from icpe.repositories import (
    ContentPageRepository,
    IntelligenceRepository,
    KeywordRepository,
    SiteRepository,
)
from icpe.schemas.intelligence import (
    IntentBulkApproveRequest,
    IntentClassificationRead,
    IntentOverrideRequest,
)
from icpe.security import (
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services import IntentService

router = APIRouter(prefix="/sites/{site_id}/intent", tags=["intent"])


def _to_intent_read(
    rec: SearchIntentRecord, kw_labels: dict[str, str], page_labels: dict[str, str]
) -> IntentClassificationRead:
    label = (
        kw_labels.get(rec.target_id, rec.target_id)
        if rec.target_type == "keyword"
        else page_labels.get(rec.target_id, rec.target_id)
    )
    return IntentClassificationRead(
        id=rec.id,
        site_id=rec.site_id,
        tenant_id=rec.tenant_id,
        target_type=rec.target_type,
        target_id=rec.target_id,
        target_label=label,
        suggested=rec.suggested_intent,
        confidence=rec.confidence,
        explanation=rec.explanation,
        evidence=[str(e) for e in (rec.evidence_json or [])],
        source_type=rec.source_type,
        review=rec.review_state,
        final_intent=rec.final_intent,
        override_note=rec.override_note,
    )


@router.get("", response_model=list[IntentClassificationRead])
async def list_intents(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
) -> list[IntentClassificationRead]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    records = await intel_repo.list_intents(db, tenant_id=ctx.tenant_id, site_id=site_id)
    kw_labels = {
        k.id: k.display_keyword
        for k in await keyword_repo.list_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    }
    page_labels = {
        p.id: p.title
        for p in await content_repo.list_pages(db, tenant_id=ctx.tenant_id, site_id=site_id)
    }
    return [_to_intent_read(r, kw_labels, page_labels) for r in records]


@router.post("/classify", response_model=dict[str, int])
async def run_intent_classification(
    site_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intent_svc: Annotated[IntentService, Depends(get_intent_service)],
    use_ai: bool = False,
) -> dict[str, int]:
    site = await site_repo.get_site(db, ctx.tenant_id, site_id)
    count = await intent_svc.classify_site(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        brand_hint=site.name,
        use_ai=use_ai,
    )
    await db.commit()
    return {"classified": count}


@router.post("/approve", response_model=dict[str, int])
async def bulk_approve_intents(
    site_id: str,
    body: IntentBulkApproveRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intent_svc: Annotated[IntentService, Depends(get_intent_service)],
) -> dict[str, int]:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    updated = await intent_svc.bulk_approve(
        db, tenant_id=ctx.tenant_id, site_id=site_id, ids=body.ids, actor=ctx.actor
    )
    await db.commit()
    return {"approved": updated}


@router.post("/{intent_id}/override", response_model=IntentClassificationRead)
async def override_intent(
    site_id: str,
    intent_id: str,
    body: IntentOverrideRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intent_svc: Annotated[IntentService, Depends(get_intent_service)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
) -> IntentClassificationRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    rec = await intent_svc.override_intent(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        intent_id=intent_id,
        new_intent=body.intent,
        note=body.note,
        actor=ctx.actor,
    )
    await db.commit()
    kw_labels = {
        k.id: k.display_keyword
        for k in await keyword_repo.list_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    }
    page_labels = {
        p.id: p.title
        for p in await content_repo.list_pages(db, tenant_id=ctx.tenant_id, site_id=site_id)
    }
    return _to_intent_read(rec, kw_labels, page_labels)


@router.post("/{intent_id}/reset", response_model=IntentClassificationRead)
async def reset_intent(
    site_id: str,
    intent_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    intent_svc: Annotated[IntentService, Depends(get_intent_service)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
) -> IntentClassificationRead:
    await site_repo.get_site(db, ctx.tenant_id, site_id)
    rec = await intent_svc.reset_intent(
        db, tenant_id=ctx.tenant_id, site_id=site_id, intent_id=intent_id, actor=ctx.actor
    )
    await db.commit()
    kw_labels = {
        k.id: k.display_keyword
        for k in await keyword_repo.list_keywords(db, tenant_id=ctx.tenant_id, site_id=site_id)
    }
    page_labels = {
        p.id: p.title
        for p in await content_repo.list_pages(db, tenant_id=ctx.tenant_id, site_id=site_id)
    }
    return _to_intent_read(rec, kw_labels, page_labels)
