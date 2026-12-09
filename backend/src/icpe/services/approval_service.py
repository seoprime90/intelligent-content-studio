"""Human-in-the-loop approval service for recommendations."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.base import utcnow
from icpe.db.models import Recommendation
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError


class ApprovalService:
    async def decide_recommendation(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        recommendation_id: str,
        decision: str,
        note: str | None,
        actor: str,
    ) -> Recommendation:
        res = await session.execute(
            select(Recommendation)
            .where(
                Recommendation.id == recommendation_id,
                Recommendation.tenant_id == tenant_id,
                Recommendation.site_id == site_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        rec = res.scalar_one_or_none()
        if rec is None:
            raise EntityNotFoundError(f"Recommendation '{recommendation_id}' not found")
        if rec.approval_status != "pending":
            raise ValidationConflictError(
                "Recommendation must be in 'pending' before decision "
                f"(current: '{rec.approval_status}')"
            )

        rec.approval_status = decision
        rec.approved_by = actor
        rec.approved_at = utcnow()
        rec.decision_note = note
        await session.flush()
        return rec
