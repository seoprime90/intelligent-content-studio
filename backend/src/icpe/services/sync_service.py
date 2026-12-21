"""Synchronization orchestration for WordPress, Rank Math, and Google Search Console."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.base import utcnow
from icpe.db.models import SyncJob
from icpe.events import DomainEventType, event_bus
from icpe.integrations.gsc import GSC_DATA_LAG_DAYS, GoogleSearchConsoleAdapter, GscApiError
from icpe.integrations.interfaces import CMSAdapter, SearchConsoleAdapter
from icpe.integrations.wordpress import WordPressRestAdapter
from icpe.repositories.base import ValidationConflictError
from icpe.repositories.content import ContentPageRepository, normalize_url_path
from icpe.repositories.intelligence import IntelligenceRepository
from icpe.repositories.keywords import KeywordRepository
from icpe.repositories.sites import SiteRepository

_MIN_GSC_DAYS = 1
_MAX_GSC_DAYS = 490
_DEFAULT_GSC_DAYS = 28
_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_PEM_RE = re.compile(r"-----BEGIN [^-]+-----.*?-----END [^-]+-----", re.DOTALL)


def _sanitize_error_message(exc: Exception, *, max_len: int = 500) -> str:
    """Return a concise, secret-redacted error message safe for DB and API display."""
    raw = str(exc).strip() or type(exc).__name__
    redacted = _PEM_RE.sub("[REDACTED_PRIVATE_KEY]", raw)
    redacted = _BEARER_RE.sub("Bearer [REDACTED]", redacted)
    if len(redacted) > max_len:
        return f"{redacted[: max_len - 3]}..."
    return redacted


def resolve_gsc_date_range(
    *,
    period_start: date | None,
    period_end: date | None,
    configured_default_days: Any = None,
    today: date | None = None,
) -> tuple[date, date]:
    """Resolve GSC query date range honoring explicit bounds, default_days, and freshness lag."""
    ref_today = today or date.today()
    end_dt = period_end or (ref_today - timedelta(days=GSC_DATA_LAG_DAYS))

    if period_start is not None:
        return period_start, end_dt

    days = _DEFAULT_GSC_DAYS
    if configured_default_days is not None:
        try:
            parsed = int(configured_default_days)
            days = max(_MIN_GSC_DAYS, min(_MAX_GSC_DAYS, parsed))
        except (TypeError, ValueError):
            days = _DEFAULT_GSC_DAYS
    return end_dt - timedelta(days=days), end_dt


class SyncService:
    def __init__(
        self,
        *,
        site_repo: SiteRepository,
        content_repo: ContentPageRepository,
        keyword_repo: KeywordRepository,
        intel_repo: IntelligenceRepository,
    ) -> None:
        self._sites = site_repo
        self._content = content_repo
        self._keywords = keyword_repo
        self._intel = intel_repo

    def _build_wp_adapter(
        self, site_base_url: str, config: dict[str, Any], creds: dict[str, Any]
    ) -> CMSAdapter:
        return WordPressRestAdapter(
            base_url=str(config.get("base_url") or site_base_url),
            username=str(creds.get("username") or config.get("username") or ""),
            app_password=str(creds.get("app_password") or ""),
            use_rest_meta=bool(config.get("use_rest_meta", True)),
            use_get_head_fallback=bool(config.get("use_get_head_fallback", True)),
            verify_ssl=bool(config.get("verify_ssl", True)),
        )

    def _build_gsc_adapter(self, creds: dict[str, Any]) -> SearchConsoleAdapter:
        return GoogleSearchConsoleAdapter(
            service_account_info=creds.get("service_account_json"),
            access_token=creds.get("access_token"),
        )

    async def _run_wordpress_phase(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        site_base_url: str,
        job_id: str,
        actor: str,
        cms_adapter: CMSAdapter | None,
    ) -> tuple[str, int, int, str | None]:
        """Execute WordPress inventory sync independently inside a SAVEPOINT.

        Returns (outcome, discovered, upserted, error_message) where outcome is one of
        'success', 'skipped', or 'failed'.
        """
        wp_int = await self._sites.get_integration(
            session, tenant_id=tenant_id, site_id=site_id, provider="wordpress"
        )
        adapter = cms_adapter
        include_drafts = False
        if adapter is None and wp_int is not None:
            try:
                creds = self._sites.decrypt_credentials(wp_int)
            except Exception as exc:
                msg = _sanitize_error_message(exc)
                wp_int.status = "error"
                wp_int.last_checked_at = utcnow()
                wp_int.last_error = f"WordPress credential decryption error: {msg}"
                await self._intel.add_sync_history(
                    session,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    sync_job_id=job_id,
                    provider="wordpress",
                    action="fetch_content",
                    status="error",
                    records_read=0,
                    records_written=0,
                    details={
                        "error": wp_int.last_error,
                        "error_kind": "credential_decryption",
                    },
                )
                return "failed", 0, 0, wp_int.last_error

            include_drafts = bool(wp_int.config_json.get("include_drafts", False))
            if (
                wp_int.status == "connected"
                or creds.get("app_password")
                or wp_int.config_json.get("base_url")
            ):
                adapter = self._build_wp_adapter(site_base_url, wp_int.config_json, creds)

        if adapter is None:
            await self._intel.add_sync_history(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                sync_job_id=job_id,
                provider="wordpress",
                action="fetch_content",
                status="warning",
                records_read=0,
                records_written=0,
                details={"reason": "wordpress_not_configured"},
            )
            return "skipped", 0, 0, None

        try:
            pages = await adapter.fetch_content(include_drafts=include_drafts)
            discovered = len(pages)
            upserted = 0
            new_pages = 0
            rm_hits = 0
            rm_mapping_conflicts = 0

            async with session.begin_nested():
                for item in pages:
                    page, is_new = await self._content.upsert_page(
                        session, tenant_id=tenant_id, site_id=site_id, item=item
                    )
                    upserted += 1
                    if is_new:
                        new_pages += 1
                        await event_bus.publish(
                            session,
                            tenant_id=tenant_id,
                            site_id=site_id,
                            event_type=DomainEventType.CONTENT_DISCOVERED,
                            aggregate_type="content_page",
                            aggregate_id=page.id,
                            payload={"url": page.url, "title": page.title},
                            actor=actor,
                        )
                    if item.focus_keyword:
                        rm_hits += 1
                        kw, kw_new = await self._keywords.upsert_keyword(
                            session,
                            tenant_id=tenant_id,
                            site_id=site_id,
                            keyword_text=item.focus_keyword,
                            source_name="rankmath",
                            status="tracked",
                        )
                        if kw_new:
                            await event_bus.publish(
                                session,
                                tenant_id=tenant_id,
                                site_id=site_id,
                                event_type=DomainEventType.KEYWORD_DISCOVERED,
                                aggregate_type="keyword",
                                aggregate_id=kw.id,
                                payload={"keyword": kw.display_keyword, "source": "rankmath"},
                                actor=actor,
                            )
                        # Isolate recoverable Rank Math primary-keyword mapping conflicts
                        # in a SAVEPOINT so the outer PostgreSQL transaction stays healthy.
                        try:
                            async with session.begin_nested():
                                await self._keywords.upsert_page_keyword(
                                    session,
                                    tenant_id=tenant_id,
                                    site_id=site_id,
                                    page_id=page.id,
                                    keyword_id=kw.id,
                                    role="primary",
                                    source="rankmath",
                                    confidence=0.95,
                                    review_status="suggested",
                                )
                                await event_bus.publish(
                                    session,
                                    tenant_id=tenant_id,
                                    site_id=site_id,
                                    event_type=DomainEventType.KEYWORD_MAPPING_SUGGESTED,
                                    aggregate_type="page_keyword",
                                    aggregate_id=f"{page.id}:{kw.id}",
                                    payload={"role": "primary", "source": "rankmath"},
                                    actor=actor,
                                )
                        except (ValidationConflictError, IntegrityError):
                            rm_mapping_conflicts += 1

            await self._intel.add_sync_history(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                sync_job_id=job_id,
                provider="wordpress",
                action="fetch_content",
                status="success",
                records_read=len(pages),
                records_written=upserted,
                details={
                    "new_pages": new_pages,
                    "rankmath_focus_keywords": rm_hits,
                    "rankmath_mapping_conflicts": rm_mapping_conflicts,
                },
            )
            if wp_int is not None:
                wp_int.status = "connected"
                wp_int.last_checked_at = utcnow()
                wp_int.last_error = None
            return "success", discovered, upserted, None
        except Exception as exc:
            msg = _sanitize_error_message(exc)
            await self._intel.add_sync_history(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                sync_job_id=job_id,
                provider="wordpress",
                action="fetch_content",
                status="error",
                records_read=0,
                records_written=0,
                details={"error": msg, "error_type": type(exc).__name__},
            )
            if wp_int is not None:
                wp_int.status = "error"
                wp_int.last_checked_at = utcnow()
                wp_int.last_error = msg
            return "failed", 0, 0, msg

    async def _run_gsc_phase(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        job_id: str,
        actor: str,
        period_start: date | None,
        period_end: date | None,
        gsc_adapter: SearchConsoleAdapter | None,
    ) -> tuple[str, int, int, str | None, date | None, date | None]:
        """Execute GSC Search Analytics sync independently inside a SAVEPOINT.

        Returns (outcome, discovered, upserted, error_message, start_dt, end_dt).
        """
        gsc_int = await self._sites.get_integration(
            session, tenant_id=tenant_id, site_id=site_id, provider="gsc"
        )
        configured_days = gsc_int.config_json.get("default_days") if gsc_int is not None else None
        start_dt, end_dt = resolve_gsc_date_range(
            period_start=period_start,
            period_end=period_end,
            configured_default_days=configured_days,
        )

        g_adapter = gsc_adapter
        property_uri = ""
        if gsc_int is not None:
            property_uri = str(gsc_int.config_json.get("property_uri") or "")
            if g_adapter is None:
                try:
                    creds = self._sites.decrypt_credentials(gsc_int)
                except Exception as exc:
                    msg = _sanitize_error_message(exc)
                    err_text = f"GSC credential decryption error: {msg}"
                    gsc_int.status = "error"
                    gsc_int.last_checked_at = utcnow()
                    gsc_int.last_error = err_text
                    await self._intel.add_sync_history(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        sync_job_id=job_id,
                        provider="gsc",
                        action="fetch_performance",
                        status="error",
                        records_read=0,
                        records_written=0,
                        details={
                            "error": err_text,
                            "error_kind": "credential_decryption",
                        },
                    )
                    return "failed", 0, 0, err_text, start_dt, end_dt

                if property_uri and (
                    creds.get("service_account_json") or creds.get("access_token")
                ):
                    g_adapter = self._build_gsc_adapter(creds)

        if g_adapter is None or not property_uri:
            await self._intel.add_sync_history(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                sync_job_id=job_id,
                provider="gsc",
                action="fetch_performance",
                status="warning",
                records_read=0,
                records_written=0,
                details={"reason": "gsc_not_configured"},
            )
            return "skipped", 0, 0, None, start_dt, end_dt

        try:
            rows = await g_adapter.fetch_performance(property_uri, start_dt, end_dt)
            discovered = len(rows)
            metrics_written = 0
            new_kws = 0

            async with session.begin_nested():
                path_index = await self._content.build_path_index(
                    session, tenant_id=tenant_id, site_id=site_id
                )
                # Fetch existing page-keyword relationships once to avoid N+1 queries.
                existing_links = await self._keywords.list_page_keywords(
                    session, tenant_id=tenant_id, site_id=site_id
                )
                existing_link_pairs: set[tuple[str, str]] = {
                    (lnk.page_id, lnk.keyword_id) for lnk in existing_links
                }

                for r in rows:
                    matched_page = (
                        path_index.get(normalize_url_path(r.page_url)) if r.page_url else None
                    )
                    kw, kw_new = await self._keywords.upsert_keyword(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        keyword_text=r.query,
                        source_name="gsc",
                        status="new" if matched_page is None else "tracked",
                    )
                    if kw_new:
                        new_kws += 1
                        await event_bus.publish(
                            session,
                            tenant_id=tenant_id,
                            site_id=site_id,
                            event_type=DomainEventType.KEYWORD_DISCOVERED,
                            aggregate_type="keyword",
                            aggregate_id=kw.id,
                            payload={"keyword": kw.display_keyword, "source": "gsc"},
                            actor=actor,
                        )

                    await self._keywords.upsert_metric(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        keyword_id=kw.id,
                        page_id=matched_page.id if matched_page else None,
                        source="gsc",
                        metric_date=r.metric_date,
                        period_start=start_dt,
                        period_end=end_dt,
                        clicks=r.clicks,
                        impressions=r.impressions,
                        ctr=r.ctr_percent,
                        avg_position=r.position,
                    )
                    metrics_written += 1

                    if matched_page is not None:
                        pair = (matched_page.id, kw.id)
                        if pair not in existing_link_pairs and r.impressions >= 10:
                            await self._keywords.upsert_page_keyword(
                                session,
                                tenant_id=tenant_id,
                                site_id=site_id,
                                page_id=matched_page.id,
                                keyword_id=kw.id,
                                role="secondary",
                                source="gsc",
                                confidence=min(0.9, round(0.4 + r.impressions / 1000.0, 2)),
                                review_status="suggested",
                            )
                            existing_link_pairs.add(pair)

            await self._intel.add_sync_history(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                sync_job_id=job_id,
                provider="gsc",
                action="fetch_performance",
                status="success",
                records_read=len(rows),
                records_written=metrics_written,
                details={
                    "new_keywords": new_kws,
                    "period": f"{start_dt}..{end_dt}",
                    "empty": len(rows) == 0,
                },
            )
            if gsc_int is not None:
                gsc_int.status = "connected"
                gsc_int.last_checked_at = utcnow()
                gsc_int.last_error = None
            return "success", discovered, metrics_written, None, start_dt, end_dt
        except Exception as exc:
            msg = _sanitize_error_message(exc)
            details: dict[str, Any] = {
                "error": msg,
                "error_type": type(exc).__name__,
                "period": f"{start_dt}..{end_dt}",
            }
            if isinstance(exc, GscApiError):
                details["error_kind"] = exc.error_kind
                if exc.status_code is not None:
                    details["status_code"] = exc.status_code
            await self._intel.add_sync_history(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                sync_job_id=job_id,
                provider="gsc",
                action="fetch_performance",
                status="error",
                records_read=0,
                records_written=0,
                details=details,
            )
            if gsc_int is not None:
                gsc_int.status = "error"
                gsc_int.last_checked_at = utcnow()
                gsc_int.last_error = msg
            return "failed", 0, 0, msg, start_dt, end_dt

    async def run_sync(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        job_type: str = "full_sync",
        period_start: date | None = None,
        period_end: date | None = None,
        actor: str = "system",
        cms_adapter: CMSAdapter | None = None,
        gsc_adapter: SearchConsoleAdapter | None = None,
    ) -> SyncJob:
        site = await self._sites.get_site(session, tenant_id, site_id)
        initial_start, initial_end = resolve_gsc_date_range(
            period_start=period_start,
            period_end=period_end,
            configured_default_days=None,
        )

        job = SyncJob(
            tenant_id=tenant_id,
            site_id=site_id,
            job_type=job_type,
            status="running",
            period_start=initial_start,
            period_end=initial_end,
            triggered_by=actor,
            started_at=utcnow(),
        )
        session.add(job)
        await session.flush()

        await event_bus.publish(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            event_type=DomainEventType.SITE_SYNC_STARTED,
            aggregate_type="sync_job",
            aggregate_id=job.id,
            payload={
                "job_type": job_type,
                "period_start": str(initial_start),
                "period_end": str(initial_end),
            },
            actor=actor,
        )

        discovered = 0
        upserted = 0
        succeeded: list[str] = []
        failed: list[str] = []
        errors: list[str] = []

        if job_type in ("wordpress_inventory", "full_sync"):
            wp_outcome, wp_disc, wp_ups, wp_err = await self._run_wordpress_phase(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                site_base_url=site.base_url,
                job_id=job.id,
                actor=actor,
                cms_adapter=cms_adapter,
            )
            discovered += wp_disc
            upserted += wp_ups
            if wp_outcome == "success":
                succeeded.append("wordpress")
            elif wp_outcome == "failed":
                failed.append("wordpress")
                errors.append(f"wordpress: {wp_err or 'failed'}")

        if job_type in ("gsc_performance", "full_sync"):
            gsc_outcome, gsc_disc, gsc_ups, gsc_err, gsc_start, gsc_end = await self._run_gsc_phase(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                job_id=job.id,
                actor=actor,
                period_start=period_start,
                period_end=period_end,
                gsc_adapter=gsc_adapter,
            )
            if gsc_start is not None:
                job.period_start = gsc_start
            if gsc_end is not None:
                job.period_end = gsc_end
            discovered += gsc_disc
            upserted += gsc_ups
            if gsc_outcome == "success":
                succeeded.append("gsc")
            elif gsc_outcome == "failed":
                failed.append("gsc")
                errors.append(f"gsc: {gsc_err or 'failed'}")

        if failed and succeeded:
            job.status = "partial"
        elif failed and not succeeded:
            job.status = "failed"
        else:
            job.status = "completed"

        job.items_discovered = discovered
        job.items_upserted = upserted
        job.error_message = "; ".join(errors) if errors else None
        job.finished_at = utcnow()

        if succeeded:
            site.last_sync_at = job.finished_at

        event_type = (
            DomainEventType.SITE_SYNC_FAILED
            if job.status == "failed"
            else DomainEventType.SITE_SYNC_COMPLETED
        )
        await event_bus.publish(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            event_type=event_type,
            aggregate_type="sync_job",
            aggregate_id=job.id,
            payload={
                "status": job.status,
                "discovered": discovered,
                "upserted": upserted,
                "succeeded_providers": succeeded,
                "failed_providers": failed,
                **({"error": job.error_message} if job.error_message else {}),
            },
            actor=actor,
        )
        await session.flush()
        return job
