"""Repository for SearchIntents, Clusters, SyncJobs, Analysis, Recommendations, and Events."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from icpe.db.models import (
    AnalysisResult,
    ClusterVersion,
    DomainEvent,
    Recommendation,
    SearchIntentRecord,
    SyncHistory,
    SyncJob,
    TopicCluster,
)


class IntelligenceRepository:
    async def list_intents(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> list[SearchIntentRecord]:
        res = await session.execute(
            select(SearchIntentRecord)
            .where(
                SearchIntentRecord.tenant_id == tenant_id,
                SearchIntentRecord.site_id == site_id,
            )
            .order_by(SearchIntentRecord.confidence.asc())
        )
        return list(res.scalars().all())

    async def list_clusters(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> list[TopicCluster]:
        res = await session.execute(
            select(TopicCluster)
            .options(selectinload(TopicCluster.keywords))
            .where(TopicCluster.tenant_id == tenant_id, TopicCluster.site_id == site_id)
            .order_by(TopicCluster.created_at.asc())
        )
        return list(res.scalars().all())

    async def list_cluster_versions(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> list[ClusterVersion]:
        res = await session.execute(
            select(ClusterVersion)
            .where(ClusterVersion.tenant_id == tenant_id, ClusterVersion.site_id == site_id)
            .order_by(ClusterVersion.version.desc())
        )
        return list(res.scalars().all())

    async def list_sync_jobs(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> list[SyncJob]:
        res = await session.execute(
            select(SyncJob)
            .options(selectinload(SyncJob.history_entries))
            .where(SyncJob.tenant_id == tenant_id, SyncJob.site_id == site_id)
            .order_by(SyncJob.created_at.desc())
            .limit(50)
        )
        return list(res.scalars().all())

    async def list_analysis_results(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        analysis_type: str | None = None,
    ) -> list[AnalysisResult]:
        q = select(AnalysisResult).where(
            AnalysisResult.tenant_id == tenant_id,
            AnalysisResult.site_id == site_id,
        )
        if analysis_type:
            q = q.where(AnalysisResult.analysis_type == analysis_type)
        q = q.order_by(AnalysisResult.score.desc(), AnalysisResult.created_at.desc())
        res = await session.execute(q)
        return list(res.scalars().all())

    async def list_recommendations(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> list[Recommendation]:
        res = await session.execute(
            select(Recommendation)
            .where(Recommendation.tenant_id == tenant_id, Recommendation.site_id == site_id)
            .order_by(Recommendation.confidence.desc(), Recommendation.created_at.desc())
        )
        return list(res.scalars().all())

    async def list_events(
        self, session: AsyncSession, *, tenant_id: str, site_id: str | None = None
    ) -> list[DomainEvent]:
        q = select(DomainEvent).where(DomainEvent.tenant_id == tenant_id)
        if site_id is not None:
            q = q.where(DomainEvent.site_id == site_id)
        q = q.order_by(DomainEvent.occurred_at.desc()).limit(100)
        res = await session.execute(q)
        return list(res.scalars().all())

    async def add_sync_history(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        sync_job_id: str,
        provider: str,
        action: str,
        status: str,
        records_read: int,
        records_written: int,
        details: dict[str, Any] | None = None,
    ) -> SyncHistory:
        entry = SyncHistory(
            tenant_id=tenant_id,
            site_id=site_id,
            sync_job_id=sync_job_id,
            provider=provider,
            action=action,
            status=status,
            records_read=records_read,
            records_written=records_written,
            details_json=details or {},
        )
        session.add(entry)
        await session.flush()
        return entry
