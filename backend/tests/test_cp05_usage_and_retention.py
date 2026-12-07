"""PostgreSQL integration tests for CP05-PR2: Media Usage Tracking & Retention Sweeper."""

from __future__ import annotations

import asyncio
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from icpe.db.media_models import MediaAsset, MediaAssetUsage, MediaAuditEvent
from icpe.db.models import ContentBrief, ContentProject, Site, Tenant
from icpe.db.session import open_tenant_session
from icpe.integrations.object_storage import InMemoryObjectStorage, ObjectStorageError
from icpe.repositories.articles import ArticleRepository
from icpe.repositories.base import ValidationConflictError
from icpe.repositories.media import MediaRepository
from icpe.schemas.articles import (
    ArticleUpdateRequest,
    HeadingBlock,
    ImageBlock,
    ParagraphBlock,
)
from icpe.services.article_service import ArticleService
from icpe.services.gutenberg import serialize_gutenberg_blocks
from icpe.services.media_service import (
    MediaProcessingWorker,
    MediaRetentionSweeper,
    MediaService,
)


def _make_png(
    width: int = 32, height: int = 32, color: tuple[int, int, int] = (40, 90, 140)
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


async def _seed_project_and_brief(
    factory: async_sessionmaker[AsyncSession],
    *,
    tenant_id: str,
    suffix: str,
) -> tuple[str, str, str]:
    site_id = f"site_{suffix}"
    proj_id = f"proj_{suffix}"
    brief_id = f"brief_{suffix}"
    async with factory() as s:
        s.add(Tenant(id=tenant_id, name=f"Tenant {suffix}", status="active"))
        await s.flush()
        s.add(
            Site(
                id=site_id,
                tenant_id=tenant_id,
                domain=f"{suffix}.example.com",
                name=f"Site {suffix}",
                cms_type="wordpress",
                base_url=f"https://{suffix}.example.com",
            )
        )
        await s.flush()
        s.add(
            ContentProject(
                id=proj_id,
                tenant_id=tenant_id,
                site_id=site_id,
                title=f"Topic {suffix}",
                slug=f"topic-{suffix}",
                language="fa",
                status="brief_approved",
            )
        )
        await s.flush()
        s.add(
            ContentBrief(
                id=brief_id,
                tenant_id=tenant_id,
                project_id=proj_id,
                site_id=site_id,
                version=1,
                status="approved",
                eligible_for_production=True,
                brief_json={"title": f"Brief {suffix}", "outline": []},
            )
        )
        await s.commit()
    return site_id, proj_id, brief_id


@pytest.mark.asyncio
async def test_article_usage_tracking_idempotency_immutability_and_tenant_isolation(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    store = InMemoryObjectStorage()
    media_svc = MediaService(storage=store)
    media_repo = MediaRepository()
    art_repo = ArticleRepository()

    t1 = f"ten-u1-{uuid.uuid4().hex[:6]}"
    t2 = f"ten-u2-{uuid.uuid4().hex[:6]}"
    site1, proj1, brief1 = await _seed_project_and_brief(factory, tenant_id=t1, suffix=t1[-6:])
    _site2, _proj2, _brief2 = await _seed_project_and_brief(factory, tenant_id=t2, suffix=t2[-6:])

    async with open_tenant_session(t1, session_factory=factory) as s:
        a1 = await media_svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="hero.png", data=_make_png(32, 32, (10, 20, 30))
        )
    async with open_tenant_session(t2, session_factory=factory) as s:
        other_asset = await media_svc.upload_asset(
            s,
            tenant_id=t2,
            actor="ed-2",
            filename="other.png",
            data=_make_png(34, 34, (40, 50, 60)),
        )

    # Create v1 article with external image + media_asset_id image
    blocks_v1 = [
        HeadingBlock(level=2, content="عنوان"),
        ImageBlock(src="https://cdn.example.com/external.jpg", alt="ext"),
        ImageBlock(media_asset_id=a1.id, alt="internal"),
    ]
    blocks_v1_dicts = [b.model_dump() for b in blocks_v1]
    html_v1 = serialize_gutenberg_blocks(blocks_v1)
    assert f'data-media-asset-id="{a1.id}"' in html_v1

    async with open_tenant_session(t1, session_factory=factory) as s:
        art_v1 = await art_repo.create_article(
            s,
            tenant_id=t1,
            project_id=proj1,
            site_id=site1,
            brief_id=brief1,
            version=1,
            title="مقاله ۱",
            slug="article-1",
            excerpt=None,
            language="fa",
            blocks_json=blocks_v1_dicts,
            serialized_html=html_v1,
            word_count=10,
            ai_provider_name=None,
            ai_model_key=None,
            ai_correlation_id=None,
            input_tokens=None,
            output_tokens=None,
            measured_cost_usd=None,
            estimated_cost_usd=None,
            cost_basis="unknown",
        )
        inserted = await media_repo.sync_article_usages(
            s,
            tenant_id=t1,
            project_id=proj1,
            article_id=art_v1.id,
            article_version=art_v1.version,
            blocks_json=blocks_v1_dicts,
        )
        assert inserted == 1
        # Idempotent retry does not duplicate usage rows
        inserted_again = await media_repo.sync_article_usages(
            s,
            tenant_id=t1,
            project_id=proj1,
            article_id=art_v1.id,
            article_version=art_v1.version,
            blocks_json=blocks_v1_dicts,
        )
        assert inserted_again == 0
        await s.commit()

    # Cross-tenant media_asset_id must be rejected
    async with open_tenant_session(t1, session_factory=factory) as s:
        with pytest.raises(ValidationConflictError):
            await media_repo.sync_article_usages(
                s,
                tenant_id=t1,
                project_id=proj1,
                article_id=art_v1.id,
                article_version=99,
                blocks_json=[ImageBlock(media_asset_id=other_asset.id).model_dump()],
            )
        await s.rollback()

    # Create v2 via ArticleService.update_article removing a1 -> v1 usage row is preserved!
    from types import SimpleNamespace
    from typing import cast

    from icpe.ai.router import TaskRouter
    from icpe.repositories.projects import ContentProjectRepository

    art_svc = ArticleService(
        project_repo=ContentProjectRepository(),
        article_repo=art_repo,
        task_router=cast(TaskRouter, SimpleNamespace()),
    )
    async with open_tenant_session(t1, session_factory=factory) as s:
        art_v2 = await art_svc.update_article(
            s,
            tenant_id=t1,
            project_id=proj1,
            article_id=art_v1.id,
            body=ArticleUpdateRequest(
                title="مقاله ۲",
                blocks=[
                    ParagraphBlock(content="متن جدید"),
                    ImageBlock(src="https://cdn.example.com/only-external.jpg", alt="ext2"),
                ],
            ),
            actor="ed-1",
        )
        await s.commit()
        assert art_v2.version == 2

    async with open_tenant_session(t1, session_factory=factory) as s:
        usages = (
            (
                await s.execute(
                    select(MediaAssetUsage).where(
                        MediaAssetUsage.tenant_id == t1,
                        MediaAssetUsage.media_asset_id == a1.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(usages) == 1
        assert usages[0].article_id == art_v1.id
        assert usages[0].article_version == 1
        assert usages[0].block_index == 2


@pytest.mark.asyncio
async def test_protected_deletion_409_vs_historical_usage_soft_delete(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    store = InMemoryObjectStorage()
    media_svc = MediaService(storage=store)
    media_repo = MediaRepository()
    art_repo = ArticleRepository()

    t1 = f"ten-prot-{uuid.uuid4().hex[:6]}"
    site1, proj1, brief1 = await _seed_project_and_brief(factory, tenant_id=t1, suffix=t1[-6:])

    async with open_tenant_session(t1, session_factory=factory) as s:
        asset = await media_svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="prot.png", data=_make_png(30, 30)
        )

    blocks = [ImageBlock(media_asset_id=asset.id, alt="p").model_dump()]
    async with open_tenant_session(t1, session_factory=factory) as s:
        art_v1 = await art_repo.create_article(
            s,
            tenant_id=t1,
            project_id=proj1,
            site_id=site1,
            brief_id=brief1,
            version=1,
            title="V1",
            slug="v1",
            excerpt=None,
            language="fa",
            blocks_json=blocks,
            serialized_html="<p>v1</p>",
            word_count=1,
            ai_provider_name=None,
            ai_model_key=None,
            ai_correlation_id=None,
            input_tokens=None,
            output_tokens=None,
            measured_cost_usd=None,
            estimated_cost_usd=None,
            cost_basis="unknown",
        )
        await media_repo.sync_article_usages(
            s,
            tenant_id=t1,
            project_id=proj1,
            article_id=art_v1.id,
            article_version=1,
            blocks_json=blocks,
        )
        await s.commit()

    # Latest draft revision blocks deletion with 409 Conflict
    async with open_tenant_session(t1, session_factory=factory) as s:
        with pytest.raises(HTTPException) as exc_info:
            await media_svc.delete_asset(s, tenant_id=t1, asset_id=asset.id, actor="ed-1")
        assert exc_info.value.status_code == 409

    # Even if v2 exists, if v1 is approved it STILL blocks deletion with 409
    async with open_tenant_session(t1, session_factory=factory) as s:
        art_v1_row = await art_repo.get_article(
            s, tenant_id=t1, project_id=proj1, article_id=art_v1.id
        )
        art_v1_row.status = "approved"
        art_v1_row.ready_for_handoff = True
        await art_repo.create_article(
            s,
            tenant_id=t1,
            project_id=proj1,
            site_id=site1,
            brief_id=brief1,
            version=2,
            title="V2",
            slug="v2",
            excerpt=None,
            language="fa",
            blocks_json=[ParagraphBlock(content="no img").model_dump()],
            serialized_html="<p>no img</p>",
            word_count=2,
            ai_provider_name=None,
            ai_model_key=None,
            ai_correlation_id=None,
            input_tokens=None,
            output_tokens=None,
            measured_cost_usd=None,
            estimated_cost_usd=None,
            cost_basis="unknown",
        )
        await s.commit()

    async with open_tenant_session(t1, session_factory=factory) as s:
        with pytest.raises(HTTPException) as exc_info2:
            await media_svc.delete_asset(s, tenant_id=t1, asset_id=asset.id, actor="ed-1")
        assert exc_info2.value.status_code == 409

    # Once v1 is a superseded historical draft (not approved/pending/latest), soft-delete succeeds
    # and historical media_asset_usages row is preserved.
    async with open_tenant_session(t1, session_factory=factory) as s:
        art_v1_row = await art_repo.get_article(
            s, tenant_id=t1, project_id=proj1, article_id=art_v1.id
        )
        art_v1_row.status = "draft"
        art_v1_row.ready_for_handoff = False
        await s.commit()

    async with open_tenant_session(t1, session_factory=factory) as s:
        await media_svc.delete_asset(s, tenant_id=t1, asset_id=asset.id, actor="ed-1")

    async with open_tenant_session(t1, session_factory=factory) as s:
        hist_usages = (
            (
                await s.execute(
                    select(MediaAssetUsage).where(
                        MediaAssetUsage.tenant_id == t1,
                        MediaAssetUsage.media_asset_id == asset.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(hist_usages) == 1
        assert hist_usages[0].article_version == 1


@pytest.mark.asyncio
async def test_historical_usage_blocks_permanent_purge_and_claim_finalize_race(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    store = InMemoryObjectStorage()
    media_svc = MediaService(storage=store)
    media_repo = MediaRepository()
    art_repo = ArticleRepository()
    now = datetime.now(UTC)
    bucket = media_svc._settings.minio_bucket

    t1 = f"ten-histpurge-{uuid.uuid4().hex[:6]}"
    site1, proj1, brief1 = await _seed_project_and_brief(factory, tenant_id=t1, suffix=t1[-6:])

    async with open_tenant_session(t1, session_factory=factory) as s:
        hist_asset = await media_svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="hist.png", data=_make_png(32, 32, (5, 10, 15))
        )
        zero_asset = await media_svc.upload_asset(
            s,
            tenant_id=t1,
            actor="ed-1",
            filename="zero.png",
            data=_make_png(34, 34, (25, 30, 35)),
        )

    # Process both so original + web.webp + thumb.webp exist in MinIO
    worker = MediaProcessingWorker(session_factory=factory, storage=store)
    assert await worker.poll_once() == 2

    # Attach hist_asset to v1, then supersede with v2 so v1 is historical-only
    blocks_v1 = [ImageBlock(media_asset_id=hist_asset.id, alt="h").model_dump()]
    async with open_tenant_session(t1, session_factory=factory) as s:
        art_v1 = await art_repo.create_article(
            s,
            tenant_id=t1,
            project_id=proj1,
            site_id=site1,
            brief_id=brief1,
            version=1,
            title="V1",
            slug="v1",
            excerpt=None,
            language="fa",
            blocks_json=blocks_v1,
            serialized_html="<p>v1</p>",
            word_count=1,
            ai_provider_name=None,
            ai_model_key=None,
            ai_correlation_id=None,
            input_tokens=None,
            output_tokens=None,
            measured_cost_usd=None,
            estimated_cost_usd=None,
            cost_basis="unknown",
        )
        await media_repo.sync_article_usages(
            s,
            tenant_id=t1,
            project_id=proj1,
            article_id=art_v1.id,
            article_version=1,
            blocks_json=blocks_v1,
        )
        await art_repo.create_article(
            s,
            tenant_id=t1,
            project_id=proj1,
            site_id=site1,
            brief_id=brief1,
            version=2,
            title="V2",
            slug="v2",
            excerpt=None,
            language="fa",
            blocks_json=[ParagraphBlock(content="v2").model_dump()],
            serialized_html="<p>v2</p>",
            word_count=1,
            ai_provider_name=None,
            ai_model_key=None,
            ai_correlation_id=None,
            input_tokens=None,
            output_tokens=None,
            measured_cost_usd=None,
            estimated_cost_usd=None,
            cost_basis="unknown",
        )
        await s.commit()

    # Soft-delete both hist_asset (historical-only usage) and zero_asset (zero usages)
    async with open_tenant_session(t1, session_factory=factory) as s:
        await media_svc.delete_asset(s, tenant_id=t1, asset_id=hist_asset.id, actor="ed-1")
        await media_svc.delete_asset(s, tenant_id=t1, asset_id=zero_asset.id, actor="ed-1")

    # Age both past the 7-day retention window
    async with open_tenant_session(t1, session_factory=factory) as s:
        for aid in (hist_asset.id, zero_asset.id):
            row = (await s.execute(select(MediaAsset).where(MediaAsset.id == aid))).scalar_one()
            row.deleted_at = now - timedelta(days=8)
        await s.commit()

    sweeper = MediaRetentionSweeper(session_factory=factory, storage=store, worker_id="sw-hist")
    # Only zero_asset is purged; hist_asset is retained because historical usage > 0
    assert await sweeper.sweep_once(now=now) == 1
    assert await sweeper.sweep_asset(tenant_id=t1, asset_id=hist_asset.id, now=now) is False

    # hist_asset DB row, historical usage row, and all MinIO objects remain intact
    assert (bucket, f"tenants/{t1}/assets/{hist_asset.id}/original.png") in store._objects
    assert (bucket, f"tenants/{t1}/assets/{hist_asset.id}/web.webp") in store._objects
    assert (bucket, f"tenants/{t1}/assets/{hist_asset.id}/thumb.webp") in store._objects
    assert (bucket, f"tenants/{t1}/assets/{zero_asset.id}/original.png") not in store._objects
    assert (bucket, f"tenants/{t1}/assets/{zero_asset.id}/web.webp") not in store._objects
    assert (bucket, f"tenants/{t1}/assets/{zero_asset.id}/thumb.webp") not in store._objects

    async with open_tenant_session(t1, session_factory=factory) as s:
        assert (
            await s.execute(select(MediaAsset).where(MediaAsset.id == hist_asset.id))
        ).scalar_one_or_none() is not None
        assert (
            await s.execute(select(MediaAsset).where(MediaAsset.id == zero_asset.id))
        ).scalar_one_or_none() is None
        assert await media_repo.count_all_usages(s, tenant_id=t1, asset_id=hist_asset.id) == 1

    # Simulate a usage appearing between claim_asset_for_sweep and finalize_asset_purge
    async with open_tenant_session(t1, session_factory=factory) as s:
        race_asset = await media_svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="race.png", data=_make_png(36, 36, (40, 45, 50))
        )
    assert await worker.poll_once() == 1
    async with open_tenant_session(t1, session_factory=factory) as s:
        await media_svc.delete_asset(s, tenant_id=t1, asset_id=race_asset.id, actor="ed-1")
    async with open_tenant_session(t1, session_factory=factory) as s:
        r_row = (
            await s.execute(select(MediaAsset).where(MediaAsset.id == race_asset.id))
        ).scalar_one()
        r_row.deleted_at = now - timedelta(days=8)
        await s.commit()

    lease_tag = "sweep:test-race"
    async with open_tenant_session(t1, session_factory=factory) as s:
        claimed = await media_repo.claim_asset_for_sweep(
            s,
            tenant_id=t1,
            asset_id=race_asset.id,
            lease_tag=lease_tag,
            failed_cutoff=now - timedelta(hours=24),
            deleted_cutoff=now - timedelta(days=7),
            stale_deleting_cutoff=now - timedelta(seconds=120),
            orphan_cutoff=now - timedelta(hours=24),
            now=now,
        )
        assert claimed is not None
        # Usage row appears after claim, before finalize_asset_purge
        s.add(
            MediaAssetUsage(
                id=f"mau_{uuid.uuid4().hex[:12]}",
                tenant_id=t1,
                media_asset_id=race_asset.id,
                project_id=proj1,
                article_id=art_v1.id,
                article_version=2,
                block_index=0,
            )
        )
        await s.commit()

    async with open_tenant_session(t1, session_factory=factory) as s:
        purged = await media_repo.finalize_asset_purge(
            s,
            tenant_id=t1,
            asset_id=race_asset.id,
            lease_tag=lease_tag,
            actor="sw-hist",
            details_json={},
        )
        assert purged is False
        await s.commit()

    async with open_tenant_session(t1, session_factory=factory) as s:
        r_after = (
            await s.execute(select(MediaAsset).where(MediaAsset.id == race_asset.id))
        ).scalar_one()
        assert r_after.status == "archived"
        assert await media_repo.count_all_usages(s, tenant_id=t1, asset_id=race_asset.id) == 1


@pytest.mark.asyncio
async def test_retention_sweeper_failed_24h_deleted_7d_orphan_partial_failure_and_concurrency(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    class FlakyDeleteStorage(InMemoryObjectStorage):
        def __init__(self) -> None:
            super().__init__()
            self.fail_key_once: str | None = None

        async def delete_object(self, *, bucket: str, object_key: str) -> None:
            if self.fail_key_once and object_key == self.fail_key_once:
                self.fail_key_once = None
                raise ObjectStorageError("transient MinIO delete failure")
            await super().delete_object(bucket=bucket, object_key=object_key)

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    store = FlakyDeleteStorage()
    media_svc = MediaService(storage=store)
    media_repo = MediaRepository()
    now = datetime.now(UTC)

    t1 = f"ten-sw1-{uuid.uuid4().hex[:6]}"
    t2 = f"ten-sw2-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add_all(
            [
                Tenant(id=t1, name="Sweep1", status="active"),
                Tenant(id=t2, name="Sweep2", status="active"),
            ]
        )
        await s.commit()

    # 1. Ready + soft-deleted asset (both > 7d and < 7d)
    async with open_tenant_session(t1, session_factory=factory) as s:
        del_old = await media_svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="old_del.png", data=_make_png(32, 32, (1, 2, 3))
        )
        del_recent = await media_svc.upload_asset(
            s,
            tenant_id=t1,
            actor="ed-1",
            filename="recent_del.png",
            data=_make_png(33, 33, (4, 5, 6)),
        )
        failed_old = await media_svc.upload_asset(
            s,
            tenant_id=t1,
            actor="ed-1",
            filename="failed_old.png",
            data=_make_png(34, 34, (7, 8, 9)),
        )
        failed_recent = await media_svc.upload_asset(
            s,
            tenant_id=t1,
            actor="ed-1",
            filename="failed_recent.png",
            data=_make_png(35, 35, (10, 11, 12)),
        )

    # Process del_old so it has both original + web.webp + thumb.webp
    worker = MediaProcessingWorker(session_factory=factory, storage=store)
    assert await worker.poll_once() >= 1

    # Soft-delete del_old and del_recent; age del_old past 7d, failed_old past 24h
    async with open_tenant_session(t1, session_factory=factory) as s:
        await media_svc.delete_asset(s, tenant_id=t1, asset_id=del_old.id, actor="ed-1")
        await media_svc.delete_asset(s, tenant_id=t1, asset_id=del_recent.id, actor="ed-1")

    async with open_tenant_session(t1, session_factory=factory) as s:
        r_old = (
            await s.execute(select(MediaAsset).where(MediaAsset.id == del_old.id))
        ).scalar_one()
        r_old.deleted_at = now - timedelta(days=8)
        r_f_old = (
            await s.execute(select(MediaAsset).where(MediaAsset.id == failed_old.id))
        ).scalar_one()
        r_f_old.status = "failed"
        r_f_old.updated_at = now - timedelta(hours=25)
        r_f_rec = (
            await s.execute(select(MediaAsset).where(MediaAsset.id == failed_recent.id))
        ).scalar_one()
        r_f_rec.status = "failed"
        r_f_rec.updated_at = now - timedelta(hours=2)

        # Orphaned uploading asset (>24h, no active job)
        orphan, _ = await media_repo.create_asset_idempotent(
            s,
            asset_id="med_orphan_1",
            tenant_id=t1,
            site_id=None,
            sha256_original="f" * 64,
            original_filename="orphan.png",
            mime_type="image/png",
            byte_size=123,
            width=10,
            height=10,
            storage_bucket=media_svc._settings.minio_bucket,
            original_object_key=f"tenants/{t1}/assets/med_orphan_1/original.png",
            title="orphan",
            alt_text="",
            caption="",
            category="general",
            tags=[],
        )
        orphan.status = "uploading"
        orphan.updated_at = now - timedelta(hours=26)
        await store.put_bytes(
            bucket=media_svc._settings.minio_bucket,
            object_key=orphan.original_object_key,
            data=b"orphan",
            content_type="image/png",
        )
        await s.commit()

    # Tenant 2 asset with >7d soft-delete must NOT be touched if we sweep only t1 asset or
    # stays isolated per tenant
    async with open_tenant_session(t2, session_factory=factory) as s:
        t2_asset = await media_svc.upload_asset(
            s, tenant_id=t2, actor="ed-2", filename="t2.png", data=_make_png(36, 36, (20, 30, 40))
        )
        await media_svc.delete_asset(s, tenant_id=t2, asset_id=t2_asset.id, actor="ed-2")

    # Simulate partial MinIO delete failure on del_old's thumb.webp first
    store.fail_key_once = f"tenants/{t1}/assets/{del_old.id}/thumb.webp"
    sweeper = MediaRetentionSweeper(session_factory=factory, storage=store, worker_id="sw-1")
    # del_old fails partial delete (stays deleting), failed_old and orphan succeed (2 purged)
    purged_first = await sweeper.sweep_once(now=now)
    assert purged_first == 2

    async with open_tenant_session(t1, session_factory=factory) as s:
        # del_old stays in status="deleting" with incomplete cleanup message
        r_old = (
            await s.execute(select(MediaAsset).where(MediaAsset.id == del_old.id))
        ).scalar_one()
        assert r_old.status == "deleting"
        assert "cleanup incomplete" in (r_old.error_message or "")
        # del_recent (<7d) and failed_recent (<24h) remain untouched
        assert (
            await s.execute(select(MediaAsset).where(MediaAsset.id == del_recent.id))
        ).scalar_one_or_none() is not None
        assert (
            await s.execute(select(MediaAsset).where(MediaAsset.id == failed_recent.id))
        ).scalar_one_or_none() is not None
        # failed_old and orphan were permanently purged, with audit events preserved
        assert (
            await s.execute(select(MediaAsset).where(MediaAsset.id == failed_old.id))
        ).scalar_one_or_none() is None
        assert (
            await s.execute(select(MediaAsset).where(MediaAsset.id == orphan.id))
        ).scalar_one_or_none() is None
        audits = (
            (
                await s.execute(
                    select(MediaAuditEvent).where(
                        MediaAuditEvent.tenant_id == t1,
                        MediaAuditEvent.media_asset_id.in_([failed_old.id, orphan.id]),
                        MediaAuditEvent.action == "delete",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(audits) == 2

    # Retry del_old after lease expiry (now + 130s) via two concurrent sweepers -> only 1 purges
    future_now = now + timedelta(seconds=130)
    sweeper2 = MediaRetentionSweeper(session_factory=factory, storage=store, worker_id="sw-2")
    results = await asyncio.gather(
        sweeper.sweep_asset(tenant_id=t1, asset_id=del_old.id, now=future_now),
        sweeper2.sweep_asset(tenant_id=t1, asset_id=del_old.id, now=future_now),
    )
    assert results.count(True) == 1
    bucket = media_svc._settings.minio_bucket
    assert (bucket, f"tenants/{t1}/assets/{del_old.id}/original.png") not in store._objects
    assert (bucket, f"tenants/{t1}/assets/{del_old.id}/web.webp") not in store._objects
    assert (bucket, f"tenants/{t1}/assets/{del_old.id}/thumb.webp") not in store._objects

    # Tenant 2's recent soft-deleted asset and MinIO object remain completely untouched
    assert (bucket, f"tenants/{t2}/assets/{t2_asset.id}/original.png") in store._objects


@pytest.mark.asyncio
async def test_usage_registration_vs_sweeper_locking_race(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    store = InMemoryObjectStorage()
    media_svc = MediaService(storage=store)
    media_repo = MediaRepository()
    art_repo = ArticleRepository()
    now = datetime.now(UTC)
    bucket = media_svc._settings.minio_bucket

    t1 = f"ten-urace-{uuid.uuid4().hex[:6]}"
    site1, proj1, brief1 = await _seed_project_and_brief(factory, tenant_id=t1, suffix=t1[-6:])

    # Case 1: Usage registration wins FOR KEY SHARE first -> sweeper skips & never deletes MinIO
    async with open_tenant_session(t1, session_factory=factory) as s:
        a1 = await media_svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="u1.png", data=_make_png(32, 32, (11, 22, 33))
        )
    worker = MediaProcessingWorker(session_factory=factory, storage=store)
    assert await worker.poll_once() == 1

    # Make a1 eligible for sweep (failed > 24h) while its MinIO objects exist
    async with open_tenant_session(t1, session_factory=factory) as s:
        a1_row = (await s.execute(select(MediaAsset).where(MediaAsset.id == a1.id))).scalar_one()
        a1_row.status = "failed"
        a1_row.updated_at = now - timedelta(hours=25)
        await s.commit()

    usage_locked = asyncio.Event()
    allow_usage_commit = asyncio.Event()

    async def _register_usage_tx() -> None:
        blocks = [ImageBlock(media_asset_id=a1.id, alt="u1").model_dump()]
        async with open_tenant_session(t1, session_factory=factory) as s:
            art = await art_repo.create_article(
                s,
                tenant_id=t1,
                project_id=proj1,
                site_id=site1,
                brief_id=brief1,
                version=1,
                title="U1",
                slug="u1",
                excerpt=None,
                language="fa",
                blocks_json=blocks,
                serialized_html="<p>u1</p>",
                word_count=1,
                ai_provider_name=None,
                ai_model_key=None,
                ai_correlation_id=None,
                input_tokens=None,
                output_tokens=None,
                measured_cost_usd=None,
                estimated_cost_usd=None,
                cost_basis="unknown",
            )
            await media_repo.sync_article_usages(
                s,
                tenant_id=t1,
                project_id=proj1,
                article_id=art.id,
                article_version=1,
                blocks_json=blocks,
            )
            usage_locked.set()
            await asyncio.wait_for(allow_usage_commit.wait(), timeout=5.0)
            await s.commit()

    reg_task = asyncio.create_task(_register_usage_tx())
    await asyncio.wait_for(usage_locked.wait(), timeout=5.0)

    sweeper = MediaRetentionSweeper(session_factory=factory, storage=store, worker_id="sw-urace")
    # While FOR KEY SHARE is held, sweeper skips the locked row
    assert await sweeper.sweep_asset(tenant_id=t1, asset_id=a1.id, now=now) is False
    allow_usage_commit.set()
    await reg_task

    # After commit, sweeper still refuses to purge because usage exists
    assert await sweeper.sweep_once(now=now) == 0
    assert (bucket, f"tenants/{t1}/assets/{a1.id}/original.png") in store._objects
    assert (bucket, f"tenants/{t1}/assets/{a1.id}/web.webp") in store._objects
    assert (bucket, f"tenants/{t1}/assets/{a1.id}/thumb.webp") in store._objects

    # Case 2: Sweeper wins FOR UPDATE first -> usage registration waits and fails safely
    async with open_tenant_session(t1, session_factory=factory) as s:
        a2 = await media_svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="u2.png", data=_make_png(34, 34, (44, 55, 66))
        )
    assert await worker.poll_once() == 1
    async with open_tenant_session(t1, session_factory=factory) as s:
        a2_row = (await s.execute(select(MediaAsset).where(MediaAsset.id == a2.id))).scalar_one()
        a2_row.status = "failed"
        a2_row.updated_at = now - timedelta(hours=25)
        await s.commit()

    sweep_claimed = asyncio.Event()
    allow_sweep_commit = asyncio.Event()

    async def _sweep_claim_tx() -> None:
        async with open_tenant_session(t1, session_factory=factory) as s:
            claimed = await media_repo.claim_asset_for_sweep(
                s,
                tenant_id=t1,
                asset_id=a2.id,
                lease_tag="sweep:race-2",
                failed_cutoff=now - timedelta(hours=24),
                deleted_cutoff=now - timedelta(days=7),
                stale_deleting_cutoff=now - timedelta(seconds=120),
                orphan_cutoff=now - timedelta(hours=24),
                now=now,
            )
            assert claimed is not None
            sweep_claimed.set()
            await asyncio.wait_for(allow_sweep_commit.wait(), timeout=5.0)
            await s.commit()

    claim_task = asyncio.create_task(_sweep_claim_tx())
    await asyncio.wait_for(sweep_claimed.wait(), timeout=5.0)

    async def _attempt_usage_registration() -> bool:
        blocks = [ImageBlock(media_asset_id=a2.id, alt="u2").model_dump()]
        async with open_tenant_session(t1, session_factory=factory) as s:
            try:
                art = await art_repo.create_article(
                    s,
                    tenant_id=t1,
                    project_id=proj1,
                    site_id=site1,
                    brief_id=brief1,
                    version=2,
                    title="U2",
                    slug="u2",
                    excerpt=None,
                    language="fa",
                    blocks_json=blocks,
                    serialized_html="<p>u2</p>",
                    word_count=1,
                    ai_provider_name=None,
                    ai_model_key=None,
                    ai_correlation_id=None,
                    input_tokens=None,
                    output_tokens=None,
                    measured_cost_usd=None,
                    estimated_cost_usd=None,
                    cost_basis="unknown",
                )
                await media_repo.sync_article_usages(
                    s,
                    tenant_id=t1,
                    project_id=proj1,
                    article_id=art.id,
                    article_version=2,
                    blocks_json=blocks,
                )
                await s.commit()
                return True
            except ValidationConflictError:
                await s.rollback()
                return False

    reg2_task = asyncio.create_task(_attempt_usage_registration())
    await asyncio.sleep(0.05)
    assert not reg2_task.done()  # Blocked on sweeper's FOR UPDATE lock
    allow_sweep_commit.set()
    await claim_task
    assert await reg2_task is False

    async with open_tenant_session(t1, session_factory=factory) as s:
        assert await media_repo.count_all_usages(s, tenant_id=t1, asset_id=a2.id) == 0


@pytest.mark.asyncio
async def test_expired_processing_worker_vs_sweeper_race_and_legitimate_retry(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from icpe.db.media_models import MediaProcessingJob

    worker_started = asyncio.Event()
    allow_worker_continue = asyncio.Event()

    class CoordinatedRaceStorage(InMemoryObjectStorage):
        def __init__(self) -> None:
            super().__init__()
            self.pause_first_get = True
            self.fail_orig_delete_once = True
            self.fail_first_put_web_once = False

        async def get_bytes(self, *, bucket: str, object_key: str) -> bytes:
            data = await super().get_bytes(bucket=bucket, object_key=object_key)
            if self.pause_first_get:
                self.pause_first_get = False
                worker_started.set()
                await asyncio.wait_for(allow_worker_continue.wait(), timeout=5.0)
            return data

        async def put_bytes(
            self, *, bucket: str, object_key: str, data: bytes, content_type: str
        ) -> int:
            if self.fail_first_put_web_once and object_key.endswith("/web.webp"):
                self.fail_first_put_web_once = False
                raise ObjectStorageError("transient put failure for retry test")
            return await super().put_bytes(
                bucket=bucket, object_key=object_key, data=data, content_type=content_type
            )

        async def delete_object(self, *, bucket: str, object_key: str) -> None:
            if self.fail_orig_delete_once and object_key.endswith("/original.png"):
                self.fail_orig_delete_once = False
                raise ObjectStorageError("partial delete failure on original")
            await super().delete_object(bucket=bucket, object_key=object_key)

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    store = CoordinatedRaceStorage()
    media_svc = MediaService(storage=store)
    media_repo = MediaRepository()
    now = datetime.now(UTC)
    bucket = media_svc._settings.minio_bucket

    t1 = f"ten-wswrace-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Worker Sweeper Race", status="active"))
        await s.commit()

    async with open_tenant_session(t1, session_factory=factory) as s:
        a1 = await media_svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="ws1.png", data=_make_png(32, 32, (12, 34, 56))
        )
        j1_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(MediaProcessingJob.media_asset_id == a1.id)
            )
        ).scalar_one()

    worker = MediaProcessingWorker(session_factory=factory, storage=store, worker_id="w-stale")
    worker_task = asyncio.create_task(worker.process_job(tenant_id=t1, job_id=j1_id))
    await asyncio.wait_for(worker_started.wait(), timeout=5.0)

    # Simulate worker lease expiry + >24h orphan age while worker is paused in processing
    async with open_tenant_session(t1, session_factory=factory) as s:
        j_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == j1_id))
        ).scalar_one()
        a_row = (await s.execute(select(MediaAsset).where(MediaAsset.id == a1.id))).scalar_one()
        j_row.lease_expires_at = now - timedelta(seconds=10)
        a_row.updated_at = now - timedelta(hours=25)
        await s.commit()

    # Sweeper claims asset, fences expired job, and hits partial MinIO delete failure on original
    sweeper = MediaRetentionSweeper(session_factory=factory, storage=store, worker_id="sw-ws")
    assert await sweeper.sweep_asset(tenant_id=t1, asset_id=a1.id, now=now) is False

    async with open_tenant_session(t1, session_factory=factory) as s:
        a_row = (await s.execute(select(MediaAsset).where(MediaAsset.id == a1.id))).scalar_one()
        j_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == j1_id))
        ).scalar_one()
        assert a_row.status == "deleting"
        assert j_row.status == "failed"
        assert j_row.error_code == "sweeper_claimed"
        assert int(j_row.fencing_token) == 2

    # Release stale worker: it must NOT write derived objects or overwrite status="deleting"
    allow_worker_continue.set()
    assert await worker_task is False
    assert (bucket, f"tenants/{t1}/assets/{a1.id}/web.webp") not in store._objects
    assert (bucket, f"tenants/{t1}/assets/{a1.id}/thumb.webp") not in store._objects

    # Explicit repository guards: complete/fail cannot transition deleting -> ready/failed
    async with open_tenant_session(t1, session_factory=factory) as s:
        assert (
            await media_repo.complete_processing_job(
                s,
                tenant_id=t1,
                job_id=j1_id,
                media_asset_id=a1.id,
                fencing_token=1,
                variants_json={},
                derived_byte_size=0,
                width=32,
                height=32,
            )
            is False
        )
        assert (
            await media_repo.fail_processing_job(
                s,
                tenant_id=t1,
                job_id=j1_id,
                media_asset_id=a1.id,
                fencing_token=1,
                attempt_count=1,
                max_attempts=3,
                error_code="x",
                error_message="x",
                retryable=False,
            )
            is False
        )
        await s.rollback()

    async with open_tenant_session(t1, session_factory=factory) as s:
        a_row = (await s.execute(select(MediaAsset).where(MediaAsset.id == a1.id))).scalar_one()
        assert a_row.status == "deleting"

    # Sweeper retries after lease expiry and completes permanent purge cleanly
    assert (
        await sweeper.sweep_asset(tenant_id=t1, asset_id=a1.id, now=now + timedelta(seconds=130))
        is True
    )
    assert (bucket, f"tenants/{t1}/assets/{a1.id}/original.png") not in store._objects
    assert (bucket, f"tenants/{t1}/assets/{a1.id}/web.webp") not in store._objects
    assert (bucket, f"tenants/{t1}/assets/{a1.id}/thumb.webp") not in store._objects

    # Legitimate retry with newer fencing_token still succeeds when asset is NOT deleting
    store.fail_first_put_web_once = True
    async with open_tenant_session(t1, session_factory=factory) as s:
        a2 = await media_svc.upload_asset(
            s, tenant_id=t1, actor="ed-1", filename="ws2.png", data=_make_png(34, 34, (78, 90, 12))
        )
        j2_id = (
            await s.execute(
                select(MediaProcessingJob.id).where(MediaProcessingJob.media_asset_id == a2.id)
            )
        ).scalar_one()

    assert await worker.process_job(tenant_id=t1, job_id=j2_id) is True
    async with open_tenant_session(t1, session_factory=factory) as s:
        j2_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == j2_id))
        ).scalar_one()
        assert j2_row.status == "queued"
        assert int(j2_row.fencing_token) == 1
        j2_row.next_retry_at = None
        await s.commit()

    assert await worker.process_job(tenant_id=t1, job_id=j2_id) is True
    async with open_tenant_session(t1, session_factory=factory) as s:
        j2_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == j2_id))
        ).scalar_one()
        a2_row = (await s.execute(select(MediaAsset).where(MediaAsset.id == a2.id))).scalar_one()
        assert j2_row.status == "completed"
        assert int(j2_row.fencing_token) == 2
        assert a2_row.status == "ready"


@pytest.mark.asyncio
async def test_simultaneous_expired_job_reclamation_vs_sweeper_no_deadlock(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from icpe.db.media_models import MediaProcessingJob

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    store = InMemoryObjectStorage()
    media_svc = MediaService(storage=store)
    media_repo = MediaRepository()
    now = datetime.now(UTC)

    t1 = f"ten-dlk-{uuid.uuid4().hex[:6]}"
    async with factory() as s:
        s.add(Tenant(id=t1, name="Deadlock Guard", status="active"))
        await s.commit()

    async def _seed_expired_asset(idx: int) -> tuple[str, str]:
        async with open_tenant_session(t1, session_factory=factory) as s:
            a = await media_svc.upload_asset(
                s,
                tenant_id=t1,
                actor="ed-1",
                filename=f"dlk_{idx}.png",
                data=_make_png(30 + idx, 30, (idx * 20, 40, 80)),
            )
            j_row = (
                await s.execute(
                    select(MediaProcessingJob).where(MediaProcessingJob.media_asset_id == a.id)
                )
            ).scalar_one()
            a_row = (await s.execute(select(MediaAsset).where(MediaAsset.id == a.id))).scalar_one()
            j_row.status = "running"
            j_row.fencing_token = 1
            j_row.lease_expires_at = now - timedelta(seconds=10)
            a_row.updated_at = now - timedelta(hours=25)
            await s.commit()
            return a.id, j_row.id

    # Ordering A: Worker reclaims expired job first -> Sweeper skips / sees active lease
    a1_id, j1_id = await _seed_expired_asset(1)
    worker_locked = asyncio.Event()
    allow_worker_commit = asyncio.Event()

    async def _worker_reclaim_tx() -> MediaProcessingJob | None:
        async with open_tenant_session(t1, session_factory=factory) as s:
            job = await media_repo.claim_processing_job(
                s, tenant_id=t1, job_id=j1_id, worker_id="w-reclaim", now=now
            )
            worker_locked.set()
            await asyncio.wait_for(allow_worker_commit.wait(), timeout=5.0)
            await s.commit()
            return job

    w_task = asyncio.create_task(_worker_reclaim_tx())
    await asyncio.wait_for(worker_locked.wait(), timeout=5.0)

    async with open_tenant_session(t1, session_factory=factory) as s:
        assert (
            await media_repo.claim_asset_for_sweep(
                s,
                tenant_id=t1,
                asset_id=a1_id,
                lease_tag="sweep:ord-a",
                failed_cutoff=now - timedelta(hours=24),
                deleted_cutoff=now - timedelta(days=7),
                stale_deleting_cutoff=now - timedelta(seconds=120),
                orphan_cutoff=now - timedelta(hours=24),
                now=now,
            )
            is None
        )
        await s.rollback()

    allow_worker_commit.set()
    reclaimed_job = await w_task
    assert reclaimed_job is not None
    assert int(reclaimed_job.fencing_token) == 2

    # Sweeper still cannot claim after worker commit because job now has an active lease
    async with open_tenant_session(t1, session_factory=factory) as s:
        assert (
            await media_repo.claim_asset_for_sweep(
                s,
                tenant_id=t1,
                asset_id=a1_id,
                lease_tag="sweep:ord-a2",
                failed_cutoff=now - timedelta(hours=24),
                deleted_cutoff=now - timedelta(days=7),
                stale_deleting_cutoff=now - timedelta(seconds=120),
                orphan_cutoff=now - timedelta(hours=24),
                now=now,
            )
            is None
        )

    # Ordering B: Sweeper claims asset first -> Worker waits on MediaAsset FOR UPDATE, then aborts
    a2_id, j2_id = await _seed_expired_asset(2)
    sweeper_locked = asyncio.Event()
    allow_sweeper_commit = asyncio.Event()

    async def _sweeper_claim_tx() -> None:
        async with open_tenant_session(t1, session_factory=factory) as s:
            claimed = await media_repo.claim_asset_for_sweep(
                s,
                tenant_id=t1,
                asset_id=a2_id,
                lease_tag="sweep:ord-b",
                failed_cutoff=now - timedelta(hours=24),
                deleted_cutoff=now - timedelta(days=7),
                stale_deleting_cutoff=now - timedelta(seconds=120),
                orphan_cutoff=now - timedelta(hours=24),
                now=now,
            )
            assert claimed is not None
            sweeper_locked.set()
            await asyncio.wait_for(allow_sweeper_commit.wait(), timeout=5.0)
            await s.commit()

    sw_task = asyncio.create_task(_sweeper_claim_tx())
    await asyncio.wait_for(sweeper_locked.wait(), timeout=5.0)

    async def _worker_attempt_reclaim() -> MediaProcessingJob | None:
        async with open_tenant_session(t1, session_factory=factory) as s:
            res = await media_repo.claim_processing_job(
                s, tenant_id=t1, job_id=j2_id, worker_id="w-late", now=now
            )
            await s.rollback()
            return res

    w2_task = asyncio.create_task(_worker_attempt_reclaim())
    await asyncio.sleep(0.05)
    assert not w2_task.done()  # Blocked cleanly on MediaAsset FOR UPDATE (no deadlock)
    allow_sweeper_commit.set()
    await sw_task
    assert await w2_task is None

    async with open_tenant_session(t1, session_factory=factory) as s:
        a2_row = (await s.execute(select(MediaAsset).where(MediaAsset.id == a2_id))).scalar_one()
        j2_row = (
            await s.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == j2_id))
        ).scalar_one()
        assert a2_row.status == "deleting"
        assert j2_row.status == "failed"
        assert j2_row.error_code == "sweeper_claimed"

    # Simultaneous gather stress check across expired assets: zero deadlocks
    a3_id, j3_id = await _seed_expired_asset(3)
    worker = MediaProcessingWorker(session_factory=factory, storage=store, worker_id="w-gather")
    sweeper = MediaRetentionSweeper(session_factory=factory, storage=store, worker_id="sw-gather")
    w_res, sw_res = await asyncio.gather(
        worker.process_job(tenant_id=t1, job_id=j3_id),
        sweeper.sweep_asset(tenant_id=t1, asset_id=a3_id, now=now),
    )
    assert (w_res or sw_res) is True
    async with open_tenant_session(t1, session_factory=factory) as s:
        a3_row = (
            await s.execute(select(MediaAsset).where(MediaAsset.id == a3_id))
        ).scalar_one_or_none()
        if sw_res:
            assert a3_row is None
        else:
            assert a3_row is not None
            assert a3_row.status == "ready"
