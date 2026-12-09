"""Repository for immutable CP-02 Article revisions."""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import Article
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError


class ArticleRepository:
    """All queries strictly scoped by tenant_id."""

    async def get_next_version(
        self, session: AsyncSession, *, tenant_id: str, project_id: str
    ) -> int:
        res = await session.execute(
            select(func.coalesce(func.max(Article.version), 0)).where(
                Article.tenant_id == tenant_id,
                Article.project_id == project_id,
            )
        )
        current_max = int(res.scalar_one())
        return current_max + 1

    async def list_articles(
        self, session: AsyncSession, *, tenant_id: str, project_id: str
    ) -> list[Article]:
        res = await session.execute(
            select(Article)
            .where(
                Article.tenant_id == tenant_id,
                Article.project_id == project_id,
            )
            .order_by(Article.version.desc(), Article.created_at.desc())
        )
        return list(res.scalars().all())

    async def get_article(
        self, session: AsyncSession, *, tenant_id: str, project_id: str, article_id: str
    ) -> Article:
        res = await session.execute(
            select(Article).where(
                Article.id == article_id,
                Article.project_id == project_id,
                Article.tenant_id == tenant_id,
            )
        )
        article = res.scalar_one_or_none()
        if article is None:
            raise EntityNotFoundError(f"Article '{article_id}' not found in project '{project_id}'")
        return article

    async def get_article_for_update(
        self, session: AsyncSession, *, tenant_id: str, project_id: str, article_id: str
    ) -> Article:
        res = await session.execute(
            select(Article)
            .where(
                Article.id == article_id,
                Article.project_id == project_id,
                Article.tenant_id == tenant_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        article = res.scalar_one_or_none()
        if article is None:
            raise EntityNotFoundError(f"Article '{article_id}' not found in project '{project_id}'")
        return article

    async def create_article(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        site_id: str,
        brief_id: str,
        version: int,
        title: str,
        slug: str | None,
        excerpt: str | None,
        language: str,
        blocks_json: list[dict[str, Any]],
        serialized_html: str,
        word_count: int,
        ai_provider_name: str | None,
        ai_model_key: str | None,
        ai_correlation_id: str | None,
        input_tokens: int | None,
        output_tokens: int | None,
        measured_cost_usd: float | None,
        estimated_cost_usd: float | None,
        cost_basis: str,
    ) -> Article:
        article = Article(
            tenant_id=tenant_id,
            project_id=project_id,
            site_id=site_id,
            brief_id=brief_id,
            version=version,
            status="draft",
            ready_for_handoff=False,
            title=title.strip(),
            slug=slug.strip() if slug and slug.strip() else None,
            excerpt=excerpt.strip() if excerpt and excerpt.strip() else None,
            language=language.strip() or "fa",
            blocks_json=blocks_json,
            serialized_html=serialized_html,
            word_count=word_count,
            ai_provider_name=ai_provider_name,
            ai_model_key=ai_model_key,
            ai_correlation_id=ai_correlation_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            measured_cost_usd=measured_cost_usd,
            estimated_cost_usd=estimated_cost_usd,
            cost_basis=cost_basis,
        )
        session.add(article)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise ValidationConflictError(
                "Concurrent article revision or handoff conflict; please retry"
            ) from exc
        return article
