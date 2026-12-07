"""CP-05 Media Library API endpoints (tenant-scoped direct upload, metadata, presigned URLs)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_media_service
from icpe.config import get_settings
from icpe.schemas.media import MediaAssetListResponse, MediaAssetRead, MediaAssetUpdateRequest
from icpe.security import ALL_ROLES, EDITOR_ROLES, TenantContext, get_tenant_db, require_roles
from icpe.services.media_service import MediaService

router = APIRouter(prefix="/media", tags=["media"])


@router.post("/upload", response_model=MediaAssetRead, status_code=status.HTTP_201_CREATED)
async def upload_media_asset(
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[MediaService, Depends(get_media_service)],
    file: Annotated[UploadFile, File()],
    site_id: Annotated[str | None, Form()] = None,
    title: Annotated[str, Form()] = "",
    alt_text: Annotated[str, Form()] = "",
    caption: Annotated[str, Form()] = "",
    category: Annotated[str, Form()] = "general",
) -> MediaAssetRead:
    settings = get_settings()
    max_bytes = settings.media_max_upload_bytes
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail={
                "code": "file_too_large",
                "message": f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes.",
            },
        )
    return await service.upload_asset(
        db,
        tenant_id=ctx.tenant_id,
        actor=ctx.actor,
        filename=file.filename or "upload",
        data=data,
        site_id=site_id.strip() if site_id and site_id.strip() else None,
        title=title,
        alt_text=alt_text,
        caption=caption,
        category=category,
    )


@router.get("", response_model=MediaAssetListResponse)
async def list_media_assets(
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[MediaService, Depends(get_media_service)],
    site_id: str | None = Query(default=None),
    category: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None),
    limit: int = Query(default=24, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> MediaAssetListResponse:
    return await service.list_assets(
        db,
        tenant_id=ctx.tenant_id,
        site_id=site_id,
        category=category,
        status_filter=status_filter,
        query_text=q,
        limit=limit,
        offset=offset,
    )


@router.get("/{asset_id}", response_model=MediaAssetRead)
async def get_media_asset(
    asset_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[MediaService, Depends(get_media_service)],
) -> MediaAssetRead:
    return await service.get_asset(db, tenant_id=ctx.tenant_id, asset_id=asset_id)


@router.patch("/{asset_id}", response_model=MediaAssetRead)
async def update_media_asset(
    asset_id: str,
    body: MediaAssetUpdateRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[MediaService, Depends(get_media_service)],
) -> MediaAssetRead:
    return await service.update_asset(
        db, tenant_id=ctx.tenant_id, asset_id=asset_id, actor=ctx.actor, body=body
    )


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_media_asset(
    asset_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[MediaService, Depends(get_media_service)],
) -> None:
    await service.delete_asset(db, tenant_id=ctx.tenant_id, asset_id=asset_id, actor=ctx.actor)
