"""Unified WorkerRunner supervisor for ICPE background workers (CP07-PR0)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import Callable
from typing import Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from icpe.config import Settings, get_settings
from icpe.db.session import dispose_engine, get_session_factory
from icpe.integrations.object_storage import MinioObjectStorage, ObjectStorageBackend
from icpe.services.media_service import MediaProcessingWorker, MediaRetentionSweeper
from icpe.workers.health import (
    WorkerHealthServer,
    check_postgres_ready,
    check_storage_ready,
)
from icpe.workers.workflow_coordinator import WorkflowCoordinatorWorker
from icpe.workers.wp_media_sync_worker import WordPressMediaSyncWorker
from icpe.workers.wp_sync_worker import WordPressSyncWorker

logger = logging.getLogger(__name__)

WorkerName = Literal[
    "wp-sync",
    "wp-media-sync",
    "media-process",
    "media-retention",
    "workflow-coordinator",
    "all",
]
WORKER_NAMES: tuple[WorkerName, ...] = (
    "wp-sync",
    "wp-media-sync",
    "media-process",
    "media-retention",
    "workflow-coordinator",
    "all",
)
MEDIA_WORKERS: frozenset[str] = frozenset(
    {"wp-media-sync", "media-process", "media-retention", "all"}
)
DEFAULT_DRAIN_TIMEOUT_SECONDS = 30.0


class UnexpectedWorkerExitError(RuntimeError):
    """Raised when a supervised worker exits cleanly before shutdown was requested."""


class _ManagedWorker(Protocol):
    async def run_forever(self) -> None: ...


class WorkerRunner:
    """Supervises one worker (or local-dev `all` bundle) with probes and bounded drain."""

    def __init__(
        self,
        *,
        worker_name: WorkerName,
        settings: Settings | None = None,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        storage: ObjectStorageBackend | None = None,
        poll_interval_seconds: float | None = None,
        drain_timeout_seconds: float = DEFAULT_DRAIN_TIMEOUT_SECONDS,
        health_host: str = "127.0.0.1",
        health_port: int | None = 8081,
    ) -> None:
        if worker_name not in WORKER_NAMES:
            raise ValueError(f"Unknown worker '{worker_name}'. Expected one of {WORKER_NAMES}.")

        self.worker_name = worker_name
        self._settings = settings or get_settings()
        if self.worker_name == "all" and self._settings.icpe_env not in {"development", "test"}:
            raise RuntimeError(
                "'all' worker mode is restricted to local development/test environments "
                f"(current ICPE_ENV={self._settings.icpe_env!r}). Run independent worker processes."
            )

        self._session_factory = session_factory or get_session_factory()
        self._owns_engine = session_factory is None
        self._storage = storage or self._build_storage_if_needed()
        self._poll_interval_seconds = poll_interval_seconds
        self._drain_timeout_seconds = drain_timeout_seconds
        self._health_host = health_host
        self._health_port = health_port
        self._health_server: WorkerHealthServer | None = None
        self._shutdown_callbacks: list[Callable[[], None]] = []
        self._stopping = False
        self._stop_event: asyncio.Event | None = None

    def _build_storage_if_needed(self) -> ObjectStorageBackend | None:
        if self.worker_name not in MEDIA_WORKERS:
            return None
        return MinioObjectStorage(
            endpoint=self._settings.minio_endpoint,
            access_key=self._settings.minio_access_key,
            secret_key=self._settings.minio_secret_key,
            use_ssl=self._settings.minio_use_ssl,
            region=self._settings.minio_region,
        )

    @property
    def health_server(self) -> WorkerHealthServer | None:
        return self._health_server

    async def check_readiness(self) -> tuple[bool, dict[str, str]]:
        """Verify worker-specific required dependencies."""
        checks: dict[str, str] = {}
        pg_ok, pg_status = await check_postgres_ready(self._session_factory)
        checks["postgres"] = pg_status
        ready = pg_ok

        if self.worker_name in MEDIA_WORKERS:
            if self._storage is None:
                checks["minio"] = "unconfigured"
                ready = False
            else:
                minio_ok, minio_status = await check_storage_ready(
                    self._storage, bucket=self._settings.minio_bucket
                )
                checks["minio"] = minio_status
                ready = ready and minio_ok

        return ready, checks

    def _build_workers(self) -> list[tuple[str, _ManagedWorker, Callable[[], None]]]:
        names: list[str]
        if self.worker_name == "all":
            names = [
                "wp-sync",
                "wp-media-sync",
                "media-process",
                "media-retention",
                "workflow-coordinator",
            ]
        else:
            names = [self.worker_name]

        worker_drain_timeout = (
            max(0.0, self._drain_timeout_seconds - 0.5)
            if self._drain_timeout_seconds >= 1.0
            else self._drain_timeout_seconds * 0.8
        )
        built: list[tuple[str, _ManagedWorker, Callable[[], None]]] = []
        for name in names:
            if name == "wp-sync":
                wp_sync = WordPressSyncWorker(
                    session_factory=self._session_factory,
                    poll_interval_seconds=(
                        self._poll_interval_seconds
                        if self._poll_interval_seconds is not None
                        else 15.0
                    ),
                )

                class _WpSyncAdapter:
                    def __init__(self, worker: WordPressSyncWorker, drain_s: float) -> None:
                        self._worker = worker
                        self._drain_s = drain_s

                    async def run_forever(self) -> None:
                        await self._worker.run_forever(drain_timeout_seconds=self._drain_s)

                built.append(
                    (name, _WpSyncAdapter(wp_sync, worker_drain_timeout), wp_sync.request_shutdown)
                )
            elif name == "wp-media-sync":
                assert self._storage is not None
                wp_media = WordPressMediaSyncWorker(
                    storage=self._storage,
                    session_factory=self._session_factory,
                    poll_interval_seconds=(
                        self._poll_interval_seconds
                        if self._poll_interval_seconds is not None
                        else 15.0
                    ),
                )

                class _WpMediaAdapter:
                    def __init__(self, worker: WordPressMediaSyncWorker, drain_s: float) -> None:
                        self._worker = worker
                        self._drain_s = drain_s

                    async def run_forever(self) -> None:
                        await self._worker.run_forever(
                            register_signals=False,
                            drain_timeout_seconds=self._drain_s,
                        )

                built.append((name, _WpMediaAdapter(wp_media, worker_drain_timeout), wp_media.stop))
            elif name == "media-process":
                assert self._storage is not None
                media_proc = MediaProcessingWorker(
                    session_factory=self._session_factory,
                    storage=self._storage,
                    settings=self._settings,
                )

                class _MediaProcessAdapter:
                    def __init__(self, worker: MediaProcessingWorker, poll_s: float) -> None:
                        self._worker = worker
                        self._poll_s = poll_s

                    async def run_forever(self) -> None:
                        await self._worker.run_forever(poll_interval_seconds=self._poll_s)

                poll_s = (
                    self._poll_interval_seconds if self._poll_interval_seconds is not None else 10.0
                )
                built.append((name, _MediaProcessAdapter(media_proc, poll_s), media_proc.stop))
            elif name == "media-retention":
                assert self._storage is not None
                sweeper = MediaRetentionSweeper(
                    session_factory=self._session_factory,
                    storage=self._storage,
                    settings=self._settings,
                )

                class _SweeperAdapter:
                    def __init__(self, worker: MediaRetentionSweeper, poll_s: float) -> None:
                        self._worker = worker
                        self._poll_s = poll_s

                    async def run_forever(self) -> None:
                        await self._worker.run_forever(poll_interval_seconds=self._poll_s)

                poll_s = (
                    self._poll_interval_seconds
                    if self._poll_interval_seconds is not None
                    else 300.0
                )
                built.append((name, _SweeperAdapter(sweeper, poll_s), sweeper.stop))
            elif name == "workflow-coordinator":
                coord = WorkflowCoordinatorWorker(
                    settings=self._settings,
                    session_factory=self._session_factory,
                    poll_interval_seconds=(
                        self._poll_interval_seconds
                        if self._poll_interval_seconds is not None
                        else 15.0
                    ),
                )

                class _WorkflowCoordAdapter:
                    def __init__(self, worker: WorkflowCoordinatorWorker, drain_s: float) -> None:
                        self._worker = worker
                        self._drain_s = drain_s

                    async def run_forever(self) -> None:
                        await self._worker.run_forever(drain_timeout_seconds=self._drain_s)

                built.append(
                    (
                        name,
                        _WorkflowCoordAdapter(coord, worker_drain_timeout),
                        coord.request_shutdown,
                    )
                )
        return built

    def request_shutdown(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        if self._stop_event is not None:
            self._stop_event.set()
        if self._health_server is not None:
            self._health_server.mark_stopping()
        for stop_cb in self._shutdown_callbacks:
            with contextlib.suppress(Exception):
                stop_cb()

    async def run(self, *, register_signals: bool = True) -> None:
        """Start health probes, run supervised worker(s), and drain on shutdown."""
        self._stopping = False
        self._stop_event = asyncio.Event()
        if self._health_port is not None:
            self._health_server = WorkerHealthServer(
                worker_name=self.worker_name,
                readiness_probe=self.check_readiness,
                host=self._health_host,
                port=self._health_port,
            )
            await self._health_server.start()
            logger.info(
                "Worker health server listening on http://%s:%s (worker=%s)",
                self._health_host,
                self._health_server.bound_port,
                self.worker_name,
            )

        workers = self._build_workers()
        self._shutdown_callbacks = [stop_cb for _, _, stop_cb in workers]

        if register_signals:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGINT, signal.SIGTERM):
                with contextlib.suppress(NotImplementedError):
                    loop.add_signal_handler(sig, self.request_shutdown)

        worker_tasks = [
            asyncio.create_task(worker.run_forever(), name=f"icpe-worker-{name}")
            for name, worker, _ in workers
        ]
        shutdown_task = asyncio.create_task(self._stop_event.wait(), name="icpe-worker-shutdown")
        all_tasks: list[asyncio.Task[object]] = [*worker_tasks, shutdown_task]
        try:
            done, _ = await asyncio.wait(all_tasks, return_when=asyncio.FIRST_COMPLETED)
            unexpected_error: BaseException | None = None
            for finished in done:
                if finished is shutdown_task:
                    continue
                exc = finished.exception()
                if exc is not None and not isinstance(exc, asyncio.CancelledError):
                    unexpected_error = exc
                    break
                if not self._stopping and not isinstance(exc, asyncio.CancelledError):
                    unexpected_error = UnexpectedWorkerExitError(
                        f"Worker '{finished.get_name()}' exited unexpectedly."
                    )
                    break

            if unexpected_error is not None:
                logger.error("Worker supervision failure: %s", unexpected_error)
                if self._health_server is not None:
                    self._health_server.mark_unhealthy(str(unexpected_error))
                self.request_shutdown()
                await self._drain_pending([t for t in worker_tasks if not t.done()])
                raise unexpected_error

            await self._drain_pending([t for t in worker_tasks if not t.done()])
        except asyncio.CancelledError:
            self.request_shutdown()
            await self._drain_pending([t for t in worker_tasks if not t.done()])
            raise
        finally:
            if not shutdown_task.done():
                shutdown_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await shutdown_task
            self.request_shutdown()
            if self._health_server is not None:
                await self._health_server.close()
            if self._owns_engine:
                await dispose_engine()

    async def _drain_pending(
        self, pending: set[asyncio.Task[None]] | list[asyncio.Task[None]]
    ) -> None:
        if not pending:
            return
        _, still_running = await asyncio.wait(pending, timeout=self._drain_timeout_seconds)
        for task in still_running:
            logger.warning(
                "Worker task %s exceeded %.1fs drain timeout; cancelling.",
                task.get_name(),
                self._drain_timeout_seconds,
            )
            task.cancel()
        if still_running:
            await asyncio.gather(*still_running, return_exceptions=True)
