"""Independent async worker for idempotent, draft-only WordPress delivery."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from icpe.config import get_settings
from icpe.db.session import get_session_factory, open_tenant_session
from icpe.integrations.rankmath import RankMathAdapter, build_approved_rankmath_meta
from icpe.integrations.wordpress_draft_adapter import WordPressDraftAdapter
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.media import MediaRepository, extract_media_asset_usages
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.seo import SeoEnrichmentRepository
from icpe.repositories.sites import SiteRepository
from icpe.repositories.wp_capabilities import WordPressCapabilityRepository
from icpe.repositories.wp_media import WordPressMediaRepository
from icpe.repositories.wp_sync import WordPressSyncRepository
from icpe.security.network import SSRFError
from icpe.security.secrets import CredentialVault, build_credential_vault
from icpe.services.gutenberg import (
    ResolvedMediaAsset,
    normalize_gutenberg_content,
    serialize_raw_gutenberg_blocks,
)
from icpe.services.wp_wakeup import WordPressWakeupBus

logger = logging.getLogger(__name__)


class WordPressSyncWorker:
    """Async PostgreSQL-backed worker with leasing, heartbeat, fencing, and crash recovery."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        worker_id: str | None = None,
        lease_seconds: int = 120,
        heartbeat_seconds: float = 30.0,
        poll_interval_seconds: float = 15.0,
        reconcile_interval_seconds: float = 60.0,
        wakeup_bus: WordPressWakeupBus | None = None,
        adapter_factory: Callable[..., WordPressDraftAdapter] | None = None,
        rankmath_adapter_factory: Callable[..., RankMathAdapter] | None = None,
        credential_vault: CredentialVault | None = None,
    ) -> None:
        self._session_factory = session_factory or get_session_factory()
        self.worker_id = worker_id or f"wp-worker-{uuid.uuid4().hex[:12]}"
        self.lease_seconds = lease_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.reconcile_interval_seconds = reconcile_interval_seconds
        self._wakeup_bus = wakeup_bus or WordPressWakeupBus()
        self._adapter_factory = adapter_factory or self._default_adapter_factory
        self._rankmath_adapter_factory = (
            rankmath_adapter_factory or self._default_rankmath_adapter_factory
        )
        self._sync_repo = WordPressSyncRepository()
        self._project_repo = ContentProjectRepository()
        self._article_repo = ArticleRepository()
        self._seo_repo = SeoEnrichmentRepository()
        settings = get_settings()
        vault = credential_vault or build_credential_vault(
            key=settings.icpe_credential_encryption_key,
            icpe_env=settings.icpe_env,
        )
        self._site_repo = SiteRepository(vault)
        self._cap_repo = WordPressCapabilityRepository()
        self._media_repo = MediaRepository()
        self._wp_media_repo = WordPressMediaRepository()
        self._stopping = False
        self._in_flight: set[asyncio.Task[bool]] = set()

    @staticmethod
    def _default_adapter_factory(
        *,
        base_url: str,
        username: str,
        app_password: str,
        verify_ssl: bool,
    ) -> WordPressDraftAdapter:
        return WordPressDraftAdapter(
            base_url=base_url,
            username=username,
            app_password=app_password,
            verify_ssl=verify_ssl,
        )

    @staticmethod
    def _default_rankmath_adapter_factory(
        *,
        base_url: str,
        username: str,
        app_password: str,
        verify_ssl: bool,
    ) -> RankMathAdapter:
        return RankMathAdapter(
            base_url=base_url,
            username=username,
            app_password=app_password,
            verify_ssl=verify_ssl,
        )

    async def _heartbeat_loop(
        self,
        *,
        tenant_id: str,
        job_id: str,
        fencing_token: int,
    ) -> None:
        while not self._stopping:
            await asyncio.sleep(self.heartbeat_seconds)
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                renewed = await self._sync_repo.renew_lease(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    worker_id=self.worker_id,
                    fencing_token=fencing_token,
                    lease_seconds=self.lease_seconds,
                )
                await db.commit()
                if not renewed:
                    return

    async def _transition_fenced(
        self,
        *,
        tenant_id: str,
        job_id: str,
        fencing_token: int,
        new_status: str,
        dispatch_status: str,
        step: str,
        wp_post_id: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        next_retry_at: datetime | None = None,
        completed_at: datetime | None = None,
        details_json: dict[str, object] | None = None,
    ) -> bool:
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            ok = await self._sync_repo.transition_job(
                db,
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status=new_status,
                dispatch_status=dispatch_status,
                wp_post_id=wp_post_id,
                error_code=error_code,
                error_message=error_message,
                next_retry_at=next_retry_at,
                completed_at=completed_at,
                step=step,
                details_json=details_json,
            )
            await db.commit()
            return ok

    async def process_job(self, *, tenant_id: str, job_id: str) -> bool:
        """Claim and execute a single `(tenant_id, job_id)` under `FORCE RLS` + fencing."""
        if self._stopping:
            return False

        # 1. Claim inside tenant-scoped RLS transaction and commit immediately (lock-free HTTP).
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            job = await self._sync_repo.claim_job_for_tenant(
                db,
                tenant_id=tenant_id,
                job_id=job_id,
                worker_id=self.worker_id,
                lease_seconds=self.lease_seconds,
            )
            if job is None:
                await db.rollback()
                return False
            fencing_token = int(job.fencing_token)
            job_type = job.job_type
            project_id = job.project_id
            site_id = job.site_id
            article_id = job.article_id
            article_version = int(job.article_version)
            seo_enrichment_id = job.seo_enrichment_id
            seo_version = int(job.seo_version)
            idempotency_key = job.idempotency_key
            existing_job_wp_post_id = job.wp_post_id
            attempt_count = int(job.attempt_count)
            max_attempts = int(job.max_attempts)
            await db.commit()

        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
            )
        )
        try:
            # 2. Load domain records and revalidate approved state before external HTTP.
            settings = get_settings()
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                project = await self._project_repo.get_project(
                    db, tenant_id=tenant_id, project_id=project_id
                )
                site = await self._site_repo.get_site(db, tenant_id, site_id)
                integration = await self._site_repo.get_integration(
                    db, tenant_id=tenant_id, site_id=site_id, provider="wordpress"
                )
                capability = await self._cap_repo.get_by_site(
                    db, tenant_id=tenant_id, site_id=site_id
                )
                article = await self._article_repo.get_article(
                    db, tenant_id=tenant_id, project_id=project_id, article_id=article_id
                )
                seo = await self._seo_repo.get_enrichment(
                    db,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    article_id=article_id,
                    seo_id=seo_enrichment_id,
                )
                mapping = await self._sync_repo.get_mapping_by_project(
                    db, tenant_id=tenant_id, project_id=project_id
                )

                if (
                    project.approved_article_id != article_id
                    or project.approved_seo_enrichment_id != seo_enrichment_id
                    or article.status != "approved"
                    or not article.ready_for_handoff
                    or article.version != article_version
                    or seo.status != "approved"
                    or not seo.ready_for_handoff
                    or seo.version != seo_version
                ):
                    await self._transition_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="preflight_failed",
                        dispatch_status="done",
                        step="revalidation_failed",
                        error_code="stale_or_unapproved_version",
                        error_message=(
                            "Approved article or SEO enrichment changed or is no longer approved."
                        ),
                        completed_at=datetime.now(UTC),
                    )
                    return True

                if integration is None or integration.status != "connected":
                    await self._transition_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="failed",
                        dispatch_status="done",
                        step="integration_unavailable",
                        error_code="wordpress_not_connected",
                        error_message="WordPress integration is not connected.",
                        completed_at=datetime.now(UTC),
                    )
                    return True

                raw_blocks = article.blocks_json if isinstance(article.blocks_json, list) else []
                media_refs = extract_media_asset_usages(raw_blocks)
                resolved_media: dict[str, ResolvedMediaAsset] = {}
                if media_refs:
                    distinct_ids = sorted({mid for _, mid in media_refs})
                    assets_by_id = await self._media_repo.get_assets_by_ids(
                        db, tenant_id=tenant_id, asset_ids=distinct_ids
                    )
                    mappings_by_id = await self._wp_media_repo.list_mappings_for_assets_on_site(
                        db, tenant_id=tenant_id, site_id=site_id, media_asset_ids=distinct_ids
                    )
                    for _, asset_id in media_refs:
                        asset = assets_by_id.get(asset_id)
                        if asset is None or asset.deleted_at is not None or asset.status != "ready":
                            await self._transition_fenced(
                                tenant_id=tenant_id,
                                job_id=job_id,
                                fencing_token=fencing_token,
                                new_status="preflight_failed",
                                dispatch_status="done",
                                step="media_resolution_failed",
                                error_code="media_asset_not_ready",
                                error_message=(
                                    f"Referenced media asset '{asset_id}' is missing, deleted, "
                                    "or not ready."
                                ),
                                completed_at=datetime.now(UTC),
                            )
                            return True
                        media_mapping = mappings_by_id.get(asset_id)
                        if (
                            media_mapping is None
                            or media_mapping.sync_status != "synced"
                            or not media_mapping.wp_media_id
                            or not media_mapping.wp_source_url
                        ):
                            err_code = (
                                "wp_media_requires_attention"
                                if media_mapping is not None
                                and media_mapping.sync_status == "requires_attention"
                                else "media_not_synced_to_wordpress"
                            )
                            await self._transition_fenced(
                                tenant_id=tenant_id,
                                job_id=job_id,
                                fencing_token=fencing_token,
                                new_status="preflight_failed",
                                dispatch_status="done",
                                step="media_resolution_failed",
                                error_code=err_code,
                                error_message=(
                                    f"Referenced media asset '{asset_id}' is not synced to "
                                    f"WordPress site '{site_id}'."
                                ),
                                completed_at=datetime.now(UTC),
                            )
                            return True
                        resolved_media[asset_id] = ResolvedMediaAsset(
                            media_asset_id=asset_id,
                            wp_media_id=media_mapping.wp_media_id,
                            wp_source_url=media_mapping.wp_source_url,
                            default_alt=asset.alt_text,
                            default_caption=asset.caption,
                        )

                ser = serialize_raw_gutenberg_blocks(
                    raw_blocks,
                    site_domain=site.domain,
                    icpe_env=settings.icpe_env,
                    resolved_media=resolved_media or None,
                    require_resolved_media=True,
                )
                if ser.errors:
                    await self._transition_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="preflight_failed",
                        dispatch_status="done",
                        step="gutenberg_validation_failed",
                        error_code=ser.errors[0].code,
                        error_message=ser.errors[0].message,
                        completed_at=datetime.now(UTC),
                    )
                    return True

                config = integration.config_json or {}
                creds = self._site_repo.decrypt_credentials(integration)
                base_url = str(config.get("base_url") or site.base_url).strip().rstrip("/")
                username = str(creds.get("username") or config.get("username") or "")
                app_password = str(creds.get("app_password") or "")
                verify_ssl = bool(config.get("verify_ssl", True))
                title = article.title
                slug = seo.slug or article.slug or ""
                serialized_html = ser.serialized_html
                correlation_advertised = bool(
                    capability and capability.icpe_correlation_meta_advertised
                )
                correlation_verified = bool(
                    capability and capability.icpe_correlation_meta_verified
                )
                raw_rm_mode = (
                    capability.rankmath_advertised_mode if capability is not None else "none"
                )
                rm_advertised_mode: Literal["rest_meta", "rankmath_api", "none"] = (
                    cast(Literal["rest_meta", "rankmath_api", "none"], raw_rm_mode)
                    if raw_rm_mode in ("rest_meta", "rankmath_api", "none")
                    else "none"
                )
                rm_detected = bool(capability and capability.rankmath_detected)
                # `wordpress_site_capabilities` stores a single `rankmath_advertised_mode` enum
                # (`rest_meta | rankmath_api | none`) without a separate `rankmath_api_advertised`
                # flag; never infer API availability from `rankmath_detected` alone.
                rm_api_available = rm_advertised_mode == "rankmath_api"
                rankmath_meta = build_approved_rankmath_meta(
                    seo_title=seo.seo_title,
                    meta_description=seo.meta_description,
                    focus_keyword=seo.focus_keyword,
                    secondary_keywords=[
                        str(k) for k in (seo.secondary_keywords_json or []) if str(k).strip()
                    ],
                    canonical_url=seo.canonical_url,
                    robots_json=seo.robots_json if isinstance(seo.robots_json, dict) else None,
                )
                mapping_wp_post_id = mapping.wp_post_id if mapping is not None else None
                mapping_post_type = mapping.wp_post_type if mapping is not None else "post"
                mapping_remote_modified = (
                    mapping.remote_modified_gmt if mapping is not None else None
                )

            adapter = self._adapter_factory(
                base_url=base_url,
                username=username,
                app_password=app_password,
                verify_ssl=verify_ssl,
            )
            rm_adapter = self._rankmath_adapter_factory(
                base_url=base_url,
                username=username,
                app_password=app_password,
                verify_ssl=verify_ssl,
            )

            # 3. Execute external WordPress HTTP calls with zero DB locks held.
            synced_wp_post_id: str | None = None
            if job_type == "create_draft":
                synced_wp_post_id = await self._execute_create_draft(
                    adapter=adapter,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    project_id=project_id,
                    article_id=article_id,
                    article_version=article_version,
                    seo_enrichment_id=seo_enrichment_id,
                    seo_version=seo_version,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    idempotency_key=idempotency_key,
                    title=title,
                    content=serialized_html,
                    slug=slug,
                    existing_job_wp_post_id=existing_job_wp_post_id,
                    correlation_advertised=correlation_advertised,
                    correlation_verified=correlation_verified,
                    attempt_count=attempt_count,
                    max_attempts=max_attempts,
                )
            elif job_type == "update_draft":
                synced_wp_post_id = await self._execute_update_draft(
                    adapter=adapter,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    project_id=project_id,
                    article_id=article_id,
                    article_version=article_version,
                    seo_enrichment_id=seo_enrichment_id,
                    seo_version=seo_version,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    title=title,
                    content=serialized_html,
                    slug=slug,
                    wp_post_id=existing_job_wp_post_id or mapping_wp_post_id,
                    wp_post_type=mapping_post_type,
                    expected_remote_modified_gmt=mapping_remote_modified,
                    correlation_advertised=correlation_advertised,
                    correlation_verified=correlation_verified,
                )
            elif job_type == "retry_seo_sync":
                target_post_id = existing_job_wp_post_id or mapping_wp_post_id
                if not target_post_id:
                    await self._transition_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="requires_attention",
                        dispatch_status="done",
                        step="missing_wp_post_id",
                        error_code="missing_wp_post_id",
                        error_message="Cannot run retry_seo_sync without a mapped wp_post_id.",
                    )
                    return True
                synced_wp_post_id = target_post_id
            else:
                await self._transition_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    new_status="failed",
                    dispatch_status="done",
                    step="unsupported_job_type",
                    error_code="unsupported_job_type",
                    error_message=f"Unsupported job_type '{job_type}'.",
                    completed_at=datetime.now(UTC),
                )
                return True

            if synced_wp_post_id is not None:
                await self._execute_rankmath_sync(
                    rm_adapter=rm_adapter,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    project_id=project_id,
                    seo_enrichment_id=seo_enrichment_id,
                    seo_version=seo_version,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    wp_post_id=synced_wp_post_id,
                    rankmath_meta=rankmath_meta,
                    rm_advertised_mode=rm_advertised_mode,
                    rm_detected=rm_detected,
                    rm_api_available=rm_api_available,
                )
            return True
        finally:
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task

    async def _execute_create_draft(
        self,
        *,
        adapter: WordPressDraftAdapter,
        tenant_id: str,
        site_id: str,
        project_id: str,
        article_id: str,
        article_version: int,
        seo_enrichment_id: str,
        seo_version: int,
        job_id: str,
        fencing_token: int,
        idempotency_key: str,
        title: str,
        content: str,
        slug: str,
        existing_job_wp_post_id: str | None,
        correlation_advertised: bool,
        correlation_verified: bool,
        attempt_count: int,
        max_attempts: int,
    ) -> str | None:
        # Crash-recovery path: if wp_post_id was already recorded, verify remote state first.
        if existing_job_wp_post_id:
            try:
                remote = await adapter.get_post_edit_context(
                    wp_post_id=existing_job_wp_post_id, wp_post_type="post"
                )
            except (SSRFError, httpx.HTTPError, ValueError) as exc:
                await self._transition_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    new_status="requires_attention",
                    dispatch_status="done",
                    step="recovery_lookup_failed",
                    error_code="unknown_create_outcome",
                    error_message=(
                        f"Unable to verify existing draft {existing_job_wp_post_id}: {exc}"
                    ),
                )
                return None
            if remote is not None:
                if remote.wp_post_id != existing_job_wp_post_id or remote.remote_status != "draft":
                    await self._transition_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="requires_attention",
                        dispatch_status="done",
                        step="recovery_remote_state_mismatch",
                        error_code="remote_state_mismatch",
                        error_message=(
                            f"Recovered WordPress post {existing_job_wp_post_id} has "
                            f"remote_status='{remote.remote_status}' (expected 'draft')."
                        ),
                    )
                    return None
                return await self._record_draft_success(
                    tenant_id=tenant_id,
                    site_id=site_id,
                    project_id=project_id,
                    article_id=article_id,
                    article_version=article_version,
                    seo_enrichment_id=seo_enrichment_id,
                    seo_version=seo_version,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    wp_post_id=remote.wp_post_id,
                    wp_post_type=remote.wp_post_type,
                    remote_status=remote.remote_status,
                    remote_modified_gmt=remote.remote_modified_gmt,
                    wp_edit_url=remote.wp_edit_url,
                    wp_preview_url=remote.wp_preview_url,
                    verify_correlation_meta=False,
                )

        if correlation_verified:
            try:
                existing_remote = await adapter.find_draft_by_correlation_meta(
                    idempotency_key=idempotency_key, wp_post_type="post"
                )
            except (SSRFError, httpx.HTTPError, ValueError) as exc:
                await self._transition_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    new_status="requires_attention",
                    dispatch_status="done",
                    step="correlation_lookup_failed",
                    error_code="correlation_lookup_failed",
                    error_message=f"Correlation metadata lookup failed: {exc}",
                )
                return None

            if existing_remote is not None:
                if existing_remote.remote_status != "draft":
                    await self._transition_fenced(
                        tenant_id=tenant_id,
                        job_id=job_id,
                        fencing_token=fencing_token,
                        new_status="requires_attention",
                        dispatch_status="done",
                        step="correlation_remote_state_mismatch",
                        wp_post_id=existing_remote.wp_post_id,
                        error_code="remote_state_mismatch",
                        error_message=(
                            f"Recovered WordPress post {existing_remote.wp_post_id} has "
                            f"remote_status='{existing_remote.remote_status}' (expected 'draft')."
                        ),
                    )
                    return None
                return await self._record_draft_success(
                    tenant_id=tenant_id,
                    site_id=site_id,
                    project_id=project_id,
                    article_id=article_id,
                    article_version=article_version,
                    seo_enrichment_id=seo_enrichment_id,
                    seo_version=seo_version,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    wp_post_id=existing_remote.wp_post_id,
                    wp_post_type=existing_remote.wp_post_type,
                    remote_status=existing_remote.remote_status,
                    remote_modified_gmt=existing_remote.remote_modified_gmt,
                    wp_edit_url=existing_remote.wp_edit_url,
                    wp_preview_url=existing_remote.wp_preview_url,
                    verify_correlation_meta=False,
                )

        try:
            result = await adapter.create_draft(
                title=title,
                content=content,
                slug=slug,
                wp_post_type="post",
                idempotency_key=idempotency_key,
                article_version=article_version,
                include_correlation_meta=correlation_advertised,
            )
        except SSRFError as exc:
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="failed",
                dispatch_status="done",
                step="ssrf_blocked",
                error_code="ssrf_blocked",
                error_message=str(exc),
                completed_at=datetime.now(UTC),
            )
            return None
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            if status_code >= 500:
                await self._transition_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    new_status="requires_attention",
                    dispatch_status="done",
                    step="ambiguous_first_write",
                    error_code="unknown_create_outcome",
                    error_message=(
                        f"WordPress returned HTTP {status_code} during draft creation; "
                        "manual verification required to prevent duplicate drafts."
                    ),
                )
                return None
            if status_code in (429,) and attempt_count < max_attempts:
                retry_at = datetime.now(UTC) + timedelta(seconds=min(60, 5 * (2**attempt_count)))
                await self._transition_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    new_status="queued",
                    dispatch_status="queued",
                    step="rate_limited_retry_scheduled",
                    error_code="rate_limited",
                    error_message=f"HTTP {status_code}",
                    next_retry_at=retry_at,
                )
                return None
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="failed",
                dispatch_status="done",
                step="wp_create_rejected",
                error_code=f"http_{status_code}",
                error_message=f"WordPress rejected draft creation with HTTP {status_code}.",
                completed_at=datetime.now(UTC),
            )
            return None
        except (httpx.HTTPError, ValueError) as exc:
            # Ambiguous first-write outcome (timeout / connection reset / malformed response):
            # NEVER blindly retry; require human resolution.
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="ambiguous_first_write",
                error_code="unknown_create_outcome",
                error_message=f"Ambiguous first-write outcome during draft creation: {exc}",
            )
            return None

        # Post-create authenticated `context=edit` read-back verification (Finding 1 & 3).
        try:
            readback = await adapter.get_post_edit_context(
                wp_post_id=result.wp_post_id, wp_post_type="post"
            )
        except (SSRFError, httpx.HTTPError, ValueError) as exc:
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="post_create_readback_failed",
                wp_post_id=result.wp_post_id,
                error_code="create_verification_failed",
                error_message=f"Post-create read-back verification failed: {exc}",
            )
            return None

        if readback is None or readback.wp_post_id != result.wp_post_id:
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="post_create_post_missing",
                wp_post_id=result.wp_post_id,
                error_code="create_verification_failed",
                error_message=(
                    f"Created WordPress post {result.wp_post_id} could not be "
                    "verified on read-back."
                ),
            )
            return None

        if readback.remote_status != "draft":
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="post_create_non_draft_status",
                wp_post_id=readback.wp_post_id,
                error_code="remote_state_mismatch",
                error_message=(
                    f"Created WordPress post {readback.wp_post_id} has remote_status="
                    f"'{readback.remote_status}' (expected 'draft')."
                ),
            )
            return None

        meta_roundtripped = (
            correlation_advertised
            and str(readback.meta.get("_icpe_idempotency_key") or "") == idempotency_key
            and str(readback.meta.get("_icpe_article_version") or "") == str(article_version)
        )

        return await self._record_draft_success(
            tenant_id=tenant_id,
            site_id=site_id,
            project_id=project_id,
            article_id=article_id,
            article_version=article_version,
            seo_enrichment_id=seo_enrichment_id,
            seo_version=seo_version,
            job_id=job_id,
            fencing_token=fencing_token,
            wp_post_id=readback.wp_post_id,
            wp_post_type=readback.wp_post_type,
            remote_status=readback.remote_status,
            remote_modified_gmt=readback.remote_modified_gmt,
            wp_edit_url=readback.wp_edit_url,
            wp_preview_url=readback.wp_preview_url,
            verify_correlation_meta=meta_roundtripped,
        )

    async def _execute_update_draft(
        self,
        *,
        adapter: WordPressDraftAdapter,
        tenant_id: str,
        site_id: str,
        project_id: str,
        article_id: str,
        article_version: int,
        seo_enrichment_id: str,
        seo_version: int,
        job_id: str,
        fencing_token: int,
        title: str,
        content: str,
        slug: str,
        wp_post_id: str | None,
        wp_post_type: str,
        expected_remote_modified_gmt: str | None,
        correlation_advertised: bool,
        correlation_verified: bool = False,
    ) -> str | None:
        if not wp_post_id:
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="missing_wp_post_id",
                error_code="missing_wp_post_id",
                error_message="Cannot update draft without a mapped wp_post_id.",
            )
            return None

        # Pre-update verification: remote post must exist, remain 'draft', and match modified_gmt.
        try:
            pre_state = await adapter.get_post_edit_context(
                wp_post_id=wp_post_id, wp_post_type=wp_post_type
            )
        except (SSRFError, httpx.HTTPError, ValueError) as exc:
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="pre_update_check_failed",
                error_code="unknown_update_outcome",
                error_message=f"Pre-update WordPress check failed: {exc}",
            )
            return None

        if pre_state is None:
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="remote_post_missing",
                error_code="remote_state_mismatch",
                error_message=f"WordPress post {wp_post_id} was not found (404).",
            )
            return None

        if pre_state.remote_status != "draft":
            async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
                mapping = await self._sync_repo.get_mapping_by_project(
                    db, tenant_id=tenant_id, project_id=project_id
                )
                if mapping is not None:
                    mapping.remote_status = pre_state.remote_status
                    mapping.sync_status = "requires_attention"
                    await db.commit()
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="remote_status_not_draft",
                error_code="remote_state_mismatch",
                error_message=(
                    f"WordPress post {wp_post_id} has remote_status='{pre_state.remote_status}' "
                    "(expected 'draft'); update blocked."
                ),
            )
            return None

        if (
            expected_remote_modified_gmt is not None
            and pre_state.remote_modified_gmt != expected_remote_modified_gmt
        ):
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="remote_modified_drift",
                error_code="remote_modified_drift",
                error_message=(
                    f"WordPress post {wp_post_id} was externally modified "
                    f"(expected modified_gmt={expected_remote_modified_gmt}, "
                    f"observed={pre_state.remote_modified_gmt})."
                ),
            )
            return None

        # Execute update WITHOUT `status` field.
        try:
            await adapter.update_draft(
                wp_post_id=wp_post_id,
                wp_post_type=wp_post_type,
                title=title,
                content=content,
                slug=slug,
                article_version=article_version,
                include_correlation_meta=correlation_advertised,
            )
        except (SSRFError, httpx.HTTPError, ValueError) as exc:
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="ambiguous_update_outcome",
                error_code="unknown_update_outcome",
                error_message=f"Ambiguous outcome during update_draft: {exc}",
            )
            return None

        # Post-update read-back verification.
        try:
            post_state = await adapter.get_post_edit_context(
                wp_post_id=wp_post_id, wp_post_type=wp_post_type
            )
        except (SSRFError, httpx.HTTPError, ValueError) as exc:
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="post_update_readback_failed",
                error_code="unknown_update_outcome",
                error_message=f"Post-update read-back verification failed: {exc}",
            )
            return None

        if post_state is None or post_state.wp_post_id != wp_post_id:
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="post_update_verification_mismatch",
                error_code="post_update_verification_failed",
                error_message="Post-update read-back post ID mismatch or missing post.",
            )
            return None

        if post_state.remote_status != "draft":
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="post_update_non_draft_status",
                error_code="remote_state_mismatch",
                error_message=(
                    f"Post-update read-back observed remote_status='{post_state.remote_status}' "
                    "(expected 'draft')."
                ),
            )
            return None

        if post_state.title_raw != title or normalize_gutenberg_content(
            post_state.content_raw
        ) != normalize_gutenberg_content(content):
            await self._transition_fenced(
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="requires_attention",
                dispatch_status="done",
                step="post_update_content_mismatch",
                error_code="post_update_verification_failed",
                error_message="Post-update read-back title or serialized content did not match.",
            )
            return None

        if correlation_verified or "_icpe_article_version" in post_state.meta:
            observed_ver = str(post_state.meta.get("_icpe_article_version") or "")
            if observed_ver != str(article_version):
                await self._transition_fenced(
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    new_status="requires_attention",
                    dispatch_status="done",
                    step="post_update_version_mismatch",
                    error_code="post_update_verification_failed",
                    error_message=(
                        f"Post-update read-back _icpe_article_version='{observed_ver}' "
                        f"did not match expected '{article_version}'."
                    ),
                )
                return None

        return await self._record_draft_success(
            tenant_id=tenant_id,
            site_id=site_id,
            project_id=project_id,
            article_id=article_id,
            article_version=article_version,
            seo_enrichment_id=seo_enrichment_id,
            seo_version=seo_version,
            job_id=job_id,
            fencing_token=fencing_token,
            wp_post_id=post_state.wp_post_id,
            wp_post_type=post_state.wp_post_type,
            remote_status=post_state.remote_status,
            remote_modified_gmt=post_state.remote_modified_gmt,
            wp_edit_url=post_state.wp_edit_url,
            wp_preview_url=post_state.wp_preview_url,
            verify_correlation_meta=False,
        )

    async def _record_draft_success(
        self,
        *,
        tenant_id: str,
        site_id: str,
        project_id: str,
        article_id: str,
        article_version: int,
        seo_enrichment_id: str,
        seo_version: int,
        job_id: str,
        fencing_token: int,
        wp_post_id: str,
        wp_post_type: str,
        remote_status: str,
        remote_modified_gmt: str | None,
        wp_edit_url: str,
        wp_preview_url: str | None,
        verify_correlation_meta: bool = False,
    ) -> str | None:
        now = datetime.now(UTC)
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            from sqlalchemy import update as sa_update

            from icpe.db.wp_models import WordPressSyncJob

            res = await db.execute(
                sa_update(WordPressSyncJob)
                .where(
                    WordPressSyncJob.id == job_id,
                    WordPressSyncJob.tenant_id == tenant_id,
                    WordPressSyncJob.fencing_token == fencing_token,
                )
                .values(wp_post_id=wp_post_id, updated_at=now)
            )
            if int(getattr(res, "rowcount", 0) or 0) == 0:
                await db.rollback()
                logger.warning(
                    "Stale fencing_token=%s for job=%s; discarding mapping write.",
                    fencing_token,
                    job_id,
                )
                return None

            await self._sync_repo.append_event(
                db,
                tenant_id=tenant_id,
                job_id=job_id,
                step="draft_synced",
                status="draft_created",
                details_json={
                    "wp_post_id": wp_post_id,
                    "remote_status": remote_status,
                    "article_version": article_version,
                    "correlation_meta_verified": verify_correlation_meta,
                },
            )
            await self._sync_repo.upsert_mapping(
                db,
                tenant_id=tenant_id,
                site_id=site_id,
                project_id=project_id,
                article_id=article_id,
                article_version=article_version,
                seo_enrichment_id=seo_enrichment_id,
                seo_version=seo_version,
                wp_post_id=wp_post_id,
                wp_post_type=wp_post_type,
                remote_status=remote_status,
                remote_modified_gmt=remote_modified_gmt,
                wp_edit_url=wp_edit_url,
                wp_preview_url=wp_preview_url,
                sync_status="draft_created",
                last_synced_at=now,
            )
            if verify_correlation_meta:
                await self._cap_repo.mark_correlation_meta_verified(
                    db, tenant_id=tenant_id, site_id=site_id
                )
            await db.commit()
            return wp_post_id

    async def _execute_rankmath_sync(
        self,
        *,
        rm_adapter: RankMathAdapter,
        tenant_id: str,
        site_id: str,
        project_id: str,
        seo_enrichment_id: str,
        seo_version: int,
        job_id: str,
        fencing_token: int,
        wp_post_id: str,
        rankmath_meta: Mapping[str, Any],
        rm_advertised_mode: Literal["rest_meta", "rankmath_api", "none"],
        rm_detected: bool,
        rm_api_available: bool = False,
    ) -> None:
        rm_result = await rm_adapter.sync_post_meta(
            wp_post_id=wp_post_id,
            meta=rankmath_meta,
            advertised_mode=rm_advertised_mode,
            rankmath_detected=rm_detected,
            rankmath_api_available=rm_api_available,
        )
        now = datetime.now(UTC)
        async with open_tenant_session(tenant_id, session_factory=self._session_factory) as db:
            if rm_result.ok:
                ok = await self._sync_repo.transition_job(
                    db,
                    tenant_id=tenant_id,
                    job_id=job_id,
                    fencing_token=fencing_token,
                    new_status="completed",
                    dispatch_status="done",
                    wp_post_id=wp_post_id,
                    completed_at=now,
                    step="rankmath_synced",
                    details_json={
                        "wp_post_id": wp_post_id,
                        "strategy": rm_result.strategy_used,
                        "submitted_keys": rm_result.submitted_keys,
                        "verified": rm_result.verified,
                        "verified_fields": rm_result.verified_fields,
                        "unverified_fields": rm_result.unverified_fields,
                    },
                )
                if not ok:
                    await db.rollback()
                    return
                mapping = await self._sync_repo.get_mapping_by_project(
                    db, tenant_id=tenant_id, project_id=project_id
                )
                if mapping is not None:
                    mapping.seo_enrichment_id = seo_enrichment_id
                    mapping.seo_version = seo_version
                    mapping.sync_status = "synced"
                    mapping.seo_sync_error = None
                    if rm_result.remote_modified_gmt:
                        mapping.remote_modified_gmt = rm_result.remote_modified_gmt
                    mapping.last_synced_at = now
                await self._cap_repo.mark_rankmath_write_verified(
                    db, tenant_id=tenant_id, site_id=site_id, verified=rm_result.verified
                )
                await db.commit()
                return

            ok = await self._sync_repo.transition_job(
                db,
                tenant_id=tenant_id,
                job_id=job_id,
                fencing_token=fencing_token,
                new_status="partial_failure",
                dispatch_status="done",
                wp_post_id=wp_post_id,
                error_code=rm_result.error_code or "rankmath_sync_failed",
                error_message=rm_result.message,
                completed_at=now,
                step="rankmath_partial_failure",
                details_json={
                    "wp_post_id": wp_post_id,
                    "strategy": rm_result.strategy_used,
                    "verified_fields": rm_result.verified_fields,
                    "unverified_fields": rm_result.unverified_fields,
                    "mismatched_fields": rm_result.mismatched_fields,
                },
            )
            if not ok:
                await db.rollback()
                return
            mapping = await self._sync_repo.get_mapping_by_project(
                db, tenant_id=tenant_id, project_id=project_id
            )
            if mapping is not None:
                mapping.sync_status = "partial_seo_failed"
                mapping.seo_sync_error = rm_result.message
                if rm_result.remote_modified_gmt:
                    mapping.remote_modified_gmt = rm_result.remote_modified_gmt
                mapping.last_synced_at = now
            await self._cap_repo.mark_rankmath_write_verified(
                db, tenant_id=tenant_id, site_id=site_id, verified=False
            )
            await db.commit()

    async def poll_once(self) -> int:
        """Discover due `(job_id, tenant_id)` pairs from `wordpress_sync_dispatch` and run them."""
        now = datetime.now(UTC)
        async with self._session_factory() as db:
            candidates = await self._sync_repo.fetch_due_dispatch_candidates(db, now=now, limit=20)
            await db.rollback()

        processed = 0
        for job_id, tenant_id in candidates:
            if self._stopping:
                break
            if await self.process_job(tenant_id=tenant_id, job_id=job_id):
                processed += 1
        return processed

    async def reconcile_dispatch_once(self) -> int:
        """Sweep stale `wordpress_sync_dispatch` entries per tenant under `FORCE RLS`."""
        async with self._session_factory() as db:
            candidates = await self._sync_repo.fetch_due_dispatch_candidates(
                db, now=datetime.now(UTC) + timedelta(days=3650), limit=200
            )
            await db.rollback()

        tenant_ids = sorted({tid for _, tid in candidates})
        cleaned = 0
        for tid in tenant_ids:
            async with open_tenant_session(tid, session_factory=self._session_factory) as db:
                cleaned += await self._sync_repo.reconcile_stale_dispatch(db, tenant_id=tid)
                await db.commit()
        return cleaned

    def request_shutdown(self) -> None:
        self._stopping = True

    async def _wakeup_loop(self) -> None:
        while not self._stopping:
            try:
                async for job_id, tenant_id in self._wakeup_bus.listen_wakeups():
                    if self._stopping:
                        return
                    task = asyncio.create_task(self.process_job(tenant_id=tenant_id, job_id=job_id))
                    self._in_flight.add(task)
                    task.add_done_callback(self._in_flight.discard)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Redis wakeup listener reconnecting after error: %s", exc)
                await asyncio.sleep(2.0)

    async def _poll_loop(self) -> None:
        while not self._stopping:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Error in WordPress worker poll loop: %s", exc)
            await asyncio.sleep(self.poll_interval_seconds)

    async def _reconcile_loop(self) -> None:
        while not self._stopping:
            await asyncio.sleep(self.reconcile_interval_seconds)
            if self._stopping:
                return
            try:
                await self.reconcile_dispatch_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Error in stale dispatch reconciliation: %s", exc)

    async def run_forever(self, *, drain_timeout_seconds: float = 15.0) -> None:
        """Run polling, Redis wakeup listener, and reconciliation until shutdown signal."""
        tasks = [
            asyncio.create_task(self._poll_loop()),
            asyncio.create_task(self._wakeup_loop()),
            asyncio.create_task(self._reconcile_loop()),
        ]
        try:
            while not self._stopping:
                await asyncio.sleep(0.5)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if self._in_flight:
                in_flight = list(self._in_flight)
                _, pending = await asyncio.wait(in_flight, timeout=drain_timeout_seconds)
                for inflight_task in pending:
                    inflight_task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            await self._wakeup_bus.aclose()


async def _main() -> None:
    logging.basicConfig(level=logging.INFO)
    worker = WordPressSyncWorker()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, worker.request_shutdown)
    await worker.run_forever()


if __name__ == "__main__":
    asyncio.run(_main())
