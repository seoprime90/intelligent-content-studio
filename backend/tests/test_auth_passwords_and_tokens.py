"""Unit & security-control tests for Argon2id, Ed25519 JWTs, CSRF/Origin, and rate limits."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi import Response
from redis.exceptions import ConnectionError as RedisConnectionError
from starlette.requests import Request

from icpe.config import Settings
from icpe.security.csrf import (
    AUTH_COOKIE_PATH,
    CSRF_COOKIE_NAME,
    CSRF_COOKIE_PATH,
    CSRF_HEADER_NAME,
    REFRESH_COOKIE_NAME,
    CsrfValidationError,
    clear_auth_cookies,
    set_auth_cookies,
    validate_double_submit_csrf,
    validate_origin_or_referer,
)
from icpe.security.passwords import (
    BoundedArgon2idHasher,
    PasswordHasherOverloadedError,
    PasswordPolicyError,
    validate_password_for_creation,
    validate_password_for_verification,
)
from icpe.security.rate_limit import (
    AuthRateLimiter,
    RateLimiterUnavailableError,
    RateLimitExceededError,
)
from icpe.security.tokens import (
    Ed25519KeyRing,
    TokenValidationError,
    extract_ip_prefix,
    generate_ed25519_pem_pair,
    hash_email,
    hash_user_agent,
    sha256_hex,
)


def _make_request(
    *,
    headers: list[tuple[str, str]] | None = None,
    cookies: dict[str, str] | None = None,
    client: tuple[str, int] = ("203.0.113.10", 45678),
) -> Request:
    raw_headers: list[tuple[bytes, bytes]] = []
    for k, v in headers or []:
        raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    if cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_str.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": raw_headers,
        "client": client,
    }
    return Request(scope)


# ---------------------------------------------------------------------------
# 1. Password length policy & bounded Argon2id verification
# ---------------------------------------------------------------------------


def test_password_length_separation_enforced_pre_hash() -> None:
    validate_password_for_verification("x")
    validate_password_for_verification("short-8c")
    validate_password_for_verification("a" * 128)
    with pytest.raises(PasswordPolicyError):
        validate_password_for_verification("")
    with pytest.raises(PasswordPolicyError):
        validate_password_for_verification("a" * 129)

    validate_password_for_creation("a" * 12)
    validate_password_for_creation("a" * 128)
    with pytest.raises(PasswordPolicyError):
        validate_password_for_creation("11-char-pw!")
    with pytest.raises(PasswordPolicyError):
        validate_password_for_creation("a" * 129)


async def test_argon2_hash_verify_legacy_short_and_dummy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hasher = BoundedArgon2idHasher(
        memory_cost_kib=19456,
        time_cost=2,
        parallelism=1,
        max_concurrency=2,
        queue_timeout_seconds=1.0,
    )
    try:
        encoded_new = await hasher.hash_password("CorrectHorseBattery12!")
        assert encoded_new.startswith("$argon2id$v=19$m=19456,t=2,p=1$")
        assert await hasher.verify_password("CorrectHorseBattery12!", encoded_new) is True
        assert await hasher.verify_password("WrongPassword123!", encoded_new) is False

        # Simulate a legacy <12-char Argon2id password hash already stored in DB.
        legacy_hash = hasher._hasher.hash("legacy8!")
        assert await hasher.verify_password("legacy8!", legacy_hash) is True
        assert await hasher.verify_dummy("anything-short") is False

        called = False

        def spy_verify(*_args: object) -> bool:
            nonlocal called
            called = True
            return False

        monkeypatch.setattr(hasher, "_verify_sync", spy_verify)
        with pytest.raises(PasswordPolicyError):
            await hasher.verify_password("a" * 129, encoded_new)
        assert called is False
    finally:
        hasher.close()


async def test_argon2_semaphore_overload_raises_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hasher = BoundedArgon2idHasher(
        memory_cost_kib=19456,
        time_cost=2,
        parallelism=1,
        max_concurrency=1,
        queue_timeout_seconds=0.05,
    )

    def slow_verify(_h: str, _p: str) -> bool:
        time.sleep(0.15)
        return False

    monkeypatch.setattr(hasher, "_verify_sync", slow_verify)
    try:
        with pytest.raises(PasswordHasherOverloadedError):
            await asyncio.gather(
                hasher.verify_dummy("pass-one"),
                hasher.verify_dummy("pass-two"),
            )
    finally:
        await hasher.aclose()


async def test_cancellation_holds_permit_until_thread_finishes_and_bounds_concurrency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hasher = BoundedArgon2idHasher(
        memory_cost_kib=19456,
        time_cost=2,
        parallelism=1,
        max_concurrency=2,
        queue_timeout_seconds=0.05,
    )
    lock = threading.Lock()
    two_started = threading.Event()
    allow_finish = threading.Event()
    started_count = 0
    active_count = 0
    max_active_seen = 0

    def blocking_verify(_h: str, _p: str) -> bool:
        nonlocal started_count, active_count, max_active_seen
        with lock:
            started_count += 1
            active_count += 1
            max_active_seen = max(max_active_seen, active_count)
            if started_count == 2:
                two_started.set()
        try:
            allow_finish.wait(timeout=5.0)
            return False
        finally:
            with lock:
                active_count -= 1

    monkeypatch.setattr(hasher, "_verify_sync", blocking_verify)
    try:
        sem = hasher._get_semaphore()
        assert sem._value == 2

        t1 = asyncio.create_task(hasher.verify_dummy("pw-1"))
        t2 = asyncio.create_task(hasher.verify_dummy("pw-2"))
        assert await asyncio.to_thread(two_started.wait, 2.0)
        assert sem._value == 0

        # Cancel both awaiting coroutines while both worker threads are still blocked.
        t1.cancel()
        t2.cancel()
        for t in (t1, t2):
            with pytest.raises(asyncio.CancelledError):
                await t

        # Permits must stay occupied until worker threads actually exit!
        assert sem.locked() is True
        assert sem._value == 0

        # Submitting additional requests while threads are active cannot bypass concurrency;
        # they fail with PasswordHasherOverloadedError and never enter the executor.
        r1, r2 = await asyncio.gather(
            hasher.verify_dummy("pw-3"),
            hasher.verify_dummy("pw-4"),
            return_exceptions=True,
        )
        assert isinstance(r1, PasswordHasherOverloadedError)
        assert isinstance(r2, PasswordHasherOverloadedError)
        assert started_count == 2
        assert max_active_seen == 2

        # Repeated cancellation storm during occupied slots also cannot grow queued work.
        storm_tasks = [asyncio.create_task(hasher.verify_dummy(f"storm-{i}")) for i in range(20)]
        await asyncio.sleep(0.01)
        for st in storm_tasks:
            st.cancel()
        storm_outcomes = await asyncio.gather(*storm_tasks, return_exceptions=True)
        assert all(
            isinstance(o, (asyncio.CancelledError, PasswordHasherOverloadedError))
            for o in storm_outcomes
        )
        assert started_count == 2
        assert max_active_seen == 2
        assert hasher._executor._work_queue.qsize() == 0

        # Unblock worker threads and wait for event-loop callbacks to release permits once.
        allow_finish.set()
        for _ in range(50):
            if sem._value == 2 and active_count == 0:
                break
            await asyncio.sleep(0.01)
        assert active_count == 0
        assert sem._value == 2

        # Fresh work runs cleanly using restored capacity.
        assert await hasher.verify_dummy("pw-after") is False
        assert started_count == 3
        assert sem._value == 2
    finally:
        allow_finish.set()
        await hasher.aclose()


async def test_executor_exceptions_and_graceful_aclose_release_permits_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hasher = BoundedArgon2idHasher(
        memory_cost_kib=19456,
        time_cost=2,
        parallelism=1,
        max_concurrency=1,
        queue_timeout_seconds=0.2,
    )
    entered = threading.Event()
    allow_raise = threading.Event()
    mode = "raise_sync"

    def faulty_verify(_h: str, _p: str) -> bool:
        entered.set()
        if mode == "wait_then_raise":
            allow_raise.wait(timeout=5.0)
        raise RuntimeError("synthetic thread failure")

    monkeypatch.setattr(hasher, "_verify_sync", faulty_verify)
    sem = hasher._get_semaphore()

    # 1. Uncancelled executor exception propagates and releases capacity exactly once.
    with pytest.raises(RuntimeError, match="synthetic thread failure"):
        await hasher.verify_dummy("pw-exc-1")
    assert sem._value == 1

    # 2. Cancelled caller whose executor thread subsequently raises still releases exact once.
    mode = "wait_then_raise"
    entered.clear()
    task_cancel_exc = asyncio.create_task(hasher.verify_dummy("pw-exc-2"))
    assert await asyncio.to_thread(entered.wait, 2.0)
    task_cancel_exc.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task_cancel_exc
    assert sem._value == 0

    allow_raise.set()
    for _ in range(50):
        if sem._value == 1:
            break
        await asyncio.sleep(0.01)
    assert sem._value == 1

    # 3. Graceful aclose() waits for active worker thread completion without leaking permits
    # and rejects subsequent submissions cleanly.
    entered.clear()
    allow_raise.clear()
    in_flight = asyncio.create_task(hasher.verify_dummy("pw-shutdown"))
    assert await asyncio.to_thread(entered.wait, 2.0)

    close_task = asyncio.create_task(hasher.aclose())
    await asyncio.sleep(0.01)
    assert close_task.done() is False

    with pytest.raises(PasswordHasherOverloadedError):
        await hasher.verify_dummy("pw-rejected-during-shutdown")

    allow_raise.set()
    await close_task
    with pytest.raises(RuntimeError, match="synthetic thread failure"):
        await in_flight
    assert sem._value == 1


# ---------------------------------------------------------------------------
# 2. Ed25519 JWT signing, verification, kid rotation & clock skew
# ---------------------------------------------------------------------------


def test_ed25519_keyring_rotation_leeway_and_alg_rejection() -> None:
    priv1_pem, pub1_pem = generate_ed25519_pem_pair()
    priv2_pem, pub2_pem = generate_ed25519_pem_pair()

    s1 = Settings(
        _env_file=None,
        icpe_env="test",
        icpe_jwt_active_kid="k1",
        icpe_jwt_private_key_pem=priv1_pem,
        icpe_jwt_verification_keys=json.dumps({"k1": pub1_pem}),
        icpe_jwt_leeway_seconds=10,
    )
    ring1 = Ed25519KeyRing.from_settings(s1)
    tok_old, ttl = ring1.issue_access_token(
        user_id="usr_1", tenant_id="ten_1", role="admin", token_version=3
    )
    assert ttl == 900

    # Retiring key k1 remains verifiable while k2 becomes active.
    s2 = Settings(
        _env_file=None,
        icpe_env="test",
        icpe_jwt_active_kid="k2",
        icpe_jwt_private_key_pem=priv2_pem,
        icpe_jwt_verification_keys=json.dumps({"k1": pub1_pem, "k2": pub2_pem}),
        icpe_jwt_leeway_seconds=10,
    )
    ring2 = Ed25519KeyRing.from_settings(s2)
    verified_old = ring2.verify_access_token(tok_old)
    assert verified_old.kid == "k1"
    assert verified_old.user_id == "usr_1"
    assert verified_old.tenant_id == "ten_1"
    assert verified_old.token_version == 3

    tok_new, _ = ring2.issue_access_token(
        user_id="usr_2", tenant_id="ten_2", role="owner", token_version=1
    )
    assert jwt.get_unverified_header(tok_new)["kid"] == "k2"
    assert ring2.verify_access_token(tok_new).kid == "k2"

    # Clock skew: <=10s leeway passes, >10s fails.
    now = datetime.now(UTC)
    skewed_ok, _ = ring2.issue_access_token(
        user_id="usr_3",
        tenant_id="ten_1",
        role="editor",
        token_version=1,
        now=now + timedelta(seconds=8),
    )
    assert ring2.verify_access_token(skewed_ok).user_id == "usr_3"

    skewed_future, _ = ring2.issue_access_token(
        user_id="usr_3",
        tenant_id="ten_1",
        role="editor",
        token_version=1,
        now=now + timedelta(seconds=15),
    )
    with pytest.raises(TokenValidationError):
        ring2.verify_access_token(skewed_future)

    expired_old, _ = ring2.issue_access_token(
        user_id="usr_3",
        tenant_id="ten_1",
        role="editor",
        token_version=1,
        now=now - timedelta(seconds=920),
    )
    with pytest.raises(TokenValidationError):
        ring2.verify_access_token(expired_old)

    # Algorithm confusion (HS256, none) and unknown kid must fail closed.
    hs_tok = jwt.encode(
        {
            "iss": s2.icpe_jwt_issuer,
            "aud": s2.icpe_jwt_audience,
            "sub": "usr_1",
            "tenant_id": "ten_1",
            "role": "owner",
            "tv": 1,
            "jti": "j1",
            "iat": int(now.timestamp()),
            "nbf": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=15)).timestamp()),
            "idp": "internal",
        },
        "attacker-hmac-secret-over-32-bytes-long",
        algorithm="HS256",
        headers={"kid": "k2"},
    )
    with pytest.raises(TokenValidationError):
        ring2.verify_access_token(hs_tok)

    none_tok = jwt.encode(
        {"sub": "usr_1"},
        None,  # type: ignore[arg-type]
        algorithm="none",
        headers={"kid": "k2"},
    )
    with pytest.raises(TokenValidationError):
        ring2.verify_access_token(none_tok)

    rogue_priv = Ed25519PrivateKey.generate()
    rogue_pem = rogue_priv.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode(
        "utf-8"
    )
    rogue_pub = (
        rogue_priv.public_key()
        .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        .decode("utf-8")
    )
    rogue_ring = Ed25519KeyRing.from_settings(
        Settings(
            _env_file=None,
            icpe_env="test",
            icpe_jwt_active_kid="rogue-kid",
            icpe_jwt_private_key_pem=rogue_pem,
            icpe_jwt_verification_keys=json.dumps({"rogue-kid": rogue_pub}),
        )
    )
    unknown_kid_tok, _ = rogue_ring.issue_access_token(
        user_id="usr_1", tenant_id="ten_1", role="owner", token_version=1
    )
    with pytest.raises(TokenValidationError):
        ring2.verify_access_token(unknown_kid_tok)


# ---------------------------------------------------------------------------
# 3. CSRF, Origin/Referer validation & cookie attributes
# ---------------------------------------------------------------------------


def test_origin_referer_fallback_and_double_submit_csrf() -> None:
    prod_settings = Settings(
        _env_file=None,
        icpe_env="staging",
        icpe_cors_origins="https://studio.example.com",
    )

    # Matching Origin passes.
    req_ok = _make_request(headers=[("Origin", "https://studio.example.com")])
    assert validate_origin_or_referer(req_ok, prod_settings) == "https://studio.example.com"

    # Absent Origin falls back to Referer origin.
    req_ref = _make_request(headers=[("Referer", "https://studio.example.com/login?next=/")])
    assert validate_origin_or_referer(req_ref, prod_settings) == "https://studio.example.com"

    # Present "null" or mismatched Origin must NOT fall back to Referer.
    req_null_origin = _make_request(
        headers=[("Origin", "null"), ("Referer", "https://studio.example.com/login")]
    )
    with pytest.raises(CsrfValidationError):
        validate_origin_or_referer(req_null_origin, prod_settings)

    req_bad_origin = _make_request(
        headers=[("Origin", "https://evil.example"), ("Referer", "https://studio.example.com/")]
    )
    with pytest.raises(CsrfValidationError):
        validate_origin_or_referer(req_bad_origin, prod_settings)

    # Absent both Origin and Referer fails closed.
    with pytest.raises(CsrfValidationError):
        validate_origin_or_referer(_make_request(), prod_settings)

    # Double-submit CSRF requires Origin/Referer + matching cookie & header.
    req_csrf_ok = _make_request(
        headers=[("Origin", "https://studio.example.com"), (CSRF_HEADER_NAME, "csrf-123")],
        cookies={CSRF_COOKIE_NAME: "csrf-123"},
    )
    validate_double_submit_csrf(req_csrf_ok, prod_settings)

    req_csrf_mismatch = _make_request(
        headers=[("Origin", "https://studio.example.com"), (CSRF_HEADER_NAME, "csrf-wrong")],
        cookies={CSRF_COOKIE_NAME: "csrf-123"},
    )
    with pytest.raises(CsrfValidationError):
        validate_double_submit_csrf(req_csrf_mismatch, prod_settings)


def test_auth_cookie_flags_by_environment() -> None:
    prod_settings = Settings(_env_file=None, icpe_env="staging")
    dev_settings = Settings(_env_file=None, icpe_env="development")

    resp_prod = Response()
    set_auth_cookies(
        resp_prod,
        settings=prod_settings,
        refresh_token="ref-secret",
        csrf_token="csrf-public",
    )
    cookies_prod = resp_prod.headers.getlist("set-cookie")
    refresh_hdr = next(c for c in cookies_prod if c.startswith(f"{REFRESH_COOKIE_NAME}="))
    csrf_hdr = next(c for c in cookies_prod if c.startswith(f"{CSRF_COOKIE_NAME}="))

    assert "HttpOnly" in refresh_hdr
    assert "Secure" in refresh_hdr
    assert "samesite=lax" in refresh_hdr.lower()
    assert f"Path={AUTH_COOKIE_PATH}" in refresh_hdr

    assert "HttpOnly" not in csrf_hdr
    assert "Secure" in csrf_hdr
    assert f"Path={CSRF_COOKIE_PATH}" in csrf_hdr

    resp_dev = Response()
    set_auth_cookies(
        resp_dev,
        settings=dev_settings,
        refresh_token="ref-secret",
        csrf_token="csrf-public",
    )
    for hdr in resp_dev.headers.getlist("set-cookie"):
        assert "Secure" not in hdr

    resp_clear = Response()
    clear_auth_cookies(resp_clear, settings=prod_settings)
    cleared = resp_clear.headers.getlist("set-cookie")
    assert any(c.startswith(f"{REFRESH_COOKIE_NAME}=") and "Max-Age=0" in c for c in cleared)
    assert any(c.startswith(f"{CSRF_COOKIE_NAME}=") and "Max-Age=0" in c for c in cleared)


# ---------------------------------------------------------------------------
# 4. IP prefix normalization & Redis outage matrix
# ---------------------------------------------------------------------------


def test_ip_prefix_and_redacted_hashes() -> None:
    assert extract_ip_prefix("203.0.113.42") == "203.0.113.0/24"
    assert extract_ip_prefix("::ffff:203.0.113.42") == "203.0.113.0/24"
    assert extract_ip_prefix("2001:db8:abcd:1234::1") == "2001:db8:abcd::/48"
    assert extract_ip_prefix("invalid-ip") is None
    assert extract_ip_prefix(None) is None

    assert hash_email(" User@Example.COM ") == sha256_hex("user@example.com")
    ua = hash_user_agent("Mozilla/5.0")
    assert ua is not None and len(ua) == 64


class _BrokenRedis:
    async def eval(self, *_args: object, **_kwargs: object) -> object:
        raise RedisConnectionError("redis down")

    async def scan_iter(self, **_kwargs: object) -> AsyncIterator[str]:
        raise RedisConnectionError("redis down")
        yield ""  # pragma: no cover

    async def delete(self, *_keys: object) -> int:
        raise RedisConnectionError("redis down")


async def test_rate_limiter_per_endpoint_outage_matrix() -> None:
    limiter = AuthRateLimiter(
        redis_url="redis://localhost:6380/0",
        redis_client=_BrokenRedis(),  # type: ignore[arg-type]
        enable_lru_fallback=True,
        login_ip_limit=2,
        refresh_ip_limit=3,
    )

    # /login degrades cleanly under Redis outage (with optional LRU backstop at limit=2).
    await limiter.check_login(client_ip="203.0.113.10", email_hash="eh1")
    await limiter.check_login(client_ip="203.0.113.10", email_hash="eh1")
    with pytest.raises(RateLimitExceededError):
        await limiter.check_login(client_ip="203.0.113.10", email_hash="eh1")

    # /refresh degrades cleanly under Redis outage (continues to DB FOR UPDATE).
    await limiter.check_refresh(client_ip="198.51.100.5", token_hash_prefix="th1")

    # /password/change and /invitations/accept fail closed (503).
    with pytest.raises(RateLimiterUnavailableError):
        await limiter.check_password_change(user_id="usr_1", client_ip="203.0.113.10")

    with pytest.raises(RateLimiterUnavailableError):
        await limiter.check_invitation_accept(client_ip="203.0.113.10", token_hash_prefix="tok1")

    # /switch-tenant & cache invalidation suppress Redis outage errors safely.
    await limiter.check_switch_tenant(user_id="usr_1")
    await limiter.invalidate_authz_cache(user_id="usr_1")
