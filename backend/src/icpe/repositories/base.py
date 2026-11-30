"""Shared tenant & site isolation helpers for repositories."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import Site, Tenant


class EntityNotFoundError(Exception):
    """Raised when an entity does not exist inside the caller's tenant/site scope."""


class ValidationConflictError(Exception):
    """Raised when a domain rule (such as primary keyword uniqueness) is violated."""


async def ensure_tenant(session: AsyncSession, tenant_id: str) -> Tenant:
    res = await session.execute(select(Tenant).where(Tenant.id == tenant_id))
    tenant = res.scalar_one_or_none()
    if tenant is None:
        try:
            async with session.begin_nested():
                tenant = Tenant(id=tenant_id, name=f"Workspace {tenant_id}", status="active")
                session.add(tenant)
                await session.flush()
        except IntegrityError:
            res = await session.execute(select(Tenant).where(Tenant.id == tenant_id))
            tenant = res.scalar_one()
    return tenant


async def get_scoped_site(session: AsyncSession, tenant_id: str, site_id: str) -> Site:
    res = await session.execute(select(Site).where(Site.id == site_id, Site.tenant_id == tenant_id))
    site = res.scalar_one_or_none()
    if site is None:
        raise EntityNotFoundError(f"Site '{site_id}' not found in tenant scope")
    return site
