"""TaskRouter, FallbackManager, and AIRequestLogger with capability enforcement."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai.contracts import (
    BaseProviderAdapter,
    DecisionProvider,
    DecisionQuestion,
    DecisionResponse,
    LLMProvider,
    LLMTextResponse,
    TokenUsage,
)
from icpe.ai.cost import UsageTracker
from icpe.ai.exceptions import AIProviderError, NoCompatibleProviderError
from icpe.ai.health import ProviderHealthMonitor
from icpe.ai.registry import ProviderRegistry, TaskProfileRegistry
from icpe.db.ai_models import AIModel, AIProvider, AIRequestLog, AITaskProfile
from icpe.db.base import utcnow


@dataclass(slots=True)
class RouteCandidate:
    provider: AIProvider
    model: AIModel | None
    priority: int
    is_fallback: bool


@dataclass(slots=True)
class RoutedExecutionResult[T]:
    result: T
    provider_name: str
    vendor: str
    model_key: str
    correlation_id: str
    is_fallback: bool
    latency_ms: int


class AIRequestLogger:
    """Persists sanitized AI request logs without exposing secrets."""

    async def log(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None,
        correlation_id: str,
        task_key: str,
        capability: str,
        provider_name: str,
        model_key: str,
        attempt_number: int,
        is_fallback: bool,
        latency_ms: int,
        status: str,
        error_code: str | None = None,
        error_message: str | None = None,
        request_meta: dict[str, Any] | None = None,
        response_meta: dict[str, Any] | None = None,
    ) -> AIRequestLog:
        row = AIRequestLog(
            tenant_id=tenant_id,
            site_id=site_id,
            correlation_id=correlation_id,
            task_key=task_key,
            capability=capability,
            provider_name=provider_name,
            model_key=model_key,
            attempt_number=attempt_number,
            is_fallback=is_fallback,
            latency_ms=latency_ms,
            status=status,
            error_code=error_code,
            error_message=(error_message or "")[:400] if error_message else None,
            request_meta_json=request_meta or {},
            response_meta_json=response_meta or {},
            created_at=utcnow(),
        )
        session.add(row)
        await session.flush()
        return row


class FallbackManager:
    """Builds strictly capability-compatible fallback candidate chains."""

    @staticmethod
    def _supports(provider: AIProvider, model: AIModel | None, capability: str) -> bool:
        prov_caps = {c.capability_id for c in provider.capabilities}
        if capability not in prov_caps:
            return False
        if model is not None:
            if not model.is_enabled:
                return False
            if capability not in (model.capabilities_json or []):
                return False
        return True

    def order_candidates(
        self,
        *,
        profile: AITaskProfile,
        providers_by_id: dict[str, AIProvider],
        health: ProviderHealthMonitor,
    ) -> list[RouteCandidate]:
        req_cap = profile.required_capability
        primaries: list[RouteCandidate] = []
        seen_pairs: set[tuple[str, str | None]] = set()

        has_explicit_primary_rule = any(r.is_enabled for r in profile.routing_rules)
        for rule in sorted(profile.routing_rules, key=lambda r: (not r.is_default, r.priority)):
            if not rule.is_enabled:
                continue
            prov = providers_by_id.get(rule.provider_id)
            if not prov or not health.is_available(prov):
                continue
            if rule.model_id:
                model = next(
                    (m for m in prov.models if m.id == rule.model_id and m.is_enabled),
                    None,
                )
                if model is None:
                    # Never silently substitute another model when model_id is set
                    continue
            else:
                model = next(
                    (
                        m
                        for m in prov.models
                        if m.is_enabled and req_cap in (m.capabilities_json or [])
                    ),
                    None,
                )
            if not self._supports(prov, model, req_cap):
                continue
            pair = (prov.id, model.id if model else None)
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                primaries.append(RouteCandidate(prov, model, rule.priority, False))

        # Apply routing_preference sorting across primary candidates
        pref = profile.routing_preference
        if pref == "quality_first":
            primaries.sort(key=lambda c: (-(c.model.quality_tier if c.model else 1), c.priority))
        elif pref == "cost_first":

            def _cost_key(c: RouteCandidate) -> tuple[int, float, int]:
                if c.model and c.model.input_cost_per_1m is not None:
                    total = c.model.input_cost_per_1m + (c.model.output_cost_per_1m or 0.0)
                    return (0, total, c.priority)
                return (1, 999999.0, c.priority)

            primaries.sort(key=_cost_key)
        elif pref == "latency_first":
            primaries.sort(
                key=lambda c: (
                    c.model.avg_latency_ms
                    if (c.model and c.model.avg_latency_ms is not None)
                    else 99999,
                    c.priority,
                )
            )

        # Only auto-select an unconfigured provider when no explicit primary rule exists
        if not primaries and not has_explicit_primary_rule:
            for prov in providers_by_id.values():
                if not health.is_available(prov):
                    continue
                model = next(
                    (
                        m
                        for m in prov.models
                        if m.is_enabled and req_cap in (m.capabilities_json or [])
                    ),
                    None,
                )
                if self._supports(prov, model, req_cap):
                    pair = (prov.id, model.id if model else None)
                    if pair not in seen_pairs:
                        seen_pairs.add(pair)
                        primaries.append(RouteCandidate(prov, model, 100, False))

        # Append compatible fallback rules strictly filtered by required_capability
        fallbacks: list[RouteCandidate] = []
        for fb in sorted(profile.fallback_rules, key=lambda r: r.priority):
            if not fb.is_enabled:
                continue
            prov = providers_by_id.get(fb.fallback_provider_id)
            if not prov or not health.is_available(prov):
                continue
            if fb.fallback_model_id:
                model = next(
                    (m for m in prov.models if m.id == fb.fallback_model_id and m.is_enabled),
                    None,
                )
                if model is None:
                    continue
            else:
                model = next(
                    (
                        m
                        for m in prov.models
                        if m.is_enabled and req_cap in (m.capabilities_json or [])
                    ),
                    None,
                )
            if not self._supports(prov, model, req_cap):
                continue
            pair = (prov.id, model.id if model else None)
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                fallbacks.append(RouteCandidate(prov, model, fb.priority, True))

        return [*primaries, *fallbacks]


class TaskRouter:
    """Routes AI tasks to capability-compatible providers with retries, fallback, and accounting."""

    def __init__(
        self,
        *,
        provider_registry: ProviderRegistry,
        profile_registry: TaskProfileRegistry,
        health_monitor: ProviderHealthMonitor,
        usage_tracker: UsageTracker,
        request_logger: AIRequestLogger,
        fallback_manager: FallbackManager | None = None,
        retry_backoff_base_seconds: float = 0.05,
    ) -> None:
        self._providers = provider_registry
        self._profiles = profile_registry
        self._health = health_monitor
        self._usage = usage_tracker
        self._logger = request_logger
        self._fallback = fallback_manager or FallbackManager()
        self._backoff_base = retry_backoff_base_seconds

    async def _execute_with_candidates(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None,
        task_key: str,
        required_capability_override: str | None,
        request_meta: dict[str, Any],
        invoker: Callable[
            [BaseProviderAdapter, str], Awaitable[tuple[Any, TokenUsage, dict[str, Any]]]
        ],
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> RoutedExecutionResult[Any]:
        await self._providers.ensure_defaults_for_tenant(session, tenant_id)
        profile = await self._profiles.get_profile_by_key(session, tenant_id, task_key)
        if profile is None:
            raise NoCompatibleProviderError(f"Task profile '{task_key}' does not exist")

        if (
            required_capability_override
            and required_capability_override != profile.required_capability
        ):
            # Override capability explicitly when running an ad-hoc call
            effective_cap = required_capability_override
        else:
            effective_cap = profile.required_capability

        await self._usage.check_daily_budget(session, tenant_id=tenant_id, profile=profile)

        providers = await self._providers.list_providers(session, tenant_id)
        providers_by_id = {p.id: p for p in providers}
        candidates = self._fallback.order_candidates(
            profile=profile, providers_by_id=providers_by_id, health=self._health
        )
        if not candidates:
            raise NoCompatibleProviderError(
                f"No enabled & healthy provider supports '{effective_cap}' for task '{task_key}'"
            )

        correlation_id = uuid.uuid4().hex[:16]
        last_error: Exception | None = None

        for cand in candidates:
            adapter = (
                adapter_overrides.get(cand.provider.id) if adapter_overrides else None
            ) or self._providers.build_adapter(cand.provider)
            model_key = (
                cand.model.model_key
                if cand.model
                else str(cand.provider.config_json.get("default_model") or "")
            )

            max_attempts = max(1, profile.max_retries + 1)
            for attempt in range(1, max_attempts + 1):
                t0 = time.monotonic()
                try:
                    result, usage, resp_meta = await invoker(adapter, model_key)
                    ms = int((time.monotonic() - t0) * 1000)
                    await self._health.record_success(session, cand.provider)
                    await self._logger.log(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        correlation_id=correlation_id,
                        task_key=task_key,
                        capability=effective_cap,
                        provider_name=cand.provider.name,
                        model_key=model_key,
                        attempt_number=attempt,
                        is_fallback=cand.is_fallback,
                        latency_ms=ms,
                        status="success",
                        request_meta=request_meta,
                        response_meta=resp_meta,
                    )
                    await self._usage.record(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        task_key=task_key,
                        capability=effective_cap,
                        provider_id=cand.provider.id,
                        provider_name=cand.provider.name,
                        model_key=model_key,
                        correlation_id=correlation_id,
                        usage=usage,
                        model=cand.model,
                        latency_ms=ms,
                        status="fallback_success" if cand.is_fallback else "success",
                    )
                    return RoutedExecutionResult(
                        result=result,
                        provider_name=cand.provider.name,
                        vendor=cand.provider.vendor,
                        model_key=model_key,
                        correlation_id=correlation_id,
                        is_fallback=cand.is_fallback,
                        latency_ms=ms,
                    )
                except AIProviderError as exc:
                    ms = int((time.monotonic() - t0) * 1000)
                    last_error = exc
                    await self._logger.log(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        correlation_id=correlation_id,
                        task_key=task_key,
                        capability=effective_cap,
                        provider_name=cand.provider.name,
                        model_key=model_key,
                        attempt_number=attempt,
                        is_fallback=cand.is_fallback,
                        latency_ms=ms,
                        status=exc.code,
                        error_code=exc.code,
                        error_message=str(exc),
                        request_meta=request_meta,
                    )
                    if exc.retryable and attempt < max_attempts:
                        await asyncio.sleep(self._backoff_base * (2 ** (attempt - 1)))
                        continue
                    await self._health.record_failure(session, cand.provider, str(exc))
                    await self._usage.record(
                        session,
                        tenant_id=tenant_id,
                        site_id=site_id,
                        task_key=task_key,
                        capability=effective_cap,
                        provider_id=cand.provider.id,
                        provider_name=cand.provider.name,
                        model_key=model_key,
                        correlation_id=correlation_id,
                        usage=TokenUsage(),
                        model=cand.model,
                        latency_ms=ms,
                        status="rate_limited" if exc.code == "rate_limit" else "error",
                    )
                    break

        raise NoCompatibleProviderError(
            f"All compatible providers failed for '{task_key}': {last_error}"
        )

    async def run_decision(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None,
        task_key: str,
        state: str | dict[str, Any],
        questions: dict[str, DecisionQuestion],
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> RoutedExecutionResult[DecisionResponse]:
        async def _invoke(
            adapter: BaseProviderAdapter, model_key: str
        ) -> tuple[DecisionResponse, TokenUsage, dict[str, Any]]:
            dec_adapter: DecisionProvider = adapter  # type: ignore[assignment]
            resp = await dec_adapter.decide(
                model_key=model_key,
                state=state,
                questions=questions,
            )
            meta = {
                "choices": {k: v.choice for k, v in resp.choices.items()},
                "nouls": {k: v.probability for k, v in resp.nouls.items()},
                "scores": {k: v.score for k, v in resp.scores.items()},
            }
            return resp, resp.usage, meta

        return await self._execute_with_candidates(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            task_key=task_key,
            required_capability_override=None,
            request_meta={"question_keys": list(questions.keys())},
            invoker=_invoke,
            adapter_overrides=adapter_overrides,
        )

    async def run_text(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None,
        task_key: str,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> RoutedExecutionResult[LLMTextResponse]:
        async def _invoke(
            adapter: BaseProviderAdapter, model_key: str
        ) -> tuple[LLMTextResponse, TokenUsage, dict[str, Any]]:
            llm_adapter: LLMProvider = adapter  # type: ignore[assignment]
            resp = await llm_adapter.generate_text(
                model_key=model_key,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_mode=json_mode,
            )
            return resp, resp.usage, {"model_used": resp.model_used}

        return await self._execute_with_candidates(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            task_key=task_key,
            required_capability_override=None,
            request_meta={"json_mode": json_mode},
            invoker=_invoke,
            adapter_overrides=adapter_overrides,
        )
