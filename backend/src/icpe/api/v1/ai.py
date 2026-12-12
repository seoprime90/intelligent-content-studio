"""Multi-Provider AI, Capability Registry, Task Routing, Usage, and Evaluation APIs."""

from __future__ import annotations

import asyncio
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from icpe.ai import (
    AIProviderError,
    CapabilityRegistry,
    FallbackManager,
    ModelRegistry,
    NoulQuestion,
    ProviderHealthMonitor,
    ProviderRegistry,
    TaskProfileRegistry,
    UsageTracker,
)
from icpe.ai.adapters.openai_compat import OpenAICompatibleAdapter
from icpe.ai.contracts import BaseProviderAdapter, DecisionProvider, LLMProvider
from icpe.api.deps import (
    get_capability_registry,
    get_decision_service,
    get_health_monitor,
    get_model_registry,
    get_provider_registry,
    get_task_profile_registry,
    get_usage_tracker,
)
from icpe.db import (
    AIEvaluationRecord,
    AIModel,
    AIProvider,
    AIRequestLog,
    AITaskProfile,
    DomainEvent,
)
from icpe.events import DomainEventType, event_bus
from icpe.repositories import EntityNotFoundError, ValidationConflictError
from icpe.schemas.ai import (
    AIAuditLogRead,
    AICapabilityRead,
    AIEvaluationCreate,
    AIEvaluationRead,
    AIModelCreate,
    AIModelRead,
    AIModelUpdate,
    AIProviderCreate,
    AIProviderRead,
    AIProviderUpdate,
    AIRequestLogRead,
    AIUsageSummaryRead,
    DefaultModelAssignRead,
    DefaultModelAssignRequest,
    DiscoveredModelRead,
    FallbackRuleCreate,
    FallbackRuleRead,
    ProviderModelDiscoveryRead,
    ProviderTestResultRead,
    ResolvedRouteCandidateRead,
    RoutingRuleCreate,
    RoutingRuleRead,
    TaskProfileRead,
    TaskProfileUpdate,
    TaskRoutingTestRead,
)
from icpe.security import (
    ADMIN_ROLES,
    ALL_ROLES,
    EDITOR_ROLES,
    TenantContext,
    get_tenant_db,
    require_roles,
)
from icpe.services import DecisionIntelligenceService

router = APIRouter(prefix="/ai", tags=["ai-providers"])


def _to_model_read(m: AIModel) -> AIModelRead:
    return AIModelRead(
        id=m.id,
        provider_id=m.provider_id,
        model_key=m.model_key,
        display_name=m.display_name,
        capabilities=[str(c) for c in (m.capabilities_json or [])],
        context_window=m.context_window,
        input_cost_per_1m=m.input_cost_per_1m,
        output_cost_per_1m=m.output_cost_per_1m,
        avg_latency_ms=m.avg_latency_ms,
        quality_tier=m.quality_tier,
        is_enabled=m.is_enabled,
    )


def _to_provider_read(p: AIProvider) -> AIProviderRead:
    return AIProviderRead(
        id=p.id,
        tenant_id=p.tenant_id,
        vendor=p.vendor,
        name=p.name,
        adapter_type=p.adapter_type,
        base_url=p.base_url,
        is_enabled=p.is_enabled,
        health_status=p.health_status,
        failure_count=p.failure_count,
        has_credentials=bool(p.encrypted_credentials),
        last_checked_at=p.last_checked_at,
        last_error=p.last_error,
        capabilities=[c.capability_id for c in (p.capabilities or [])],
        models=[_to_model_read(m) for m in (p.models or [])],
    )


def _to_profile_read(tp: AITaskProfile) -> TaskProfileRead:
    return TaskProfileRead(
        id=tp.id,
        tenant_id=tp.tenant_id,
        task_key=tp.task_key,
        name=tp.name,
        required_capability=tp.required_capability,
        routing_preference=tp.routing_preference,
        confidence_threshold=tp.confidence_threshold,
        max_budget_usd_daily=tp.max_budget_usd_daily,
        timeout_seconds=tp.timeout_seconds,
        max_retries=tp.max_retries,
        routing_rules=[
            RoutingRuleRead(
                id=r.id,
                provider_id=r.provider_id,
                model_id=r.model_id,
                priority=r.priority,
                is_default=r.is_default,
                is_enabled=r.is_enabled,
            )
            for r in sorted(tp.routing_rules or [], key=lambda x: x.priority)
        ],
        fallback_rules=[
            FallbackRuleRead(
                id=f.id,
                from_provider_id=f.from_provider_id,
                fallback_provider_id=f.fallback_provider_id,
                fallback_model_id=f.fallback_model_id,
                priority=f.priority,
                is_enabled=f.is_enabled,
            )
            for f in sorted(tp.fallback_rules or [], key=lambda x: x.priority)
        ],
    )


@router.get("/capabilities", response_model=list[AICapabilityRead])
async def list_capabilities(
    _ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    caps: Annotated[CapabilityRegistry, Depends(get_capability_registry)],
) -> list[AICapabilityRead]:
    return [
        AICapabilityRead(
            id=c.id.value,
            name=c.name,
            description=c.description,
            input_formats=list(c.input_formats),
            output_formats=list(c.output_formats),
        )
        for c in caps.list_all()
    ]


@router.get("/providers", response_model=list[AIProviderRead])
async def list_providers(
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
) -> list[AIProviderRead]:
    await reg.ensure_defaults_for_tenant(db, ctx.tenant_id)
    await db.commit()
    rows = await reg.list_providers(db, ctx.tenant_id)
    return [_to_provider_read(p) for p in rows]


@router.post("/providers", response_model=AIProviderRead, status_code=status.HTTP_201_CREATED)
async def create_provider(
    body: AIProviderCreate,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
) -> AIProviderRead:
    p = await reg.create_provider(
        db,
        tenant_id=ctx.tenant_id,
        vendor=body.vendor,
        name=body.name,
        adapter_type=body.adapter_type,
        base_url=body.base_url,
        api_key=body.api_key,
        is_enabled=body.is_enabled,
        capabilities=body.capabilities,
        config_json=body.config,
    )
    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=None,
        event_type=DomainEventType.AI_CONFIG_UPDATED,
        aggregate_type="ai_provider",
        aggregate_id=p.id,
        payload={
            "action": "provider_created",
            "vendor": p.vendor,
            "name": p.name,
            "is_enabled": p.is_enabled,
            "credentials_updated": bool(body.api_key),
        },
        actor=ctx.actor,
    )
    await db.commit()
    return _to_provider_read(p)


@router.patch("/providers/{provider_id}", response_model=AIProviderRead)
async def update_provider(
    provider_id: str,
    body: AIProviderUpdate,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
) -> AIProviderRead:
    p = await reg.update_provider(
        db,
        tenant_id=ctx.tenant_id,
        provider_id=provider_id,
        name=body.name,
        base_url=body.base_url,
        api_key=body.api_key,
        is_enabled=body.is_enabled,
        config_json=body.config,
    )
    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=None,
        event_type=DomainEventType.AI_CONFIG_UPDATED,
        aggregate_type="ai_provider",
        aggregate_id=p.id,
        payload={
            "action": "provider_updated",
            "vendor": p.vendor,
            "name": p.name,
            "is_enabled": p.is_enabled,
            "credentials_updated": body.api_key is not None,
            "default_model": (body.config or {}).get("default_model"),
        },
        actor=ctx.actor,
    )
    await db.commit()
    return _to_provider_read(p)


@router.post("/providers/{provider_id}/test", response_model=ProviderTestResultRead)
async def test_provider(
    provider_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
    health: Annotated[ProviderHealthMonitor, Depends(get_health_monitor)],
    model_id: str | None = None,
) -> ProviderTestResultRead:
    provider = await reg.get_provider(db, ctx.tenant_id, provider_id)
    adapter = reg.build_adapter(provider)
    selected_model = (
        next((m.model_key for m in provider.models if m.id == model_id), None)
        if model_id
        else (provider.models[0].model_key if provider.models else None)
    )
    res = await health.probe(db, provider, adapter, model_key=selected_model)
    await db.commit()
    return ProviderTestResultRead(
        ok=res.ok,
        status=res.status,
        message=res.message,
        latency_ms=res.latency_ms,
    )


@router.post(
    "/providers/{provider_id}/discover-models",
    response_model=ProviderModelDiscoveryRead,
)
async def discover_provider_models(
    provider_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
) -> ProviderModelDiscoveryRead:
    provider = await reg.get_provider(db, ctx.tenant_id, provider_id)
    if not provider.encrypted_credentials:
        return ProviderModelDiscoveryRead(
            ok=False,
            status="not_configured",
            message=f"{provider.name} credentials are not configured",
            latency_ms=0,
            models=[],
        )
    adapter = reg.build_adapter(provider)
    if not isinstance(adapter, OpenAICompatibleAdapter):
        return ProviderModelDiscoveryRead(
            ok=False,
            status="unsupported",
            message=f"Vendor '{provider.vendor}' does not support model discovery",
            latency_ms=0,
            models=[],
        )
    ok, status_str, message, latency_ms, raw_models = await adapter.discover_models()
    registered_keys = {m.model_key for m in provider.models}
    return ProviderModelDiscoveryRead(
        ok=ok,
        status=status_str,
        message=message,
        latency_ms=latency_ms,
        models=[
            DiscoveredModelRead(
                id=str(item["id"]),
                owned_by=item.get("owned_by"),
                already_registered=str(item["id"]) in registered_keys,
            )
            for item in raw_models
        ],
    )


@router.post("/models/{model_id}/test", response_model=ProviderTestResultRead)
async def test_model(
    model_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
    model_reg: Annotated[ModelRegistry, Depends(get_model_registry)],
) -> ProviderTestResultRead:
    model = await model_reg.get_model(db, ctx.tenant_id, model_id)
    provider = await reg.get_provider(db, ctx.tenant_id, model.provider_id)
    if not provider.encrypted_credentials:
        return ProviderTestResultRead(
            ok=False,
            status="not_configured",
            message=f"{provider.name} credentials are not configured",
            latency_ms=0,
        )
    adapter = reg.build_adapter(provider)
    t0 = time.monotonic()
    try:
        caps = set(model.capabilities_json or [])
        if "text_generation" in caps and isinstance(adapter, LLMProvider):
            await adapter.generate_text(
                model_key=model.model_key,
                system_prompt="You are a health check responder.",
                user_prompt="Reply with OK only.",
                temperature=0.0,
                timeout_seconds=25.0,
            )
        elif isinstance(adapter, DecisionProvider):
            await adapter.decide(
                model_key=model.model_key,
                state="healthcheck",
                questions={"alive": NoulQuestion(instructions="Is this a valid healthcheck ping?")},
                timeout_seconds=12.0,
            )
        else:
            res = await adapter.health_check(model_key=model.model_key)
            return ProviderTestResultRead(
                ok=res.ok,
                status=res.status,
                message=res.message,
                latency_ms=res.latency_ms,
            )
        latency_ms = int((time.monotonic() - t0) * 1000)
        model.avg_latency_ms = latency_ms
        await db.commit()
        return ProviderTestResultRead(
            ok=True,
            status="healthy",
            message=f"Model '{model.model_key}' responded cleanly",
            latency_ms=latency_ms,
        )
    except AIProviderError as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return ProviderTestResultRead(
            ok=False,
            status="error",
            message=str(exc),
            latency_ms=latency_ms,
        )
    except TimeoutError:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return ProviderTestResultRead(
            ok=False,
            status="timeout",
            message=f"Model '{model.model_key}' probe timed out",
            latency_ms=latency_ms,
        )
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return ProviderTestResultRead(
            ok=False,
            status="error",
            message=f"Model '{model.model_key}' probe failed ({type(exc).__name__})",
            latency_ms=latency_ms,
        )


@router.get("/models", response_model=list[AIModelRead])
async def list_models(
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
    model_reg: Annotated[ModelRegistry, Depends(get_model_registry)],
    provider_id: str | None = None,
) -> list[AIModelRead]:
    await reg.ensure_defaults_for_tenant(db, ctx.tenant_id)
    await db.commit()
    rows = await model_reg.list_models(db, ctx.tenant_id, provider_id=provider_id)
    return [_to_model_read(m) for m in rows]


@router.post("/models", response_model=AIModelRead, status_code=status.HTTP_201_CREATED)
async def register_model(
    body: AIModelCreate,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    model_reg: Annotated[ModelRegistry, Depends(get_model_registry)],
) -> AIModelRead:
    m = await model_reg.register_model(
        db,
        tenant_id=ctx.tenant_id,
        provider_id=body.provider_id,
        model_key=body.model_key,
        display_name=body.display_name,
        capabilities=body.capabilities,
        context_window=body.context_window,
        input_cost_per_1m=body.input_cost_per_1m,
        output_cost_per_1m=body.output_cost_per_1m,
        avg_latency_ms=body.avg_latency_ms,
        quality_tier=body.quality_tier,
        is_enabled=body.is_enabled,
    )
    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=None,
        event_type=DomainEventType.AI_CONFIG_UPDATED,
        aggregate_type="ai_model",
        aggregate_id=m.id,
        payload={
            "action": "model_registered",
            "provider_id": m.provider_id,
            "model_key": m.model_key,
            "capabilities": m.capabilities_json or [],
        },
        actor=ctx.actor,
    )
    await db.commit()
    return _to_model_read(m)


@router.patch("/models/{model_id}", response_model=AIModelRead)
async def update_model(
    model_id: str,
    body: AIModelUpdate,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    model_reg: Annotated[ModelRegistry, Depends(get_model_registry)],
) -> AIModelRead:
    updates = {k: getattr(body, k) for k in body.model_fields_set}
    m = await model_reg.update_model(
        db,
        tenant_id=ctx.tenant_id,
        model_id=model_id,
        updates=updates,
    )
    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=None,
        event_type=DomainEventType.AI_CONFIG_UPDATED,
        aggregate_type="ai_model",
        aggregate_id=m.id,
        payload={
            "action": "model_updated",
            "provider_id": m.provider_id,
            "model_key": m.model_key,
            "updated_fields": sorted(updates.keys()),
            "is_enabled": m.is_enabled,
        },
        actor=ctx.actor,
    )
    await db.commit()
    return _to_model_read(m)


@router.get("/task-profiles", response_model=list[TaskProfileRead])
async def list_task_profiles(
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
    profiles: Annotated[TaskProfileRegistry, Depends(get_task_profile_registry)],
) -> list[TaskProfileRead]:
    await reg.ensure_defaults_for_tenant(db, ctx.tenant_id)
    await db.commit()
    rows = await profiles.list_profiles(db, ctx.tenant_id)
    return [_to_profile_read(tp) for tp in rows]


@router.patch("/task-profiles/{profile_id}", response_model=TaskProfileRead)
async def update_task_profile(
    profile_id: str,
    body: TaskProfileUpdate,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    profiles: Annotated[TaskProfileRegistry, Depends(get_task_profile_registry)],
) -> TaskProfileRead:
    res = await db.execute(
        select(AITaskProfile).where(
            AITaskProfile.id == profile_id, AITaskProfile.tenant_id == ctx.tenant_id
        )
    )
    tp = res.scalar_one_or_none()
    if tp is None:
        raise EntityNotFoundError(f"Task profile '{profile_id}' not found")
    if body.routing_preference is not None:
        tp.routing_preference = body.routing_preference
    if body.confidence_threshold is not None:
        tp.confidence_threshold = body.confidence_threshold
    if body.max_budget_usd_daily is not None:
        tp.max_budget_usd_daily = body.max_budget_usd_daily
    if (
        body.primary_provider_id is not None
        or body.fallback_provider_id is not None
        or body.fallback_enabled is not None
    ):
        tp = await profiles.configure_task_routing(
            db,
            tenant_id=ctx.tenant_id,
            task_profile_id=profile_id,
            primary_provider_id=body.primary_provider_id,
            primary_model_id=body.primary_model_id,
            fallback_enabled=body.fallback_enabled,
            fallback_provider_id=body.fallback_provider_id,
            fallback_model_id=body.fallback_model_id,
        )
    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=None,
        event_type=DomainEventType.AI_CONFIG_UPDATED,
        aggregate_type="ai_task_profile",
        aggregate_id=tp.id,
        payload={
            "action": "task_profile_updated",
            "task_key": tp.task_key,
            "routing_preference": tp.routing_preference,
            "primary_provider_id": body.primary_provider_id,
            "primary_model_id": body.primary_model_id,
            "fallback_enabled": body.fallback_enabled,
            "fallback_provider_id": body.fallback_provider_id,
            "fallback_model_id": body.fallback_model_id,
        },
        actor=ctx.actor,
    )
    await db.commit()
    all_p = await profiles.list_profiles(db, ctx.tenant_id)
    hydrated = next(p for p in all_p if p.id == profile_id)
    return _to_profile_read(hydrated)


async def _probe_model_adapter(
    adapter: BaseProviderAdapter,
    *,
    model_key: str,
    capabilities: list[str],
) -> ProviderTestResultRead:
    t0 = time.monotonic()
    try:
        caps = set(capabilities)
        if "text_generation" in caps and isinstance(adapter, LLMProvider):
            await adapter.generate_text(
                model_key=model_key,
                system_prompt="You are a health check responder.",
                user_prompt="Reply with OK only.",
                temperature=0.0,
                timeout_seconds=25.0,
            )
        elif isinstance(adapter, DecisionProvider):
            await adapter.decide(
                model_key=model_key,
                state="healthcheck",
                questions={"alive": NoulQuestion(instructions="Is this a valid healthcheck ping?")},
                timeout_seconds=12.0,
            )
        else:
            res = await adapter.health_check(model_key=model_key)
            return ProviderTestResultRead(
                ok=res.ok,
                status=res.status,
                message=res.message,
                latency_ms=res.latency_ms,
            )
        latency_ms = int((time.monotonic() - t0) * 1000)
        return ProviderTestResultRead(
            ok=True,
            status="healthy",
            message=f"Model '{model_key}' responded cleanly",
            latency_ms=latency_ms,
        )
    except AIProviderError as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return ProviderTestResultRead(
            ok=False,
            status="error",
            message=str(exc),
            latency_ms=latency_ms,
        )
    except TimeoutError:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return ProviderTestResultRead(
            ok=False,
            status="timeout",
            message=f"Model '{model_key}' probe timed out",
            latency_ms=latency_ms,
        )
    except Exception as exc:
        latency_ms = int((time.monotonic() - t0) * 1000)
        return ProviderTestResultRead(
            ok=False,
            status="error",
            message=f"Model '{model_key}' probe failed ({type(exc).__name__})",
            latency_ms=latency_ms,
        )


_TOTAL_ROUTING_TEST_TIMEOUT_SECONDS = 30.0


@router.post("/task-profiles/default-model", response_model=DefaultModelAssignRead)
async def assign_default_model(
    body: DefaultModelAssignRequest,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
    model_reg: Annotated[ModelRegistry, Depends(get_model_registry)],
    profiles: Annotated[TaskProfileRegistry, Depends(get_task_profile_registry)],
) -> DefaultModelAssignRead:
    provider = await reg.get_provider(db, ctx.tenant_id, body.provider_id)
    model = await model_reg.get_model(db, ctx.tenant_id, body.model_id)
    if model.provider_id != provider.id:
        raise ValidationConflictError(
            f"Model '{model.model_key}' does not belong to provider '{provider.name}'"
        )
    if not model.is_enabled:
        raise ValidationConflictError(f"Model '{model.model_key}' is disabled")

    await reg.ensure_defaults_for_tenant(db, ctx.tenant_id)
    all_profiles = await profiles.list_profiles(db, ctx.tenant_id)
    prov_caps = {c.capability_id for c in provider.capabilities}
    model_caps = set(model.capabilities_json or [])

    updated_keys: list[str] = []
    skipped_keys: list[str] = []
    for tp in all_profiles:
        if tp.required_capability not in prov_caps or tp.required_capability not in model_caps:
            skipped_keys.append(tp.task_key)
            continue
        has_explicit_model = any(r.is_enabled and r.model_id is not None for r in tp.routing_rules)
        if has_explicit_model and not body.overwrite_existing:
            skipped_keys.append(tp.task_key)
            continue
        await profiles.configure_task_routing(
            db,
            tenant_id=ctx.tenant_id,
            task_profile_id=tp.id,
            primary_provider_id=provider.id,
            primary_model_id=model.id,
            deactivate_secondary_primaries=True,
        )
        updated_keys.append(tp.task_key)

    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=None,
        event_type=DomainEventType.AI_CONFIG_UPDATED,
        aggregate_type="ai_task_profile",
        aggregate_id=model.id,
        payload={
            "action": "default_model_assigned",
            "provider_id": provider.id,
            "model_id": model.id,
            "model_key": model.model_key,
            "overwrite_existing": body.overwrite_existing,
            "updated_profile_keys": updated_keys,
            "skipped_profile_keys": skipped_keys,
        },
        actor=ctx.actor,
    )
    await db.commit()
    return DefaultModelAssignRead(
        provider_id=provider.id,
        model_id=model.id,
        model_key=model.model_key,
        updated_profile_keys=updated_keys,
        skipped_profile_keys=skipped_keys,
    )


@router.post("/task-profiles/{profile_id}/test-routing", response_model=TaskRoutingTestRead)
async def test_task_routing(
    profile_id: str,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    reg: Annotated[ProviderRegistry, Depends(get_provider_registry)],
    health: Annotated[ProviderHealthMonitor, Depends(get_health_monitor)],
) -> TaskRoutingTestRead:
    tp_res = await db.execute(
        select(AITaskProfile)
        .options(
            selectinload(AITaskProfile.routing_rules),
            selectinload(AITaskProfile.fallback_rules),
        )
        .where(AITaskProfile.id == profile_id, AITaskProfile.tenant_id == ctx.tenant_id)
    )
    loaded_tp = tp_res.scalar_one_or_none()
    if loaded_tp is None:
        raise EntityNotFoundError(f"Task profile '{profile_id}' not found")

    all_providers = await reg.list_providers(db, ctx.tenant_id)
    providers_by_id = {p.id: p for p in all_providers}
    candidates = FallbackManager().order_candidates(
        profile=loaded_tp,
        providers_by_id=providers_by_id,
        health=health,
    )
    candidate_reads = [
        ResolvedRouteCandidateRead(
            provider_id=c.provider.id,
            provider_name=c.provider.name,
            model_id=c.model.id if c.model else None,
            model_key=c.model.model_key if c.model else None,
            priority=c.priority,
            is_fallback=c.is_fallback,
        )
        for c in candidates
    ]
    if not candidates:
        result = TaskRoutingTestRead(
            ok=False,
            status="no_route",
            message=f"No compatible active provider/model resolved for '{loaded_tp.task_key}'",
            latency_ms=0,
            task_key=loaded_tp.task_key,
            required_capability=loaded_tp.required_capability,
            candidates=[],
        )
    else:
        t_start = time.monotonic()
        last_probe = ProviderTestResultRead(
            ok=False, status="not_configured", message="No credentials", latency_ms=0
        )
        first_primary = next((c for c in candidates if not c.is_fallback), None)
        first_fallback = next((c for c in candidates if c.is_fallback), None)
        probe_candidates = [c for c in (first_primary, first_fallback) if c is not None]
        resolved_cand = probe_candidates[0]

        async def _run_bounded_probes() -> None:
            nonlocal last_probe, resolved_cand
            for cand in probe_candidates:
                resolved_cand = cand
                if not cand.provider.encrypted_credentials:
                    last_probe = ProviderTestResultRead(
                        ok=False,
                        status="not_configured",
                        message=f"{cand.provider.name} credentials are not configured",
                        latency_ms=0,
                    )
                    continue
                adapter = reg.build_adapter(cand.provider)
                m_key = (
                    cand.model.model_key
                    if cand.model
                    else str(cand.provider.config_json.get("default_model") or "gpt-4o-mini")
                )
                m_caps = (
                    list(cand.model.capabilities_json or [])
                    if cand.model
                    else [loaded_tp.required_capability]
                )
                last_probe = await _probe_model_adapter(
                    adapter,
                    model_key=m_key,
                    capabilities=m_caps,
                )
                if last_probe.ok:
                    break

        try:
            await asyncio.wait_for(
                _run_bounded_probes(),
                timeout=_TOTAL_ROUTING_TEST_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            last_probe = ProviderTestResultRead(
                ok=False,
                status="timeout",
                message=f"Routing test exceeded {_TOTAL_ROUTING_TEST_TIMEOUT_SECONDS:.0f}s budget",
                latency_ms=int((time.monotonic() - t_start) * 1000),
            )

        result = TaskRoutingTestRead(
            ok=last_probe.ok,
            status=last_probe.status,
            message=last_probe.message,
            latency_ms=last_probe.latency_ms,
            task_key=loaded_tp.task_key,
            required_capability=loaded_tp.required_capability,
            resolved_provider_id=resolved_cand.provider.id,
            resolved_provider_name=resolved_cand.provider.name,
            resolved_model_id=resolved_cand.model.id if resolved_cand.model else None,
            resolved_model_key=resolved_cand.model.model_key if resolved_cand.model else None,
            used_fallback=resolved_cand.is_fallback,
            candidates=candidate_reads,
        )

    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=None,
        event_type=DomainEventType.AI_CONFIG_UPDATED,
        aggregate_type="ai_task_profile",
        aggregate_id=loaded_tp.id,
        payload={
            "action": "routing_tested",
            "task_key": loaded_tp.task_key,
            "ok": result.ok,
            "status": result.status,
            "resolved_provider_id": result.resolved_provider_id,
            "resolved_model_id": result.resolved_model_id,
            "used_fallback": result.used_fallback,
            "candidate_count": len(candidate_reads),
        },
        actor=ctx.actor,
    )
    await db.commit()
    return result


@router.post("/task-profiles/{profile_id}/routing-rules", response_model=RoutingRuleRead)
async def add_routing_rule(
    profile_id: str,
    body: RoutingRuleCreate,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    profiles: Annotated[TaskProfileRegistry, Depends(get_task_profile_registry)],
) -> RoutingRuleRead:
    rule = await profiles.set_routing_rule(
        db,
        tenant_id=ctx.tenant_id,
        task_profile_id=profile_id,
        provider_id=body.provider_id,
        model_id=body.model_id,
        priority=body.priority,
        is_default=body.is_default,
        is_enabled=body.is_enabled,
    )
    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=None,
        event_type=DomainEventType.AI_CONFIG_UPDATED,
        aggregate_type="ai_routing_rule",
        aggregate_id=rule.id,
        payload={
            "action": "routing_rule_added",
            "task_profile_id": profile_id,
            "provider_id": body.provider_id,
            "model_id": body.model_id,
        },
        actor=ctx.actor,
    )
    await db.commit()
    return RoutingRuleRead(
        id=rule.id,
        provider_id=rule.provider_id,
        model_id=rule.model_id,
        priority=rule.priority,
        is_default=rule.is_default,
        is_enabled=rule.is_enabled,
    )


@router.post("/task-profiles/{profile_id}/fallback-rules", response_model=FallbackRuleRead)
async def add_fallback_rule(
    profile_id: str,
    body: FallbackRuleCreate,
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    profiles: Annotated[TaskProfileRegistry, Depends(get_task_profile_registry)],
) -> FallbackRuleRead:
    rule = await profiles.set_fallback_rule(
        db,
        tenant_id=ctx.tenant_id,
        task_profile_id=profile_id,
        from_provider_id=body.from_provider_id,
        fallback_provider_id=body.fallback_provider_id,
        fallback_model_id=body.fallback_model_id,
        priority=body.priority,
        is_enabled=body.is_enabled,
    )
    await event_bus.publish(
        db,
        tenant_id=ctx.tenant_id,
        site_id=None,
        event_type=DomainEventType.AI_CONFIG_UPDATED,
        aggregate_type="ai_fallback_rule",
        aggregate_id=rule.id,
        payload={
            "action": "fallback_rule_added",
            "task_profile_id": profile_id,
            "fallback_provider_id": body.fallback_provider_id,
            "fallback_model_id": body.fallback_model_id,
            "is_enabled": body.is_enabled,
        },
        actor=ctx.actor,
    )
    await db.commit()
    return FallbackRuleRead(
        id=rule.id,
        from_provider_id=rule.from_provider_id,
        fallback_provider_id=rule.fallback_provider_id,
        fallback_model_id=rule.fallback_model_id,
        priority=rule.priority,
        is_enabled=rule.is_enabled,
    )


@router.get("/usage", response_model=AIUsageSummaryRead)
async def get_usage_summary(
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    usage: Annotated[UsageTracker, Depends(get_usage_tracker)],
    days: int = Query(default=30, ge=1, le=365),
) -> AIUsageSummaryRead:
    summary = await usage.summarize(db, tenant_id=ctx.tenant_id, days=days)
    return AIUsageSummaryRead(**summary)


@router.get("/logs", response_model=list[AIRequestLogRead])
async def list_request_logs(
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    limit: int = Query(default=50, ge=1, le=200),
) -> list[AIRequestLogRead]:
    res = await db.execute(
        select(AIRequestLog)
        .where(AIRequestLog.tenant_id == ctx.tenant_id)
        .order_by(AIRequestLog.created_at.desc())
        .limit(limit)
    )
    rows = list(res.scalars().all())
    return [
        AIRequestLogRead(
            id=r.id,
            correlation_id=r.correlation_id,
            task_key=r.task_key,
            capability=r.capability,
            provider_name=r.provider_name,
            model_key=r.model_key,
            attempt_number=r.attempt_number,
            is_fallback=r.is_fallback,
            latency_ms=r.latency_ms,
            status=r.status,
            error_code=r.error_code,
            error_message=r.error_message,
            response_meta=r.response_meta_json or {},
            created_at=r.created_at,
        )
        for r in rows
    ]


@router.get("/evaluations", response_model=list[AIEvaluationRead])
async def list_evaluations(
    ctx: Annotated[TenantContext, Depends(require_roles(*ALL_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
) -> list[AIEvaluationRead]:
    res = await db.execute(
        select(AIEvaluationRecord)
        .where(AIEvaluationRecord.tenant_id == ctx.tenant_id)
        .order_by(AIEvaluationRecord.evaluated_at.desc())
    )
    return [
        AIEvaluationRead(
            id=e.id,
            task_key=e.task_key,
            dataset_name=e.dataset_name,
            provider_name=e.provider_name,
            model_key=e.model_key,
            sample_count=e.sample_count,
            accuracy_score=e.accuracy_score,
            avg_confidence=e.avg_confidence,
            avg_latency_ms=e.avg_latency_ms,
            total_cost_usd=e.total_cost_usd,
            notes=e.notes,
            evaluated_at=e.evaluated_at,
        )
        for e in res.scalars().all()
    ]


@router.post("/evaluations", response_model=AIEvaluationRead, status_code=status.HTTP_201_CREATED)
async def create_evaluation(
    body: AIEvaluationCreate,
    ctx: Annotated[TenantContext, Depends(require_roles(*EDITOR_ROLES))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    decision_svc: Annotated[DecisionIntelligenceService, Depends(get_decision_service)],
) -> AIEvaluationRead:
    rec = await decision_svc.record_evaluation(
        db,
        tenant_id=ctx.tenant_id,
        task_key=body.task_key,
        dataset_name=body.dataset_name,
        provider_name=body.provider_name,
        model_key=body.model_key,
        sample_count=body.sample_count,
        accuracy_score=body.accuracy_score,
        avg_confidence=body.avg_confidence,
        avg_latency_ms=body.avg_latency_ms,
        total_cost_usd=body.total_cost_usd,
        notes=body.notes,
    )
    await db.commit()
    return AIEvaluationRead(
        id=rec.id,
        task_key=rec.task_key,
        dataset_name=rec.dataset_name,
        provider_name=rec.provider_name,
        model_key=rec.model_key,
        sample_count=rec.sample_count,
        accuracy_score=rec.accuracy_score,
        avg_confidence=rec.avg_confidence,
        avg_latency_ms=rec.avg_latency_ms,
        total_cost_usd=rec.total_cost_usd,
        notes=rec.notes,
        evaluated_at=rec.evaluated_at,
    )


@router.get("/audit-logs", response_model=list[AIAuditLogRead])
async def list_ai_audit_logs(
    ctx: Annotated[TenantContext, Depends(require_roles(*ADMIN_ROLES, authoritative=True))],
    db: Annotated[AsyncSession, Depends(get_tenant_db)],
    limit: int = Query(default=30, ge=1, le=200),
) -> list[AIAuditLogRead]:
    res = await db.execute(
        select(DomainEvent)
        .where(
            DomainEvent.tenant_id == ctx.tenant_id,
            DomainEvent.event_type == DomainEventType.AI_CONFIG_UPDATED.value,
        )
        .order_by(DomainEvent.occurred_at.desc())
        .limit(limit)
    )
    return [
        AIAuditLogRead(
            id=ev.id,
            event_type=ev.event_type,
            aggregate_type=ev.aggregate_type,
            aggregate_id=ev.aggregate_id,
            actor=ev.actor,
            payload=ev.payload_json or {},
            occurred_at=ev.occurred_at,
        )
        for ev in res.scalars().all()
    ]
