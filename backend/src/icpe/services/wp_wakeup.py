"""Redis pub/sub wakeup notifications for `wp_sync_worker` (untrusted hints only)."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from icpe.config import get_settings

logger = logging.getLogger(__name__)

WP_SYNC_WAKEUP_CHANNEL = "icpe:wp_sync:wakeup"


class WordPressWakeupBus:
    """Best-effort Redis pub/sub wakeup bus; PostgreSQL remains the source of truth."""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        redis_client: aioredis.Redis | None = None,
        channel: str = WP_SYNC_WAKEUP_CHANNEL,
    ) -> None:
        settings = get_settings()
        self._redis_url = redis_url or settings.redis_url
        self._client = redis_client
        self._owns_client = redis_client is None
        self._channel = channel

    def _get_client(self) -> aioredis.Redis:
        if self._client is None:
            self._client = aioredis.from_url(
                self._redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=2.0,
            )
        return self._client

    async def publish_wakeup(self, *, job_id: str, tenant_id: str) -> bool:
        """Publish an untrusted `(job_id, tenant_id)` wakeup hint after DB commit."""
        payload = json.dumps({"job_id": job_id, "tenant_id": tenant_id}, separators=(",", ":"))
        try:
            await self._get_client().publish(self._channel, payload)
            return True
        except RedisError as exc:
            logger.debug("Redis wakeup publish skipped (polling fallback active): %s", exc)
            return False

    @staticmethod
    def parse_wakeup_payload(raw_data: Any) -> tuple[str, str] | None:
        """Parse an untrusted wakeup message into `(job_id, tenant_id)` or `None`."""
        if not isinstance(raw_data, str):
            return None
        try:
            parsed = json.loads(raw_data)
        except ValueError:
            return None
        if not isinstance(parsed, dict):
            return None
        job_id = str(parsed.get("job_id") or "").strip()
        tenant_id = str(parsed.get("tenant_id") or "").strip()
        if not job_id or not tenant_id:
            return None
        return job_id, tenant_id

    async def listen_wakeups(self) -> AsyncIterator[tuple[str, str]]:
        """Yield untrusted `(job_id, tenant_id)` hints from Redis pub/sub."""
        client = self._get_client()
        pubsub = client.pubsub()
        await pubsub.subscribe(self._channel)
        try:
            async for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                hint = self.parse_wakeup_payload(message.get("data"))
                if hint is not None:
                    yield hint
        finally:
            await pubsub.unsubscribe(self._channel)
            await pubsub.aclose()

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
