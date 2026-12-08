"""PG17 integration tests for CP07-PR0 worker lifecycle, readiness, and media lease recovery."""

from __future__ import annotations

import asyncio
import io
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from icpe.cli.worker import run_healthcheck
from icpe.config import Settings
from icpe.db.media_models import (
    MediaAsset,
    MediaProcessingDispatch,
    MediaProcessingJob,
    WordPressMediaSyncDispatch,
    WordPressMediaSyncJob,
)
from icpe.db.models import Site, Tenant
from icpe.integrations.object_storage import InMemoryObjectStorage, build_asset_object_key
from icpe.workers.runner import WorkerRunner


def _make_test_settings() -> Settings:
    return Settings(
        icpe_env="test",
        database_url="postgresql+asyncpg://icpe:icpe@localhost:5432/icpe_test",
        database_url_sync="postgresql+psycopg://icpe:icpe@localhost:5432/icpe_test",
        minio_bucket="icpe-media-test",
        jwt_active_kid="test-kid",
        jwt_private_key_pem="unused",
        jwt_verification_keys={"test-kid": "unused"},
    )


def _sample_png_bytes() -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (64, 64), color=(120, 45, 200))
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "worker_name",
    ["wp-sync", "wp-media-sync", "media-process", "media-retention"],
)
async def test_each_worker_starts_reports_ready_and_drains_cleanly_on_pg17(
    db_engine: AsyncEngine,
    worker_name: str,
) -> None:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    storage = InMemoryObjectStorage(healthy=True)
    runner = WorkerRunner(
        worker_name=worker_name,  # type: ignore[arg-type]
        settings=_make_test_settings(),
        session_factory=factory,
        storage=storage,
        poll_interval_seconds=0.2,
        drain_timeout_seconds=5.0,
        health_host="127.0.0.1",
        health_port=0,
    )

    task = asyncio.create_task(runner.run(register_signals=False))
    try:
        # Wait briefly for health server socket to bind
        for _ in range(20):
            if runner.health_server is not None and runner.health_server.bound_port is not None:
                break
            await asyncio.sleep(0.05)

        assert runner.health_server is not None
        port = runner.health_server.bound_port
        assert port is not None

        assert await asyncio.to_thread(run_healthcheck, url=f"http://127.0.0.1:{port}/livez") == 0
        assert await asyncio.to_thread(run_healthcheck, url=f"http://127.0.0.1:{port}/readyz") == 0

        runner.request_shutdown()
        assert await asyncio.to_thread(run_healthcheck, url=f"http://127.0.0.1:{port}/readyz") == 1
        await asyncio.wait_for(task, timeout=5.0)
    finally:
        if not task.done():
            runner.request_shutdown()
            await asyncio.wait_for(task, timeout=5.0)


@pytest.mark.asyncio
async def test_media_processing_worker_reclaims_expired_lease_via_runner(
    db_engine: AsyncEngine,
) -> None:
    """Verify CP-05 expired media-processing leases are reclaimed when run via WorkerRunner."""
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    storage = InMemoryObjectStorage(healthy=True)
    settings = _make_test_settings()

    tenant_id = str(uuid.uuid4())
    asset_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    raw_key = build_asset_object_key(
        tenant_id=tenant_id, asset_id=asset_id, filename="original.png"
    )
    png_bytes = _sample_png_bytes()
    await storage.put_bytes(
        bucket=settings.minio_bucket,
        object_key=raw_key,
        data=png_bytes,
        content_type="image/png",
    )

    expired_at = datetime.now(UTC) - timedelta(seconds=60)
    async with factory() as db:
        db.add(
            Tenant(
                id=tenant_id,
                name="Lease Recovery Tenant",
                status="active",
            )
        )
        await db.flush()
        db.add(
            MediaAsset(
                id=asset_id,
                tenant_id=tenant_id,
                storage_bucket=settings.minio_bucket,
                original_object_key=raw_key,
                original_filename="original.png",
                mime_type="image/png",
                byte_size=len(png_bytes),
                sha256_original="a" * 64,
                status="processing",
            )
        )
        await db.flush()
        db.add(
            MediaProcessingJob(
                id=job_id,
                tenant_id=tenant_id,
                media_asset_id=asset_id,
                status="running",
                attempt_count=1,
                max_attempts=3,
                worker_id="crashed-worker",
                fencing_token=1,
                lease_expires_at=expired_at,
                next_retry_at=expired_at,
            )
        )
        await db.flush()
        db.add(
            MediaProcessingDispatch(
                job_id=job_id,
                tenant_id=tenant_id,
                status="running",
                available_at=expired_at,
                lease_expires_at=expired_at,
            )
        )
        await db.commit()

    runner = WorkerRunner(
        worker_name="media-process",
        settings=settings,
        session_factory=factory,
        storage=storage,
        poll_interval_seconds=0.1,
        drain_timeout_seconds=5.0,
        health_port=None,
    )

    task = asyncio.create_task(runner.run(register_signals=False))
    try:
        # Poll until the expired lease is reclaimed and completed
        completed = False
        for _ in range(50):
            async with factory() as db:
                job = (
                    await db.execute(
                        select(MediaProcessingJob).where(MediaProcessingJob.id == job_id)
                    )
                ).scalar_one()
                if job.status == "completed":
                    completed = True
                    break
            await asyncio.sleep(0.1)

        assert completed is True, "Expired media-processing job lease was not reclaimed"
    finally:
        runner.request_shutdown()
        await asyncio.wait_for(task, timeout=5.0)

    async with factory() as db:
        job = (
            await db.execute(select(MediaProcessingJob).where(MediaProcessingJob.id == job_id))
        ).scalar_one()
        asset = (await db.execute(select(MediaAsset).where(MediaAsset.id == asset_id))).scalar_one()
        dispatch = (
            await db.execute(
                select(MediaProcessingDispatch).where(MediaProcessingDispatch.job_id == job_id)
            )
        ).scalar_one()

        assert job.status == "completed"
        assert job.fencing_token >= 2
        assert job.lease_expires_at is None
        assert asset.status == "ready"
        assert "web" in asset.variants_json
        assert "thumb" in asset.variants_json
        assert dispatch.status == "done"


@pytest.mark.asyncio
async def test_wp_sync_starts_and_remains_ready_without_redis(
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify wp-sync starts, passes /readyz, and drains cleanly when Redis is unreachable."""
    monkeypatch.setenv("REDIS_URL", "redis://127.0.0.1:1/0")
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    runner = WorkerRunner(
        worker_name="wp-sync",
        settings=_make_test_settings(),
        session_factory=factory,
        poll_interval_seconds=0.2,
        drain_timeout_seconds=5.0,
        health_host="127.0.0.1",
        health_port=0,
    )

    task = asyncio.create_task(runner.run(register_signals=False))
    try:
        for _ in range(20):
            if runner.health_server is not None and runner.health_server.bound_port is not None:
                break
            await asyncio.sleep(0.05)

        assert runner.health_server is not None
        port = runner.health_server.bound_port
        assert port is not None

        assert await asyncio.to_thread(run_healthcheck, url=f"http://127.0.0.1:{port}/livez") == 0
        assert await asyncio.to_thread(run_healthcheck, url=f"http://127.0.0.1:{port}/readyz") == 0

        # Let poll loop run at least one cycle while Redis is unreachable
        await asyncio.sleep(0.3)
        assert await asyncio.to_thread(run_healthcheck, url=f"http://127.0.0.1:{port}/readyz") == 0
    finally:
        runner.request_shutdown()
        await asyncio.wait_for(task, timeout=5.0)


@pytest.mark.asyncio
async def test_wp_media_sync_reclaims_expired_lease_after_interrupted_operation(
    db_engine: AsyncEngine,
) -> None:
    """Verify WordPressMediaSyncWorker reclaims an expired lease after interrupted shutdown."""
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    storage = InMemoryObjectStorage(healthy=True)
    settings = _make_test_settings()

    tenant_id = str(uuid.uuid4())
    site_id = str(uuid.uuid4())
    asset_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    raw_key = build_asset_object_key(
        tenant_id=tenant_id, asset_id=asset_id, filename="original.png"
    )
    png_bytes = _sample_png_bytes()
    await storage.put_bytes(
        bucket=settings.minio_bucket,
        object_key=raw_key,
        data=png_bytes,
        content_type="image/png",
    )

    expired_at = datetime.now(UTC) - timedelta(seconds=60)
    async with factory() as db:
        db.add(Tenant(id=tenant_id, name="WP Media Lease Tenant", status="active"))
        await db.flush()
        db.add(
            Site(
                id=site_id,
                tenant_id=tenant_id,
                name="Test Site",
                domain="example.com",
                base_url="https://example.com",
                status="active",
            )
        )
        await db.flush()
        db.add(
            MediaAsset(
                id=asset_id,
                tenant_id=tenant_id,
                site_id=site_id,
                storage_bucket=settings.minio_bucket,
                original_object_key=raw_key,
                original_filename="original.png",
                mime_type="image/png",
                byte_size=len(png_bytes),
                sha256_original="b" * 64,
                status="ready",
            )
        )
        await db.flush()
        db.add(
            WordPressMediaSyncJob(
                id=job_id,
                tenant_id=tenant_id,
                site_id=site_id,
                media_asset_id=asset_id,
                status="running",
                worker_id="crashed-wp-media-worker",
                fencing_token=1,
                lease_expires_at=expired_at,
                attempt_count=1,
                max_attempts=3,
            )
        )
        await db.flush()
        db.add(
            WordPressMediaSyncDispatch(
                job_id=job_id,
                tenant_id=tenant_id,
                status="running",
                available_at=expired_at,
                lease_expires_at=expired_at,
            )
        )
        await db.commit()

    runner = WorkerRunner(
        worker_name="wp-media-sync",
        settings=settings,
        session_factory=factory,
        storage=storage,
        poll_interval_seconds=0.1,
        drain_timeout_seconds=5.0,
        health_port=None,
    )

    task = asyncio.create_task(runner.run(register_signals=False))
    try:
        reclaimed = False
        for _ in range(50):
            async with factory() as db:
                job = (
                    await db.execute(
                        select(WordPressMediaSyncJob).where(WordPressMediaSyncJob.id == job_id)
                    )
                ).scalar_one()
                if job.fencing_token >= 2:
                    reclaimed = True
                    break
            await asyncio.sleep(0.1)

        assert reclaimed is True, "Expired WordPressMediaSyncJob lease was not reclaimed"
    finally:
        runner.request_shutdown()
        await asyncio.wait_for(task, timeout=5.0)
