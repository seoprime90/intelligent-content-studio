"""Repository for ContentProject, ContentProjectKeyword, and ContentBrief."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import (
    ContentBrief,
    ContentProject,
    ContentProjectKeyword,
    Keyword,
)
from icpe.repositories.base import (
    EntityNotFoundError,
    ValidationConflictError,
    ensure_tenant,
    get_scoped_site,
)


class ContentProjectRepository:
    """All queries strictly scoped by tenant_id."""

    async def create_project(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        title: str,
        slug: str | None,
        language: str,
        keyword_ids: list[str],
        primary_keyword_id: str | None,
        created_by: str | None,
    ) -> tuple[ContentProject, list[tuple[ContentProjectKeyword, Keyword]]]:
        await ensure_tenant(session, tenant_id)
        await get_scoped_site(session, tenant_id, site_id)

        unique_kw_ids = list(dict.fromkeys(keyword_ids))
        if not unique_kw_ids:
            raise ValidationConflictError("At least one keyword is required to create a project")

        if primary_keyword_id and primary_keyword_id not in unique_kw_ids:
            raise ValidationConflictError("primary_keyword_id must be one of the selected keywords")

        kw_res = await session.execute(
            select(Keyword).where(
                Keyword.tenant_id == tenant_id,
                Keyword.site_id == site_id,
                Keyword.id.in_(unique_kw_ids),
            )
        )
        kw_by_id = {k.id: k for k in kw_res.scalars().all()}
        missing = [kid for kid in unique_kw_ids if kid not in kw_by_id]
        if missing:
            raise EntityNotFoundError(
                f"Keywords not found in site '{site_id}' for tenant: {', '.join(missing)}"
            )

        effective_primary = primary_keyword_id or unique_kw_ids[0]
        project = ContentProject(
            tenant_id=tenant_id,
            site_id=site_id,
            title=title.strip(),
            slug=slug.strip() if slug and slug.strip() else None,
            status="draft",
            language=language.strip() or "fa",
            created_by=created_by,
        )
        session.add(project)
        await session.flush()

        links: list[tuple[ContentProjectKeyword, Keyword]] = []
        for kid in unique_kw_ids:
            link = ContentProjectKeyword(
                tenant_id=tenant_id,
                project_id=project.id,
                site_id=site_id,
                keyword_id=kid,
                role="primary" if kid == effective_primary else "secondary",
            )
            session.add(link)
            links.append((link, kw_by_id[kid]))
        await session.flush()
        return project, links

    async def get_project(
        self, session: AsyncSession, *, tenant_id: str, project_id: str
    ) -> ContentProject:
        res = await session.execute(
            select(ContentProject).where(
                ContentProject.id == project_id,
                ContentProject.tenant_id == tenant_id,
            )
        )
        project = res.scalar_one_or_none()
        if project is None:
            raise EntityNotFoundError(f"ContentProject '{project_id}' not found in tenant scope")
        return project

    async def get_project_for_update(
        self, session: AsyncSession, *, tenant_id: str, project_id: str
    ) -> ContentProject:
        res = await session.execute(
            select(ContentProject)
            .where(
                ContentProject.id == project_id,
                ContentProject.tenant_id == tenant_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        project = res.scalar_one_or_none()
        if project is None:
            raise EntityNotFoundError(f"ContentProject '{project_id}' not found in tenant scope")
        return project

    async def list_projects(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None = None,
        status: str | None = None,
    ) -> list[ContentProject]:
        stmt = select(ContentProject).where(ContentProject.tenant_id == tenant_id)
        if site_id:
            stmt = stmt.where(ContentProject.site_id == site_id)
        if status:
            stmt = stmt.where(ContentProject.status == status)
        stmt = stmt.order_by(ContentProject.created_at.desc())
        res = await session.execute(stmt)
        return list(res.scalars().all())

    async def list_project_keywords(
        self, session: AsyncSession, *, tenant_id: str, project_ids: list[str]
    ) -> list[tuple[ContentProjectKeyword, Keyword]]:
        if not project_ids:
            return []
        res = await session.execute(
            select(ContentProjectKeyword, Keyword)
            .join(Keyword, ContentProjectKeyword.keyword_id == Keyword.id)
            .where(
                ContentProjectKeyword.tenant_id == tenant_id,
                ContentProjectKeyword.project_id.in_(project_ids),
                Keyword.tenant_id == tenant_id,
            )
            .order_by(ContentProjectKeyword.created_at.asc())
        )
        return list(res.all())

    async def list_briefs_for_projects(
        self, session: AsyncSession, *, tenant_id: str, project_ids: list[str]
    ) -> list[ContentBrief]:
        if not project_ids:
            return []
        res = await session.execute(
            select(ContentBrief)
            .where(
                ContentBrief.tenant_id == tenant_id,
                ContentBrief.project_id.in_(project_ids),
            )
            .order_by(ContentBrief.version.desc(), ContentBrief.created_at.desc())
        )
        return list(res.scalars().all())

    async def get_brief(
        self, session: AsyncSession, *, tenant_id: str, project_id: str, brief_id: str
    ) -> ContentBrief:
        res = await session.execute(
            select(ContentBrief).where(
                ContentBrief.id == brief_id,
                ContentBrief.project_id == project_id,
                ContentBrief.tenant_id == tenant_id,
            )
        )
        brief = res.scalar_one_or_none()
        if brief is None:
            raise EntityNotFoundError(
                f"ContentBrief '{brief_id}' not found in project '{project_id}'"
            )
        return brief

    async def get_brief_for_update(
        self, session: AsyncSession, *, tenant_id: str, project_id: str, brief_id: str
    ) -> ContentBrief:
        res = await session.execute(
            select(ContentBrief)
            .where(
                ContentBrief.id == brief_id,
                ContentBrief.project_id == project_id,
                ContentBrief.tenant_id == tenant_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        brief = res.scalar_one_or_none()
        if brief is None:
            raise EntityNotFoundError(
                f"ContentBrief '{brief_id}' not found in project '{project_id}'"
            )
        return brief

    async def create_brief(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        site_id: str,
        version: int,
        brief_json: dict[str, Any],
        ai_provider_name: str | None,
        ai_model_key: str | None,
        ai_correlation_id: str | None,
        input_tokens: int | None,
        output_tokens: int | None,
        measured_cost_usd: float | None,
        estimated_cost_usd: float | None,
        cost_basis: str,
    ) -> ContentBrief:
        brief = ContentBrief(
            tenant_id=tenant_id,
            project_id=project_id,
            site_id=site_id,
            version=version,
            status="draft",
            eligible_for_production=False,
            brief_json=brief_json,
            ai_provider_name=ai_provider_name,
            ai_model_key=ai_model_key,
            ai_correlation_id=ai_correlation_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            measured_cost_usd=measured_cost_usd,
            estimated_cost_usd=estimated_cost_usd,
            cost_basis=cost_basis,
        )
        session.add(brief)
        await session.flush()
        return brief
