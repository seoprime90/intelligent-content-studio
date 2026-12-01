"""CostCalculator & UsageTracker: separates measured vs estimated cost without inventing tokens."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai.contracts import TokenUsage
from icpe.ai.exceptions import BudgetExceededError
from icpe.db.ai_models import AIModel, AITaskProfile, AIUsageRecord
from icpe.db.base import utcnow


class CostCalculator:
    """Computes cost only from real usage and registered model pricing."""

    @staticmethod
    def calculate(
        usage: TokenUsage, model: AIModel | None
    ) -> tuple[float | None, float | None, str]:
        if usage.measured_cost_usd is not None:
            return round(usage.measured_cost_usd, 8), None, "measured"

        if (
            model is not None
            and usage.input_tokens is not None
            and model.input_cost_per_1m is not None
        ):
            in_cost = (usage.input_tokens / 1_000_000.0) * model.input_cost_per_1m
            out_tokens = usage.output_tokens or 0
            out_rate = model.output_cost_per_1m or 0.0
            out_cost = (out_tokens / 1_000_000.0) * out_rate
            return None, round(in_cost + out_cost, 8), "estimated"

        return None, None, "unknown"


class UsageTracker:
    """Persists AI usage & enforces daily task budgets."""

    async def check_daily_budget(
        self, session: AsyncSession, *, tenant_id: str, profile: AITaskProfile
    ) -> None:
        if profile.max_budget_usd_daily is None:
            return
        day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        res = await session.execute(
            select(
                func.coalesce(func.sum(AIUsageRecord.measured_cost_usd), 0.0),
                func.coalesce(func.sum(AIUsageRecord.estimated_cost_usd), 0.0),
            ).where(
                AIUsageRecord.tenant_id == tenant_id,
                AIUsageRecord.task_key == profile.task_key,
                AIUsageRecord.recorded_at >= day_start,
            )
        )
        measured_sum, estimated_sum = res.one()
        spent = float(measured_sum or 0.0) + float(estimated_sum or 0.0)
        if spent >= profile.max_budget_usd_daily:
            raise BudgetExceededError(
                f"Daily budget (${profile.max_budget_usd_daily:.4f}) exceeded "
                f"for task '{profile.task_key}'"
            )

    async def record(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None,
        task_key: str,
        capability: str,
        provider_id: str | None,
        provider_name: str,
        model_key: str,
        correlation_id: str,
        usage: TokenUsage,
        model: AIModel | None,
        latency_ms: int,
        status: str,
    ) -> AIUsageRecord:
        measured, estimated, basis = CostCalculator.calculate(usage, model)
        rec = AIUsageRecord(
            tenant_id=tenant_id,
            site_id=site_id,
            task_key=task_key,
            capability=capability,
            provider_id=provider_id,
            provider_name=provider_name,
            model_key=model_key,
            correlation_id=correlation_id,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            measured_cost_usd=measured,
            estimated_cost_usd=estimated,
            cost_basis=basis,
            latency_ms=latency_ms,
            status=status,
            recorded_at=utcnow(),
        )
        session.add(rec)
        await session.flush()
        return rec

    async def summarize(
        self, session: AsyncSession, *, tenant_id: str, days: int = 30
    ) -> dict[str, Any]:
        since = utcnow() - timedelta(days=days)
        res = await session.execute(
            select(AIUsageRecord).where(
                AIUsageRecord.tenant_id == tenant_id,
                AIUsageRecord.recorded_at >= since,
            )
        )
        rows = list(res.scalars().all())
        by_provider: dict[str, dict[str, Any]] = {}
        total_requests = len(rows)
        total_input_tokens = 0
        total_output_tokens = 0
        total_measured = 0.0
        total_estimated = 0.0

        for r in rows:
            total_input_tokens += r.input_tokens or 0
            total_output_tokens += r.output_tokens or 0
            total_measured += r.measured_cost_usd or 0.0
            total_estimated += r.estimated_cost_usd or 0.0
            bucket = by_provider.setdefault(
                r.provider_name,
                {
                    "provider_name": r.provider_name,
                    "requests": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "measured_cost_usd": 0.0,
                    "estimated_cost_usd": 0.0,
                    "avg_latency_ms": 0.0,
                    "_lat_sum": 0,
                },
            )
            bucket["requests"] += 1
            bucket["input_tokens"] += r.input_tokens or 0
            bucket["output_tokens"] += r.output_tokens or 0
            bucket["measured_cost_usd"] = round(
                bucket["measured_cost_usd"] + (r.measured_cost_usd or 0.0), 6
            )
            bucket["estimated_cost_usd"] = round(
                bucket["estimated_cost_usd"] + (r.estimated_cost_usd or 0.0), 6
            )
            bucket["_lat_sum"] += r.latency_ms

        provider_rows = []
        for b in by_provider.values():
            reqs = max(1, b["requests"])
            b["avg_latency_ms"] = round(b.pop("_lat_sum") / reqs, 1)
            provider_rows.append(b)

        return {
            "days": days,
            "total_requests": total_requests,
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "measured_cost_usd": round(total_measured, 6),
            "estimated_cost_usd": round(total_estimated, 6),
            "by_provider": provider_rows,
        }
