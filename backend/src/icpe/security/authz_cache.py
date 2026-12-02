"""Bounded Redis authorization cache (`<= 30s` TTL) with fail-safe DB fallback."""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated

import redis.asyncio as aioredis
from fastapi import Depends, Request
from redis.exceptions import RedisError

from icpe.config import Settings, get_settings

logger = logging.getLogger(__name__)

MAX_AUTHZ_CACHE_TTL_SECONDS = 30


@dataclass(frozen=True, slots=True)
class CachedAuthzState:
    """Non-secret authorization state cached up to 30 seconds for standard routes."""

    user_status: str
    token_version: int
    tenant_status: str
    membership_status: str
    role: str
    is_locked: bool = False
    must_change_password: bool = False


class AuthzCache:
    """Redis cache storing active authorization state with strict `<= 30s` TTL cap."""

    def __init__(
        self,
        *,
        redis_url: str,
        ttl_seconds: int = MAX_AUTHZ_CACHE_TTL_SECONDS,
        redis_client: aioredis.Redis | None = None,
    ) -> None:
        if not (0 <= ttl_seconds <= MAX_AUTHZ_CACHE_TTL_SECONDS):
            raise ValueError(
                f"Authz cache TTL must be between 0 and {MAX_AUTHZ_CACHE_TTL_SECONDS} seconds."
            )
        self._redis_url = redis_url
        self._ttl_seconds = ttl_seconds
        self._client = redis_client
        self._owns_client = redis_client is None

    @classmethod
    def from_settings(cls, settings: Settings) -> AuthzCache:
        return cls(
            redis_url=settings.redis_url,
            ttl_seconds=settings.icpe_authz_cache_ttl_seconds,
        )

    @property
    def ttl_seconds(self) -> int:
        return self._ttl_seconds

    @staticmethod
    def build_key(*, user_id: str, tenant_id: str) -> str:
        return f"authz:{user_id}:{tenant_id}"

    def _get_client(self) -> aioredis.Redis:
        if self._client is None:
            self._client = aioredis.from_url(
                self._redis_url,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
                decode_responses=True,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            with contextlib.suppress(Exception):
                await self._client.aclose()
            self._client = None

    async def get(self, *, user_id: str, tenant_id: str) -> CachedAuthzState | None:
        """Read cached authz state; returns None on miss or Redis outage to fall back to DB."""
        if self._ttl_seconds <= 0:
            return None

        key = self.build_key(user_id=user_id, tenant_id=tenant_id)
        try:
            raw = await self._get_client().get(key)
        except (RedisError, OSError, TimeoutError):
            logger.warning("Redis unavailable reading authz cache; falling back to PostgreSQL.")
            return None

        if not raw:
            return None

        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            logger.warning("Corrupted authz cache payload ignored; falling back to PostgreSQL.")
            return None

        if not isinstance(parsed, dict):
            return None

        user_status = parsed.get("user_status")
        token_version = parsed.get("token_version")
        tenant_status = parsed.get("tenant_status")
        membership_status = parsed.get("membership_status")
        role = parsed.get("role")
        is_locked = parsed.get("is_locked", False)
        must_change_password = parsed.get("must_change_password")

        if (
            not isinstance(user_status, str)
            or isinstance(token_version, bool)
            or not isinstance(token_version, int)
            or token_version < 1
            or not isinstance(tenant_status, str)
            or not isinstance(membership_status, str)
            or not isinstance(role, str)
            or not role.strip()
            or not isinstance(is_locked, bool)
            or not isinstance(must_change_password, bool)
        ):
            return None

        return CachedAuthzState(
            user_status=user_status,
            token_version=token_version,
            tenant_status=tenant_status,
            membership_status=membership_status,
            role=role,
            is_locked=is_locked,
            must_change_password=must_change_password,
        )

    async def set(self, *, user_id: str, tenant_id: str, state: CachedAuthzState) -> None:
        """Cache active authz state with bounded `<= 30s` TTL; suppresses Redis write errors."""
        if self._ttl_seconds <= 0:
            return

        key = self.build_key(user_id=user_id, tenant_id=tenant_id)
        payload = json.dumps(
            {
                "user_status": state.user_status,
                "token_version": state.token_version,
                "tenant_status": state.tenant_status,
                "membership_status": state.membership_status,
                "role": state.role,
                "is_locked": state.is_locked,
                "must_change_password": state.must_change_password,
            },
            separators=(",", ":"),
        )
        try:
            await self._get_client().set(key, payload, ex=self._ttl_seconds)
        except (RedisError, OSError, TimeoutError):
            logger.warning("Redis unavailable writing authz cache; continuing safely.")

    async def invalidate_user(
        self, *, user_id: str, tenant_ids: Sequence[str] | None = None
    ) -> None:
        """Best-effort cache eviction for a user's authorization entries."""
        if self._ttl_seconds <= 0:
            return
        keys = [self.build_key(user_id=user_id, tenant_id=tid) for tid in (tenant_ids or ())]
        if not keys:
            return
        try:
            await self._get_client().delete(*keys)
        except (RedisError, OSError, TimeoutError):
            logger.warning("Redis unavailable invalidating authz cache; continuing safely.")


def get_authz_cache(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthzCache:
    """Return the app-scoped bounded Redis AuthzCache."""
    cache: AuthzCache | None = getattr(request.app.state, "authz_cache", None)
    if cache is None:
        cache = AuthzCache.from_settings(settings)
        request.app.state.authz_cache = cache
    return cache
