"""Human-approved WordPress draft enqueueing, retry, and recovery service."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.wp_models import WordPressPostMapping, WordPressSyncEvent, WordPressSyncJob
from icpe.integrations.wordpress_draft_adapter import WordPressDraftAdapter
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.projects import ContentProjectRepository
from icpe.repositories.sites import SiteRepository
from icpe.repositories.wp_sync import WordPressSyncRepository
from icpe.schemas.wordpress import WordPressJobResolveRequest
from icpe.security.network import SSRFError
from icpe.services.wp_preflight_service import WpPreflightService
from icpe.services.wp_wakeup import WordPressWakeupBus


class WpPublishService:
    """Enforces human approval, preflight gates, and idempotent draft job lifecycle."""

    def __init__(
        self,
        *,
        project_repo: ContentProjectRepository,
        article_repo: ArticleRepository,
        site_repo: SiteRepository,
        sync_repo: WordPressSyncRepository,
        preflight_service: WpPreflightService,
        wakeup_bus: WordPressWakeupBus,
        adapter_factory: Callable[..., WordPressDraftAdapter] | None = None,
    ) -> None:
        self._project_repo = project_repo
        self._article_repo = article_repo
        self._site_repo = site_repo
        self._sync_repo = sync_repo
        self._preflight = preflight_service
        self._wakeup = wakeup_bus
        self._adapter_factory = adapter_factory or self._default_adapter_factory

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

    async def enqueue_create_draft(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        actor: str,
        confirm_draft_only: bool,
    ) -> WordPressSyncJob:
        if not confirm_draft_only:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="confirm_draft_only must be true to enqueue a WordPress draft.",
            )

        project = await self._project_repo.get_project(
            db, tenant_id=tenant_id, project_id=project_id
        )
        existing_mapping = await self._sync_repo.get_mapping_by_project(
            db, tenant_id=tenant_id, project_id=project_id
        )
        if existing_mapping is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"A WordPress draft mapping already exists for this project "
                    f"(wp_post_id={existing_mapping.wp_post_id}). Use /drafts/update instead."
                ),
            )

        report = await self._preflight.run_preflight(db, tenant_id=tenant_id, project_id=project_id)
        if (
            not report.ok
            or report.article_id is None
            or report.article_version is None
            or report.seo_enrichment_id is None
            or report.seo_version is None
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "message": "WordPress preflight failed; resolve blocking errors first.",
                    "blocking_errors": [e.model_dump() for e in report.blocking_errors],
                },
            )

        idempotency_key = self._sync_repo.compute_idempotency_key(
            tenant_id=tenant_id,
            site_id=project.site_id,
            project_id=project.id,
            article_id=report.article_id,
            article_version=report.article_version,
            seo_enrichment_id=report.seo_enrichment_id,
            seo_version=report.seo_version,
            job_type="create_draft",
        )
        existing_job = await self._sync_repo.get_job_by_idempotency_key(
            db, tenant_id=tenant_id, idempotency_key=idempotency_key
        )
        if existing_job is not None and existing_job.status not in ("cancelled", "failed"):
            return existing_job

        job = await self._sync_repo.create_job_with_dispatch(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            project_id=project.id,
            article_id=report.article_id,
            article_version=report.article_version,
            seo_enrichment_id=report.seo_enrichment_id,
            seo_version=report.seo_version,
            idempotency_key=idempotency_key,
            job_type="create_draft",
            approved_by=actor,
        )
        await db.commit()
        await self._wakeup.publish_wakeup(job_id=job.id, tenant_id=tenant_id)
        return job

    async def enqueue_update_draft(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        actor: str,
        expected_wp_post_id: str,
        confirm_draft_only: bool,
    ) -> WordPressSyncJob:
        if not confirm_draft_only:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="confirm_draft_only must be true to update a WordPress draft.",
            )

        project = await self._project_repo.get_project(
            db, tenant_id=tenant_id, project_id=project_id
        )
        mapping = await self._sync_repo.get_mapping_by_project(
            db, tenant_id=tenant_id, project_id=project_id
        )
        if mapping is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No WordPress draft mapping exists for this project; create a draft first.",
            )
        if mapping.wp_post_id != expected_wp_post_id.strip():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"expected_wp_post_id '{expected_wp_post_id}' does not match mapped "
                    f"wp_post_id '{mapping.wp_post_id}'."
                ),
            )

        report = await self._preflight.run_preflight(db, tenant_id=tenant_id, project_id=project_id)
        if (
            not report.ok
            or report.article_id is None
            or report.article_version is None
            or report.seo_enrichment_id is None
            or report.seo_version is None
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "message": "WordPress preflight failed; resolve blocking errors first.",
                    "blocking_errors": [e.model_dump() for e in report.blocking_errors],
                },
            )

        idempotency_key = self._sync_repo.compute_idempotency_key(
            tenant_id=tenant_id,
            site_id=project.site_id,
            project_id=project.id,
            article_id=report.article_id,
            article_version=report.article_version,
            seo_enrichment_id=report.seo_enrichment_id,
            seo_version=report.seo_version,
            job_type="update_draft",
        )
        existing_job = await self._sync_repo.get_job_by_idempotency_key(
            db, tenant_id=tenant_id, idempotency_key=idempotency_key
        )
        if existing_job is not None and existing_job.status not in ("cancelled", "failed"):
            return existing_job

        job = await self._sync_repo.create_job_with_dispatch(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            project_id=project.id,
            article_id=report.article_id,
            article_version=report.article_version,
            seo_enrichment_id=report.seo_enrichment_id,
            seo_version=report.seo_version,
            idempotency_key=idempotency_key,
            job_type="update_draft",
            approved_by=actor,
            wp_post_id=mapping.wp_post_id,
        )
        await db.commit()
        await self._wakeup.publish_wakeup(job_id=job.id, tenant_id=tenant_id)
        return job

    async def enqueue_seo_sync(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
        actor: str,
    ) -> WordPressSyncJob:
        """Enqueue or requeue a Rank Math SEO sync job for an already-mapped WordPress draft."""
        project = await self._project_repo.get_project(
            db, tenant_id=tenant_id, project_id=project_id
        )
        mapping = await self._sync_repo.get_mapping_by_project(
            db, tenant_id=tenant_id, project_id=project_id
        )
        if mapping is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="No WordPress draft mapping exists for this project; create a draft first.",
            )

        report = await self._preflight.run_preflight(db, tenant_id=tenant_id, project_id=project_id)
        if (
            not report.ok
            or report.article_id is None
            or report.article_version is None
            or report.seo_enrichment_id is None
            or report.seo_version is None
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "message": "WordPress preflight failed; resolve blocking errors first.",
                    "blocking_errors": [e.model_dump() for e in report.blocking_errors],
                },
            )

        idempotency_key = self._sync_repo.compute_idempotency_key(
            tenant_id=tenant_id,
            site_id=project.site_id,
            project_id=project.id,
            article_id=report.article_id,
            article_version=report.article_version,
            seo_enrichment_id=report.seo_enrichment_id,
            seo_version=report.seo_version,
            job_type="retry_seo_sync",
        )
        existing_job = await self._sync_repo.get_job_by_idempotency_key(
            db, tenant_id=tenant_id, idempotency_key=idempotency_key
        )
        if existing_job is not None:
            if existing_job.status == "partial_failure":
                updated = await self._sync_repo.requeue_job_for_retry(
                    db, tenant_id=tenant_id, job=existing_job, actor=actor
                )
                await db.commit()
                await self._wakeup.publish_wakeup(job_id=updated.id, tenant_id=tenant_id)
                return updated
            if existing_job.status not in ("cancelled", "failed"):
                return existing_job

        job = await self._sync_repo.create_job_with_dispatch(
            db,
            tenant_id=tenant_id,
            site_id=project.site_id,
            project_id=project.id,
            article_id=report.article_id,
            article_version=report.article_version,
            seo_enrichment_id=report.seo_enrichment_id,
            seo_version=report.seo_version,
            idempotency_key=idempotency_key,
            job_type="retry_seo_sync",
            approved_by=actor,
            wp_post_id=mapping.wp_post_id,
        )
        await db.commit()
        await self._wakeup.publish_wakeup(job_id=job.id, tenant_id=tenant_id)
        return job

    async def get_mapping(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        project_id: str,
    ) -> WordPressPostMapping:
        await self._project_repo.get_project(db, tenant_id=tenant_id, project_id=project_id)
        mapping = await self._sync_repo.get_mapping_by_project(
            db, tenant_id=tenant_id, project_id=project_id
        )
        if mapping is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No WordPress post mapping exists for this project.",
            )
        return mapping

    async def list_site_jobs(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
    ) -> list[WordPressSyncJob]:
        await self._site_repo.get_site(db, tenant_id, site_id)
        return await self._sync_repo.list_jobs_by_site(db, tenant_id=tenant_id, site_id=site_id)

    async def get_job_with_events(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
    ) -> tuple[WordPressSyncJob, list[WordPressSyncEvent]]:
        job = await self._sync_repo.get_job(db, tenant_id=tenant_id, job_id=job_id)
        events = await self._sync_repo.list_events_for_job(db, tenant_id=tenant_id, job_id=job_id)
        return job, events

    async def retry_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        actor: str,
    ) -> WordPressSyncJob:
        job = await self._sync_repo.get_job(db, tenant_id=tenant_id, job_id=job_id)
        if job.status not in ("failed", "partial_failure"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Cannot retry job in status '{job.status}'.",
            )
        if job.status == "partial_failure":
            job.job_type = "retry_seo_sync"
        updated = await self._sync_repo.requeue_job_for_retry(
            db, tenant_id=tenant_id, job=job, actor=actor
        )
        await db.commit()
        await self._wakeup.publish_wakeup(job_id=updated.id, tenant_id=tenant_id)
        return updated

    async def resolve_job(
        self,
        db: AsyncSession,
        *,
        tenant_id: str,
        job_id: str,
        actor: str,
        body: WordPressJobResolveRequest,
    ) -> WordPressSyncJob:
        job = await self._sync_repo.get_job(db, tenant_id=tenant_id, job_id=job_id)
        if job.status != "requires_attention":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only 'requires_attention' jobs can be resolved (current: '{job.status}').",
            )

        if body.action == "attach_existing":
            wp_post_id = (body.wp_post_id or "").strip()
            if not wp_post_id or not wp_post_id.isdigit():
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="wp_post_id must be a numeric WordPress post ID when attaching.",
                )
            site = await self._site_repo.get_site(db, tenant_id, job.site_id)
            integration = await self._site_repo.get_integration(
                db, tenant_id=tenant_id, site_id=site.id, provider="wordpress"
            )
            if integration is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="WordPress integration is not configured for this site.",
                )
            config = integration.config_json or {}
            creds = self._site_repo.decrypt_credentials(integration)
            base_url = str(config.get("base_url") or site.base_url).strip().rstrip("/")
            username = str(creds.get("username") or config.get("username") or "")
            app_password = str(creds.get("app_password") or "")
            verify_ssl = bool(config.get("verify_ssl", True))

            adapter = self._adapter_factory(
                base_url=base_url,
                username=username,
                app_password=app_password,
                verify_ssl=verify_ssl,
            )
            try:
                remote = await adapter.get_post_edit_context(
                    wp_post_id=wp_post_id, wp_post_type="post"
                )
            except SSRFError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"WordPress verification blocked by SSRF policy: {exc}",
                ) from exc
            except (httpx.HTTPError, ValueError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Unable to verify WordPress post {wp_post_id}: {exc}",
                ) from exc

            if remote is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"WordPress post {wp_post_id} was not found.",
                )
            if remote.wp_post_id != wp_post_id or remote.wp_post_type != "post":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"WordPress post {wp_post_id} has unexpected type '{remote.wp_post_type}' "
                        "(expected 'post')."
                    ),
                )
            if remote.remote_status != "draft":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        f"WordPress post {wp_post_id} has remote_status='{remote.remote_status}'; "
                        "only 'draft' posts can be attached."
                    ),
                )
            if remote.wp_preview_url:
                preview_host = (
                    (urlsplit(remote.wp_preview_url).hostname or "")
                    .strip()
                    .lower()
                    .removeprefix("www.")
                )
                site_host = site.domain.strip().lower().removeprefix("www.")
                if preview_host and site_host and preview_host != site_host:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            f"WordPress post {wp_post_id} preview host '{preview_host}' "
                            f"does not match site domain '{site.domain}'."
                        ),
                    )

            await self._sync_repo.upsert_mapping(
                db,
                tenant_id=tenant_id,
                site_id=job.site_id,
                project_id=job.project_id,
                article_id=job.article_id,
                article_version=job.article_version,
                seo_enrichment_id=job.seo_enrichment_id,
                seo_version=job.seo_version,
                wp_post_id=remote.wp_post_id,
                wp_post_type=remote.wp_post_type,
                remote_status=remote.remote_status,
                remote_modified_gmt=remote.remote_modified_gmt,
                wp_edit_url=remote.wp_edit_url,
                wp_preview_url=remote.wp_preview_url,
                sync_status="draft_created",
            )
            resolved = await self._sync_repo.resolve_attention_job(
                db,
                tenant_id=tenant_id,
                job=job,
                new_status="completed",
                wp_post_id=remote.wp_post_id,
                actor=actor,
                action=body.action,
                note=body.note,
            )
        else:
            resolved = await self._sync_repo.resolve_attention_job(
                db,
                tenant_id=tenant_id,
                job=job,
                new_status="cancelled",
                wp_post_id=None,
                actor=actor,
                action=body.action,
                note=body.note,
            )

        await db.commit()
        return resolved
