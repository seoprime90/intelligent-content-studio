"""Operational analytics, reporting, and export endpoints (CP-06)."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_reports_service, get_tenant_db
from icpe.schemas.reports import (
    MAX_REPORT_TOP_LIMIT,
    AiCostsReportRead,
    OverviewReportRead,
    ProductionReportRead,
    ReportExportFormat,
    ReportExportType,
    SearchReportRead,
)
from icpe.security import ADMIN_ROLES, ALL_ROLES, TenantContext, require_roles
from icpe.services.reports_service import ReportsService, resolve_report_date_range

router = APIRouter(prefix="/reports", tags=["reports"])

_AllRolesContext = Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))]
_AdminRolesContext = Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES))]


@router.get("/overview", response_model=OverviewReportRead)
async def get_overview_report(
    ctx: _AllRolesContext,
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[ReportsService, Depends(get_reports_service)],
) -> OverviewReportRead:
    """Return live tenant-scoped KPIs, recent projects/activity, and service health."""
    return await service.get_overview(db, tenant_id=ctx.tenant_id)


@router.get("/production", response_model=ProductionReportRead)
async def get_production_report(
    ctx: _AllRolesContext,
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[ReportsService, Depends(get_reports_service)],
    date_from: date | None = None,
    date_to: date | None = None,
    site_id: str | None = None,
) -> ProductionReportRead:
    """Return bounded daily production throughput and WordPress delivery summary."""
    resolved_from, resolved_to = resolve_report_date_range(date_from, date_to)
    return await service.get_production(
        db,
        tenant_id=ctx.tenant_id,
        date_from=resolved_from,
        date_to=resolved_to,
        site_id=site_id,
    )


@router.get("/search", response_model=SearchReportRead)
async def get_search_report(
    ctx: _AllRolesContext,
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[ReportsService, Depends(get_reports_service)],
    date_from: date | None = None,
    date_to: date | None = None,
    site_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_REPORT_TOP_LIMIT)] = 20,
) -> SearchReportRead:
    """Return bounded GSC search totals, daily series, and top pages/queries."""
    resolved_from, resolved_to = resolve_report_date_range(date_from, date_to)
    return await service.get_search(
        db,
        tenant_id=ctx.tenant_id,
        date_from=resolved_from,
        date_to=resolved_to,
        site_id=site_id,
        limit=limit,
    )


@router.get("/ai-costs", response_model=AiCostsReportRead)
async def get_ai_costs_report(
    ctx: _AdminRolesContext,
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[ReportsService, Depends(get_reports_service)],
    date_from: date | None = None,
    date_to: date | None = None,
    site_id: str | None = None,
) -> AiCostsReportRead:
    """Return admin-only AI spend, token usage, capability, and provider metrics."""
    resolved_from, resolved_to = resolve_report_date_range(date_from, date_to)
    return await service.get_ai_costs(
        db,
        tenant_id=ctx.tenant_id,
        date_from=resolved_from,
        date_to=resolved_to,
        site_id=site_id,
    )


@router.get("/export")
async def export_report(
    ctx: _AllRolesContext,
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    service: Annotated[ReportsService, Depends(get_reports_service)],
    report_type: ReportExportType,
    export_format: Annotated[ReportExportFormat, Query(alias="format")] = "csv",
    date_from: date | None = None,
    date_to: date | None = None,
    site_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_REPORT_TOP_LIMIT)] = MAX_REPORT_TOP_LIMIT,
) -> StreamingResponse:
    """Stream a sanitized CSV (UTF-8 BOM) or JSON attachment for the requested report."""
    if report_type == "ai_cost" and ctx.role not in ADMIN_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions for this operation",
        )
    resolved_from, resolved_to = resolve_report_date_range(date_from, date_to)
    content, media_type, filename = await service.export_report(
        db,
        tenant_id=ctx.tenant_id,
        report_type=report_type,
        export_format=export_format,
        date_from=resolved_from,
        date_to=resolved_to,
        site_id=site_id,
        limit=limit,
    )
    return StreamingResponse(
        iter([content.encode("utf-8")]),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
