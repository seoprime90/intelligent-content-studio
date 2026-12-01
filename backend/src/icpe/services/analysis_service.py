"""SEO Intelligence Analysis: Cannibalization, Content Gaps, Weak Pages & Opportunity Scoring."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import AnalysisResult, Recommendation
from icpe.events import DomainEventType, event_bus
from icpe.repositories.content import ContentPageRepository
from icpe.repositories.keywords import KeywordRepository

# Expected baseline organic CTR (%) by position band for weak-page CTR gap detection
_EXPECTED_CTR_BY_POS = [
    (1.5, 22.0),
    (3.5, 11.0),
    (6.5, 5.5),
    (10.5, 2.5),
    (20.5, 1.0),
]


def _expected_ctr(position: float) -> float:
    for threshold, ctr in _EXPECTED_CTR_BY_POS:
        if position <= threshold:
            return ctr
    return 0.5


def compute_opportunity_score(
    *,
    impressions: int,
    clicks: int,
    ctr_percent: float,
    avg_position: float,
    intent: str | None,
    has_primary_page: bool,
) -> tuple[float, dict[str, float]]:
    """Deterministic 0-100 opportunity score. Never treats GSC impressions as volume."""
    imp_score = min(35.0, (impressions / 1000.0) * 14.0) if impressions > 0 else 5.0
    if 4.0 <= avg_position <= 20.0:
        pos_score = 30.0
    elif 1.0 <= avg_position < 4.0:
        pos_score = 12.0
    elif avg_position > 20.0:
        pos_score = 18.0
    else:
        pos_score = 10.0

    exp_ctr = _expected_ctr(avg_position) if avg_position > 0 else 2.0
    ctr_gap = max(0.0, exp_ctr - ctr_percent)
    ctr_score = min(15.0, ctr_gap * 2.5)

    intent_bonus = {
        "transactional": 12.0,
        "commercial": 10.0,
        "informational": 6.0,
        "navigational": 2.0,
    }.get(intent or "", 5.0)
    coverage_bonus = 8.0 if not has_primary_page else 0.0

    total = round(min(100.0, imp_score + pos_score + ctr_score + intent_bonus + coverage_bonus), 1)
    breakdown = {
        "impression_signal": round(imp_score, 1),
        "position_striking_distance": round(pos_score, 1),
        "ctr_headroom": round(ctr_score, 1),
        "intent_value": round(intent_bonus, 1),
        "coverage_gap": round(coverage_bonus, 1),
    }
    return total, breakdown


class AnalysisService:
    def __init__(
        self,
        *,
        content_repo: ContentPageRepository,
        keyword_repo: KeywordRepository,
    ) -> None:
        self._content = content_repo
        self._keywords = keyword_repo

    async def run_site_analysis(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str,
        actor: str = "system",
    ) -> dict[str, int]:
        pages = await self._content.list_pages(session, tenant_id=tenant_id, site_id=site_id)
        keywords = await self._keywords.list_keywords(session, tenant_id=tenant_id, site_id=site_id)
        links = await self._keywords.list_page_keywords(
            session, tenant_id=tenant_id, site_id=site_id
        )
        metrics = await self._keywords.list_metrics(session, tenant_id=tenant_id, site_id=site_id)

        pages_by_id = {p.id: p for p in pages}

        # Clear previous rule-engine snapshots & pending rule recommendations for idempotency
        # (Preserves human-reviewed approved/rejected/applied recommendations)
        await session.execute(
            delete(Recommendation).where(
                Recommendation.tenant_id == tenant_id,
                Recommendation.site_id == site_id,
                Recommendation.origin == "rule_engine",
                Recommendation.approval_status == "pending",
            )
        )
        await session.execute(
            delete(AnalysisResult).where(
                AnalysisResult.tenant_id == tenant_id,
                AnalysisResult.site_id == site_id,
                AnalysisResult.source_basis == "verified_data",
            )
        )

        # Aggregate GSC metrics by keyword and by (keyword, page)
        kw_agg: dict[str, dict[str, float]] = defaultdict(
            lambda: {"clicks": 0.0, "impressions": 0.0, "pos_sum": 0.0, "count": 0.0}
        )
        kw_page_agg: dict[str, dict[str, dict[str, float]]] = defaultdict(
            lambda: defaultdict(
                lambda: {"clicks": 0.0, "impressions": 0.0, "pos_sum": 0.0, "count": 0.0}
            )
        )
        page_agg: dict[str, dict[str, float]] = defaultdict(
            lambda: {"clicks": 0.0, "impressions": 0.0, "pos_sum": 0.0, "count": 0.0}
        )

        for m in metrics:
            ka = kw_agg[m.keyword_id]
            ka["clicks"] += m.clicks
            ka["impressions"] += m.impressions
            ka["pos_sum"] += m.avg_position * max(1, m.impressions)
            ka["count"] += max(1, m.impressions)
            if m.page_id:
                kpa = kw_page_agg[m.keyword_id][m.page_id]
                kpa["clicks"] += m.clicks
                kpa["impressions"] += m.impressions
                kpa["pos_sum"] += m.avg_position * max(1, m.impressions)
                kpa["count"] += max(1, m.impressions)

                pa = page_agg[m.page_id]
                pa["clicks"] += m.clicks
                pa["impressions"] += m.impressions
                pa["pos_sum"] += m.avg_position * max(1, m.impressions)
                pa["count"] += max(1, m.impressions)

        primary_links_by_kw: dict[str, list[str]] = defaultdict(list)
        all_links_by_kw: dict[str, list[str]] = defaultdict(list)
        for link in links:
            if link.review_status == "rejected":
                continue
            all_links_by_kw[link.keyword_id].append(link.page_id)
            if link.role == "primary":
                primary_links_by_kw[link.keyword_id].append(link.page_id)

        # 1. Opportunity Scoring for every keyword
        for kw in keywords:
            agg = kw_agg.get(kw.id)
            impr = int(agg["impressions"]) if agg else 0
            clk = int(agg["clicks"]) if agg else 0
            pos = round(agg["pos_sum"] / agg["count"], 2) if agg and agg["count"] > 0 else 0.0
            ctr = round((clk / impr) * 100.0, 2) if impr > 0 else 0.0
            score, breakdown = compute_opportunity_score(
                impressions=impr,
                clicks=clk,
                ctr_percent=ctr,
                avg_position=pos,
                intent=None,
                has_primary_page=bool(primary_links_by_kw.get(kw.id)),
            )
            kw.opportunity_score = score
            kw.opportunity_breakdown_json = breakdown

        cannibal_count = 0
        gap_count = 0
        weak_count = 0

        # 2. Cannibalization Detection:
        # >= 2 pages claiming same primary keyword OR >= 2 pages getting GSC impressions for query
        for kw in keywords:
            prim_pages = list(dict.fromkeys(primary_links_by_kw.get(kw.id, [])))
            gsc_pages = [
                pid
                for pid, stats in kw_page_agg.get(kw.id, {}).items()
                if stats["impressions"] >= 20
            ]
            competing = list(dict.fromkeys([*prim_pages, *gsc_pages]))
            if len(competing) >= 2:
                cannibal_count += 1
                severity = "high" if len(prim_pages) >= 2 else "medium"
                an = AnalysisResult(
                    tenant_id=tenant_id,
                    site_id=site_id,
                    analysis_type="cannibalization",
                    subject_type="keyword",
                    subject_id=kw.id,
                    severity=severity,
                    score=min(100.0, 60.0 + len(competing) * 15.0),
                    title=f"Keyword cannibalization: {kw.display_keyword}",
                    summary=(
                        f"{len(competing)} pages compete for '{kw.display_keyword}' "
                        f"({len(prim_pages)} primary assignments, "
                        f"{len(gsc_pages)} ranking pages in GSC)."
                    ),
                    evidence_json={
                        "keyword": kw.display_keyword,
                        "competing_pages": [
                            {
                                "page_id": pid,
                                "title": pages_by_id[pid].title if pid in pages_by_id else pid,
                                "url": pages_by_id[pid].url if pid in pages_by_id else "",
                                "impressions": int(
                                    kw_page_agg.get(kw.id, {}).get(pid, {}).get("impressions", 0)
                                ),
                            }
                            for pid in competing
                        ],
                    },
                    source_basis="verified_data",
                )
                session.add(an)
                await session.flush()
                session.add(
                    Recommendation(
                        tenant_id=tenant_id,
                        site_id=site_id,
                        analysis_result_id=an.id,
                        rec_type="resolve_cannibalization",
                        target_keyword_id=kw.id,
                        title=f"Consolidate or re-target '{kw.display_keyword}'",
                        rationale=an.summary,
                        suggested_action_json={"competing_page_ids": competing},
                        origin="rule_engine",
                        confidence=0.88 if len(prim_pages) >= 2 else 0.74,
                        approval_status="pending",
                    )
                )
                await event_bus.publish(
                    session,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    event_type=DomainEventType.CANNIBALIZATION_DETECTED,
                    aggregate_type="keyword",
                    aggregate_id=kw.id,
                    payload={"keyword": kw.display_keyword, "page_count": len(competing)},
                    actor=actor,
                )

        # 3. Content Gap Detection:
        # Keywords with impressions >= 50 (or tracked manually) with NO mapped page
        for kw in keywords:
            if kw.status == "ignored":
                continue
            mapped = all_links_by_kw.get(kw.id, [])
            impr = int(kw_agg.get(kw.id, {}).get("impressions", 0))
            if not mapped and (impr >= 50 or kw.source_name == "manual"):
                gap_count += 1
                an = AnalysisResult(
                    tenant_id=tenant_id,
                    site_id=site_id,
                    analysis_type="content_gap",
                    subject_type="keyword",
                    subject_id=kw.id,
                    severity="high" if impr >= 500 else "medium",
                    score=kw.opportunity_score,
                    title=f"Content gap: {kw.display_keyword}",
                    summary=(
                        f"No dedicated target page mapped for '{kw.display_keyword}' "
                        f"({impr} GSC impressions)."
                    ),
                    evidence_json={"impressions": impr, "source": kw.source_name},
                    source_basis="verified_data",
                )
                session.add(an)
                await session.flush()
                session.add(
                    Recommendation(
                        tenant_id=tenant_id,
                        site_id=site_id,
                        analysis_result_id=an.id,
                        rec_type="new_content",
                        target_keyword_id=kw.id,
                        title=f"Create dedicated page for '{kw.display_keyword}'",
                        rationale=an.summary,
                        suggested_action_json={"keyword": kw.display_keyword, "impressions": impr},
                        origin="rule_engine",
                        confidence=0.82,
                        approval_status="pending",
                    )
                )
                await event_bus.publish(
                    session,
                    tenant_id=tenant_id,
                    site_id=site_id,
                    event_type=DomainEventType.CONTENT_GAP_DETECTED,
                    aggregate_type="keyword",
                    aggregate_id=kw.id,
                    payload={"keyword": kw.display_keyword, "impressions": impr},
                    actor=actor,
                )

        # 4. Weak-page Identification:
        # Striking distance (pos 4..20 with >= 100 impressions) or CTR < 50% benchmark
        for pid, stats in page_agg.items():
            page = pages_by_id.get(pid)
            if page is None or stats["impressions"] < 100:
                continue
            impr = int(stats["impressions"])
            clk = int(stats["clicks"])
            pos = round(stats["pos_sum"] / stats["count"], 2) if stats["count"] > 0 else 0.0
            ctr = round((clk / impr) * 100.0, 2)
            exp_ctr = _expected_ctr(pos)
            is_striking = 4.0 <= pos <= 20.0
            is_low_ctr = pos <= 10.0 and ctr < (exp_ctr * 0.5)
            if is_striking or is_low_ctr:
                weak_count += 1
                an = AnalysisResult(
                    tenant_id=tenant_id,
                    site_id=site_id,
                    analysis_type="weak_page",
                    subject_type="page",
                    subject_id=page.id,
                    severity="high" if is_low_ctr else "medium",
                    score=min(100.0, round((impr / 50.0) + (exp_ctr - ctr) * 3.0, 1)),
                    title=f"Weak / optimization candidate: {page.title}",
                    summary=(
                        f"Avg position {pos}, CTR {ctr}% (expected ~{exp_ctr}%) "
                        f"across {impr} impressions."
                    ),
                    evidence_json={
                        "url": page.url,
                        "position": pos,
                        "ctr": ctr,
                        "expected_ctr": exp_ctr,
                        "impressions": impr,
                    },
                    source_basis="verified_data",
                )
                session.add(an)
                await session.flush()
                session.add(
                    Recommendation(
                        tenant_id=tenant_id,
                        site_id=site_id,
                        analysis_result_id=an.id,
                        rec_type="update_content",
                        target_page_id=page.id,
                        title=f"Optimize title/meta and content for '{page.title}'",
                        rationale=an.summary,
                        suggested_action_json={"page_id": page.id, "url": page.url},
                        origin="rule_engine",
                        confidence=0.79,
                        approval_status="pending",
                    )
                )

        await session.flush()
        return {
            "keywords_scored": len(keywords),
            "cannibalization_issues": cannibal_count,
            "content_gaps": gap_count,
            "weak_pages": weak_count,
        }
