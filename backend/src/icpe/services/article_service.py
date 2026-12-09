"""CP-02 Article Generation & Immutable Article Revisions service."""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai.contracts import BaseProviderAdapter
from icpe.ai.router import TaskRouter
from icpe.db.ai_models import AIUsageRecord
from icpe.db.base import utcnow
from icpe.db.models import Article
from icpe.events import DomainEventType, event_bus
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.base import ValidationConflictError
from icpe.repositories.media import MediaRepository
from icpe.repositories.projects import ContentProjectRepository
from icpe.schemas.articles import (
    ArticleDecision,
    ArticleUpdateRequest,
    GeneratedArticlePayload,
)
from icpe.services.gutenberg import compute_word_count, serialize_gutenberg_blocks


class ArticleGenerationError(Exception):
    """Raised when AI article output is malformed or fails Gutenberg schema validation."""


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(
        r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", cleaned, flags=re.DOTALL | re.IGNORECASE
    )
    return match.group(1).strip() if match else cleaned


class ArticleService:
    """Orchestrates CP-02 article generation from approved briefs, editing, and HITL approval."""

    def __init__(
        self,
        *,
        project_repo: ContentProjectRepository,
        article_repo: ArticleRepository,
        task_router: TaskRouter,
        media_repo: MediaRepository | None = None,
    ) -> None:
        self._projects = project_repo
        self._articles = article_repo
        self._router = task_router
        self._media_repo = media_repo or MediaRepository()

    async def generate_article(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        actor: str,
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> Article:
        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        if not project.approved_brief_id:
            raise ValidationConflictError(
                "Project does not have an approved ContentBrief eligible for article generation"
            )

        approved_brief = await self._projects.get_brief(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            brief_id=project.approved_brief_id,
        )
        if approved_brief.status != "approved" or not approved_brief.eligible_for_production:
            raise ValidationConflictError(
                "Source ContentBrief revision must be approved and eligible for production"
            )

        kw_links = await self._projects.list_project_keywords(
            db, tenant_id=tenant_id, project_ids=[project.id]
        )
        primary_kws = [kw.display_keyword for link, kw in kw_links if link.role == "primary"]
        secondary_kws = [kw.display_keyword for link, kw in kw_links if link.role != "primary"]

        task_key = (
            "persian_article_generation" if project.language == "fa" else "content_generation"
        )
        system_prompt = (
            "You are an expert SEO Editorial Writer for the ICPE platform. "
            "Write a complete, well-structured article strictly following the approved "
            "Content Brief. "
            "Return ONLY a single valid JSON object with fields: "
            "title (string), excerpt (string), and blocks (array of Gutenberg blocks). "
            "Supported block types: "
            '{"type":"core/heading","level":2|3|4,"content":"..."}, '
            '{"type":"core/paragraph","content":"..."}, '
            '{"type":"core/list","ordered":false,"items":["..."]}, '
            '{"type":"core/quote","content":"...","citation":"..."}, '
            '{"type":"core/code","content":"...","language":"..."}, '
            '{"type":"core/separator","style":"default"}.'
        )
        user_payload = {
            "project_title": project.title,
            "language": project.language,
            "primary_keywords": primary_kws,
            "secondary_keywords": secondary_kws,
            "approved_brief_version": approved_brief.version,
            "approved_brief": approved_brief.brief_json,
        }

        routed = await self._router.run_text(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            task_key=task_key,
            system_prompt=system_prompt,
            user_prompt=json.dumps(user_payload, ensure_ascii=False),
            json_mode=True,
            adapter_overrides=adapter_overrides,
        )

        raw_obj: Any = routed.result.parsed_json
        if raw_obj is None:
            try:
                raw_obj = json.loads(_strip_json_fences(routed.result.text))
            except (json.JSONDecodeError, TypeError) as exc:
                raise ArticleGenerationError(
                    "AI provider returned malformed JSON for article"
                ) from exc

        if not isinstance(raw_obj, dict):
            raise ArticleGenerationError("AI article output must be a JSON object")

        try:
            validated = GeneratedArticlePayload.model_validate(raw_obj)
        except ValidationError as exc:
            err_msg = exc.errors()[0].get("msg", "invalid")
            raise ArticleGenerationError(
                f"AI article output failed schema validation: {err_msg}"
            ) from exc

        blocks_dicts = [b.model_dump() for b in validated.blocks]
        serialized = serialize_gutenberg_blocks(validated.blocks)
        word_count = compute_word_count(validated.blocks)

        usage_res = await db.execute(
            select(AIUsageRecord)
            .where(
                AIUsageRecord.tenant_id == tenant_id,
                AIUsageRecord.correlation_id == routed.correlation_id,
            )
            .order_by(AIUsageRecord.recorded_at.desc())
            .limit(1)
        )
        usage_rec = usage_res.scalar_one_or_none()

        # Lock parent project row after external AI call to serialize version allocation
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project.id
        )
        if project.approved_brief_id != approved_brief.id:
            raise ValidationConflictError(
                "Approved ContentBrief changed during article generation; please retry"
            )
        current_brief = await self._projects.get_brief(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            brief_id=approved_brief.id,
        )
        await db.refresh(current_brief)
        if current_brief.status != "approved" or not current_brief.eligible_for_production:
            raise ValidationConflictError(
                "Source ContentBrief revision is no longer approved for production"
            )
        next_version = await self._articles.get_next_version(
            db, tenant_id=tenant_id, project_id=project.id
        )

        article = await self._articles.create_article(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            site_id=project.site_id,
            brief_id=approved_brief.id,
            version=next_version,
            title=validated.title,
            slug=project.slug,
            excerpt=validated.excerpt,
            language=project.language,
            blocks_json=blocks_dicts,
            serialized_html=serialized,
            word_count=word_count,
            ai_provider_name=routed.provider_name,
            ai_model_key=routed.model_key,
            ai_correlation_id=routed.correlation_id,
            input_tokens=usage_rec.input_tokens if usage_rec else None,
            output_tokens=usage_rec.output_tokens if usage_rec else None,
            measured_cost_usd=usage_rec.measured_cost_usd if usage_rec else None,
            estimated_cost_usd=usage_rec.estimated_cost_usd if usage_rec else None,
            cost_basis=usage_rec.cost_basis if usage_rec else "unknown",
        )
        await db.flush()
        await self._media_repo.sync_article_usages(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            article_id=article.id,
            article_version=article.version,
            blocks_json=blocks_dicts,
        )

        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.CONTENT_ARTICLE_GENERATED,
            aggregate_type="article",
            aggregate_id=article.id,
            payload={
                "project_id": project.id,
                "brief_id": approved_brief.id,
                "version": article.version,
                "word_count": article.word_count,
                "provider": routed.provider_name,
                "model": routed.model_key,
            },
            actor=actor,
        )
        return article

    async def update_article(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        body: ArticleUpdateRequest,
        actor: str,
    ) -> Article:
        """Create a new immutable draft article revision without mutating previous revisions."""
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project_id
        )
        source = await self._articles.get_article(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id
        )
        next_version = await self._articles.get_next_version(
            db, tenant_id=tenant_id, project_id=project.id
        )

        blocks_dicts = [b.model_dump() for b in body.blocks]
        serialized = serialize_gutenberg_blocks(body.blocks)
        word_count = compute_word_count(body.blocks)

        new_article = await self._articles.create_article(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            site_id=project.site_id,
            brief_id=source.brief_id,
            version=next_version,
            title=body.title,
            slug=body.slug if body.slug is not None else source.slug,
            excerpt=body.excerpt if body.excerpt is not None else source.excerpt,
            language=source.language,
            blocks_json=blocks_dicts,
            serialized_html=serialized,
            word_count=word_count,
            ai_provider_name=source.ai_provider_name,
            ai_model_key=source.ai_model_key,
            ai_correlation_id=None,
            input_tokens=None,
            output_tokens=None,
            measured_cost_usd=None,
            estimated_cost_usd=None,
            cost_basis="unknown",
        )
        await db.flush()
        await self._media_repo.sync_article_usages(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            article_id=new_article.id,
            article_version=new_article.version,
            blocks_json=blocks_dicts,
        )

        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.CONTENT_ARTICLE_UPDATED,
            aggregate_type="article",
            aggregate_id=new_article.id,
            payload={
                "project_id": project.id,
                "source_article_id": source.id,
                "version": new_article.version,
                "word_count": new_article.word_count,
            },
            actor=actor,
        )
        return new_article

    async def submit_for_approval(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        actor: str,
    ) -> Article:
        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        article = await self._articles.get_article(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id
        )
        if article.status not in ("draft", "rejected"):
            raise ValidationConflictError(
                f"Cannot submit article from status '{article.status}'; must be draft or rejected"
            )
        article.status = "pending_approval"
        article.ready_for_handoff = False
        article.submitted_by = actor
        article.submitted_at = utcnow()
        await db.flush()

        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.CONTENT_ARTICLE_SUBMITTED,
            aggregate_type="article",
            aggregate_id=article.id,
            payload={"project_id": project.id, "version": article.version},
            actor=actor,
        )
        return article

    async def decide_article(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        decision: ArticleDecision,
        note: str | None,
        actor: str,
    ) -> Article:
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project_id
        )
        article = await self._articles.get_article_for_update(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id
        )
        if article.status != "pending_approval":
            raise ValidationConflictError(
                "Article must be in 'pending_approval' before decision "
                f"(current: '{article.status}')"
            )

        if decision == "approved":
            existing_articles = await self._articles.list_articles(
                db, tenant_id=tenant_id, project_id=project.id
            )
            for other in existing_articles:
                if other.id != article.id and other.ready_for_handoff:
                    other.ready_for_handoff = False
            await db.flush()
            project.approved_article_id = article.id
            evt_type = DomainEventType.CONTENT_ARTICLE_APPROVED
        else:
            if project.approved_article_id == article.id:
                project.approved_article_id = None
            evt_type = DomainEventType.CONTENT_ARTICLE_REJECTED

        article.status = decision
        article.ready_for_handoff = decision == "approved"
        article.reviewed_by = actor
        article.reviewed_at = utcnow()
        article.decision_note = note.strip() if note and note.strip() else None

        await db.flush()
        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=evt_type,
            aggregate_type="article",
            aggregate_id=article.id,
            payload={
                "project_id": project.id,
                "version": article.version,
                "decision": decision,
                "ready_for_handoff": article.ready_for_handoff,
            },
            actor=actor,
        )
        return article
