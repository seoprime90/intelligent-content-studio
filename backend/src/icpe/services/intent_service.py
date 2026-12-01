"""Search Intent Classification service (Persian + English heuristic + optional 9Router AI)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.base import utcnow
from icpe.db.models import SearchIntentRecord
from icpe.events import DomainEventType, event_bus
from icpe.integrations.interfaces import LLMGatewayAdapter
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError
from icpe.repositories.content import ContentPageRepository
from icpe.repositories.keywords import KeywordRepository, normalize_keyword
from icpe.services.decision_service import DecisionIntelligenceService

_TRANSACTIONAL_TERMS = (
    "خرید",
    "فروش",
    "سفارش",
    "ارزان",
    "تخفیف",
    "دانلود",
    "ثبت نام",
    "buy",
    "order",
    "price",
    "cheap",
    "shop",
)
_COMMERCIAL_TERMS = (
    "قیمت",
    "بهترین",
    "مقایسه",
    "بررسی",
    "نظرات",
    "مدل",
    "معرفی",
    "best",
    "review",
    "vs",
    "compare",
    "top",
)
_INFORMATIONAL_TERMS = (
    "راهنما",
    "آموزش",
    "چگونه",
    "چطور",
    "چیست",
    "نحوه",
    "انواع",
    "علت",
    "مزایا",
    "معایب",
    "how",
    "what",
    "guide",
    "tutorial",
    "why",
)


@dataclass(slots=True)
class IntentGuess:
    intent: str
    confidence: float
    explanation: str
    evidence: list[str]
    source_type: str = "heuristic"


def classify_text_intent(text: str, *, brand_hint: str = "") -> IntentGuess:
    norm = normalize_keyword(text)
    if brand_hint and normalize_keyword(brand_hint) in norm:
        return IntentGuess(
            intent="navigational",
            confidence=0.9,
            explanation=f"Brand token '{brand_hint}' detected in query/title.",
            evidence=[f"Matched brand term: {brand_hint}"],
        )

    matched_tx = [t for t in _TRANSACTIONAL_TERMS if t in norm]
    if matched_tx:
        return IntentGuess(
            intent="transactional",
            confidence=min(0.94, 0.76 + 0.06 * len(matched_tx)),
            explanation="Transactional action modifiers detected.",
            evidence=[f"Matched modifier: {t}" for t in matched_tx[:3]],
        )

    matched_cm = [t for t in _COMMERCIAL_TERMS if t in norm]
    if matched_cm:
        return IntentGuess(
            intent="commercial",
            confidence=min(0.9, 0.72 + 0.06 * len(matched_cm)),
            explanation="Commercial evaluation or comparison modifiers detected.",
            evidence=[f"Matched modifier: {t}" for t in matched_cm[:3]],
        )

    matched_info = [t for t in _INFORMATIONAL_TERMS if t in norm]
    if matched_info:
        return IntentGuess(
            intent="informational",
            confidence=min(0.92, 0.74 + 0.06 * len(matched_info)),
            explanation="Educational or question modifiers detected.",
            evidence=[f"Matched modifier: {t}" for t in matched_info[:3]],
        )

    return IntentGuess(
        intent="informational",
        confidence=0.58,
        explanation=(
            "Default informational classification (no strong commercial/transactional signal)."
        ),
        evidence=["No explicit transactional/commercial modifiers"],
    )


class IntentService:
    def __init__(
        self,
        *,
        keyword_repo: KeywordRepository,
        content_repo: ContentPageRepository,
        llm: LLMGatewayAdapter | None = None,
        decision_service: DecisionIntelligenceService | None = None,
    ) -> None:
        self._keywords = keyword_repo
        self._content = content_repo
        self._llm = llm
        self._decision = decision_service

    async def classify_site(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        brand_hint: str = "",
        use_ai: bool = False,
    ) -> int:
        keywords = await self._keywords.list_keywords(session, tenant_id=tenant_id, site_id=site_id)
        pages = await self._content.list_pages(session, tenant_id=tenant_id, site_id=site_id)
        existing_res = await session.execute(
            select(SearchIntentRecord).where(
                SearchIntentRecord.tenant_id == tenant_id,
                SearchIntentRecord.site_id == site_id,
            )
        )
        existing = {(r.target_type, r.target_id): r for r in existing_res.scalars().all()}

        created_or_updated = 0
        targets: list[tuple[str, str, str]] = [
            *[("keyword", k.id, k.display_keyword) for k in keywords],
            *[("content", p.id, p.title) for p in pages],
        ]

        for target_type, target_id, label in targets:
            rec = existing.get((target_type, target_id))
            if rec is not None and rec.review_state in ("approved", "overridden"):
                continue

            guess = classify_text_intent(label, brand_hint=brand_hint)
            if use_ai and self._decision is not None and guess.confidence < 0.75:
                routed = await self._decision.safe_classify_intent(
                    session,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    text=label,
                    brand_hint=brand_hint,
                )
                if routed is not None:
                    r_intent, r_conf, r_probs, r_prov, r_model, r_esc = routed
                    ev = [f"Routed via {r_prov} ({r_model})"]
                    if r_probs:
                        top_probs = ", ".join(f"{k}:{v:.2f}" for k, v in r_probs.items())
                        ev.append(f"Distribution: {top_probs}")
                    if r_esc:
                        ev.append("Flagged for human review escalation")
                    guess = IntentGuess(
                        intent=r_intent,
                        confidence=r_conf,
                        explanation=f"Decision Intelligence via {r_prov} ({r_model}).",
                        evidence=ev,
                        source_type="ai",
                    )
            elif (
                use_ai
                and self._llm is not None
                and self._llm.is_configured
                and guess.confidence < 0.7
            ):
                ai_resp = await self._llm.complete_json(
                    system_prompt=(
                        "Classify SEO search intent into one of: informational, commercial, "
                        "transactional, navigational. "
                        "Return JSON: {intent, confidence, explanation}."
                    ),
                    user_prompt=f"Text: {label}",
                )
                if ai_resp and ai_resp.get("intent") in (
                    "informational",
                    "commercial",
                    "transactional",
                    "navigational",
                ):
                    guess = IntentGuess(
                        intent=str(ai_resp["intent"]),
                        confidence=float(ai_resp.get("confidence", 0.75)),
                        explanation=str(ai_resp.get("explanation", "AI-assisted classification")),
                        evidence=["Classified via 9Router LLM gateway"],
                        source_type="ai",
                    )

            if rec is None:
                rec = SearchIntentRecord(
                    tenant_id=tenant_id,
                    site_id=site_id,
                    target_type=target_type,
                    target_id=target_id,
                    suggested_intent=guess.intent,
                    confidence=round(guess.confidence, 2),
                    explanation=guess.explanation,
                    evidence_json=guess.evidence,
                    source_type=guess.source_type,
                    review_state="suggested",
                    final_intent=guess.intent,
                )
                session.add(rec)
            else:
                rec.suggested_intent = guess.intent
                rec.confidence = round(guess.confidence, 2)
                rec.explanation = guess.explanation
                rec.evidence_json = guess.evidence
                rec.source_type = guess.source_type
                rec.final_intent = guess.intent
            created_or_updated += 1

        await session.flush()
        return created_or_updated

    async def bulk_approve(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        ids: list[str],
        actor: str,
    ) -> int:
        res = await session.execute(
            select(SearchIntentRecord).where(
                SearchIntentRecord.tenant_id == tenant_id,
                SearchIntentRecord.site_id == site_id,
                SearchIntentRecord.id.in_(ids),
            )
        )
        updated = 0
        for rec in res.scalars().all():
            if rec.review_state == "suggested":
                rec.review_state = "approved"
                rec.reviewed_by = actor
                rec.reviewed_at = utcnow()
                updated += 1
        await session.flush()
        if updated:
            await event_bus.publish(
                session,
                tenant_id=tenant_id,
                site_id=site_id,
                event_type=DomainEventType.INTENT_REVIEWED,
                aggregate_type="search_intent",
                aggregate_id=ids[0],
                payload={"action": "bulk_approve", "count": updated},
                actor=actor,
            )
        return updated

    async def override_intent(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        intent_id: str,
        new_intent: str,
        note: str,
        actor: str,
    ) -> SearchIntentRecord:
        res = await session.execute(
            select(SearchIntentRecord).where(
                SearchIntentRecord.id == intent_id,
                SearchIntentRecord.tenant_id == tenant_id,
                SearchIntentRecord.site_id == site_id,
            )
        )
        rec = res.scalar_one_or_none()
        if rec is None:
            raise EntityNotFoundError(f"Intent record '{intent_id}' not found")
        if new_intent == rec.suggested_intent:
            raise ValidationConflictError("Override intent must differ from suggested intent")
        if not note.strip():
            raise ValidationConflictError("Override note is required")

        rec.review_state = "overridden"
        rec.final_intent = new_intent
        rec.override_note = note.strip()
        rec.reviewed_by = actor
        rec.reviewed_at = utcnow()
        await session.flush()

        await event_bus.publish(
            session,
            tenant_id=tenant_id,
            site_id=site_id,
            event_type=DomainEventType.INTENT_REVIEWED,
            aggregate_type="search_intent",
            aggregate_id=rec.id,
            payload={"action": "override", "final_intent": new_intent},
            actor=actor,
        )
        return rec

    async def reset_intent(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        intent_id: str,
        actor: str,
    ) -> SearchIntentRecord:
        res = await session.execute(
            select(SearchIntentRecord).where(
                SearchIntentRecord.id == intent_id,
                SearchIntentRecord.tenant_id == tenant_id,
                SearchIntentRecord.site_id == site_id,
            )
        )
        rec = res.scalar_one_or_none()
        if rec is None:
            raise EntityNotFoundError(f"Intent record '{intent_id}' not found")

        rec.review_state = "suggested"
        rec.final_intent = rec.suggested_intent
        rec.override_note = None
        rec.reviewed_by = actor
        rec.reviewed_at = utcnow()
        await session.flush()
        return rec
