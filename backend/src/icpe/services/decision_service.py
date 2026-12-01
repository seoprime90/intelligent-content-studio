"""Decision Intelligence service using capability-routed Noul, Choice, and Score primitives."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai.contracts import (
    BaseProviderAdapter,
    ChoiceQuestion,
    DecisionResponse,
    NoulQuestion,
    ScoreQuestion,
)
from icpe.ai.exceptions import NoCompatibleProviderError
from icpe.ai.router import TaskRouter
from icpe.db.ai_models import AIEvaluationRecord


@dataclass(slots=True)
class MappingDecisionOutcome:
    is_relevant: bool
    relevance_probability: float
    fit_score: float
    confidence: float
    needs_human_review: bool
    provider_name: str
    model_key: str
    correlation_id: str


class DecisionIntelligenceService:
    """Routes structured SEO decisions through TaskRouter (preferring Jev when configured)."""

    def __init__(self, task_router: TaskRouter) -> None:
        self._router = task_router

    async def evaluate_keyword_mapping_candidate(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        keyword: str,
        page_title: str,
        page_url: str,
        confidence_threshold: float = 0.75,
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> MappingDecisionOutcome:
        exec_res = await self._router.run_decision(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            task_key="keyword_mapping_eval",
            state={
                "keyword": keyword,
                "page_title": page_title,
                "page_url": page_url,
            },
            questions={
                "relevant": NoulQuestion(
                    instructions=(
                        f"Is '{page_title}' a strong semantic target for keyword '{keyword}'?"
                    )
                ),
                "fit": ScoreQuestion(
                    instructions="Rate how well the page satisfies searchers of this keyword.",
                    criteria=[
                        "Unrelated topic",
                        "Tangential mention only",
                        "Partial match needing update",
                        "Strong match for secondary keyword",
                        "Exact primary target page match",
                    ],
                ),
                "escalate": NoulQuestion(
                    instructions="Is this mapping ambiguous enough to require human SEO review?"
                ),
            },
            adapter_overrides=adapter_overrides,
        )
        dec: DecisionResponse = exec_res.result
        rel_ans = dec.nouls["relevant"]
        fit_ans = dec.scores["fit"]
        esc_ans = dec.nouls["escalate"]

        overall_conf = round(min(rel_ans.confidence, fit_ans.confidence), 4)
        needs_review = (
            esc_ans.decision
            or overall_conf < confidence_threshold
            or 0.35 <= rel_ans.probability <= 0.65
        )
        return MappingDecisionOutcome(
            is_relevant=rel_ans.decision,
            relevance_probability=rel_ans.probability,
            fit_score=fit_ans.score,
            confidence=overall_conf,
            needs_human_review=needs_review,
            provider_name=exec_res.provider_name,
            model_key=exec_res.model_key,
            correlation_id=exec_res.correlation_id,
        )

    async def evaluate_intent_choice(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None,
        text: str,
        brand_hint: str = "",
        adapter_overrides: dict[str, BaseProviderAdapter] | None = None,
    ) -> tuple[str, float, dict[str, float], str, str, bool]:
        """Returns (intent, confidence, probabilities, provider_name, model_key, escalate)."""
        exec_res = await self._router.run_decision(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            task_key="intent_classification",
            state={"query_or_title": text, "brand": brand_hint},
            questions={
                "intent": ChoiceQuestion(
                    instructions=(
                        "Classify the primary search intent of this Persian/English query or title."
                    ),
                    criteria={
                        "informational": "User wants knowledge, guide, or explanation.",
                        "commercial": "User is comparing options, prices, or best products.",
                        "transactional": "User intends immediate purchase, order, or signup.",
                        "navigational": "User is searching specifically for a brand or website.",
                    },
                ),
                "escalate": NoulQuestion(
                    instructions=(
                        "Is the intent ambiguous or mixed so a human editor should review it?"
                    )
                ),
            },
            adapter_overrides=adapter_overrides,
        )
        choice_ans = exec_res.result.choices["intent"]
        esc_ans = exec_res.result.nouls["escalate"]
        return (
            choice_ans.choice,
            choice_ans.confidence,
            choice_ans.probabilities,
            exec_res.provider_name,
            exec_res.model_key,
            esc_ans.decision,
        )

    async def safe_classify_intent(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None,
        text: str,
        brand_hint: str = "",
    ) -> tuple[str, float, dict[str, float], str, str, bool] | None:
        try:
            return await self.evaluate_intent_choice(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                text=text,
                brand_hint=brand_hint,
            )
        except NoCompatibleProviderError:
            return None

    async def record_evaluation(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        task_key: str,
        dataset_name: str,
        provider_name: str,
        model_key: str,
        sample_count: int,
        accuracy_score: float | None,
        avg_confidence: float | None,
        avg_latency_ms: float | None,
        total_cost_usd: float | None,
        notes: str | None = None,
        metrics: dict[str, Any] | None = None,
    ) -> AIEvaluationRecord:
        rec = AIEvaluationRecord(
            tenant_id=tenant_id,
            task_key=task_key,
            dataset_name=dataset_name,
            provider_name=provider_name,
            model_key=model_key,
            sample_count=sample_count,
            accuracy_score=accuracy_score,
            avg_confidence=avg_confidence,
            avg_latency_ms=avg_latency_ms,
            total_cost_usd=total_cost_usd,
            notes=notes,
            metrics_json=metrics or {},
        )
        session.add(rec)
        await session.flush()
        return rec
