"""Tenant-scoped ProviderRegistry, ModelRegistry, and TaskProfileRegistry."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from icpe.ai.adapters import (
    JevDecisionAdapter,
    NineRouterProviderAdapter,
    OpenAIDirectAdapter,
    build_prepared_stub,
)
from icpe.ai.capabilities import AICapabilityType, CapabilityRegistry
from icpe.ai.contracts import BaseProviderAdapter
from icpe.config import Settings
from icpe.db.ai_models import (
    AIFallbackRule,
    AIModel,
    AIProvider,
    AIRoutingRule,
    AITaskProfile,
    ProviderCapability,
)
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError, ensure_tenant
from icpe.security.secrets import CredentialVault

DEFAULT_TASK_PROFILES: list[dict[str, Any]] = [
    {
        "task_key": "intent_classification",
        "name": "Search Intent Classification",
        "required_capability": AICapabilityType.CLASSIFICATION.value,
        "routing_preference": "quality_first",
        "confidence_threshold": 0.72,
    },
    {
        "task_key": "keyword_mapping_eval",
        "name": "Keyword-to-Page Mapping Evaluation",
        "required_capability": AICapabilityType.DECISION_MAKING.value,
        "routing_preference": "quality_first",
        "confidence_threshold": 0.75,
    },
    {
        "task_key": "internal_link_scoring",
        "name": "Internal Link Candidate Scoring",
        "required_capability": AICapabilityType.SCORING_RANKING.value,
        "routing_preference": "balanced",
        "confidence_threshold": 0.70,
    },
    {
        "task_key": "topic_categorization",
        "name": "Topic Categorization",
        "required_capability": AICapabilityType.CLASSIFICATION.value,
        "routing_preference": "balanced",
        "confidence_threshold": 0.70,
    },
    {
        "task_key": "content_quality_eval",
        "name": "Content Quality Evaluation",
        "required_capability": AICapabilityType.SCORING_RANKING.value,
        "routing_preference": "quality_first",
        "confidence_threshold": 0.75,
    },
    {
        "task_key": "opportunity_scoring",
        "name": "Content Opportunity Scoring",
        "required_capability": AICapabilityType.SCORING_RANKING.value,
        "routing_preference": "balanced",
        "confidence_threshold": 0.70,
    },
    {
        "task_key": "human_escalation",
        "name": "Human-Review Escalation Decision",
        "required_capability": AICapabilityType.DECISION_MAKING.value,
        "routing_preference": "quality_first",
        "confidence_threshold": 0.80,
    },
    {
        "task_key": "content_generation",
        "name": "Content Generation",
        "required_capability": AICapabilityType.TEXT_GENERATION.value,
        "routing_preference": "quality_first",
        "confidence_threshold": 0.70,
    },
    {
        "task_key": "structured_generation",
        "name": "Structured JSON Generation",
        "required_capability": AICapabilityType.STRUCTURED_EXTRACTION.value,
        "routing_preference": "quality_first",
        "confidence_threshold": 0.75,
    },
    {
        "task_key": "keyword_research",
        "name": "Keyword Research & Expansion",
        "required_capability": AICapabilityType.REASONING.value,
        "routing_preference": "balanced",
        "confidence_threshold": 0.70,
    },
    {
        "task_key": "persian_article_generation",
        "name": "Persian Article Generation",
        "required_capability": AICapabilityType.TEXT_GENERATION.value,
        "routing_preference": "quality_first",
        "confidence_threshold": 0.70,
    },
    {
        "task_key": "web_research",
        "name": "Web Search & SERP Research",
        "required_capability": AICapabilityType.WEB_SEARCH.value,
        "routing_preference": "balanced",
        "confidence_threshold": 0.70,
    },
    {
        "task_key": "image_generation",
        "name": "Editorial Image Generation",
        "required_capability": AICapabilityType.IMAGE_GENERATION.value,
        "routing_preference": "quality_first",
        "confidence_threshold": 0.70,
    },
]


_SEED_LOCKS: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


class ProviderRegistry:
    """Manages tenant-scoped AI providers, encrypted keys, and adapter instantiation."""

    def __init__(
        self,
        *,
        vault: CredentialVault,
        cap_registry: CapabilityRegistry,
        settings: Settings | None = None,
    ) -> None:
        self._vault = vault
        self._caps = cap_registry
        self._settings = settings

    def build_adapter(
        self,
        provider: AIProvider,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> BaseProviderAdapter:
        creds = (
            self._vault.decrypt_dict(provider.encrypted_credentials)
            if provider.encrypted_credentials
            else {}
        )
        api_key = str(creds.get("api_key") or "")
        vendor = provider.vendor.lower()
        default_model = str(provider.config_json.get("default_model") or "")

        if vendor == "jev":
            return JevDecisionAdapter(
                api_key=api_key,
                base_url=provider.base_url or "https://api.typesafe.ai/v1",
                default_model=default_model or "jev-latest",
                client=http_client,
            )
        if vendor == "9router":
            return NineRouterProviderAdapter(
                api_key=api_key,
                base_url=provider.base_url,
                default_model=default_model or "gpt-4o-mini",
                client=http_client,
            )
        if vendor == "openai":
            return OpenAIDirectAdapter(
                api_key=api_key,
                base_url=provider.base_url or "https://api.openai.com/v1",
                default_model=default_model or "gpt-4o-mini",
                client=http_client,
            )
        return build_prepared_stub(vendor)

    async def list_providers(self, session: AsyncSession, tenant_id: str) -> list[AIProvider]:
        res = await session.execute(
            select(AIProvider)
            .options(selectinload(AIProvider.models), selectinload(AIProvider.capabilities))
            .execution_options(populate_existing=True)
            .where(AIProvider.tenant_id == tenant_id)
            .order_by(AIProvider.created_at.asc())
        )
        return list(res.scalars().all())

    async def get_provider(
        self, session: AsyncSession, tenant_id: str, provider_id: str
    ) -> AIProvider:
        res = await session.execute(
            select(AIProvider)
            .options(selectinload(AIProvider.models), selectinload(AIProvider.capabilities))
            .execution_options(populate_existing=True)
            .where(AIProvider.id == provider_id, AIProvider.tenant_id == tenant_id)
        )
        p = res.scalar_one_or_none()
        if p is None:
            raise EntityNotFoundError(f"AI provider '{provider_id}' not found")
        return p

    async def create_provider(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        vendor: str,
        name: str,
        adapter_type: str | None = None,
        base_url: str = "",
        api_key: str | None = None,
        is_enabled: bool = True,
        capabilities: list[str] | None = None,
        config_json: dict[str, Any] | None = None,
    ) -> AIProvider:
        await ensure_tenant(session, tenant_id)
        await self._caps.ensure_seeded(session)

        existing = await session.execute(
            select(AIProvider).where(AIProvider.tenant_id == tenant_id, AIProvider.name == name)
        )
        if existing.scalar_one_or_none() is not None:
            raise ValidationConflictError(f"AI provider '{name}' already exists")

        encrypted = self._vault.encrypt_dict({"api_key": api_key}) if api_key else ""
        provider = AIProvider(
            tenant_id=tenant_id,
            vendor=vendor.lower().strip(),
            name=name.strip(),
            adapter_type=(adapter_type or vendor).lower().strip(),
            base_url=base_url.strip().rstrip("/"),
            is_enabled=is_enabled,
            health_status="unknown" if api_key else "not_configured",
            config_json=config_json or {},
            encrypted_credentials=encrypted,
        )
        session.add(provider)
        await session.flush()

        adapter = self.build_adapter(provider)
        declared = {d.capability.value: d for d in adapter.declared_capabilities()}
        requested = capabilities if capabilities is not None else list(declared.keys())
        for cap_id in requested:
            spec = self._caps.get(cap_id)
            if declared and cap_id not in declared:
                raise ValidationConflictError(
                    f"Vendor '{vendor}' does not support capability '{cap_id}'"
                )
            decl = declared.get(cap_id)
            session.add(
                ProviderCapability(
                    tenant_id=tenant_id,
                    provider_id=provider.id,
                    capability_id=spec.id.value,
                    supported_inputs_json=list(decl.input_formats if decl else spec.input_formats),
                    supported_outputs_json=list(
                        decl.output_formats if decl else spec.output_formats
                    ),
                )
            )
        await session.flush()
        return await self.get_provider(session, tenant_id, provider.id)

    async def update_provider(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        provider_id: str,
        name: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        is_enabled: bool | None = None,
        config_json: dict[str, Any] | None = None,
    ) -> AIProvider:
        p = await self.get_provider(session, tenant_id, provider_id)
        if name is not None:
            p.name = name.strip()
        if base_url is not None:
            p.base_url = base_url.strip().rstrip("/")
        if api_key is not None:
            p.encrypted_credentials = (
                self._vault.encrypt_dict({"api_key": api_key}) if api_key else ""
            )
            p.health_status = "unknown" if api_key else "not_configured"
        if is_enabled is not None:
            p.is_enabled = is_enabled
        if config_json is not None:
            p.config_json = {**p.config_json, **config_json}
        await session.flush()
        return await self.get_provider(session, tenant_id, p.id)

    async def ensure_defaults_for_tenant(self, session: AsyncSession, tenant_id: str) -> None:
        """Seed default providers/models/task-profiles on first tenant access (concurrency-safe)."""
        async with _SEED_LOCKS[tenant_id]:
            await ensure_tenant(session, tenant_id)
            await self._caps.ensure_seeded(session)

            model_reg = ModelRegistry(self._caps)
            prof_reg = TaskProfileRegistry(self, model_reg)
            profiles = await prof_reg.ensure_defaults(session, tenant_id)

            existing = await self.list_providers(session, tenant_id)
            if not existing:
                try:
                    async with session.begin_nested():
                        s = self._settings
                        jev = await self.create_provider(
                            session,
                            tenant_id=tenant_id,
                            vendor="jev",
                            name="TypeSafe Jev (Decision Intelligence)",
                            base_url=s.jev_base_url if s else "https://api.typesafe.ai/v1",
                            api_key=s.jev_api_key if (s and s.jev_api_key) else None,
                            is_enabled=bool(s and s.jev_api_key),
                            config_json={
                                "default_model": s.jev_default_model if s else "jev-latest"
                            },
                        )
                        nine_router = await self.create_provider(
                            session,
                            tenant_id=tenant_id,
                            vendor="9router",
                            name="9Router Gateway",
                            base_url=s.nine_router_base_url if s else "",
                            api_key=(
                                s.nine_router_api_key if (s and s.nine_router_api_key) else None
                            ),
                            is_enabled=bool(s and s.nine_router_base_url and s.nine_router_api_key),
                            config_json={
                                "default_model": (
                                    s.nine_router_default_model if s else "gpt-4o-mini"
                                )
                            },
                        )
                        openai_p = await self.create_provider(
                            session,
                            tenant_id=tenant_id,
                            vendor="openai",
                            name="OpenAI Direct",
                            base_url=s.openai_base_url if s else "https://api.openai.com/v1",
                            api_key=s.openai_api_key if (s and s.openai_api_key) else None,
                            is_enabled=bool(s and s.openai_api_key),
                            config_json={"default_model": "gpt-4o-mini"},
                        )

                        jev_model = await model_reg.register_model(
                            session,
                            tenant_id=tenant_id,
                            provider_id=jev.id,
                            model_key="jev-latest",
                            display_name="Jev System One (Latest)",
                            capabilities=["classification", "decision_making", "scoring_ranking"],
                            input_cost_per_1m=0.5,
                            output_cost_per_1m=0.0,
                            avg_latency_ms=180,
                            quality_tier=5,
                        )
                        nr_default_key = (
                            (s.nine_router_default_model or "").strip() if s else ""
                        ) or "glm-5.3-abliterated"
                        nr_model = await model_reg.register_model(
                            session,
                            tenant_id=tenant_id,
                            provider_id=nine_router.id,
                            model_key=nr_default_key,
                            display_name=f"9Router Default ({nr_default_key})",
                            capabilities=[
                                "text_generation",
                                "reasoning",
                                "structured_extraction",
                                "classification",
                                "decision_making",
                                "scoring_ranking",
                                "embeddings",
                            ],
                            avg_latency_ms=1200,
                            quality_tier=4,
                        )
                        nr_gemini_model = await model_reg.register_model(
                            session,
                            tenant_id=tenant_id,
                            provider_id=nine_router.id,
                            model_key="Claude-Gemini",
                            display_name="9Router Claude-Gemini (Structured JSON)",
                            capabilities=[
                                "text_generation",
                                "reasoning",
                                "structured_extraction",
                                "classification",
                                "decision_making",
                                "scoring_ranking",
                            ],
                            avg_latency_ms=850,
                            quality_tier=4,
                        )
                        nr_gpt_model = await model_reg.register_model(
                            session,
                            tenant_id=tenant_id,
                            provider_id=nine_router.id,
                            model_key="Claude-GPT",
                            display_name="9Router Claude-GPT (Text Generation)",
                            capabilities=[
                                "text_generation",
                                "reasoning",
                                "structured_extraction",
                                "classification",
                                "decision_making",
                                "scoring_ranking",
                            ],
                            avg_latency_ms=1500,
                            quality_tier=4,
                        )
                        oai_model = await model_reg.register_model(
                            session,
                            tenant_id=tenant_id,
                            provider_id=openai_p.id,
                            model_key="gpt-4o-mini",
                            display_name="GPT-4o Mini",
                            capabilities=[
                                "text_generation",
                                "reasoning",
                                "structured_extraction",
                                "classification",
                                "decision_making",
                                "scoring_ranking",
                            ],
                            input_cost_per_1m=0.15,
                            output_cost_per_1m=0.60,
                            avg_latency_ms=520,
                            quality_tier=4,
                        )

                        for p in profiles:
                            if p.required_capability in (
                                "classification",
                                "decision_making",
                                "scoring_ranking",
                            ):
                                await prof_reg.set_routing_rule(
                                    session,
                                    tenant_id=tenant_id,
                                    task_profile_id=p.id,
                                    provider_id=jev.id,
                                    model_id=jev_model.id,
                                    priority=1,
                                    is_default=True,
                                )
                                await prof_reg.set_fallback_rule(
                                    session,
                                    tenant_id=tenant_id,
                                    task_profile_id=p.id,
                                    from_provider_id=jev.id,
                                    fallback_provider_id=nine_router.id,
                                    fallback_model_id=nr_model.id,
                                    priority=1,
                                )
                            elif p.task_key == "structured_generation":
                                await prof_reg.set_routing_rule(
                                    session,
                                    tenant_id=tenant_id,
                                    task_profile_id=p.id,
                                    provider_id=nine_router.id,
                                    model_id=nr_model.id,
                                    priority=1,
                                    is_default=True,
                                )
                                await prof_reg.set_fallback_rule(
                                    session,
                                    tenant_id=tenant_id,
                                    task_profile_id=p.id,
                                    from_provider_id=nine_router.id,
                                    fallback_provider_id=nine_router.id,
                                    fallback_model_id=nr_gemini_model.id,
                                    priority=1,
                                )
                            elif p.task_key in ("content_generation", "keyword_research"):
                                await prof_reg.set_routing_rule(
                                    session,
                                    tenant_id=tenant_id,
                                    task_profile_id=p.id,
                                    provider_id=nine_router.id,
                                    model_id=nr_model.id,
                                    priority=1,
                                    is_default=True,
                                )
                                await prof_reg.set_fallback_rule(
                                    session,
                                    tenant_id=tenant_id,
                                    task_profile_id=p.id,
                                    from_provider_id=nine_router.id,
                                    fallback_provider_id=nine_router.id,
                                    fallback_model_id=nr_gpt_model.id,
                                    priority=1,
                                )
                            elif p.required_capability == "text_generation":
                                await prof_reg.set_routing_rule(
                                    session,
                                    tenant_id=tenant_id,
                                    task_profile_id=p.id,
                                    provider_id=nine_router.id,
                                    model_id=nr_model.id,
                                    priority=1,
                                    is_default=True,
                                )
                                await prof_reg.set_fallback_rule(
                                    session,
                                    tenant_id=tenant_id,
                                    task_profile_id=p.id,
                                    from_provider_id=nine_router.id,
                                    fallback_provider_id=openai_p.id,
                                    fallback_model_id=oai_model.id,
                                    priority=1,
                                )
                except (IntegrityError, ValidationConflictError):
                    pass
            else:
                # Seed initial routing on newly added default profiles for existing tenants
                try:
                    async with session.begin_nested():
                        nr = next((p for p in existing if p.vendor == "9router"), None)
                        jev_existing = next((p for p in existing if p.vendor == "jev"), None)
                        if nr is not None:
                            nr_keys = {m.model_key: m for m in nr.models}
                            s = self._settings
                            glm_key = (
                                (s.nine_router_default_model or "").strip() if s else ""
                            ) or "glm-5.3-abliterated"
                            for mk, disp, lat in (
                                (glm_key, f"9Router Default ({glm_key})", 1200),
                                ("Claude-Gemini", "9Router Claude-Gemini (Structured JSON)", 850),
                                ("Claude-GPT", "9Router Claude-GPT (Text Generation)", 1500),
                            ):
                                if mk not in nr_keys:
                                    nr_keys[mk] = await model_reg.register_model(
                                        session,
                                        tenant_id=tenant_id,
                                        provider_id=nr.id,
                                        model_key=mk,
                                        display_name=disp,
                                        capabilities=[
                                            "text_generation",
                                            "reasoning",
                                            "structured_extraction",
                                            "classification",
                                            "decision_making",
                                            "scoring_ranking",
                                        ],
                                        avg_latency_ms=lat,
                                        quality_tier=4,
                                    )
                            glm_m = nr_keys.get(glm_key)
                            gem_m = nr_keys.get("Claude-Gemini")
                            gpt_m = nr_keys.get("Claude-GPT")
                            for p in profiles:
                                if p.routing_rules:
                                    continue
                                if p.task_key == "structured_generation" and glm_m and gem_m:
                                    await prof_reg.set_routing_rule(
                                        session,
                                        tenant_id=tenant_id,
                                        task_profile_id=p.id,
                                        provider_id=nr.id,
                                        model_id=glm_m.id,
                                        priority=1,
                                        is_default=True,
                                    )
                                    await prof_reg.set_fallback_rule(
                                        session,
                                        tenant_id=tenant_id,
                                        task_profile_id=p.id,
                                        from_provider_id=nr.id,
                                        fallback_provider_id=nr.id,
                                        fallback_model_id=gem_m.id,
                                        priority=1,
                                    )
                                elif (
                                    p.task_key in ("content_generation", "keyword_research")
                                    and glm_m
                                    and gpt_m
                                ):
                                    await prof_reg.set_routing_rule(
                                        session,
                                        tenant_id=tenant_id,
                                        task_profile_id=p.id,
                                        provider_id=nr.id,
                                        model_id=glm_m.id,
                                        priority=1,
                                        is_default=True,
                                    )
                                    await prof_reg.set_fallback_rule(
                                        session,
                                        tenant_id=tenant_id,
                                        task_profile_id=p.id,
                                        from_provider_id=nr.id,
                                        fallback_provider_id=nr.id,
                                        fallback_model_id=gpt_m.id,
                                        priority=1,
                                    )
                                elif (
                                    p.required_capability
                                    in ("classification", "decision_making", "scoring_ranking")
                                    and jev_existing
                                    and glm_m
                                ):
                                    jm = jev_existing.models[0] if jev_existing.models else None
                                    await prof_reg.set_routing_rule(
                                        session,
                                        tenant_id=tenant_id,
                                        task_profile_id=p.id,
                                        provider_id=jev_existing.id,
                                        model_id=jm.id if jm else None,
                                        priority=1,
                                        is_default=True,
                                    )
                                    await prof_reg.set_fallback_rule(
                                        session,
                                        tenant_id=tenant_id,
                                        task_profile_id=p.id,
                                        from_provider_id=jev_existing.id,
                                        fallback_provider_id=nr.id,
                                        fallback_model_id=glm_m.id,
                                        priority=1,
                                    )
                except (IntegrityError, ValidationConflictError):
                    pass
            await session.commit()


class ModelRegistry:
    """Manages registered AI models and verifies model-level capability declarations."""

    def __init__(self, cap_registry: CapabilityRegistry) -> None:
        self._caps = cap_registry

    async def register_model(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        provider_id: str,
        model_key: str,
        display_name: str,
        capabilities: list[str],
        context_window: int | None = None,
        input_cost_per_1m: float | None = None,
        output_cost_per_1m: float | None = None,
        avg_latency_ms: int | None = None,
        quality_tier: int = 3,
        is_enabled: bool = True,
    ) -> AIModel:
        res = await session.execute(
            select(AIProvider)
            .options(selectinload(AIProvider.capabilities))
            .where(AIProvider.id == provider_id, AIProvider.tenant_id == tenant_id)
        )
        provider = res.scalar_one_or_none()
        if provider is None:
            raise EntityNotFoundError(f"AI provider '{provider_id}' not found")

        prov_caps = {c.capability_id for c in provider.capabilities}
        for cap_id in capabilities:
            self._caps.get(cap_id)
            if prov_caps and cap_id not in prov_caps:
                raise ValidationConflictError(
                    f"Provider '{provider.name}' does not declare capability '{cap_id}'"
                )

        existing = await session.execute(
            select(AIModel).where(
                AIModel.provider_id == provider_id, AIModel.model_key == model_key
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise ValidationConflictError(
                f"Model '{model_key}' already registered for provider '{provider.name}'"
            )

        model = AIModel(
            tenant_id=tenant_id,
            provider_id=provider_id,
            model_key=model_key.strip(),
            display_name=display_name.strip(),
            capabilities_json=capabilities,
            context_window=context_window,
            input_cost_per_1m=input_cost_per_1m,
            output_cost_per_1m=output_cost_per_1m,
            avg_latency_ms=avg_latency_ms,
            quality_tier=quality_tier,
            is_enabled=is_enabled,
        )
        session.add(model)
        await session.flush()
        return model

    async def list_models(
        self, session: AsyncSession, tenant_id: str, provider_id: str | None = None
    ) -> list[AIModel]:
        q = select(AIModel).where(AIModel.tenant_id == tenant_id)
        if provider_id is not None:
            q = q.where(AIModel.provider_id == provider_id)
        q = q.order_by(AIModel.quality_tier.desc(), AIModel.display_name.asc())
        res = await session.execute(q)
        return list(res.scalars().all())

    async def get_model(self, session: AsyncSession, tenant_id: str, model_id: str) -> AIModel:
        res = await session.execute(
            select(AIModel).where(AIModel.id == model_id, AIModel.tenant_id == tenant_id)
        )
        model = res.scalar_one_or_none()
        if model is None:
            raise EntityNotFoundError(f"Model '{model_id}' not found")
        return model

    async def update_model(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        model_id: str,
        updates: dict[str, Any],
    ) -> AIModel:
        model = await self.get_model(session, tenant_id, model_id)
        if "capabilities" in updates and updates["capabilities"] is not None:
            caps: list[str] = updates["capabilities"]
            prov_res = await session.execute(
                select(AIProvider)
                .options(selectinload(AIProvider.capabilities))
                .where(AIProvider.id == model.provider_id, AIProvider.tenant_id == tenant_id)
            )
            provider = prov_res.scalar_one()
            prov_caps = {c.capability_id for c in provider.capabilities}
            for cap_id in caps:
                self._caps.get(cap_id)
                if prov_caps and cap_id not in prov_caps:
                    raise ValidationConflictError(
                        f"Provider '{provider.name}' does not declare capability '{cap_id}'"
                    )
            model.capabilities_json = caps
        if "display_name" in updates and updates["display_name"] is not None:
            model.display_name = str(updates["display_name"]).strip()
        if "context_window" in updates:
            model.context_window = updates["context_window"]
        if "input_cost_per_1m" in updates:
            model.input_cost_per_1m = updates["input_cost_per_1m"]
        if "output_cost_per_1m" in updates:
            model.output_cost_per_1m = updates["output_cost_per_1m"]
        if "quality_tier" in updates and updates["quality_tier"] is not None:
            model.quality_tier = int(updates["quality_tier"])
        if "is_enabled" in updates and updates["is_enabled"] is not None:
            model.is_enabled = bool(updates["is_enabled"])
        await session.flush()
        return model


class TaskProfileRegistry:
    """Manages task profiles and capability-validated routing/fallback rules."""

    def __init__(self, provider_reg: ProviderRegistry, model_reg: ModelRegistry) -> None:
        self._providers = provider_reg
        self._models = model_reg

    async def list_profiles(self, session: AsyncSession, tenant_id: str) -> list[AITaskProfile]:
        res = await session.execute(
            select(AITaskProfile)
            .options(
                selectinload(AITaskProfile.routing_rules),
                selectinload(AITaskProfile.fallback_rules),
            )
            .execution_options(populate_existing=True)
            .where(AITaskProfile.tenant_id == tenant_id)
            .order_by(AITaskProfile.task_key.asc())
        )
        return list(res.scalars().all())

    async def get_profile_by_key(
        self, session: AsyncSession, tenant_id: str, task_key: str
    ) -> AITaskProfile | None:
        res = await session.execute(
            select(AITaskProfile)
            .options(
                selectinload(AITaskProfile.routing_rules),
                selectinload(AITaskProfile.fallback_rules),
            )
            .execution_options(populate_existing=True)
            .where(AITaskProfile.tenant_id == tenant_id, AITaskProfile.task_key == task_key)
        )
        return res.scalar_one_or_none()

    async def ensure_defaults(self, session: AsyncSession, tenant_id: str) -> list[AITaskProfile]:
        existing = {p.task_key: p for p in await self.list_profiles(session, tenant_id)}
        for spec in DEFAULT_TASK_PROFILES:
            if spec["task_key"] not in existing:
                try:
                    async with session.begin_nested():
                        session.add(AITaskProfile(tenant_id=tenant_id, **spec))
                        await session.flush()
                except IntegrityError:
                    pass
        return await self.list_profiles(session, tenant_id)

    async def _validate_provider_capability(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        provider_id: str,
        model_id: str | None,
        required_capability: str,
    ) -> None:
        provider = await self._providers.get_provider(session, tenant_id, provider_id)
        prov_caps = {c.capability_id for c in provider.capabilities}
        if required_capability not in prov_caps:
            raise ValidationConflictError(
                f"Provider '{provider.name}' lacks required capability '{required_capability}'"
            )
        if model_id is not None:
            m_res = await session.execute(
                select(AIModel).where(
                    AIModel.id == model_id,
                    AIModel.provider_id == provider_id,
                    AIModel.tenant_id == tenant_id,
                )
            )
            model = m_res.scalar_one_or_none()
            if model is None:
                raise EntityNotFoundError(
                    f"Model '{model_id}' not found on provider '{provider.name}'"
                )
            if required_capability not in (model.capabilities_json or []):
                raise ValidationConflictError(
                    f"Model '{model.model_key}' does not support capability '{required_capability}'"
                )

    async def set_routing_rule(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        task_profile_id: str,
        provider_id: str,
        model_id: str | None = None,
        priority: int = 10,
        is_default: bool = False,
        is_enabled: bool = True,
    ) -> AIRoutingRule:
        res = await session.execute(
            select(AITaskProfile).where(
                AITaskProfile.id == task_profile_id, AITaskProfile.tenant_id == tenant_id
            )
        )
        profile = res.scalar_one_or_none()
        if profile is None:
            raise EntityNotFoundError(f"Task profile '{task_profile_id}' not found")

        await self._validate_provider_capability(
            session,
            tenant_id=tenant_id,
            provider_id=provider_id,
            model_id=model_id,
            required_capability=profile.required_capability,
        )
        rule = AIRoutingRule(
            tenant_id=tenant_id,
            task_profile_id=task_profile_id,
            provider_id=provider_id,
            model_id=model_id,
            priority=priority,
            is_default=is_default,
            is_enabled=is_enabled,
        )
        session.add(rule)
        await session.flush()
        return rule

    async def set_fallback_rule(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        task_profile_id: str,
        from_provider_id: str | None,
        fallback_provider_id: str,
        fallback_model_id: str | None = None,
        priority: int = 10,
        is_enabled: bool = True,
    ) -> AIFallbackRule:
        res = await session.execute(
            select(AITaskProfile).where(
                AITaskProfile.id == task_profile_id, AITaskProfile.tenant_id == tenant_id
            )
        )
        profile = res.scalar_one_or_none()
        if profile is None:
            raise EntityNotFoundError(f"Task profile '{task_profile_id}' not found")

        await self._validate_provider_capability(
            session,
            tenant_id=tenant_id,
            provider_id=fallback_provider_id,
            model_id=fallback_model_id,
            required_capability=profile.required_capability,
        )
        rule = AIFallbackRule(
            tenant_id=tenant_id,
            task_profile_id=task_profile_id,
            from_provider_id=from_provider_id,
            fallback_provider_id=fallback_provider_id,
            fallback_model_id=fallback_model_id,
            priority=priority,
            is_enabled=is_enabled,
        )
        session.add(rule)
        await session.flush()
        return rule

    async def configure_task_routing(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        task_profile_id: str,
        primary_provider_id: str | None = None,
        primary_model_id: str | None = None,
        fallback_enabled: bool | None = None,
        fallback_provider_id: str | None = None,
        fallback_model_id: str | None = None,
        deactivate_secondary_primaries: bool = False,
    ) -> AITaskProfile:
        """Atomically validates and updates primary routing and fallback rules for a task."""
        res = await session.execute(
            select(AITaskProfile)
            .options(
                selectinload(AITaskProfile.routing_rules),
                selectinload(AITaskProfile.fallback_rules),
            )
            .execution_options(populate_existing=True)
            .where(AITaskProfile.id == task_profile_id, AITaskProfile.tenant_id == tenant_id)
        )
        profile = res.scalar_one_or_none()
        if profile is None:
            raise EntityNotFoundError(f"Task profile '{task_profile_id}' not found")

        if primary_provider_id is not None:
            await self._validate_provider_capability(
                session,
                tenant_id=tenant_id,
                provider_id=primary_provider_id,
                model_id=primary_model_id,
                required_capability=profile.required_capability,
            )
            sorted_rules = sorted(
                profile.routing_rules, key=lambda r: (not r.is_default, r.priority)
            )
            if sorted_rules:
                primary_rule = sorted_rules[0]
                primary_rule.provider_id = primary_provider_id
                primary_rule.model_id = primary_model_id
                primary_rule.is_default = True
                primary_rule.is_enabled = True
                primary_rule.priority = 1
                if deactivate_secondary_primaries:
                    for extra_rule in sorted_rules[1:]:
                        extra_rule.is_enabled = False
                        extra_rule.is_default = False
            else:
                session.add(
                    AIRoutingRule(
                        tenant_id=tenant_id,
                        task_profile_id=task_profile_id,
                        provider_id=primary_provider_id,
                        model_id=primary_model_id,
                        priority=1,
                        is_default=True,
                        is_enabled=True,
                    )
                )

        if fallback_provider_id is not None:
            await self._validate_provider_capability(
                session,
                tenant_id=tenant_id,
                provider_id=fallback_provider_id,
                model_id=fallback_model_id,
                required_capability=profile.required_capability,
            )
            active_primary_pid = primary_provider_id or (
                profile.routing_rules[0].provider_id if profile.routing_rules else None
            )
            sorted_fb = sorted(profile.fallback_rules, key=lambda r: r.priority)
            if sorted_fb:
                fb_rule = sorted_fb[0]
                fb_rule.from_provider_id = active_primary_pid
                fb_rule.fallback_provider_id = fallback_provider_id
                fb_rule.fallback_model_id = fallback_model_id
                fb_rule.priority = 1
                if fallback_enabled is not None:
                    fb_rule.is_enabled = fallback_enabled
            else:
                session.add(
                    AIFallbackRule(
                        tenant_id=tenant_id,
                        task_profile_id=task_profile_id,
                        from_provider_id=active_primary_pid,
                        fallback_provider_id=fallback_provider_id,
                        fallback_model_id=fallback_model_id,
                        priority=1,
                        is_enabled=True if fallback_enabled is None else fallback_enabled,
                    )
                )
        elif fallback_enabled is not None:
            for fb_rule in profile.fallback_rules:
                fb_rule.is_enabled = fallback_enabled

        await session.flush()
        reloaded = await self.get_profile_by_key(session, tenant_id, profile.task_key)
        assert reloaded is not None
        return reloaded
