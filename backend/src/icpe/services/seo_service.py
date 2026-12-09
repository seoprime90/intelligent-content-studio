"""CP-03 AI SEO Enrichment, Hybrid Internal/External Linking & HITL Approval service."""

from __future__ import annotations

import json
import re
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai.contracts import BaseProviderAdapter
from icpe.ai.router import TaskRouter
from icpe.db.ai_models import AIUsageRecord
from icpe.db.base import utcnow
from icpe.db.models import Article, ArticleSeoEnrichment, ContentPage
from icpe.events import DomainEventType, event_bus
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.base import ValidationConflictError
from icpe.repositories.content import ContentPageRepository, normalize_url_path
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.seo import SeoEnrichmentRepository, TrustedSourceRepository, extract_domain
from icpe.repositories.sites import SiteRepository
from icpe.schemas.seo import (
    AiExternalLinksListPayload,
    AiInternalLinksListPayload,
    ExternalLinkItem,
    GeneratedSeoMetadataPayload,
    InternalLinkItem,
    LinkDecisionItem,
    RobotsDirective,
    SeoEnrichmentUpdateRequest,
    SeoValidationReport,
)
from icpe.services.seo_validation import (
    build_article_schema_json,
    build_rank_math_payload,
    normalize_seo_text,
    normalize_slug,
    validate_seo_enrichment,
)


class SeoGenerationError(Exception):
    """Raised when AI SEO output is malformed or fails schema validation."""


def _strip_json_fences(raw: str) -> str:
    cleaned = raw.strip()
    match = re.match(
        r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", cleaned, flags=re.DOTALL | re.IGNORECASE
    )
    return match.group(1).strip() if match else cleaned


def _parse_ai_json[T: BaseModel](raw: str, schema: type[T]) -> T:
    try:
        parsed = json.loads(_strip_json_fences(raw))
        return schema.model_validate(parsed)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise SeoGenerationError(f"AI output failed {schema.__name__} validation: {exc}") from exc


def _is_trusted_domain(domain: str, trusted_domains: set[str]) -> bool:
    if not domain:
        return False
    return any(domain == td or domain.endswith(f".{td}") for td in trusted_domains)


def _is_valid_http_url(url: str) -> bool:
    parsed = urlparse(url.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


def _article_body_text(article: Article) -> str:
    parts: list[str] = [article.title]
    for block in article.blocks_json:
        if not isinstance(block, dict):
            continue
        if "content" in block:
            parts.append(str(block["content"]))
        if isinstance(block.get("items"), list):
            parts.extend(str(item) for item in block["items"])
    return " ".join(parts)


_INTERNAL_LINKS_ADAPTER = TypeAdapter(list[InternalLinkItem])
_EXTERNAL_LINKS_ADAPTER = TypeAdapter(list[ExternalLinkItem])
_ROBOTS_ADAPTER = TypeAdapter(RobotsDirective)


class SeoEnrichmentService:
    """Orchestrates CP-03 SEO enrichment, hybrid linking, validation, and HITL approval."""

    def __init__(
        self,
        *,
        project_repo: ContentProjectRepository,
        article_repo: ArticleRepository,
        seo_repo: SeoEnrichmentRepository,
        trusted_source_repo: TrustedSourceRepository,
        content_page_repo: ContentPageRepository,
        site_repo: SiteRepository,
        task_router: TaskRouter,
    ) -> None:
        self._projects = project_repo
        self._articles = article_repo
        self._seo = seo_repo
        self._sources = trusted_source_repo
        self._pages = content_page_repo
        self._sites = site_repo
        self._router = task_router

    def _find_deterministic_internal_links(
        self,
        *,
        article: Article,
        pages: list[ContentPage],
        max_links: int = 5,
    ) -> list[InternalLinkItem]:
        norm_body = normalize_seo_text(_article_body_text(article))
        article_slug = normalize_slug(article.slug or article.title)
        scored: list[tuple[int, InternalLinkItem]] = []
        seen_paths: set[str] = set()

        for page in pages:
            if page.wp_status != "publish":
                continue
            if normalize_slug(page.slug) == article_slug:
                continue
            path_key = normalize_url_path(page.url)
            if path_key in seen_paths:
                continue

            score = 0
            matched_kw: str | None = None
            if page.focus_keyword:
                norm_fk = normalize_seo_text(page.focus_keyword)
                if len(norm_fk) >= 3 and norm_fk in norm_body:
                    score += 3
                    matched_kw = page.focus_keyword
            norm_title = normalize_seo_text(page.title)
            if len(norm_title) >= 4 and norm_title in norm_body:
                score += 2
                matched_kw = matched_kw or page.title

            if score > 0:
                seen_paths.add(path_key)
                anchor = matched_kw or page.title
                scored.append(
                    (
                        score,
                        InternalLinkItem(
                            target_page_id=page.id,
                            target_url=page.url,
                            target_title=page.title,
                            anchor_text=anchor[:300],
                            origin="deterministic",
                            approval_status="auto_approved",
                            matched_keyword=matched_kw,
                        ),
                    )
                )

        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in scored[:max_links]]

    async def _lookup_usage(
        self, db: AsyncSession, *, tenant_id: str, correlation_id: str | None
    ) -> AIUsageRecord | None:
        if not correlation_id:
            return None
        res = await db.execute(
            select(AIUsageRecord)
            .where(
                AIUsageRecord.tenant_id == tenant_id,
                AIUsageRecord.correlation_id == correlation_id,
            )
            .order_by(AIUsageRecord.recorded_at.desc())
            .limit(1)
        )
        return res.scalar_one_or_none()

    async def _extract_faq_items(
        self, db: AsyncSession, *, tenant_id: str, project_id: str, brief_id: str
    ) -> list[dict[str, str]]:
        brief = await self._projects.get_brief(
            db, tenant_id=tenant_id, project_id=project_id, brief_id=brief_id
        )
        raw_faqs = brief.brief_json.get("faq_questions", [])
        faq_items: list[dict[str, str]] = []
        if isinstance(raw_faqs, list):
            for entry in raw_faqs:
                if isinstance(entry, str) and entry.strip():
                    faq_items.append({"question": entry.strip(), "answer": entry.strip()})
                elif isinstance(entry, dict) and entry.get("question") and entry.get("answer"):
                    faq_items.append(
                        {
                            "question": str(entry["question"]).strip(),
                            "answer": str(entry["answer"]).strip(),
                        }
                    )
        return faq_items

    async def _persist_validated_revision(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article: Article,
        seo_title: str,
        meta_description: str,
        slug: str,
        canonical_url: str | None,
        robots: RobotsDirective,
        focus_keyword: str,
        secondary_keywords: list[str],
        internal_links: list[InternalLinkItem],
        external_links: list[ExternalLinkItem],
        faq_items: list[dict[str, str]] | None = None,
        ai_provider_name: str | None = None,
        ai_model_key: str | None = None,
        ai_correlation_id: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        measured_cost_usd: float | None = None,
        estimated_cost_usd: float | None = None,
        cost_basis: str = "unknown",
    ) -> ArticleSeoEnrichment:
        site = await self._sites.get_site(db, tenant_id=tenant_id, site_id=article.site_id)
        resolved_slug = normalize_slug(slug, fallback_title=seo_title)
        if not resolved_slug:
            resolved_slug = normalize_slug(article.slug or article.title, fallback_title="article")

        if faq_items is None:
            faq_items = await self._extract_faq_items(
                db, tenant_id=tenant_id, project_id=project_id, brief_id=article.brief_id
            )

        site_url = f"https://{site.domain}" if site.domain else None
        schema_json = build_article_schema_json(
            seo_title=seo_title,
            meta_description=meta_description,
            slug=resolved_slug,
            language=article.language,
            focus_keyword=focus_keyword,
            secondary_keywords=secondary_keywords,
            word_count=article.word_count,
            site_url=site_url,
            site_name=site.name,
            canonical_url=canonical_url,
            faq_items=faq_items,
        )
        report = validate_seo_enrichment(
            seo_title=seo_title,
            meta_description=meta_description,
            slug=resolved_slug,
            focus_keyword=focus_keyword,
            blocks=article.blocks_json,
            internal_links=internal_links,
            external_links=external_links,
            schema_json=schema_json,
        )
        rm_payload = build_rank_math_payload(
            seo_title=seo_title,
            meta_description=meta_description,
            slug=resolved_slug,
            canonical_url=canonical_url,
            robots=robots,
            focus_keyword=focus_keyword,
            secondary_keywords=secondary_keywords,
            seo_score=report.score,
            schema_json=schema_json,
        )
        next_version = await self._seo.get_next_version(
            db, tenant_id=tenant_id, article_id=article.id
        )
        return await self._seo.create_enrichment(
            db,
            tenant_id=tenant_id,
            project_id=project_id,
            site_id=article.site_id,
            article_id=article.id,
            version=next_version,
            seo_title=seo_title.strip(),
            meta_description=meta_description.strip(),
            slug=resolved_slug,
            canonical_url=canonical_url,
            robots_json=robots.model_dump(),
            focus_keyword=focus_keyword.strip(),
            secondary_keywords_json=[kw.strip() for kw in secondary_keywords if kw.strip()],
            internal_links_json=[lnk.model_dump() for lnk in internal_links],
            external_links_json=[lnk.model_dump() for lnk in external_links],
            schema_json=schema_json,
            rank_math_payload_json=rm_payload,
            seo_score=report.score,
            validation_results_json=[c.model_dump() for c in report.checks],
            validation_passed=report.passed,
            ai_provider_name=ai_provider_name,
            ai_model_key=ai_model_key,
            ai_correlation_id=ai_correlation_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            measured_cost_usd=measured_cost_usd,
            estimated_cost_usd=estimated_cost_usd,
            cost_basis=cost_basis,
        )

    async def generate_enrichment(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        actor: str,
        include_ai_links: bool = True,
        custom_focus_keyword: str | None = None,
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> ArticleSeoEnrichment:
        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        article = await self._articles.get_article(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id
        )
        if article.status != "approved":
            raise ValidationConflictError(
                "Only an approved Article revision can be enriched with SEO metadata"
            )

        kw_links = await self._projects.list_project_keywords(
            db, tenant_id=tenant_id, project_ids=[project.id]
        )
        primary_kws = [kw.display_keyword for link, kw in kw_links if link.role == "primary"]
        secondary_kws = [kw.display_keyword for link, kw in kw_links if link.role != "primary"]
        seed_focus = (
            custom_focus_keyword.strip()
            if custom_focus_keyword and custom_focus_keyword.strip()
            else (primary_kws[0] if primary_kws else article.title)
        )

        pages = await self._pages.list_pages(db, tenant_id=tenant_id, site_id=project.site_id)
        det_internal = self._find_deterministic_internal_links(article=article, pages=pages)
        trusted_sources = await self._sources.list_sources(
            db, tenant_id=tenant_id, site_id=project.site_id, active_only=True
        )

        task_key = (
            "persian_article_generation" if article.language == "fa" else "content_generation"
        )
        system_prompt = (
            "You are an expert Persian-first SEO strategist. Return strictly valid JSON matching: "
            '{"seo_title": str, "meta_description": str, "slug": str, '
            '"focus_keyword": str, "secondary_keywords": [str]}. '
            "Keep seo_title 35-62 chars and meta_description 120-158 chars."
        )
        user_prompt = json.dumps(
            {
                "language": article.language,
                "article_title": article.title,
                "article_excerpt": article.excerpt or "",
                "seed_focus_keyword": seed_focus,
                "secondary_keywords": secondary_kws,
                "article_preview": _article_body_text(article)[:2500],
            },
            ensure_ascii=False,
        )

        routed = await self._router.run_text(
            db,
            tenant_id=tenant_id,
            site_id=article.site_id,
            task_key=task_key,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=True,
            adapter_overrides=adapter_overrides,
        )
        payload = _parse_ai_json(routed.result.text, GeneratedSeoMetadataPayload)
        usage_rec = await self._lookup_usage(
            db, tenant_id=tenant_id, correlation_id=routed.correlation_id
        )

        ai_internal: list[InternalLinkItem] = []
        ai_external: list[ExternalLinkItem] = []
        if include_ai_links and pages:
            ai_internal = await self._run_ai_internal_link_suggestions(
                db,
                tenant_id=tenant_id,
                article=article,
                pages=pages,
                existing=det_internal,
                max_suggestions=3,
                adapter_overrides=adapter_overrides,
            )
        if include_ai_links and trusted_sources:
            ai_external = await self._run_ai_external_link_suggestions(
                db,
                tenant_id=tenant_id,
                article=article,
                trusted_domains={s.domain for s in trusted_sources},
                existing=[],
                max_suggestions=3,
                adapter_overrides=adapter_overrides,
            )

        # Lock parent project row after external AI calls to serialize version allocation
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project.id
        )
        article = await self._articles.get_article(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article.id
        )
        await db.refresh(article)
        if article.status != "approved":
            raise ValidationConflictError(
                "Article approval status changed during SEO generation; please retry"
            )

        enrichment = await self._persist_validated_revision(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            article=article,
            seo_title=payload.seo_title,
            meta_description=payload.meta_description,
            slug=payload.slug,
            canonical_url=None,
            robots=RobotsDirective(index=True, follow=True),
            focus_keyword=custom_focus_keyword.strip()
            if custom_focus_keyword and custom_focus_keyword.strip()
            else payload.focus_keyword,
            secondary_keywords=payload.secondary_keywords or secondary_kws,
            internal_links=[*det_internal, *ai_internal],
            external_links=ai_external,
            ai_provider_name=routed.provider_name,
            ai_model_key=routed.model_key,
            ai_correlation_id=routed.correlation_id,
            input_tokens=usage_rec.input_tokens if usage_rec else routed.result.usage.input_tokens,
            output_tokens=(
                usage_rec.output_tokens if usage_rec else routed.result.usage.output_tokens
            ),
            measured_cost_usd=usage_rec.measured_cost_usd if usage_rec else None,
            estimated_cost_usd=usage_rec.estimated_cost_usd if usage_rec else None,
            cost_basis=usage_rec.cost_basis if usage_rec else "unknown",
        )
        await db.flush()

        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.SEO_ENRICHMENT_GENERATED,
            aggregate_type="article_seo_enrichment",
            aggregate_id=enrichment.id,
            payload={
                "project_id": project.id,
                "article_id": article.id,
                "version": enrichment.version,
                "seo_score": enrichment.seo_score,
            },
            actor=actor,
        )
        return enrichment

    async def _run_ai_internal_link_suggestions(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        article: Article,
        pages: list[ContentPage],
        existing: list[InternalLinkItem],
        max_suggestions: int,
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> list[InternalLinkItem]:
        article_slug = normalize_slug(article.slug or article.title)
        candidates = [
            p for p in pages if p.wp_status == "publish" and normalize_slug(p.slug) != article_slug
        ][:20]
        if not candidates:
            return []

        page_by_id = {p.id: p for p in candidates}
        seen_paths = {normalize_url_path(lnk.target_url) for lnk in existing}
        task_key = (
            "persian_article_generation" if article.language == "fa" else "content_generation"
        )
        system_prompt = (
            "Suggest relevant internal links ONLY from the provided candidate pages. "
            'Return JSON: {"suggestions": [{"target_page_id": str, "anchor_text": str}]}.'
        )
        user_prompt = json.dumps(
            {
                "article_title": article.title,
                "article_preview": _article_body_text(article)[:1500],
                "candidates": [
                    {
                        "id": p.id,
                        "title": p.title,
                        "focus_keyword": p.focus_keyword,
                    }
                    for p in candidates
                ],
                "max_suggestions": max_suggestions,
            },
            ensure_ascii=False,
        )
        routed = await self._router.run_text(
            db,
            tenant_id=tenant_id,
            site_id=article.site_id,
            task_key=task_key,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=True,
            adapter_overrides=adapter_overrides,
        )
        parsed = _parse_ai_json(routed.result.text, AiInternalLinksListPayload)

        out: list[InternalLinkItem] = []
        for s in parsed.suggestions:
            page = page_by_id.get(s.target_page_id)
            if page is None:
                continue
            path_key = normalize_url_path(page.url)
            if path_key in seen_paths:
                continue
            seen_paths.add(path_key)
            out.append(
                InternalLinkItem(
                    target_page_id=page.id,
                    target_url=page.url,
                    target_title=page.title,
                    anchor_text=s.anchor_text.strip(),
                    origin="ai_suggested",
                    approval_status="pending",
                    matched_keyword=page.focus_keyword,
                )
            )
            if len(out) >= max_suggestions:
                break
        return out

    async def _run_ai_external_link_suggestions(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        article: Article,
        trusted_domains: set[str],
        existing: list[ExternalLinkItem],
        max_suggestions: int,
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> list[ExternalLinkItem]:
        if not trusted_domains:
            return []

        seen_urls = {lnk.url.strip().rstrip("/").lower() for lnk in existing}
        task_key = (
            "persian_article_generation" if article.language == "fa" else "content_generation"
        )
        system_prompt = (
            "Suggest authoritative external references ONLY on the allowed trusted domains. "
            'Return JSON: {"suggestions": [{"url": str, "anchor_text": str, "title": str}]}.'
        )
        user_prompt = json.dumps(
            {
                "article_title": article.title,
                "article_preview": _article_body_text(article)[:1500],
                "trusted_domains": sorted(trusted_domains),
                "max_suggestions": max_suggestions,
            },
            ensure_ascii=False,
        )
        routed = await self._router.run_text(
            db,
            tenant_id=tenant_id,
            site_id=article.site_id,
            task_key=task_key,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            json_mode=True,
            adapter_overrides=adapter_overrides,
        )
        parsed = _parse_ai_json(routed.result.text, AiExternalLinksListPayload)

        out: list[ExternalLinkItem] = []
        for s in parsed.suggestions:
            raw_url = s.url.strip()
            if not _is_valid_http_url(raw_url):
                continue
            domain = extract_domain(raw_url)
            if not _is_trusted_domain(domain, trusted_domains):
                continue
            norm_url = raw_url.rstrip("/").lower()
            if norm_url in seen_urls:
                continue
            seen_urls.add(norm_url)
            out.append(
                ExternalLinkItem(
                    url=raw_url,
                    domain=domain,
                    anchor_text=s.anchor_text.strip(),
                    title=s.title.strip() if s.title else None,
                    origin="ai_suggested",
                    is_trusted_source=True,
                    approval_status="pending",
                )
            )
            if len(out) >= max_suggestions:
                break
        return out

    async def suggest_internal_links(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        seo_id: str,
        max_suggestions: int,
        actor: str,
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> ArticleSeoEnrichment:
        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        article = await self._articles.get_article(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id
        )
        source = await self._seo.get_enrichment(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article.id, seo_id=seo_id
        )
        pages = await self._pages.list_pages(db, tenant_id=tenant_id, site_id=project.site_id)
        existing_internal = _INTERNAL_LINKS_ADAPTER.validate_python(source.internal_links_json)
        existing_external = _EXTERNAL_LINKS_ADAPTER.validate_python(source.external_links_json)

        new_links = await self._run_ai_internal_link_suggestions(
            db,
            tenant_id=tenant_id,
            article=article,
            pages=pages,
            existing=existing_internal,
            max_suggestions=max_suggestions,
            adapter_overrides=adapter_overrides,
        )
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project.id
        )
        enrichment = await self._persist_validated_revision(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            article=article,
            seo_title=source.seo_title,
            meta_description=source.meta_description,
            slug=source.slug,
            canonical_url=source.canonical_url,
            robots=_ROBOTS_ADAPTER.validate_python(source.robots_json),
            focus_keyword=source.focus_keyword,
            secondary_keywords=list(source.secondary_keywords_json),
            internal_links=[*existing_internal, *new_links],
            external_links=existing_external,
        )
        await db.flush()
        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.SEO_ENRICHMENT_UPDATED,
            aggregate_type="article_seo_enrichment",
            aggregate_id=enrichment.id,
            payload={
                "project_id": project.id,
                "article_id": article.id,
                "added_internal": len(new_links),
            },
            actor=actor,
        )
        return enrichment

    async def suggest_external_links(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        seo_id: str,
        max_suggestions: int,
        actor: str,
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> ArticleSeoEnrichment:
        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        article = await self._articles.get_article(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id
        )
        source = await self._seo.get_enrichment(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article.id, seo_id=seo_id
        )
        trusted_sources = await self._sources.list_sources(
            db, tenant_id=tenant_id, site_id=project.site_id, active_only=True
        )
        existing_internal = _INTERNAL_LINKS_ADAPTER.validate_python(source.internal_links_json)
        existing_external = _EXTERNAL_LINKS_ADAPTER.validate_python(source.external_links_json)

        new_links = await self._run_ai_external_link_suggestions(
            db,
            tenant_id=tenant_id,
            article=article,
            trusted_domains={s.domain for s in trusted_sources},
            existing=existing_external,
            max_suggestions=max_suggestions,
            adapter_overrides=adapter_overrides,
        )
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project.id
        )
        enrichment = await self._persist_validated_revision(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            article=article,
            seo_title=source.seo_title,
            meta_description=source.meta_description,
            slug=source.slug,
            canonical_url=source.canonical_url,
            robots=_ROBOTS_ADAPTER.validate_python(source.robots_json),
            focus_keyword=source.focus_keyword,
            secondary_keywords=list(source.secondary_keywords_json),
            internal_links=existing_internal,
            external_links=[*existing_external, *new_links],
        )
        await db.flush()
        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.SEO_ENRICHMENT_UPDATED,
            aggregate_type="article_seo_enrichment",
            aggregate_id=enrichment.id,
            payload={
                "project_id": project.id,
                "article_id": article.id,
                "added_external": len(new_links),
            },
            actor=actor,
        )
        return enrichment

    async def update_enrichment(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        seo_id: str,
        body: SeoEnrichmentUpdateRequest,
        actor: str,
    ) -> ArticleSeoEnrichment:
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project_id
        )
        article = await self._articles.get_article_for_update(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id
        )
        source = await self._seo.get_enrichment_for_update(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article.id, seo_id=seo_id
        )
        trusted_sources = await self._sources.list_sources(
            db, tenant_id=tenant_id, site_id=project.site_id, active_only=True
        )
        trusted_domains = {s.domain for s in trusted_sources}

        if body.internal_links is not None:
            pages = await self._pages.list_pages(db, tenant_id=tenant_id, site_id=project.site_id)
            page_by_id = {p.id: p for p in pages}
            article_slug = normalize_slug(article.slug or article.title)
            seen_page_ids: set[str] = set()
            internal_links: list[InternalLinkItem] = []
            for lnk in body.internal_links:
                if not lnk.target_page_id or lnk.target_page_id not in page_by_id:
                    raise ValidationConflictError(
                        f"Internal link target_page_id '{lnk.target_page_id}' "
                        "not found in project site inventory"
                    )
                if lnk.target_page_id in seen_page_ids:
                    raise ValidationConflictError(
                        f"Duplicate internal link target_page_id '{lnk.target_page_id}'"
                    )
                page = page_by_id[lnk.target_page_id]
                if normalize_slug(page.slug) == article_slug:
                    raise ValidationConflictError(
                        f"Self-link to article slug '{article_slug}' is not allowed"
                    )
                if extract_domain(lnk.target_url) != extract_domain(page.url) or normalize_url_path(
                    lnk.target_url
                ) != normalize_url_path(page.url):
                    raise ValidationConflictError(
                        f"Internal link URL '{lnk.target_url}' does not match "
                        f"ContentPage '{page.id}' URL '{page.url}'"
                    )
                seen_page_ids.add(page.id)
                approval_status = "approved" if lnk.origin == "manual" else lnk.approval_status
                internal_links.append(
                    InternalLinkItem(
                        target_page_id=page.id,
                        target_url=page.url,
                        target_title=page.title,
                        anchor_text=lnk.anchor_text.strip(),
                        origin=lnk.origin,
                        approval_status=approval_status,
                        matched_keyword=lnk.matched_keyword or page.focus_keyword,
                    )
                )
        else:
            internal_links = _INTERNAL_LINKS_ADAPTER.validate_python(source.internal_links_json)
        raw_external = (
            body.external_links
            if body.external_links is not None
            else _EXTERNAL_LINKS_ADAPTER.validate_python(source.external_links_json)
        )
        external_links: list[ExternalLinkItem] = []
        for ext in raw_external:
            if not _is_valid_http_url(ext.url):
                raise ValidationConflictError(f"Invalid external link URL '{ext.url}'")
            dom = extract_domain(ext.url)
            external_links.append(
                ExternalLinkItem(
                    url=ext.url.strip(),
                    domain=dom,
                    anchor_text=ext.anchor_text.strip(),
                    title=ext.title,
                    origin=ext.origin,
                    is_trusted_source=_is_trusted_domain(dom, trusted_domains),
                    approval_status=ext.approval_status,
                )
            )

        enrichment = await self._persist_validated_revision(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            article=article,
            seo_title=body.seo_title,
            meta_description=body.meta_description,
            slug=body.slug,
            canonical_url=body.canonical_url,
            robots=body.robots,
            focus_keyword=body.focus_keyword,
            secondary_keywords=body.secondary_keywords,
            internal_links=internal_links,
            external_links=external_links,
            faq_items=body.faq_items,
            ai_provider_name=source.ai_provider_name,
            ai_model_key=source.ai_model_key,
        )
        await db.flush()
        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.SEO_ENRICHMENT_UPDATED,
            aggregate_type="article_seo_enrichment",
            aggregate_id=enrichment.id,
            payload={
                "project_id": project.id,
                "article_id": article.id,
                "version": enrichment.version,
            },
            actor=actor,
        )
        return enrichment

    async def decide_links(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        seo_id: str,
        decisions: list[LinkDecisionItem],
        actor: str,
    ) -> ArticleSeoEnrichment:
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project_id
        )
        article = await self._articles.get_article_for_update(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id
        )
        source = await self._seo.get_enrichment_for_update(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article.id, seo_id=seo_id
        )
        internal_links = _INTERNAL_LINKS_ADAPTER.validate_python(source.internal_links_json)
        external_links = _EXTERNAL_LINKS_ADAPTER.validate_python(source.external_links_json)

        int_map = {d.target_url.strip(): d.decision for d in decisions if d.link_type == "internal"}
        ext_map = {d.target_url.strip(): d.decision for d in decisions if d.link_type == "external"}
        updated_internal = [
            lnk.model_copy(update={"approval_status": int_map[lnk.target_url]})
            if lnk.target_url in int_map
            else lnk
            for lnk in internal_links
        ]
        updated_external = [
            lnk.model_copy(update={"approval_status": ext_map[lnk.url]})
            if lnk.url in ext_map
            else lnk
            for lnk in external_links
        ]

        enrichment = await self._persist_validated_revision(
            db,
            tenant_id=tenant_id,
            project_id=project.id,
            article=article,
            seo_title=source.seo_title,
            meta_description=source.meta_description,
            slug=source.slug,
            canonical_url=source.canonical_url,
            robots=_ROBOTS_ADAPTER.validate_python(source.robots_json),
            focus_keyword=source.focus_keyword,
            secondary_keywords=list(source.secondary_keywords_json),
            internal_links=updated_internal,
            external_links=updated_external,
            ai_provider_name=source.ai_provider_name,
            ai_model_key=source.ai_model_key,
        )
        await db.flush()
        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.SEO_ENRICHMENT_UPDATED,
            aggregate_type="article_seo_enrichment",
            aggregate_id=enrichment.id,
            payload={
                "project_id": project.id,
                "article_id": article.id,
                "version": enrichment.version,
            },
            actor=actor,
        )
        return enrichment

    async def validate_enrichment_record(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        seo_id: str,
    ) -> SeoValidationReport:
        await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        article = await self._articles.get_article(
            db, tenant_id=tenant_id, project_id=project_id, article_id=article_id
        )
        item = await self._seo.get_enrichment(
            db, tenant_id=tenant_id, project_id=project_id, article_id=article_id, seo_id=seo_id
        )
        return validate_seo_enrichment(
            seo_title=item.seo_title,
            meta_description=item.meta_description,
            slug=item.slug,
            focus_keyword=item.focus_keyword,
            blocks=article.blocks_json,
            internal_links=_INTERNAL_LINKS_ADAPTER.validate_python(item.internal_links_json),
            external_links=_EXTERNAL_LINKS_ADAPTER.validate_python(item.external_links_json),
            schema_json=item.schema_json,
        )

    async def submit_for_approval(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        seo_id: str,
        actor: str,
    ) -> ArticleSeoEnrichment:
        project = await self._projects.get_project(db, tenant_id=tenant_id, project_id=project_id)
        item = await self._seo.get_enrichment(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id, seo_id=seo_id
        )
        if item.status not in ("draft", "rejected"):
            raise ValidationConflictError(
                f"Cannot submit SEO enrichment from '{item.status}'; must be draft or rejected"
            )
        if not item.validation_passed:
            raise ValidationConflictError(
                "SEO enrichment has failing validation checks (or pending link approvals) "
                "and cannot be submitted for approval"
            )
        item.status = "pending_approval"
        item.ready_for_handoff = False
        item.submitted_by = actor
        item.submitted_at = utcnow()
        await db.flush()

        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=DomainEventType.SEO_ENRICHMENT_SUBMITTED,
            aggregate_type="article_seo_enrichment",
            aggregate_id=item.id,
            payload={"project_id": project.id, "article_id": article_id, "version": item.version},
            actor=actor,
        )
        return item

    async def decide_enrichment(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        article_id: str,
        seo_id: str,
        decision: Literal["approved", "rejected"],
        note: str | None,
        actor: str,
    ) -> ArticleSeoEnrichment:
        project = await self._projects.get_project_for_update(
            db, tenant_id=tenant_id, project_id=project_id
        )
        article = await self._articles.get_article_for_update(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article_id
        )
        item = await self._seo.get_enrichment_for_update(
            db, tenant_id=tenant_id, project_id=project.id, article_id=article.id, seo_id=seo_id
        )
        if item.status != "pending_approval":
            raise ValidationConflictError(
                "SEO enrichment must be in 'pending_approval' before decision "
                f"(current: '{item.status}')"
            )

        if decision == "approved":
            if not item.validation_passed:
                raise ValidationConflictError(
                    "SEO enrichment must pass all validation checks before approval"
                )
            if article.status != "approved":
                raise ValidationConflictError(
                    "Parent Article must be approved before SEO enrichment can be marked ready"
                )
            existing_all = await self._seo.list_enrichments(
                db, tenant_id=tenant_id, project_id=project.id, article_id=article.id
            )
            for other in existing_all:
                if other.id != item.id and other.ready_for_handoff:
                    other.ready_for_handoff = False
            await db.flush()
            item.status = "approved"
            item.ready_for_handoff = True
            if project.approved_article_id == article.id:
                project.approved_seo_enrichment_id = item.id
            ev_type = DomainEventType.SEO_ENRICHMENT_APPROVED
        else:
            item.status = "rejected"
            item.ready_for_handoff = False
            ev_type = DomainEventType.SEO_ENRICHMENT_REJECTED

        item.reviewed_by = actor
        item.reviewed_at = utcnow()
        item.decision_note = note
        await db.flush()

        await event_bus.publish(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            event_type=ev_type,
            aggregate_type="article_seo_enrichment",
            aggregate_id=item.id,
            payload={
                "project_id": project.id,
                "article_id": article.id,
                "version": item.version,
                "ready_for_handoff": item.ready_for_handoff,
            },
            actor=actor,
        )
        return item
