"""Topic clustering service with versioned history & deterministic undo."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import ClusterVersion, Keyword, TopicCluster
from icpe.events import DomainEventType, event_bus
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError
from icpe.repositories.intelligence import IntelligenceRepository
from icpe.repositories.keywords import KeywordRepository, normalize_keyword

_STOP_WORDS = {
    "خرید",
    "قیمت",
    "بهترین",
    "راهنمای",
    "انتخاب",
    "مقایسه",
    "نحوه",
    "ارزان",
    "انواع",
    "سفارش",
    "آنلاین",
    "بررسی",
    "در",
    "با",
    "و",
    "از",
    "برای",
    "the",
    "best",
    "buy",
    "how",
    "to",
    "for",
    "of",
}


def _topic_tokens(keyword: str) -> list[str]:
    norm = normalize_keyword(keyword)
    tokens = [t for t in re.split(r"[\s\-_]+", norm) if len(t) > 1 and t not in _STOP_WORDS]
    return tokens or [norm]


class ClusteringService:
    def __init__(
        self,
        *,
        keyword_repo: KeywordRepository,
        intel_repo: IntelligenceRepository,
    ) -> None:
        self._keywords = keyword_repo
        self._intel = intel_repo

    async def _capture_snapshot(
        self, session: AsyncSession, *, tenant_id: str, site_id: str
    ) -> tuple[int, dict[str, Any]]:
        clusters = await self._intel.list_clusters(session, tenant_id=tenant_id, site_id=site_id)
        keywords = await self._keywords.list_keywords(session, tenant_id=tenant_id, site_id=site_id)
        versions = await self._intel.list_cluster_versions(
            session, tenant_id=tenant_id, site_id=site_id
        )
        current_ver = versions[0].version if versions else 1
        snapshot = {
            "clusters": [
                {
                    "id": c.id,
                    "name": c.name,
                    "primary_topic": c.primary_topic,
                    "confidence": c.confidence,
                    "status": c.status,
                    "version": c.version,
                    "source_type": c.source_type,
                }
                for c in clusters
            ],
            "keyword_clusters": {k.id: k.cluster_id for k in keywords},
        }
        return current_ver, snapshot

    async def _record_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        prev_version: int,
        snapshot: dict[str, Any],
        action: str,
        summary: str,
        actor: str,
    ) -> int:
        next_ver = prev_version + 1
        session.add(
            ClusterVersion(
                tenant_id=tenant_id,
                site_id=site_id,
                version=next_ver,
                action=action,
                summary=summary,
                snapshot_json=snapshot,
                actor=actor,
            )
        )
        await session.flush()
        await event_bus.publish(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            event_type=DomainEventType.CLUSTER_UPDATED,
            aggregate_type="topic_cluster",
            aggregate_id=site_id,
            payload={"version": next_ver, "action": action, "summary": summary},
            actor=actor,
        )
        return next_ver

    async def auto_cluster_unassigned(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        actor: str = "system",
    ) -> int:
        keywords = await self._keywords.list_keywords(session, tenant_id=tenant_id, site_id=site_id)
        unassigned = [k for k in keywords if k.cluster_id is None and k.status != "ignored"]
        if not unassigned:
            return 0

        prev_ver, snapshot = await self._capture_snapshot(
            session, tenant_id=tenant_id, site_id=site_id
        )
        existing_clusters = await self._intel.list_clusters(
            session, tenant_id=tenant_id, site_id=site_id
        )
        by_topic: dict[str, TopicCluster] = {
            normalize_keyword(c.primary_topic): c for c in existing_clusters
        }

        groups: dict[str, list[Keyword]] = {}
        for kw in unassigned:
            tokens = _topic_tokens(kw.display_keyword)
            stem = " ".join(tokens[:2]) if len(tokens) >= 2 else tokens[0]
            groups.setdefault(stem, []).append(kw)

        created_count = 0
        for stem, group_kws in groups.items():
            cluster = by_topic.get(stem)
            if cluster is None:
                cluster = TopicCluster(
                    tenant_id=tenant_id,
                    site_id=site_id,
                    name=stem,
                    primary_topic=stem,
                    confidence=0.72 if len(group_kws) > 1 else 0.55,
                    status="suggested",
                    version=prev_ver + 1,
                    source_type="heuristic",
                )
                session.add(cluster)
                await session.flush()
                by_topic[stem] = cluster
                created_count += 1
            for kw in group_kws:
                kw.cluster_id = cluster.id

        await session.flush()
        await self._record_version(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            prev_version=prev_ver,
            snapshot=snapshot,
            action="auto_cluster",
            summary=f"Auto-clustered {len(unassigned)} keywords into {created_count} new clusters",
            actor=actor,
        )
        return created_count

    async def create_cluster(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        name: str,
        primary_topic: str,
        actor: str,
    ) -> TopicCluster:
        prev_ver, snapshot = await self._capture_snapshot(
            session, tenant_id=tenant_id, site_id=site_id
        )
        cluster = TopicCluster(
            tenant_id=tenant_id,
            site_id=site_id,
            name=name.strip(),
            primary_topic=(primary_topic.strip() or name.strip()),
            confidence=1.0,
            status="suggested",
            version=prev_ver + 1,
            source_type="human",
        )
        session.add(cluster)
        await session.flush()
        await self._record_version(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            prev_version=prev_ver,
            snapshot=snapshot,
            action="create",
            summary=f"Created cluster '{cluster.name}'",
            actor=actor,
        )
        return cluster

    async def move_keyword(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        keyword_id: str,
        to_cluster_id: str,
        actor: str,
    ) -> None:
        kw = await self._keywords.get_keyword(
            session, tenant_id=tenant_id, site_id=site_id, keyword_id=keyword_id
        )
        res = await session.execute(
            select(TopicCluster).where(
                TopicCluster.id == to_cluster_id,
                TopicCluster.tenant_id == tenant_id,
                TopicCluster.site_id == site_id,
            )
        )
        target = res.scalar_one_or_none()
        if target is None:
            raise EntityNotFoundError(f"Cluster '{to_cluster_id}' not found")
        if kw.cluster_id == target.id:
            return

        prev_ver, snapshot = await self._capture_snapshot(
            session, tenant_id=tenant_id, site_id=site_id
        )
        kw.cluster_id = target.id
        await session.flush()
        await self._record_version(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            prev_version=prev_ver,
            snapshot=snapshot,
            action="move",
            summary=f"Moved '{kw.display_keyword}' -> '{target.name}'",
            actor=actor,
        )

    async def merge_clusters(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        cluster_ids: list[str],
        name: str,
        actor: str,
    ) -> TopicCluster:
        unique_ids = list(dict.fromkeys(cluster_ids))
        if len(unique_ids) < 2:
            raise ValidationConflictError("At least 2 clusters are required to merge")

        clusters = await self._intel.list_clusters(session, tenant_id=tenant_id, site_id=site_id)
        by_id = {c.id: c for c in clusters}
        selected = [by_id[cid] for cid in unique_ids if cid in by_id]
        if len(selected) < 2:
            raise EntityNotFoundError("One or more clusters not found in site")

        prev_ver, snapshot = await self._capture_snapshot(
            session, tenant_id=tenant_id, site_id=site_id
        )
        keeper = selected[0]
        rest = selected[1:]
        rest_ids = {c.id for c in rest}

        keeper.name = name.strip()
        keeper.status = "suggested"
        keeper.version = prev_ver + 1

        keywords = await self._keywords.list_keywords(session, tenant_id=tenant_id, site_id=site_id)
        for kw in keywords:
            if kw.cluster_id in rest_ids:
                kw.cluster_id = keeper.id
        for c in rest:
            await session.delete(c)
        await session.flush()

        await self._record_version(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            prev_version=prev_ver,
            snapshot=snapshot,
            action="merge",
            summary=f"Merged {len(selected)} clusters into '{keeper.name}'",
            actor=actor,
        )
        return keeper

    async def split_cluster(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        cluster_id: str,
        keyword_ids: list[str],
        name: str,
        actor: str,
    ) -> TopicCluster:
        res = await session.execute(
            select(TopicCluster).where(
                TopicCluster.id == cluster_id,
                TopicCluster.tenant_id == tenant_id,
                TopicCluster.site_id == site_id,
            )
        )
        src = res.scalar_one_or_none()
        if src is None:
            raise EntityNotFoundError(f"Cluster '{cluster_id}' not found")

        keywords = await self._keywords.list_keywords(session, tenant_id=tenant_id, site_id=site_id)
        src_kws = [k for k in keywords if k.cluster_id == src.id]
        moving = [k for k in src_kws if k.id in set(keyword_ids)]
        if not moving or len(moving) == len(src_kws):
            raise ValidationConflictError(
                "Split requires selecting at least 1 and fewer than all keywords in the cluster"
            )

        prev_ver, snapshot = await self._capture_snapshot(
            session, tenant_id=tenant_id, site_id=site_id
        )
        new_cluster = TopicCluster(
            tenant_id=tenant_id,
            site_id=site_id,
            name=name.strip(),
            primary_topic=src.primary_topic,
            confidence=src.confidence,
            status="suggested",
            version=prev_ver + 1,
            source_type="human",
        )
        session.add(new_cluster)
        await session.flush()
        for kw in moving:
            kw.cluster_id = new_cluster.id
        await session.flush()

        await self._record_version(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            prev_version=prev_ver,
            snapshot=snapshot,
            action="split",
            summary=f"Split {len(moving)} keywords from '{src.name}' into '{new_cluster.name}'",
            actor=actor,
        )
        return new_cluster

    async def undo_last(self, session: AsyncSession, *, tenant_id: str, site_id: str) -> int:
        versions = await self._intel.list_cluster_versions(
            session, tenant_id=tenant_id, site_id=site_id
        )
        if not versions:
            raise ValidationConflictError("No cluster history available to undo")

        latest = versions[0]
        snapshot = latest.snapshot_json or {}
        snap_clusters = snapshot.get("clusters", [])
        kw_map: dict[str, str | None] = snapshot.get("keyword_clusters", {})

        # Detach keywords first so deleting recreated/split clusters never fails FK
        keywords = await self._keywords.list_keywords(session, tenant_id=tenant_id, site_id=site_id)
        for kw in keywords:
            kw.cluster_id = None
        await session.flush()

        current_clusters = await self._intel.list_clusters(
            session, tenant_id=tenant_id, site_id=site_id
        )
        for c in current_clusters:
            await session.delete(c)
        await session.flush()

        for cdata in snap_clusters:
            session.add(
                TopicCluster(
                    id=cdata["id"],
                    tenant_id=tenant_id,
                    site_id=site_id,
                    name=cdata["name"],
                    primary_topic=cdata["primary_topic"],
                    confidence=float(cdata["confidence"]),
                    status=cdata["status"],
                    version=int(cdata["version"]),
                    source_type=cdata.get("source_type", "heuristic"),
                )
            )
        await session.flush()

        valid_cluster_ids = {c["id"] for c in snap_clusters}
        for kw in keywords:
            restored_cid = kw_map.get(kw.id)
            kw.cluster_id = restored_cid if restored_cid in valid_cluster_ids else None

        await session.delete(latest)
        await session.flush()
        return max(1, latest.version - 1)
