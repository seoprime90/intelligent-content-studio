"""ProviderHealthMonitor with circuit-breaker protection."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai.contracts import BaseProviderAdapter, ProviderHealthResult
from icpe.db.ai_models import AIProvider
from icpe.db.base import utcnow

CIRCUIT_FAILURE_THRESHOLD = 3
CIRCUIT_COOLDOWN_SECONDS = 60


class ProviderHealthMonitor:
    """Tracks provider health and protects against cascading upstream failures."""

    def is_available(self, provider: AIProvider) -> bool:
        if not provider.is_enabled:
            return False
        return not (
            provider.circuit_open_until is not None and provider.circuit_open_until > utcnow()
        )

    async def record_success(self, session: AsyncSession, provider: AIProvider) -> None:
        provider.health_status = "healthy"
        provider.failure_count = 0
        provider.circuit_open_until = None
        provider.last_checked_at = utcnow()
        provider.last_error = None
        await session.flush()

    async def record_failure(
        self, session: AsyncSession, provider: AIProvider, error_message: str
    ) -> None:
        provider.failure_count += 1
        provider.last_checked_at = utcnow()
        provider.last_error = error_message[:500]
        if provider.failure_count >= CIRCUIT_FAILURE_THRESHOLD:
            provider.health_status = "open_circuit"
            provider.circuit_open_until = utcnow() + timedelta(seconds=CIRCUIT_COOLDOWN_SECONDS)
        else:
            provider.health_status = "degraded"
        await session.flush()

    async def probe(
        self,
        session: AsyncSession,
        provider: AIProvider,
        adapter: BaseProviderAdapter,
        model_key: str | None = None,
    ) -> ProviderHealthResult:
        res = await adapter.health_check(model_key=model_key)
        provider.last_checked_at = utcnow()
        if res.ok:
            provider.health_status = "healthy"
            provider.failure_count = 0
            provider.circuit_open_until = None
            provider.last_error = None
        else:
            provider.health_status = res.status
            provider.last_error = res.message[:500]
        await session.flush()
        return res
