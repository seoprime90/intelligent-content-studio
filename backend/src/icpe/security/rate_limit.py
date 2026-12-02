"""Redis fixed-window rate limiter with per-endpoint outage matrix."""

from __future__ import annotations

import contextlib
import logging
import time
from collections import OrderedDict
from typing import cast

import redis.asyncio as aioredis
from redis.exceptions import RedisError

from icpe.config import Settings
from icpe.security.tokens import extract_ip_prefix

logger = logging.getLogger(__name__)

_INCR_WITH_EXPIRE_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
local ttl = redis.call('TTL', KEYS[1])
if ttl < 0 then
    ttl = tonumber(ARGV[1])
    redis.call('EXPIRE', KEYS[1], ttl)
end
return {current, ttl}
"""


class RateLimitExceededError(Exception):
    """Raised when a pre-hash or auth rate-limit window is exceeded (HTTP 429)."""

    def __init__(self, message: str, *, retry_after_seconds: int = 60) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, retry_after_seconds)


class RateLimiterUnavailableError(Exception):
    """Raised on fail-closed endpoints when Redis is unavailable (HTTP 503)."""


class _WorkerLruIpLimiter:
    """Bounded-memory per-worker LRU fixed-window IP limiter for Redis outage fallback only."""

    def __init__(self, *, max_entries: int = 10_000) -> None:
        self._max_entries = max_entries
        self._buckets: OrderedDict[str, tuple[int, float]] = OrderedDict()

    def allow(self, key: str, *, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        entry = self._buckets.get(key)
        if entry is None or now >= entry[1]:
            expires_at = now + window_seconds
            self._buckets[key] = (1, expires_at)
            self._buckets.move_to_end(key)
            while len(self._buckets) > self._max_entries:
                self._buckets.popitem(last=False)
            return True, window_seconds

        count, expires_at = entry
        new_count = count + 1
        self._buckets[key] = (new_count, expires_at)
        self._buckets.move_to_end(key)
        remaining_ttl = max(1, int(expires_at - now) + 1)
        return new_count <= limit, remaining_ttl


class AuthRateLimiter:
    """Applies AUTH-02 pre-hash rate limits and per-endpoint Redis outage policy."""

    def __init__(
        self,
        *,
        redis_url: str,
        redis_client: aioredis.Redis | None = None,
        enable_lru_fallback: bool = True,
        login_ip_limit: int = 20,
        login_email_limit: int = 10,
        login_window_seconds: int = 60,
        refresh_ip_limit: int = 60,
        refresh_token_limit: int = 15,
        refresh_window_seconds: int = 60,
        password_change_limit: int = 5,
        password_change_ip_limit: int = 15,
        password_change_window_seconds: int = 300,
        invite_ip_limit: int = 10,
        invite_token_limit: int = 5,
        invite_window_seconds: int = 300,
        switch_tenant_limit: int = 30,
        switch_tenant_window_seconds: int = 60,
    ) -> None:
        self._redis_url = redis_url
        self._client = redis_client
        self._owns_client = redis_client is None
        self._enable_lru_fallback = enable_lru_fallback
        self._lru = _WorkerLruIpLimiter()

        self._login_ip_limit = login_ip_limit
        self._login_email_limit = login_email_limit
        self._login_window_seconds = login_window_seconds
        self._refresh_ip_limit = refresh_ip_limit
        self._refresh_token_limit = refresh_token_limit
        self._refresh_window_seconds = refresh_window_seconds
        self._password_change_limit = password_change_limit
        self._password_change_ip_limit = password_change_ip_limit
        self._password_change_window_seconds = password_change_window_seconds
        self._invite_ip_limit = invite_ip_limit
        self._invite_token_limit = invite_token_limit
        self._invite_window_seconds = invite_window_seconds
        self._switch_tenant_limit = switch_tenant_limit
        self._switch_tenant_window_seconds = switch_tenant_window_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> AuthRateLimiter:
        return cls(
            redis_url=settings.redis_url,
            enable_lru_fallback=settings.icpe_auth_rate_limit_lru_fallback,
        )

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

    async def _increment_redis(self, key: str, window_seconds: int) -> tuple[int, int]:
        client = self._get_client()
        raw = await client.eval(_INCR_WITH_EXPIRE_LUA, 1, key, str(window_seconds))
        pair = cast(list[int | str], raw)
        return int(pair[0]), max(1, int(pair[1]))

    async def _enforce_redis_limits(self, checks: list[tuple[str, int, int]]) -> None:
        for key, limit, window_seconds in checks:
            count, ttl = await self._increment_redis(key, window_seconds)
            if count > limit:
                raise RateLimitExceededError(
                    "Too many requests. Please try again later.",
                    retry_after_seconds=ttl,
                )

    def _fallback_lru(self, key: str, *, limit: int, window_seconds: int) -> None:
        if not self._enable_lru_fallback:
            return
        allowed, ttl = self._lru.allow(key, limit=limit, window_seconds=window_seconds)
        if not allowed:
            raise RateLimitExceededError(
                "Too many requests. Please try again later.",
                retry_after_seconds=ttl,
            )

    @staticmethod
    def _ip_bucket_key(client_ip: str | None) -> str:
        prefix = extract_ip_prefix(client_ip)
        return prefix if prefix is not None else "unknown"

    async def check_login(self, *, client_ip: str | None, email_hash: str) -> None:
        ip_key = self._ip_bucket_key(client_ip)
        checks = [
            (f"rl:auth:login:ip:{ip_key}", self._login_ip_limit, self._login_window_seconds),
            (
                f"rl:auth:login:email:{email_hash[:24]}",
                self._login_email_limit,
                self._login_window_seconds,
            ),
        ]
        try:
            await self._enforce_redis_limits(checks)
        except (RedisError, OSError, TimeoutError):
            logger.warning(
                "Redis unavailable during login rate-limit check; degrading to DB lockout."
            )
            self._fallback_lru(
                f"login:{ip_key}",
                limit=self._login_ip_limit,
                window_seconds=self._login_window_seconds,
            )

    async def check_refresh(self, *, client_ip: str | None, token_hash_prefix: str) -> None:
        ip_key = self._ip_bucket_key(client_ip)
        checks = [
            (
                f"rl:auth:refresh:ip:{ip_key}",
                self._refresh_ip_limit,
                self._refresh_window_seconds,
            ),
            (
                f"rl:auth:refresh:tok:{token_hash_prefix[:16]}",
                self._refresh_token_limit,
                self._refresh_window_seconds,
            ),
        ]
        try:
            await self._enforce_redis_limits(checks)
        except (RedisError, OSError, TimeoutError):
            logger.warning(
                "Redis unavailable during refresh rate-limit check; continuing via PG FOR UPDATE."
            )
            self._fallback_lru(
                f"refresh:{ip_key}",
                limit=self._refresh_ip_limit,
                window_seconds=self._refresh_window_seconds,
            )

    async def check_password_change(self, *, user_id: str, client_ip: str | None) -> None:
        """Fail closed (503) if Redis rate-limiter is unavailable."""
        ip_key = self._ip_bucket_key(client_ip)
        checks = [
            (
                f"rl:auth:pwchange:uid:{user_id}",
                self._password_change_limit,
                self._password_change_window_seconds,
            ),
            (
                f"rl:auth:pwchange:ip:{ip_key}",
                self._password_change_ip_limit,
                self._password_change_window_seconds,
            ),
        ]
        try:
            await self._enforce_redis_limits(checks)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis unavailable for fail-closed password change endpoint.")
            raise RateLimiterUnavailableError(
                "Authentication rate limiter is temporarily unavailable."
            ) from exc

    async def check_invitation_accept(
        self, *, client_ip: str | None, token_hash_prefix: str
    ) -> None:
        """Fail closed (503) if Redis rate-limiter is unavailable."""
        ip_key = self._ip_bucket_key(client_ip)
        checks = [
            (
                f"rl:auth:invite:ip:{ip_key}",
                self._invite_ip_limit,
                self._invite_window_seconds,
            ),
            (
                f"rl:auth:invite:tok:{token_hash_prefix[:16]}",
                self._invite_token_limit,
                self._invite_window_seconds,
            ),
        ]
        try:
            await self._enforce_redis_limits(checks)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis unavailable for fail-closed invitation accept endpoint.")
            raise RateLimiterUnavailableError(
                "Invitation rate limiter is temporarily unavailable."
            ) from exc

    async def check_invitation_create(
        self, *, tenant_id: str, actor_user_id: str, client_ip: str | None
    ) -> None:
        """Fail closed when tenant invitation creation cannot be rate limited."""
        ip_key = self._ip_bucket_key(client_ip)
        checks = [
            (
                f"rl:tenant-invite:create:tenant:{tenant_id}",
                self._invite_ip_limit,
                self._invite_window_seconds,
            ),
            (
                f"rl:tenant-invite:create:actor:{actor_user_id}",
                self._invite_token_limit,
                self._invite_window_seconds,
            ),
            (
                f"rl:tenant-invite:create:ip:{ip_key}",
                self._invite_ip_limit,
                self._invite_window_seconds,
            ),
        ]
        try:
            await self._enforce_redis_limits(checks)
        except (RedisError, OSError, TimeoutError) as exc:
            raise RateLimiterUnavailableError(
                "Invitation rate limiter is temporarily unavailable."
            ) from exc

    async def check_invitation_resend(
        self, *, tenant_id: str, actor_user_id: str, invitation_id: str, client_ip: str | None
    ) -> None:
        """Fail closed when invitation resend cannot be rate limited."""
        ip_key = self._ip_bucket_key(client_ip)
        checks = [
            (
                f"rl:tenant-invite:resend:tenant:{tenant_id}",
                self._invite_ip_limit,
                self._invite_window_seconds,
            ),
            (
                f"rl:tenant-invite:resend:actor:{actor_user_id}",
                self._invite_token_limit,
                self._invite_window_seconds,
            ),
            (
                f"rl:tenant-invite:resend:invitation:{invitation_id}",
                self._invite_token_limit,
                self._invite_window_seconds,
            ),
            (
                f"rl:tenant-invite:resend:ip:{ip_key}",
                self._invite_ip_limit,
                self._invite_window_seconds,
            ),
        ]
        try:
            await self._enforce_redis_limits(checks)
        except (RedisError, OSError, TimeoutError) as exc:
            raise RateLimiterUnavailableError(
                "Invitation rate limiter is temporarily unavailable."
            ) from exc

    async def check_switch_tenant(self, *, user_id: str) -> None:
        checks = [
            (
                f"rl:auth:switch:{user_id}",
                self._switch_tenant_limit,
                self._switch_tenant_window_seconds,
            )
        ]
        try:
            await self._enforce_redis_limits(checks)
        except (RedisError, OSError, TimeoutError):
            logger.warning(
                "Redis unavailable during switch-tenant rate-limit check; continuing DB check."
            )

    async def invalidate_authz_cache(self, *, user_id: str) -> None:
        """Best-effort post-commit `authz:<user_id>:*` invalidation; suppresses Redis failures."""
        pattern = f"authz:{user_id}:*"
        try:
            client = self._get_client()
            keys = [key async for key in client.scan_iter(match=pattern, count=100)]
            if keys:
                await client.delete(*keys)
        except (RedisError, OSError, TimeoutError):
            logger.warning("Redis cache invalidation failed post-commit; continuing safely.")
