"""Deterministic CP04-PR2 WordPress preflight validation service."""

from __future__ import annotations

from urllib.parse import urlsplit

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.config import get_settings
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.media import MediaRepository, extract_media_asset_usages
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.seo import SeoEnrichmentRepository, TrustedSourceRepository, extract_domain
from icpe.repositories.sites import SiteRepository
from icpe.repositories.wp_capabilities import WordPressCapabilityRepository
from icpe.repositories.wp_media import WordPressMediaRepository
from icpe.schemas.seo import ExternalLinkItem, InternalLinkItem
from icpe.schemas.wordpress import WordPressPreflightIssue, WordPressPreflightReport
from icpe.security.network import SSRFError, validate_outbound_url
from icpe.services.gutenberg import ResolvedMediaAsset, serialize_raw_gutenberg_blocks

_INTERNAL_LINKS_ADAPTER: TypeAdapter[list[InternalLinkItem]] = TypeAdapter(list[InternalLinkItem])
_EXTERNAL_LINKS_ADAPTER: TypeAdapter[list[ExternalLinkItem]] = TypeAdapter(list[ExternalLinkItem])
_APPROVED_LINK_STATUSES: frozenset[str] = frozenset({"approved", "auto_approved"})


class WpPreflightService:
    """Validates approved article, SEO enrichment, Gutenberg HTML, images, and links."""

    def __init__(
        self,
        *,
        project_repo: ContentProjectRepository,
        article_repo: ArticleRepository,
        seo_repo: SeoEnrichmentRepository,
        trusted_source_repo: TrustedSourceRepository,
        site_repo: SiteRepository,
        capability_repo: WordPressCapabilityRepository,
        media_repo: MediaRepository | None = None,
        wp_media_repo: WordPressMediaRepository | None = None,
    ) -> None:
        self._project_repo = project_repo
        self._article_repo = article_repo
        self._seo_repo = seo_repo
        self._trusted_source_repo = trusted_source_repo
        self._site_repo = site_repo
        self._capability_repo = capability_repo
        self._media_repo = media_repo or MediaRepository()
        self._wp_media_repo = wp_media_repo or WordPressMediaRepository()

    async def run_preflight(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
    ) -> WordPressPreflightReport:
        settings = get_settings()
        project = await self._project_repo.get_project(
            db, tenant_id=tenant_id, project_id=project_id
        )
        site = await self._site_repo.get_site(db, tenant_id, project.site_id)
        integration = await self._site_repo.get_integration(
            db, tenant_id=tenant_id, site_id=site.id, provider="wordpress"
        )
        capability = await self._capability_repo.get_by_site(
            db, tenant_id=tenant_id, site_id=site.id
        )

        blocking_errors: list[WordPressPreflightIssue] = []
        warnings: list[WordPressPreflightIssue] = []

        # 1. WordPress connection & capability checks
        if integration is None or integration.status != "connected":
            blocking_errors.append(
                WordPressPreflightIssue(
                    code="wordpress_not_connected",
                    message="WordPress integration is not connected for this site.",
                    field="site_integrations",
                )
            )

        if capability is None:
            warnings.append(
                WordPressPreflightIssue(
                    code="capabilities_not_discovered",
                    message="WordPress site capabilities have not been discovered yet.",
                    field="wordpress_site_capabilities",
                )
            )
        else:
            if not capability.rest_api_available:
                blocking_errors.append(
                    WordPressPreflightIssue(
                        code="rest_api_unavailable",
                        message="WordPress REST API is reported unavailable on the target site.",
                        field="wordpress_site_capabilities.rest_api_available",
                    )
                )
            if not capability.gutenberg_supported:
                warnings.append(
                    WordPressPreflightIssue(
                        code="gutenberg_unverified",
                        message=(
                            "Gutenberg block editor support was not confirmed during discovery."
                        ),
                        field="wordpress_site_capabilities.gutenberg_supported",
                    )
                )
            if (
                capability.rankmath_advertised_mode == "none"
                or not capability.rankmath_write_verified
            ):
                warnings.append(
                    WordPressPreflightIssue(
                        code="rankmath_write_unverified",
                        message=(
                            "Rank Math write support is unverified; draft delivery may require "
                            "manual SEO sync if REST meta is not writable."
                        ),
                        field="wordpress_site_capabilities.rankmath_write_verified",
                    )
                )

        # 2. Approved article & stale version check
        article = None
        if not project.approved_article_id:
            blocking_errors.append(
                WordPressPreflightIssue(
                    code="missing_approved_article",
                    message="Project does not have an approved article for handoff.",
                    field="approved_article_id",
                )
            )
        else:
            article = await self._article_repo.get_article(
                db,
                tenant_id=tenant_id,
                project_id=project_id,
                article_id=project.approved_article_id,
            )
            if article.status != "approved" or not article.ready_for_handoff:
                blocking_errors.append(
                    WordPressPreflightIssue(
                        code="article_not_approved",
                        message="Linked article is not approved and ready for handoff.",
                        field="approved_article_id",
                    )
                )
            all_articles = await self._article_repo.list_articles(
                db, tenant_id=tenant_id, project_id=project_id
            )
            if any(a.version > article.version for a in all_articles):
                max_ver = max(a.version for a in all_articles)
                blocking_errors.append(
                    WordPressPreflightIssue(
                        code="stale_article_version",
                        message=(
                            f"Approved article v{article.version} is stale; "
                            f"newer revision v{max_ver} exists."
                        ),
                        field="approved_article_id",
                    )
                )

        # 3. Approved SEO enrichment & stale version check
        seo = None
        if not project.approved_seo_enrichment_id:
            blocking_errors.append(
                WordPressPreflightIssue(
                    code="missing_approved_seo",
                    message="Project does not have an approved SEO enrichment for handoff.",
                    field="approved_seo_enrichment_id",
                )
            )
        elif article is not None:
            seo = await self._seo_repo.get_enrichment(
                db,
                tenant_id=tenant_id,
                project_id=project_id,
                article_id=article.id,
                seo_id=project.approved_seo_enrichment_id,
            )
            if seo.status != "approved" or not seo.ready_for_handoff or not seo.validation_passed:
                blocking_errors.append(
                    WordPressPreflightIssue(
                        code="seo_not_approved",
                        message="Linked SEO enrichment is not approved and validated.",
                        field="approved_seo_enrichment_id",
                    )
                )
            if seo.article_id != article.id:
                blocking_errors.append(
                    WordPressPreflightIssue(
                        code="seo_article_mismatch",
                        message="Approved SEO enrichment does not match the approved article.",
                        field="approved_seo_enrichment_id",
                    )
                )
            all_seos = await self._seo_repo.list_enrichments(
                db, tenant_id=tenant_id, project_id=project_id, article_id=article.id
            )
            if any(s.version > seo.version for s in all_seos):
                max_seo_ver = max(s.version for s in all_seos)
                blocking_errors.append(
                    WordPressPreflightIssue(
                        code="stale_seo_version",
                        message=(
                            f"Approved SEO enrichment v{seo.version} is stale; "
                            f"newer revision v{max_seo_ver} exists."
                        ),
                        field="approved_seo_enrichment_id",
                    )
                )

        # 4. Gutenberg serialization, image URL, XSS & HTML tag-balance validation
        serialized_preview = ""
        block_count = 0
        word_count = 0
        if article is not None:
            raw_blocks = article.blocks_json if isinstance(article.blocks_json, list) else []
            if not raw_blocks:
                blocking_errors.append(
                    WordPressPreflightIssue(
                        code="empty_article_blocks",
                        message="Approved article contains no Gutenberg blocks.",
                        field="blocks_json",
                    )
                )
            else:
                media_refs = extract_media_asset_usages(raw_blocks)
                resolved_media: dict[str, ResolvedMediaAsset] = {}
                if media_refs:
                    distinct_ids = sorted({mid for _, mid in media_refs})
                    assets_by_id = await self._media_repo.get_assets_by_ids(
                        db, tenant_id=tenant_id, asset_ids=distinct_ids
                    )
                    mappings_by_id = await self._wp_media_repo.list_mappings_for_assets_on_site(
                        db, tenant_id=tenant_id, site_id=site.id, media_asset_ids=distinct_ids
                    )
                    for block_idx, asset_id in media_refs:
                        field = f"blocks_json[{block_idx}]"
                        asset = assets_by_id.get(asset_id)
                        if asset is None or asset.deleted_at is not None:
                            blocking_errors.append(
                                WordPressPreflightIssue(
                                    code="media_asset_not_found",
                                    message=(
                                        f"Media asset '{asset_id}' was not found or was deleted."
                                    ),
                                    field=field,
                                )
                            )
                            continue
                        if asset.status != "ready":
                            blocking_errors.append(
                                WordPressPreflightIssue(
                                    code="media_asset_not_ready",
                                    message=(
                                        f"Media asset '{asset_id}' has status '{asset.status}' "
                                        "(must be 'ready')."
                                    ),
                                    field=field,
                                )
                            )
                            continue
                        mapping = mappings_by_id.get(asset_id)
                        if (
                            mapping is None
                            or mapping.sync_status != "synced"
                            or not mapping.wp_media_id
                            or not mapping.wp_source_url
                        ):
                            if capability is not None and not capability.media_upload_supported:
                                blocking_errors.append(
                                    WordPressPreflightIssue(
                                        code="wp_media_upload_unsupported",
                                        message=(
                                            "Target WordPress site does not support "
                                            "/wp/v2/media uploads."
                                        ),
                                        field=field,
                                    )
                                )
                            elif (
                                mapping is not None and mapping.sync_status == "requires_attention"
                            ):
                                blocking_errors.append(
                                    WordPressPreflightIssue(
                                        code="wp_media_requires_attention",
                                        message=(
                                            f"Media asset '{asset_id}' WordPress upload requires "
                                            "manual resolution before publishing."
                                        ),
                                        field=field,
                                    )
                                )
                            else:
                                blocking_errors.append(
                                    WordPressPreflightIssue(
                                        code="media_not_synced_to_wordpress",
                                        message=(
                                            f"Media asset '{asset_id}' has not been synced to "
                                            f"WordPress site '{site.id}' yet."
                                        ),
                                        field=field,
                                    )
                                )
                            continue
                        resolved_media[asset_id] = ResolvedMediaAsset(
                            media_asset_id=asset_id,
                            wp_media_id=mapping.wp_media_id,
                            wp_source_url=mapping.wp_source_url,
                            default_alt=asset.alt_text,
                            default_caption=asset.caption,
                        )

                ser_result = serialize_raw_gutenberg_blocks(
                    raw_blocks,
                    site_domain=site.domain,
                    icpe_env=settings.icpe_env,
                    resolved_media=resolved_media or None,
                )
                serialized_preview = ser_result.serialized_html
                block_count = ser_result.block_count
                word_count = ser_result.word_count

                for err in ser_result.errors:
                    field = (
                        f"blocks_json[{err.block_index}]"
                        if err.block_index is not None
                        else "serialized_html"
                    )
                    blocking_errors.append(
                        WordPressPreflightIssue(code=err.code, message=err.message, field=field)
                    )
                for warn in ser_result.warnings:
                    field = (
                        f"blocks_json[{warn.block_index}]"
                        if warn.block_index is not None
                        else "serialized_html"
                    )
                    warnings.append(
                        WordPressPreflightIssue(code=warn.code, message=warn.message, field=field)
                    )

        # 5. Internal & External link approval and domain validation
        if seo is not None:
            site_host = site.domain.strip().lower().removeprefix("www.")
            try:
                internal_links = _INTERNAL_LINKS_ADAPTER.validate_python(
                    seo.internal_links_json or []
                )
            except ValidationError:
                blocking_errors.append(
                    WordPressPreflightIssue(
                        code="invalid_internal_links_payload",
                        message="SEO enrichment internal_links_json is malformed.",
                        field="internal_links_json",
                    )
                )
                internal_links = []

            for idx, link in enumerate(internal_links):
                if link.approval_status not in _APPROVED_LINK_STATUSES:
                    blocking_errors.append(
                        WordPressPreflightIssue(
                            code="unapproved_internal_link",
                            message=(
                                f"Internal link '{link.target_url}' has unapproved status "
                                f"'{link.approval_status}'."
                            ),
                            field=f"internal_links_json[{idx}]",
                        )
                    )
                raw_target = link.target_url.strip()
                if not raw_target or raw_target.startswith("\\"):
                    blocking_errors.append(
                        WordPressPreflightIssue(
                            code="unsafe_internal_link",
                            message=f"Internal link '{link.target_url}' is not a valid safe URL.",
                            field=f"internal_links_json[{idx}]",
                        )
                    )
                    continue

                parsed_internal = urlsplit(raw_target)
                scheme_lower = parsed_internal.scheme.lower()
                if scheme_lower:
                    if scheme_lower not in ("http", "https"):
                        blocking_errors.append(
                            WordPressPreflightIssue(
                                code="unsafe_internal_link",
                                message=(
                                    f"Internal link '{link.target_url}' uses forbidden scheme "
                                    f"'{scheme_lower}'."
                                ),
                                field=f"internal_links_json[{idx}]",
                            )
                        )
                        continue
                    if (
                        not parsed_internal.hostname
                        or parsed_internal.username is not None
                        or parsed_internal.password is not None
                    ):
                        blocking_errors.append(
                            WordPressPreflightIssue(
                                code="unsafe_internal_link",
                                message=(
                                    f"Internal link '{link.target_url}' has invalid host or "
                                    "embedded credentials."
                                ),
                                field=f"internal_links_json[{idx}]",
                            )
                        )
                        continue
                    link_host = parsed_internal.hostname.strip().lower().removeprefix("www.")
                    if link_host != site_host:
                        blocking_errors.append(
                            WordPressPreflightIssue(
                                code="invalid_internal_link_domain",
                                message=(
                                    f"Internal link '{link.target_url}' does not belong to "
                                    f"site domain '{site.domain}'."
                                ),
                                field=f"internal_links_json[{idx}]",
                            )
                        )
                elif parsed_internal.netloc or raw_target.startswith("//"):
                    blocking_errors.append(
                        WordPressPreflightIssue(
                            code="unsafe_internal_link",
                            message=(
                                f"Protocol-relative internal link '{link.target_url}' is forbidden."
                            ),
                            field=f"internal_links_json[{idx}]",
                        )
                    )
                elif not raw_target.startswith("/"):
                    blocking_errors.append(
                        WordPressPreflightIssue(
                            code="unsafe_internal_link",
                            message=(
                                f"Internal link '{link.target_url}' must be an absolute "
                                "HTTP(S) site URL or a root-relative '/' path."
                            ),
                            field=f"internal_links_json[{idx}]",
                        )
                    )

            try:
                external_links = _EXTERNAL_LINKS_ADAPTER.validate_python(
                    seo.external_links_json or []
                )
            except ValidationError:
                blocking_errors.append(
                    WordPressPreflightIssue(
                        code="invalid_external_links_payload",
                        message="SEO enrichment external_links_json is malformed.",
                        field="external_links_json",
                    )
                )
                external_links = []

            trusted_sources = await self._trusted_source_repo.list_sources(
                db, tenant_id=tenant_id, site_id=site.id, active_only=True
            )
            trusted_domains = {extract_domain(s.domain) for s in trusted_sources}

            for idx, ext in enumerate(external_links):
                if ext.approval_status not in _APPROVED_LINK_STATUSES:
                    blocking_errors.append(
                        WordPressPreflightIssue(
                            code="unapproved_external_link",
                            message=(
                                f"External link '{ext.url}' has unapproved status "
                                f"'{ext.approval_status}'."
                            ),
                            field=f"external_links_json[{idx}]",
                        )
                    )
                try:
                    validate_outbound_url(ext.url, icpe_env=settings.icpe_env)
                except SSRFError as exc:
                    blocking_errors.append(
                        WordPressPreflightIssue(
                            code="unsafe_external_link",
                            message=f"External link '{ext.url}' failed URL safety check: {exc}",
                            field=f"external_links_json[{idx}]",
                        )
                    )
                    continue

                ext_domain = extract_domain(ext.url)
                if ext_domain not in trusted_domains:
                    blocking_errors.append(
                        WordPressPreflightIssue(
                            code="untrusted_external_domain",
                            message=(
                                f"External link domain '{ext_domain}' is not in active "
                                "trusted external sources."
                            ),
                            field=f"external_links_json[{idx}]",
                        )
                    )

        return WordPressPreflightReport(
            ok=len(blocking_errors) == 0,
            project_id=project.id,
            site_id=site.id,
            tenant_id=tenant_id,
            article_id=article.id if article is not None else None,
            article_version=article.version if article is not None else None,
            seo_enrichment_id=seo.id if seo is not None else None,
            seo_version=seo.version if seo is not None else None,
            language=(article.language if article is not None else project.language),
            block_count=block_count,
            word_count=word_count,
            serialized_html_preview=serialized_preview,
            blocking_errors=blocking_errors,
            warnings=warnings,
        )
