"""Bounded Argon2id password hashing and verification utilities for internal auth."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import secrets
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import ParamSpec, TypeVar
from weakref import WeakKeyDictionary

import argon2
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from icpe.config import Settings

_P = ParamSpec("_P")
_R = TypeVar("_R")

PASSWORD_VERIFY_MIN_LENGTH = 1
PASSWORD_CREATE_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128


class PasswordPolicyError(ValueError):
    """Raised when a password violates length bounds prior to Argon2id processing."""


class PasswordHasherOverloadedError(RuntimeError):
    """Raised when the bounded Argon2id verification queue times out (HTTP 503)."""


def validate_password_for_creation(password: str) -> None:
    """Validate `12 <= len(password) <= 128` for new password creation or password change."""
    if not isinstance(password, str) or len(password) < PASSWORD_CREATE_MIN_LENGTH:
        raise PasswordPolicyError(
            f"Password must be at least {PASSWORD_CREATE_MIN_LENGTH} characters long."
        )
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordPolicyError(f"Password must not exceed {PASSWORD_MAX_LENGTH} characters.")


def validate_password_for_verification(password: str) -> None:
    """Validate `1 <= len(password) <= 128` prior to Argon2id verification.

    Allows previously established passwords shorter than 12 characters to authenticate
    while still blocking empty inputs and multi-kilobyte hashing DoS attacks.
    """
    if not isinstance(password, str) or len(password) < PASSWORD_VERIFY_MIN_LENGTH:
        raise PasswordPolicyError("Password cannot be empty.")
    if len(password) > PASSWORD_MAX_LENGTH:
        raise PasswordPolicyError(f"Password must not exceed {PASSWORD_MAX_LENGTH} characters.")


class BoundedArgon2idHasher:
    """Bounded Argon2id hasher/verifier isolating CPU and RAM per worker process."""

    def __init__(
        self,
        *,
        memory_cost_kib: int = 19456,
        time_cost: int = 2,
        parallelism: int = 1,
        max_concurrency: int = 4,
        queue_timeout_seconds: float = 2.0,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be at least 1.")
        if queue_timeout_seconds <= 0:
            raise ValueError("queue_timeout_seconds must be positive.")

        self._max_concurrency = max_concurrency
        self._queue_timeout_seconds = queue_timeout_seconds
        self._closed = False
        self._hasher = argon2.PasswordHasher(
            time_cost=time_cost,
            memory_cost=memory_cost_kib,
            parallelism=parallelism,
            hash_len=32,
            salt_len=16,
            type=argon2.Type.ID,
        )
        self._executor = ThreadPoolExecutor(
            max_workers=max_concurrency,
            thread_name_prefix="icpe-argon2",
        )
        # Keep one Semaphore per running event loop so multi-loop async test runners
        # and worker lifespans never hit cross-loop binding RuntimeErrors.
        self._semaphores: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            WeakKeyDictionary()
        )
        # Pre-computed dummy hash using the same Argon2id parameters for uniform work.
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(24))

    @classmethod
    def from_settings(cls, settings: Settings) -> BoundedArgon2idHasher:
        return cls(
            memory_cost_kib=settings.icpe_argon2_memory_kib,
            time_cost=settings.icpe_argon2_time_cost,
            parallelism=settings.icpe_argon2_parallelism,
            max_concurrency=settings.icpe_password_hash_max_concurrency,
            queue_timeout_seconds=settings.icpe_password_hash_queue_timeout_seconds,
        )

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._semaphores.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(self._max_concurrency)
            self._semaphores[loop] = sem
        return sem

    def _hash_sync(self, password: str) -> str:
        return self._hasher.hash(password)

    def _verify_sync(self, encoded_hash: str, password: str) -> bool:
        try:
            return bool(self._hasher.verify(encoded_hash, password))
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def needs_rehash(self, encoded_hash: str) -> bool:
        return self._hasher.check_needs_rehash(encoded_hash)

    async def hash_password(self, password: str) -> str:
        validate_password_for_creation(password)
        return await self._run_bounded(self._hash_sync, password)

    async def verify_password(self, password: str, encoded_hash: str | None) -> bool:
        validate_password_for_verification(password)
        target_hash = encoded_hash if encoded_hash else self._dummy_hash
        verified = await self._run_bounded(self._verify_sync, target_hash, password)
        return bool(encoded_hash) and verified

    async def verify_dummy(self, password: str) -> bool:
        """Execute full bounded Argon2id verification against the dummy hash and return False."""
        validate_password_for_verification(password)
        await self._run_bounded(self._verify_sync, self._dummy_hash, password)
        return False

    async def _run_bounded(
        self, fn: Callable[_P, _R], /, *args: _P.args, **kwargs: _P.kwargs
    ) -> _R:
        """Execute `fn` in the bounded executor while holding its permit until thread exit.

        Cancelling the awaiting coroutine immediately raises `CancelledError` to the caller
        without releasing the semaphore permit early; the permit is released on the owning
        event loop strictly via the underlying `concurrent.futures.Future` completion callback
        after the executor operation itself returns or raises.
        """
        if self._closed:
            raise PasswordHasherOverloadedError("Password hasher is shutting down.")

        sem = self._get_semaphore()
        try:
            await asyncio.wait_for(sem.acquire(), timeout=self._queue_timeout_seconds)
        except TimeoutError as exc:
            raise PasswordHasherOverloadedError(
                "Password verification capacity temporarily exhausted."
            ) from exc

        if self._closed:
            sem.release()
            raise PasswordHasherOverloadedError("Password hasher is shutting down.")

        loop = asyncio.get_running_loop()
        async_fut: asyncio.Future[_R] = loop.create_future()
        work = functools.partial(fn, *args, **kwargs)

        try:
            thread_fut: Future[_R] = self._executor.submit(work)
        except RuntimeError as exc:
            sem.release()
            raise PasswordHasherOverloadedError("Password hasher executor is unavailable.") from exc

        def _finish_on_loop(done_cf: Future[_R]) -> None:
            try:
                if done_cf.cancelled():
                    if not async_fut.done():
                        async_fut.cancel()
                    return
                exc = done_cf.exception()
                if exc is not None:
                    if not async_fut.done():
                        async_fut.set_exception(exc)
                elif not async_fut.done():
                    async_fut.set_result(done_cf.result())
            finally:
                # Ownership of the permit transfers strictly to this callback once submitted,
                # so normal completion, executor exceptions, and cancelled callers release once.
                sem.release()

        def _on_thread_done(done_cf: Future[_R]) -> None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_finish_on_loop, done_cf)

        thread_fut.add_done_callback(_on_thread_done)
        return await async_fut

    def close(self, *, wait: bool = True) -> None:
        self._closed = True
        self._executor.shutdown(wait=wait, cancel_futures=True)

    async def aclose(self) -> None:
        """Gracefully stop accepting new hashes and wait for in-flight executor threads."""
        self._closed = True
        await asyncio.to_thread(self._executor.shutdown, True, cancel_futures=True)
