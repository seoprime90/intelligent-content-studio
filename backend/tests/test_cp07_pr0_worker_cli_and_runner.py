"""Unit tests for CP07-PR0 unified CLI, WorkerRunner, health probes, and bounded drain."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import urllib.request
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from icpe.cli import build_parser, main
from icpe.cli.worker import run_healthcheck
from icpe.config import Settings
from icpe.integrations.object_storage import InMemoryObjectStorage
from icpe.services.media_service import MediaProcessingWorker, MediaRetentionSweeper
from icpe.workers.health import WorkerHealthServer
from icpe.workers.runner import UnexpectedWorkerExitError, WorkerRunner


def _make_settings(*, icpe_env: str = "test") -> Settings:
    return Settings(
        icpe_env=icpe_env,  # type: ignore[arg-type]
        database_url="postgresql+asyncpg://icpe:icpe@localhost:5432/icpe_test",
        database_url_sync="postgresql+psycopg://icpe:icpe@localhost:5432/icpe_test",
        minio_bucket="icpe-media-test",
        jwt_active_kid="test-kid",
        jwt_private_key_pem="unused-in-unit-test",
        jwt_verification_keys={"test-kid": "unused"},
    )


def test_cli_parser_accepts_valid_worker_commands() -> None:
    parser = build_parser()
    for name in ("wp-sync", "wp-media-sync", "media-process", "media-retention", "all"):
        args = parser.parse_args(["worker", "run", name, "--health-port", "0"])
        assert args.command == "worker"
        assert args.worker_command == "run"
        assert args.name == name
        assert args.health_port == 0

    hc_args = parser.parse_args(["worker", "healthcheck", "--url", "http://127.0.0.1:9999/readyz"])
    assert hc_args.worker_command == "healthcheck"
    assert hc_args.url == "http://127.0.0.1:9999/readyz"


def test_cli_rejects_unknown_worker() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["worker", "run", "nonexistent-worker"])


def test_worker_all_rejected_in_production_and_staging() -> None:
    for env in ("production", "staging"):
        with pytest.raises(RuntimeError, match="restricted to local development/test"):
            WorkerRunner(
                worker_name="all",
                settings=Settings.model_construct(icpe_env=env),
            )


def test_cli_main_returns_exit_2_when_all_mode_blocked_in_prod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "icpe.workers.runner.WorkerRunner",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("blocked in production")),
    )
    rc = main(["worker", "run", "all"])
    assert rc == 2


@pytest.mark.asyncio
async def test_health_server_livez_readyz_and_stopping_transitions() -> None:
    ready_flag = True

    async def _probe() -> tuple[bool, dict[str, str]]:
        return ready_flag, {"postgres": "ok" if ready_flag else "unavailable"}

    server = WorkerHealthServer(
        worker_name="wp-sync",
        readiness_probe=_probe,
        host="127.0.0.1",
        port=0,
    )
    await server.start()
    try:
        port = server.bound_port
        assert port is not None

        def _get(path: str) -> tuple[int, dict[str, object]]:
            url = f"http://127.0.0.1:{port}{path}"
            try:
                with urllib.request.urlopen(url, timeout=2.0) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        code, body = await asyncio.to_thread(_get, "/livez")
        assert code == 200
        assert body["status"] == "ok"

        code, body = await asyncio.to_thread(_get, "/readyz")
        assert code == 200
        assert body["status"] == "ready"
        assert await asyncio.to_thread(run_healthcheck, url=f"http://127.0.0.1:{port}/readyz") == 0

        ready_flag = False
        code, body = await asyncio.to_thread(_get, "/readyz")
        assert code == 503
        assert body["status"] == "not_ready"
        assert await asyncio.to_thread(run_healthcheck, url=f"http://127.0.0.1:{port}/readyz") == 1

        ready_flag = True
        server.mark_stopping()
        code, body = await asyncio.to_thread(_get, "/readyz")
        assert code == 503
        assert body["status"] == "stopping"

        server.mark_unhealthy("boom")
        code, body = await asyncio.to_thread(_get, "/livez")
        assert code == 503
        assert body["status"] == "unhealthy"
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_worker_specific_readiness_checks() -> None:
    dummy_factory = AsyncMock()

    with patch("icpe.workers.runner.check_postgres_ready", return_value=(True, "ok")):
        wp_sync_runner = WorkerRunner(
            worker_name="wp-sync",
            settings=_make_settings(),
            session_factory=dummy_factory,
            health_port=None,
        )
        ready, checks = await wp_sync_runner.check_readiness()
        assert ready is True
        assert checks == {"postgres": "ok"}

        unhealthy_storage = InMemoryObjectStorage(healthy=False)
        media_runner = WorkerRunner(
            worker_name="media-process",
            settings=_make_settings(),
            session_factory=dummy_factory,
            storage=unhealthy_storage,
            health_port=None,
        )
        ready, checks = await media_runner.check_readiness()
        assert ready is False
        assert checks == {"postgres": "ok", "minio": "bucket_missing"}

        healthy_storage = InMemoryObjectStorage(healthy=True)
        media_runner_ok = WorkerRunner(
            worker_name="media-process",
            settings=_make_settings(),
            session_factory=dummy_factory,
            storage=healthy_storage,
            health_port=None,
        )
        ready, checks = await media_runner_ok.check_readiness()
        assert ready is True
        assert checks == {"postgres": "ok", "minio": "ok"}


@pytest.mark.asyncio
async def test_runner_bounded_drain_cancels_stuck_worker() -> None:
    dummy_factory = AsyncMock()
    stop_called = False

    class _StubbornWorker:
        async def run_forever(self) -> None:
            await asyncio.sleep(60.0)

        def request_shutdown(self) -> None:
            nonlocal stop_called
            stop_called = True

    runner = WorkerRunner(
        worker_name="wp-sync",
        settings=_make_settings(),
        session_factory=dummy_factory,
        drain_timeout_seconds=0.1,
        health_port=0,
    )

    stubborn = _StubbornWorker()
    with patch.object(
        runner,
        "_build_workers",
        return_value=[("wp-sync", stubborn, stubborn.request_shutdown)],
    ):
        task = asyncio.create_task(runner.run(register_signals=False))
        await asyncio.sleep(0.05)
        runner.request_shutdown()
        # Even though the worker slept for 60s ignoring stop, bounded drain cancels it quickly.
        await asyncio.wait_for(task, timeout=2.0)

    assert stop_called is True
    assert not Path("nonexistent-marker").exists()
    with contextlib.suppress(Exception):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_runner_coordinates_shutdown_on_unexpected_clean_exit() -> None:
    dummy_factory = AsyncMock()
    other_stopped = False

    class _EarlyExitWorker:
        async def run_forever(self) -> None:
            await asyncio.sleep(0.02)

        def stop(self) -> None:
            pass

    class _LongRunningWorker:
        def __init__(self) -> None:
            self._ev = asyncio.Event()

        async def run_forever(self) -> None:
            await self._ev.wait()

        def stop(self) -> None:
            nonlocal other_stopped
            other_stopped = True
            self._ev.set()

    runner = WorkerRunner(
        worker_name="all",
        settings=_make_settings(),
        session_factory=dummy_factory,
        storage=InMemoryObjectStorage(healthy=True),
        drain_timeout_seconds=1.0,
        health_port=None,
    )
    early = _EarlyExitWorker()
    long_running = _LongRunningWorker()

    with (
        patch.object(
            runner,
            "_build_workers",
            return_value=[
                ("wp-sync", early, early.stop),
                ("media-process", long_running, long_running.stop),
            ],
        ),
        pytest.raises(UnexpectedWorkerExitError, match="exited unexpectedly"),
    ):
        await asyncio.wait_for(runner.run(register_signals=False), timeout=2.0)

    assert other_stopped is True


@pytest.mark.asyncio
async def test_runner_coordinates_shutdown_and_preserves_exception() -> None:
    dummy_factory = AsyncMock()
    other_stopped = False

    class _FailingWorker:
        async def run_forever(self) -> None:
            await asyncio.sleep(0.02)
            raise RuntimeError("boom-worker")

        def stop(self) -> None:
            pass

    class _LongRunningWorker:
        def __init__(self) -> None:
            self._ev = asyncio.Event()

        async def run_forever(self) -> None:
            await self._ev.wait()

        def stop(self) -> None:
            nonlocal other_stopped
            other_stopped = True
            self._ev.set()

    runner = WorkerRunner(
        worker_name="all",
        settings=_make_settings(),
        session_factory=dummy_factory,
        storage=InMemoryObjectStorage(healthy=True),
        drain_timeout_seconds=1.0,
        health_port=None,
    )
    failing = _FailingWorker()
    long_running = _LongRunningWorker()

    with (
        patch.object(
            runner,
            "_build_workers",
            return_value=[
                ("wp-sync", failing, failing.stop),
                ("media-process", long_running, long_running.stop),
            ],
        ),
        pytest.raises(RuntimeError, match="boom-worker"),
    ):
        await asyncio.wait_for(runner.run(register_signals=False), timeout=2.0)

    assert other_stopped is True


@pytest.mark.asyncio
async def test_sigterm_in_all_mode_stops_all_workers_and_marks_stopping() -> None:
    dummy_factory = AsyncMock()
    storage = InMemoryObjectStorage(healthy=True)
    runner = WorkerRunner(
        worker_name="all",
        settings=_make_settings(),
        session_factory=dummy_factory,
        storage=storage,
        poll_interval_seconds=0.05,
        drain_timeout_seconds=2.0,
        health_port=0,
    )

    with (
        patch.object(runner, "check_readiness", return_value=(True, {"postgres": "ok"})),
        patch("icpe.workers.wp_sync_worker.WordPressSyncWorker.poll_once", return_value=0),
        patch(
            "icpe.workers.wp_sync_worker.WordPressSyncWorker.reconcile_dispatch_once",
            return_value=0,
        ),
        patch(
            "icpe.workers.wp_media_sync_worker.WordPressMediaSyncWorker.poll_once", return_value=0
        ),
        patch(
            "icpe.workers.wp_media_sync_worker.WordPressMediaSyncWorker.reclaim_expired_leases",
            return_value=0,
        ),
        patch(
            "icpe.workers.wp_media_sync_worker.WordPressMediaSyncWorker.reconcile_stale_dispatch",
            return_value=0,
        ),
        patch("icpe.services.media_service.MediaProcessingWorker.poll_once", return_value=0),
        patch("icpe.services.media_service.MediaRetentionSweeper.sweep_once", return_value=0),
    ):
        task = asyncio.create_task(runner.run(register_signals=True))
        await asyncio.sleep(0.1)
        assert runner.health_server is not None
        port = runner.health_server.bound_port
        assert port is not None
        assert await asyncio.to_thread(run_healthcheck, url=f"http://127.0.0.1:{port}/readyz") == 0

        # Send SIGTERM; WordPressMediaSyncWorker must not have overwritten WorkerRunner's handler.
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(task, timeout=3.0)
        assert runner._stopping is True


@pytest.mark.asyncio
async def test_media_processing_worker_stops_between_jobs() -> None:
    session_ctx = MagicMock()
    session_ctx.__aenter__ = AsyncMock(return_value=AsyncMock())
    session_ctx.__aexit__ = AsyncMock(return_value=False)
    factory = MagicMock(return_value=session_ctx)

    worker = MediaProcessingWorker(
        session_factory=factory,
        storage=InMemoryObjectStorage(healthy=True),
        settings=_make_settings(),
    )
    processed_jobs: list[str] = []

    async def _fake_process(*, tenant_id: str, job_id: str) -> bool:
        del tenant_id
        processed_jobs.append(job_id)
        worker.stop()
        return True

    with (
        patch.object(
            worker._repo,
            "list_due_dispatch",
            return_value=[("job-1", "t1"), ("job-2", "t1"), ("job-3", "t1")],
        ),
        patch.object(worker, "process_job", side_effect=_fake_process),
    ):
        count = await worker.poll_once()

    assert count == 1
    assert processed_jobs == ["job-1"]


@pytest.mark.asyncio
async def test_media_retention_sweeper_stops_between_assets_and_tenants() -> None:
    db_mock = MagicMock()
    scalars_mock = MagicMock()
    scalars_mock.all.return_value = ["t1", "t2"]
    exec_result = MagicMock()
    exec_result.scalars.return_value = scalars_mock
    db_mock.execute = AsyncMock(return_value=exec_result)

    session_ctx = MagicMock()
    session_ctx.__aenter__ = AsyncMock(return_value=db_mock)
    session_ctx.__aexit__ = AsyncMock(return_value=False)
    factory = MagicMock(return_value=session_ctx)

    sweeper = MediaRetentionSweeper(
        session_factory=factory,
        storage=InMemoryObjectStorage(healthy=True),
        settings=_make_settings(),
    )
    swept: list[tuple[str, str]] = []

    async def _fake_sweep(*, tenant_id: str, asset_id: str, now: object = None) -> bool:
        del now
        swept.append((tenant_id, asset_id))
        sweeper.stop()
        return True

    tenant_ctx = MagicMock()
    tenant_ctx.__aenter__ = AsyncMock(return_value=AsyncMock())
    tenant_ctx.__aexit__ = AsyncMock(return_value=False)

    with (
        patch("icpe.services.media_service.open_tenant_session", return_value=tenant_ctx),
        patch.object(
            sweeper._repo,
            "find_tenant_sweep_candidates",
            return_value=["asset-1", "asset-2"],
        ),
        patch.object(sweeper, "sweep_asset", side_effect=_fake_sweep),
    ):
        purged = await sweeper.sweep_once()

    assert purged == 1
    assert swept == [("t1", "asset-1")]
