"""CP-01 Content Project & AI Content Brief orchestration service."""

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
from icpe.db.models import ContentBrief, ContentProject, ContentProjectKeyword, Keyword
from icpe.events import DomainEventType, event_bus
from icpe.repositories.base import ValidationConflictError
from icpe.repositories.content import ContentPageRepository
from icpe.repositories.projects import ContentProjectRepository
from icpe.schemas.projects import BriefContentSchema, BriefDecision


class BriefGenerationError(Exception):
    """Raised when AI brief output is malformed or cannot be validated."""


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(
        r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", cleaned, flags=re.DOTALL | re.IGNORECASE
    )
    return match.group(1).strip() if match else cleaned


class ContentProjectService:
    """Orchestrates ContentProject creation, AI brief generation, editing, and HITL approval."""

    def __init__(
        self,
        *,
        project_repo: ContentProjectRepository,
        content_repo: ContentPageRepository,
        task_router: TaskRouter,
    ) -> None:
        self._projects = project_repo
        self._content = content_repo
        self._router = task_router

    async def create_project(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        title: str,
        slug: str | None,
        language: str,
        keyword_ids: list[str],
        primary_keyword_id: str | None,
        actor: str,
    ) -> tuple[ContentProject, list[tuple[ContentProjectKeyword, Keyword]]]:
        project, links = await self._projects.create_project(
            db,
            tenant_id=tenant_id,
            site_id=site_id,
            title=title,
            slug=slug,
            language=language,
            keyword_ids=keyword_ids,
            primary_keyword_id=primary_keyword_id,
            created_by=actor,
        )
        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=site_id,
            event_type=DomainEventType.CONTENT_PROJECT_CREATED,
            aggregate_type="content_project",
            aggregate_id=project.id,
            payload={
                "title": project.title,
                "keyword_count": len(links),
            },
            actor=actor,
        )
        return project, links

    async def generate_brief(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        actor: str,
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> ContentBrief:
        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        kw_links = await self._projects.list_project_keywords(
            db, tenant_id=tenant_id, project_ids=[project.id]
        )
        existing_briefs = await self._projects.list_briefs_for_projects(
            db, tenant_id=tenant_id, project_ids=[project.id]
        )
        next_version = (existing_briefs[0].version + 1) if existing_briefs else 1

        pages = await self._content.list_pages(db, tenant_id=tenant_id, site_id=project.site_id)
        internal_candidates = [
            {"title": p.title, "url": p.url} for p in pages if p.wp_status == "publish"
        ][:12]

        primary_kws = [kw.display_keyword for link, kw in kw_links if link.role == "primary"]
        secondary_kws = [kw.display_keyword for link, kw in kw_links if link.role != "primary"]

        system_prompt = (
            "You are an expert SEO Content Strategist for the ICPE platform. "
            "Return ONLY a single valid JSON object matching the required Content Brief schema. "
            "Write all editorial fields in the requested project language."
        )
        user_payload = {
            "project_title": project.title,
            "language": project.language,
            "primary_keywords": primary_kws,
            "secondary_keywords": secondary_kws,
            "existing_site_pages": internal_candidates,
            "required_json_schema": {
                "search_goal": "string",
                "search_intent": "informational | commercial | transactional | navigational",
                "target_audience": "string",
                "language": project.language,
                "suggested_title": "string",
                "seo_title": "string",
                "meta_description": "string",
                "outline": [{"level": "h2 | h3", "heading": "string", "notes": "string"}],
                "questions_to_answer": ["string"],
                "entities_and_terms": ["string"],
                "internal_link_candidates": [
                    {"title": "string", "url": "string", "anchor_hint": "string"}
                ],
                "sources_and_references": ["string"],
                "tone_and_style": "string",
                "suggested_word_count": 1500,
            },
        }

        routed = await self._router.run_text(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            task_key="structured_generation",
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
                raise BriefGenerationError(
                    "AI provider returned malformed JSON for content brief"
                ) from exc

        if not isinstance(raw_obj, dict):
            raise BriefGenerationError("AI provider output must be a JSON object")

        try:
            validated = BriefContentSchema.model_validate(raw_obj)
        except ValidationError as exc:
            raise BriefGenerationError(
                f"AI brief output failed schema validation: {exc.errors()[0].get('msg', 'invalid')}"
            ) from exc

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

        brief = await self._projects.create_brief(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            site_id=project.site_id,
            version=next_version,
            brief_json=validated.model_dump(),
            ai_provider_name=routed.provider_name,
            ai_model_key=routed.model_key,
            ai_correlation_id=routed.correlation_id,
            input_tokens=usage_rec.input_tokens if usage_rec else None,
            output_tokens=usage_rec.output_tokens if usage_rec else None,
            measured_cost_usd=usage_rec.measured_cost_usd if usage_rec else None,
            estimated_cost_usd=usage_rec.estimated_cost_usd if usage_rec else None,
            cost_basis=usage_rec.cost_basis if usage_rec else "unknown",
        )
        project.status = "brief_generated"
        await db.flush()

        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.CONTENT_BRIEF_CREATED,
            aggregate_type="content_brief",
            aggregate_id=brief.id,
            payload={
                "project_id": project.id,
                "version": brief.version,
                "provider": routed.provider_name,
                "model": routed.model_key,
            },
            actor=actor,
        )
        return brief

    async def update_brief(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        brief_id: str,
        brief_content: BriefContentSchema,
        actor: str,
    ) -> ContentBrief:
        """Create a new immutable draft revision without mutating previous revisions."""
        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        source_brief = await self._projects.get_brief(
            db, tenant_id=tenant_id, project_id=project.id, brief_id=brief_id
        )
        existing_briefs = await self._projects.list_briefs_for_projects(
            db, tenant_id=tenant_id, project_ids=[project.id]
        )
        next_version = (existing_briefs[0].version + 1) if existing_briefs else 1

        new_brief = await self._projects.create_brief(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            site_id=project.site_id,
            version=next_version,
            brief_json=brief_content.model_dump(),
            ai_provider_name=source_brief.ai_provider_name,
            ai_model_key=source_brief.ai_model_key,
            ai_correlation_id=None,
            input_tokens=None,
            output_tokens=None,
            measured_cost_usd=None,
            estimated_cost_usd=None,
            cost_basis="unknown",
        )
        project.status = "brief_generated"
        await db.flush()

        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.CONTENT_BRIEF_UPDATED,
            aggregate_type="content_brief",
            aggregate_id=new_brief.id,
            payload={
                "project_id": project.id,
                "source_brief_id": source_brief.id,
                "version": new_brief.version,
            },
            actor=actor,
        )
        return new_brief

    async def submit_for_approval(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        brief_id: str,
        actor: str,
    ) -> ContentBrief:
        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        brief = await self._projects.get_brief(
            db, tenant_id=tenant_id, project_id=project.id, brief_id=brief_id
        )
        if brief.status not in ("draft", "rejected"):
            raise ValidationConflictError(
                f"Cannot submit brief from status '{brief.status}'; must be draft or rejected"
            )
        brief.status = "pending_approval"
        brief.eligible_for_production = False
        brief.submitted_by = actor
        brief.submitted_at = utcnow()
        project.status = "in_review"
        await db.flush()

        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.CONTENT_BRIEF_SUBMITTED,
            aggregate_type="content_brief",
            aggregate_id=brief.id,
            payload={"project_id": project.id, "version": brief.version},
            actor=actor,
        )
        return brief

    async def decide_brief(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        brief_id: str,
        decision: BriefDecision,
        note: str | None,
        actor: str,
    ) -> ContentBrief:
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project_id
        )
        brief = await self._projects.get_brief_for_update(
            db, tenant_id=tenant_id, project_id=project.id, brief_id=brief_id
        )
        if brief.status != "pending_approval":
            raise ValidationConflictError(
                f"Brief must be in 'pending_approval' before decision (current: '{brief.status}')"
            )

        brief.status = decision
        brief.eligible_for_production = decision == "approved"
        brief.reviewed_by = actor
        brief.reviewed_at = utcnow()
        brief.decision_note = note.strip() if note and note.strip() else None

        if decision == "approved":
            existing_briefs = await self._projects.list_briefs_for_projects(
                db, tenant_id=tenant_id, project_ids=[project.id]
            )
            for other in existing_briefs:
                if other.id != brief.id and other.eligible_for_production:
                    other.eligible_for_production = False
            project.status = "approved"
            project.approved_brief_id = brief.id
            evt_type = DomainEventType.CONTENT_BRIEF_APPROVED
        else:
            if project.approved_brief_id == brief.id:
                project.approved_brief_id = None
            if project.approved_brief_id is None:
                project.status = "rejected"
            evt_type = DomainEventType.CONTENT_BRIEF_REJECTED

        await db.flush()
        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=evt_type,
            aggregate_type="content_brief",
            aggregate_id=brief.id,
            payload={
                "project_id": project.id,
                "version": brief.version,
                "decision": decision,
                "eligible_for_production": brief.eligible_for_production,
            },
            actor=actor,
        )
        return brief
