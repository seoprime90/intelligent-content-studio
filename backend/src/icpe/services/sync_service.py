"""Synchronization orchestration for WordPress, Rank Math, and Google Search Console."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.base import utcnow
from icpe.db.models import SyncJob
from icpe.events import DomainEventType, event_bus
from icpe.integrations.gsc import GoogleSearchConsoleAdapter
from icpe.integrations.interfaces import CMSAdapter, SearchConsoleAdapter
from icpe.integrations.wordpress import WordPressRestAdapter
from icpe.repositories.content import ContentPageRepository, normalize_url_path
from icpe.repositories.intelligence import IntelligenceRepository
from icpe.repositories.keywords import KeywordRepository
from icpe.repositories.sites import SiteRepository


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
        end_dt = period_end or date.today()
        start_dt = period_start or (end_dt - timedelta(days=28))

        job = SyncJob(
            tenant_id=tenant_id,
            site_id=site_id,
            job_type=job_type,
            status="running",
            period_start=start_dt,
            period_end=end_dt,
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
                "period_start": str(start_dt),
                "period_end": str(end_dt),
            },
            actor=actor,
        )

        discovered = 0
        upserted = 0
        errors: list[str] = []

        try:
            if job_type in ("wordpress_inventory", "full_sync"):
                wp_int = await self._sites.get_integration(
                    session, tenant_id=tenant_id, site_id=site_id, provider="wordpress"
                )
                adapter = cms_adapter
                include_drafts = False
                if adapter is None and wp_int is not None:
                    creds = self._sites.decrypt_credentials(wp_int)
                    include_drafts = bool(wp_int.config_json.get("include_drafts", False))
                    if (
                        wp_int.status == "connected"
                        or creds.get("app_password")
                        or wp_int.config_json.get("base_url")
                    ):
                        adapter = self._build_wp_adapter(site.base_url, wp_int.config_json, creds)

                if adapter is not None:
                    pages = await adapter.fetch_content(include_drafts=include_drafts)
                    discovered += len(pages)
                    new_pages = 0
                    rm_hits = 0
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
                            # Link Rank Math focus keyword safely
                            try:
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
                            except Exception:
                                pass

                    await self._intel.add_sync_history(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        sync_job_id=job.id,
                        provider="wordpress",
                        action="fetch_content",
                        status="success",
                        records_read=len(pages),
                        records_written=len(pages),
                        details={"new_pages": new_pages, "rankmath_focus_keywords": rm_hits},
                    )
                    if wp_int is not None:
                        wp_int.status = "connected"
                        wp_int.last_checked_at = utcnow()
                        wp_int.last_error = None
                else:
                    await self._intel.add_sync_history(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        sync_job_id=job.id,
                        provider="wordpress",
                        action="fetch_content",
                        status="warning",
                        records_read=0,
                        records_written=0,
                        details={"reason": "wordpress_not_configured"},
                    )

            if job_type in ("gsc_performance", "full_sync"):
                gsc_int = await self._sites.get_integration(
                    session, tenant_id=tenant_id, site_id=site_id, provider="gsc"
                )
                g_adapter = gsc_adapter
                property_uri = ""
                if gsc_int is not None:
                    property_uri = str(gsc_int.config_json.get("property_uri") or "")
                    if g_adapter is None:
                        creds = self._sites.decrypt_credentials(gsc_int)
                        if property_uri and (
                            creds.get("service_account_json") or creds.get("access_token")
                        ):
                            g_adapter = self._build_gsc_adapter(creds)

                if g_adapter is not None and property_uri:
                    rows = await g_adapter.fetch_performance(property_uri, start_dt, end_dt)
                    path_index = await self._content.build_path_index(
                        session, tenant_id=tenant_id, site_id=site_id
                    )
                    discovered += len(rows)
                    metrics_written = 0
                    new_kws = 0
                    for r in rows:
                        kw, kw_new = await self._keywords.upsert_keyword(
                            session,
                            tenant_id=tenant_id,
                            site_id=site_id,
                            keyword_text=r.query,
                            source_name="gsc",
                            status="new"
                            if not path_index.get(normalize_url_path(r.page_url or ""))
                            else "tracked",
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

                        matched_page = (
                            path_index.get(normalize_url_path(r.page_url)) if r.page_url else None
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
                        upserted += 1

                        if matched_page is not None:
                            # Suggest a secondary mapping from GSC co-occurrence if none exists
                            existing_links = await self._keywords.list_page_keywords(
                                session, tenant_id=tenant_id, site_id=site_id
                            )
                            already = any(
                                lnk.page_id == matched_page.id and lnk.keyword_id == kw.id
                                for lnk in existing_links
                            )
                            if not already and r.impressions >= 10:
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

                    await self._intel.add_sync_history(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        sync_job_id=job.id,
                        provider="gsc",
                        action="fetch_performance",
                        status="success",
                        records_read=len(rows),
                        records_written=metrics_written,
                        details={"new_keywords": new_kws, "period": f"{start_dt}..{end_dt}"},
                    )
                    if gsc_int is not None:
                        gsc_int.status = "connected"
                        gsc_int.last_checked_at = utcnow()
                        gsc_int.last_error = None
                else:
                    await self._intel.add_sync_history(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        sync_job_id=job.id,
                        provider="gsc",
                        action="fetch_performance",
                        status="warning",
                        records_read=0,
                        records_written=0,
                        details={"reason": "gsc_not_configured"},
                    )

            job.status = "completed" if not errors else "partial"
            job.items_discovered = discovered
            job.items_upserted = upserted
            job.finished_at = utcnow()
            site.last_sync_at = job.finished_at

            await event_bus.publish(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                event_type=DomainEventType.SITE_SYNC_COMPLETED,
                aggregate_type="sync_job",
                aggregate_id=job.id,
                payload={"discovered": discovered, "upserted": upserted},
                actor=actor,
            )
            await session.flush()
            return job
        except Exception as exc:
            job.status = "failed"
            job.error_message = str(exc)
            job.finished_at = utcnow()
            await self._intel.add_sync_history(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                sync_job_id=job.id,
                provider="sync",
                action=job_type,
                status="error",
                records_read=discovered,
                records_written=upserted,
                details={"error": str(exc)},
            )
            await event_bus.publish(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                event_type=DomainEventType.SITE_SYNC_FAILED,
                aggregate_type="sync_job",
                aggregate_id=job.id,
                payload={"error": str(exc)},
                actor=actor,
            )
            await session.flush()
            return job
