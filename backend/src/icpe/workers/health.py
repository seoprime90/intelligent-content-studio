"""Lightweight asyncio HTTP liveness and readiness probes for ICPE workers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from icpe.integrations.object_storage import ObjectStorageBackend

logger = logging.getLogger(__name__)

ReadinessProbe = Callable[[], Awaitable[tuple[bool, dict[str, str]]]]


async def check_postgres_ready(
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[bool, str]:
    """Execute a lightweight `SELECT 1` to confirm PostgreSQL connectivity."""
    try:
        async with session_factory() as db:
            await db.execute(text("SELECT 1"))
        return True, "ok"
    except Exception as exc:
        logger.warning("Worker PostgreSQL readiness probe failed: %s", exc)
        return False, "unavailable"


async def check_storage_ready(
    storage: ObjectStorageBackend, *, bucket: str
) -> tuple[bool, str]:
    """Verify MinIO/object-storage connectivity and target bucket visibility."""
    try:
        exists = await storage.check_health(bucket=bucket)
        return (True, "ok") if exists else (False, "bucket_missing")
    except Exception as exc:
        logger.warning("Worker MinIO readiness probe failed: %s", exc)
        return False, "unavailable"


@dataclass
class WorkerHealthServer:
    """Minimal loopback HTTP server exposing `/livez` and `/readyz` for workers."""

    worker_name: str
    readiness_probe: ReadinessProbe
    host: str = "127.0.0.1"
    port: int = 8081
    _server: asyncio.Server | None = field(default=None, init=False, repr=False)
    _stopping: bool = field(default=False, init=False)
    _unhealthy_reason: str | None = field(default=None, init=False)

    @property
    def bound_port(self) -> int | None:
        if self._server is None or not self._server.sockets:
            return None
        sockname = self._server.sockets[0].getsockname()
        return int(sockname[1])

    def mark_stopping(self) -> None:
        self._stopping = True

    def mark_unhealthy(self, reason: str) -> None:
        self._unhealthy_reason = reason

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_client,
            host=self.host,
            port=self.port,
        )

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
            if not raw_line:
                return
            parts = raw_line.decode("ascii", errors="replace").strip().split()
            method = parts[0].upper() if len(parts) >= 1 else "GET"
            path = parts[1].split("?", 1)[0] if len(parts) >= 2 else "/"

            if method not in {"GET", "HEAD"}:
                await self._write_response(
                    writer, status_code=405, payload={"status": "method_not_allowed"}
                )
                return

            if path == "/livez":
                if self._unhealthy_reason is not None:
                    await self._write_response(
                        writer,
                        status_code=503,
                        payload={
                            "status": "unhealthy",
                            "worker": self.worker_name,
                            "reason": self._unhealthy_reason,
                        },
                    )
                else:
                    await self._write_response(
                        writer,
                        status_code=200,
                        payload={"status": "ok", "worker": self.worker_name},
                    )
                return

            if path == "/readyz":
                if self._stopping:
                    await self._write_response(
                        writer,
                        status_code=503,
                        payload={"status": "stopping", "worker": self.worker_name},
                    )
                    return
                if self._unhealthy_reason is not None:
                    await self._write_response(
                        writer,
                        status_code=503,
                        payload={
                            "status": "unhealthy",
                            "worker": self.worker_name,
                            "reason": self._unhealthy_reason,
                        },
                    )
                    return
                ready, checks = await self.readiness_probe()
                await self._write_response(
                    writer,
                    status_code=200 if ready else 503,
                    payload={
                        "status": "ready" if ready else "not_ready",
                        "worker": self.worker_name,
                        "checks": checks,
                    },
                )
                return

            await self._write_response(writer, status_code=404, payload={"status": "not_found"})
        except Exception:
            with contextlib.suppress(Exception):
                await self._write_response(
                    writer, status_code=500, payload={"status": "internal_error"}
                )
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    @staticmethod
    async def _write_response(
        writer: asyncio.StreamWriter, *, status_code: int, payload: dict[str, object]
    ) -> None:
        reason = {
            200: "OK",
            404: "Not Found",
            405: "Method Not Allowed",
            500: "Internal Server Error",
            503: "Service Unavailable",
        }.get(status_code, "OK")
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        headers = (
            f"HTTP/1.1 {status_code} {reason}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii")
        writer.write(headers + body)
        await writer.drain()
