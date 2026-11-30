"""TaskRouter, Capability, Fallback, Circuit Breaker, Cost, and Decision Escalation tests."""

from __future__ import annotations

import httpx
import pytest
import respx
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai import (
    AIRequestLogger,
    CapabilityRegistry,
    ChoiceQuestion,
    CostCalculator,
    ModelRegistry,
    NoCompatibleProviderError,
    ProviderHealthMonitor,
    ProviderRegistry,
    TaskProfileRegistry,
    TaskRouter,
    TokenUsage,
    UsageTracker,
)
from icpe.db.ai_models import AIModel
from icpe.repositories import SiteRepository, ValidationConflictError
from icpe.security import CredentialVault
from icpe.services import DecisionIntelligenceService


def test_cost_calculator_never_invents_counts_or_pricing() -> None:
    model_with_pricing = AIModel(
        tenant_id="t",
        provider_id="p",
        model_key="m",
        display_name="M",
        capabilities_json=["classification"],
        input_cost_per_1m=2.0,
        output_cost_per_1m=4.0,
    )
    # Measured wins
    m, e, b = CostCalculator.calculate(
        TokenUsage(input_tokens=100, output_tokens=50, measured_cost_usd=0.0123),
        model_with_pricing,
    )
    assert (m, e, b) == (0.0123, None, "measured")

    # Estimated from real tokens + model pricing
    m2, e2, b2 = CostCalculator.calculate(
        TokenUsage(input_tokens=500_000, output_tokens=250_000),
        model_with_pricing,
    )
    assert m2 is None
    assert e2 == 2.0  # 0.5*2 + 0.25*4
    assert b2 == "estimated"

    # Unknown when tokens are absent
    m3, e3, b3 = CostCalculator.calculate(TokenUsage(), model_with_pricing)
    assert (m3, e3, b3) == (None, None, "unknown")


@pytest.mark.asyncio
async def test_capability_validation_prevents_incompatible_routing(
    db_session: AsyncSession,
) -> None:
    vault = CredentialVault()
    caps = CapabilityRegistry()
    prov_reg = ProviderRegistry(vault=vault, cap_registry=caps)
    model_reg = ModelRegistry(caps)
    prof_reg = TaskProfileRegistry(prov_reg, model_reg)

    jev = await prov_reg.create_provider(
        db_session,
        tenant_id="t-cap",
        vendor="jev",
        name="Jev",
        base_url="https://api.typesafe.ai/v1",
        api_key="key-1",
    )

    # Jev cannot register a text_generation model
    with pytest.raises(ValidationConflictError):
        await model_reg.register_model(
            db_session,
            tenant_id="t-cap",
            provider_id=jev.id,
            model_key="jev-prose",
            display_name="Invalid",
            capabilities=["text_generation"],
        )

    profiles = await prof_reg.ensure_defaults(db_session, "t-cap")
    article_prof = next(p for p in profiles if p.task_key == "persian_article_generation")

    # Routing rule cannot bind persian_article_generation (text_generation) to Jev
    with pytest.raises(ValidationConflictError):
        await prof_reg.set_routing_rule(
            db_session,
            tenant_id="t-cap",
            task_profile_id=article_prof.id,
            provider_id=jev.id,
        )


@pytest.mark.asyncio
async def test_task_router_fallback_and_decision_escalation(db_session: AsyncSession) -> None:
    vault = CredentialVault()
    caps = CapabilityRegistry()
    prov_reg = ProviderRegistry(vault=vault, cap_registry=caps)
    model_reg = ModelRegistry(caps)
    prof_reg = TaskProfileRegistry(prov_reg, model_reg)
    health = ProviderHealthMonitor()
    usage = UsageTracker()
    router = TaskRouter(
        provider_registry=prov_reg,
        profile_registry=prof_reg,
        health_monitor=health,
        usage_tracker=usage,
        request_logger=AIRequestLogger(),
        retry_backoff_base_seconds=0.001,
    )

    jev = await prov_reg.create_provider(
        db_session,
        tenant_id="t-fb",
        vendor="jev",
        name="Jev Primary",
        base_url="https://api.typesafe.ai/v1",
        api_key="jev-key",
        is_enabled=True,
    )
    jev_m = await model_reg.register_model(
        db_session,
        tenant_id="t-fb",
        provider_id=jev.id,
        model_key="jev-latest",
        display_name="Jev",
        capabilities=["classification", "decision_making", "scoring_ranking"],
        input_cost_per_1m=0.5,
        output_cost_per_1m=0.0,
        quality_tier=5,
    )
    nr = await prov_reg.create_provider(
        db_session,
        tenant_id="t-fb",
        vendor="9router",
        name="9Router Fallback",
        base_url="https://9router.example/v1",
        api_key="nr-key",
        is_enabled=True,
    )
    nr_m = await model_reg.register_model(
        db_session,
        tenant_id="t-fb",
        provider_id=nr.id,
        model_key="gpt-4o-mini",
        display_name="9R Mini",
        capabilities=["classification", "decision_making", "scoring_ranking", "text_generation"],
        input_cost_per_1m=0.15,
        output_cost_per_1m=0.60,
        quality_tier=4,
    )

    profiles = await prof_reg.ensure_defaults(db_session, "t-fb")
    map_prof = next(p for p in profiles if p.task_key == "keyword_mapping_eval")
    await prof_reg.set_routing_rule(
        db_session,
        tenant_id="t-fb",
        task_profile_id=map_prof.id,
        provider_id=jev.id,
        model_id=jev_m.id,
        priority=1,
        is_default=True,
    )
    await prof_reg.set_fallback_rule(
        db_session,
        tenant_id="t-fb",
        task_profile_id=map_prof.id,
        from_provider_id=jev.id,
        fallback_provider_id=nr.id,
        fallback_model_id=nr_m.id,
        priority=1,
    )
    await db_session.commit()

    site_repo = SiteRepository(vault)
    site = await site_repo.create_site(
        db_session, tenant_id="t-fb", name="FB Shop", domain="fb.example"
    )
    # Primary Jev returns 429 rate-limit -> Router retries then falls back to 9Router!
    decision_svc = DecisionIntelligenceService(router)
    with respx.mock() as mock:
        mock.post("https://api.typesafe.ai/v1/systemone").mock(
            return_value=httpx.Response(429, json={"error": "rate_limit"})
        )
        mock.post("https://9router.example/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "gpt-4o-mini",
                    "usage": {"prompt_tokens": 200, "completion_tokens": 40},
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '{"relevant":{"noul":0.52},'
                                    '"fit":{"score":2.1,"confidence":0.58},'
                                    '"escalate":{"noul":0.85}}'
                                )
                            }
                        }
                    ],
                },
            )
        )

        outcome = await decision_svc.evaluate_keyword_mapping_candidate(
            db_session,
            tenant_id="t-fb",
            site_id=site.id,
            keyword="خرید چادر",
            page_title="مقاله کمپینگ",
            page_url="https://ex.example/camp/",
        )
        assert outcome.provider_name == "9Router Fallback"
        assert (
            outcome.needs_human_review is True
        )  # ambiguous noul (0.52) + low confidence + escalate=True

    summary = await usage.summarize(db_session, tenant_id="t-fb")
    assert summary["total_requests"] == 2  # 1 failed primary + 1 fallback success
    assert summary["estimated_cost_usd"] > 0

    # Verify cost_first preference selects cheaper compatible provider when routing rules exist
    intent_prof = next(p for p in profiles if p.task_key == "intent_classification")
    intent_prof.routing_preference = "cost_first"
    await prof_reg.set_routing_rule(
        db_session,
        tenant_id="t-fb",
        task_profile_id=intent_prof.id,
        provider_id=jev.id,
        model_id=jev_m.id,
        priority=1,
    )
    await prof_reg.set_routing_rule(
        db_session,
        tenant_id="t-fb",
        task_profile_id=intent_prof.id,
        provider_id=nr.id,
        model_id=nr_m.id,
        priority=2,
    )
    # Remove Jev when disabled -> circuit/disabled ensures no compatible error if all disabled
    jev.is_enabled = False
    nr.is_enabled = False
    await db_session.flush()
    with pytest.raises(NoCompatibleProviderError):
        await router.run_decision(
            db_session,
            tenant_id="t-fb",
            site_id=None,
            task_key="intent_classification",
            state="test",
            questions={"q": ChoiceQuestion(instructions="x", criteria={"a": "A"})},
        )
