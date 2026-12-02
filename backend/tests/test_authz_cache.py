"""Unit tests for bounded Redis AuthzCache (TTL bounds, validation, Redis failure)."""

from __future__ import annotations

import json

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from icpe.config import Settings
from icpe.security.authz_cache import AuthzCache, CachedAuthzState


class _FakeRedisKV:
    def __init__(self) -> None:
        self.store: dict[str, tuple[str, int | None]] = {}

    async def get(self, key: str) -> str | None:
        item = self.store.get(key)
        return item[0] if item is not None else None

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.store[key] = (value, ex)
        return True


class _BrokenRedisKV:
    async def get(self, _key: str) -> str | None:
        raise RedisConnectionError("redis down")

    async def set(self, _key: str, _value: str, ex: int | None = None) -> bool:
        raise RedisConnectionError("redis down")


def test_authz_cache_rejects_ttl_above_30_or_negative() -> None:
    with pytest.raises(ValueError, match="30 seconds"):
        AuthzCache(redis_url="redis://localhost:6380/0", ttl_seconds=31)
    with pytest.raises(ValueError, match="30 seconds"):
        AuthzCache(redis_url="redis://localhost:6380/0", ttl_seconds=-1)


async def test_authz_cache_roundtrip_and_zero_ttl_disabled() -> None:
    fake = _FakeRedisKV()
    cache = AuthzCache.from_settings(
        Settings(_env_file=None, icpe_env="test", icpe_authz_cache_ttl_seconds=30)
    )
    assert cache.ttl_seconds == 30

    cache_with_fake = AuthzCache(
        redis_url="redis://localhost:6380/0",
        ttl_seconds=25,
        redis_client=fake,  # type: ignore[arg-type]
    )
    state = CachedAuthzState(
        user_status="active",
        token_version=4,
        tenant_status="active",
        membership_status="active",
        role="editor",
        must_change_password=True,
    )
    await cache_with_fake.set(user_id="usr_1", tenant_id="ten_1", state=state)
    key = "authz:usr_1:ten_1"
    assert key in fake.store
    assert fake.store[key][1] == 25

    loaded = await cache_with_fake.get(user_id="usr_1", tenant_id="ten_1")
    assert loaded == state

    # Zero TTL disables caching completely.
    zero_cache = AuthzCache(
        redis_url="redis://localhost:6380/0",
        ttl_seconds=0,
        redis_client=fake,  # type: ignore[arg-type]
    )
    await zero_cache.set(user_id="usr_2", tenant_id="ten_2", state=state)
    assert "authz:usr_2:ten_2" not in fake.store
    assert await zero_cache.get(user_id="usr_1", tenant_id="ten_1") is None


async def test_authz_cache_handles_corrupt_payload_and_redis_outage() -> None:
    fake = _FakeRedisKV()
    cache = AuthzCache(
        redis_url="redis://localhost:6380/0",
        ttl_seconds=30,
        redis_client=fake,  # type: ignore[arg-type]
    )
    fake.store["authz:u:t"] = ("not-json", 30)
    assert await cache.get(user_id="u", tenant_id="t") is None

    fake.store["authz:u:t"] = (json.dumps({"user_status": "active", "token_version": True}), 30)
    assert await cache.get(user_id="u", tenant_id="t") is None

    outage_cache = AuthzCache(
        redis_url="redis://localhost:6380/0",
        ttl_seconds=30,
        redis_client=_BrokenRedisKV(),  # type: ignore[arg-type]
    )
    assert await outage_cache.get(user_id="u", tenant_id="t") is None
    await outage_cache.set(
        user_id="u",
        tenant_id="t",
        state=CachedAuthzState(
            user_status="active",
            token_version=1,
            tenant_status="active",
            membership_status="active",
            role="viewer",
        ),
    )


async def test_authz_cache_treats_legacy_payload_without_must_change_password_as_miss() -> None:
    fake = _FakeRedisKV()
    cache = AuthzCache(
        redis_url="redis://localhost:6380/0",
        ttl_seconds=30,
        redis_client=fake,  # type: ignore[arg-type]
    )
    legacy_payload = {
        "user_status": "active",
        "token_version": 1,
        "tenant_status": "active",
        "membership_status": "active",
        "role": "admin",
        "is_locked": False,
    }
    fake.store["authz:usr_legacy:ten_legacy"] = (json.dumps(legacy_payload), 30)
    assert await cache.get(user_id="usr_legacy", tenant_id="ten_legacy") is None

    bad_type_payload = {**legacy_payload, "must_change_password": "true"}
    fake.store["authz:usr_legacy:ten_legacy"] = (json.dumps(bad_type_payload), 30)
    assert await cache.get(user_id="usr_legacy", tenant_id="ten_legacy") is None
