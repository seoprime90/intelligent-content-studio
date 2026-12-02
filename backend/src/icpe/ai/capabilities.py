"""Capability taxonomy and CapabilityRegistry for ICPE Multi-Provider AI."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.ai_models import AICapability


class AICapabilityType(StrEnum):
    TEXT_GENERATION = "text_generation"
    REASONING = "reasoning"
    STRUCTURED_EXTRACTION = "structured_extraction"
    CLASSIFICATION = "classification"
    DECISION_MAKING = "decision_making"
    SCORING_RANKING = "scoring_ranking"
    WEB_SEARCH = "web_search"
    IMAGE_GENERATION = "image_generation"
    IMAGE_EDITING = "image_editing"
    EMBEDDINGS = "embeddings"
    SEO_DATA = "seo_data"


@dataclass(frozen=True, slots=True)
class CapabilitySpec:
    id: AICapabilityType
    name: str
    description: str
    input_formats: tuple[str, ...]
    output_formats: tuple[str, ...]


CAPABILITY_SPECS: dict[AICapabilityType, CapabilitySpec] = {
    AICapabilityType.TEXT_GENERATION: CapabilitySpec(
        id=AICapabilityType.TEXT_GENERATION,
        name="Text Generation",
        description="Long-form or short-form text generation (e.g. Persian articles, briefs).",
        input_formats=("text", "json"),
        output_formats=("text", "markdown"),
    ),
    AICapabilityType.REASONING: CapabilitySpec(
        id=AICapabilityType.REASONING,
        name="Reasoning",
        description="Multi-step analytical reasoning and strategy synthesis.",
        input_formats=("text", "json"),
        output_formats=("text", "json"),
    ),
    AICapabilityType.STRUCTURED_EXTRACTION: CapabilitySpec(
        id=AICapabilityType.STRUCTURED_EXTRACTION,
        name="Structured Extraction",
        description="Schema-constrained JSON extraction from unstructured content.",
        input_formats=("text", "json"),
        output_formats=("json",),
    ),
    AICapabilityType.CLASSIFICATION: CapabilitySpec(
        id=AICapabilityType.CLASSIFICATION,
        name="Classification",
        description="Discrete categorization among predefined classes with confidence.",
        input_formats=("text", "json"),
        output_formats=("choice", "json"),
    ),
    AICapabilityType.DECISION_MAKING: CapabilitySpec(
        id=AICapabilityType.DECISION_MAKING,
        name="Decision Making",
        description="Probabilistic yes/no (Noul) and multi-option (Choice) decisions.",
        input_formats=("text", "json"),
        output_formats=("noul", "choice", "json"),
    ),
    AICapabilityType.SCORING_RANKING: CapabilitySpec(
        id=AICapabilityType.SCORING_RANKING,
        name="Scoring and Ranking",
        description="Ordered rubric evaluation (Score) and candidate ranking.",
        input_formats=("text", "json"),
        output_formats=("score", "json"),
    ),
    AICapabilityType.WEB_SEARCH: CapabilitySpec(
        id=AICapabilityType.WEB_SEARCH,
        name="Web Search and Research",
        description="Live web search and SERP research preserving source URLs.",
        input_formats=("text",),
        output_formats=("search_results", "json"),
    ),
    AICapabilityType.IMAGE_GENERATION: CapabilitySpec(
        id=AICapabilityType.IMAGE_GENERATION,
        name="Image Generation",
        description="Generate editorial or hero images from prompts.",
        input_formats=("text",),
        output_formats=("image_bytes", "image_url"),
    ),
    AICapabilityType.IMAGE_EDITING: CapabilitySpec(
        id=AICapabilityType.IMAGE_EDITING,
        name="Image Editing and Processing",
        description="Edit, resize, or transform existing images.",
        input_formats=("image_bytes", "text"),
        output_formats=("image_bytes", "image_url"),
    ),
    AICapabilityType.EMBEDDINGS: CapabilitySpec(
        id=AICapabilityType.EMBEDDINGS,
        name="Embeddings and Semantic Search",
        description="Dense vector embeddings for clustering and retrieval.",
        input_formats=("text",),
        output_formats=("vector",),
    ),
    AICapabilityType.SEO_DATA: CapabilitySpec(
        id=AICapabilityType.SEO_DATA,
        name="Specialized SEO Data Services",
        description="External SEO data APIs (search volume, backlinks, SERP metrics).",
        input_formats=("text", "json"),
        output_formats=("json",),
    ),
}


class CapabilityRegistry:
    """In-memory and DB-synchronized registry of ICPE AI capabilities."""

    def list_all(self) -> list[CapabilitySpec]:
        return list(CAPABILITY_SPECS.values())

    def get(self, capability_id: str) -> CapabilitySpec:
        try:
            cap = AICapabilityType(capability_id)
        except ValueError as exc:
            raise ValueError(f"Unknown AI capability: {capability_id}") from exc
        return CAPABILITY_SPECS[cap]

    async def ensure_seeded(self, session: AsyncSession) -> None:
        res = await session.execute(select(AICapability.id))
        existing = set(res.scalars().all())
        missing = [spec for spec in CAPABILITY_SPECS.values() if spec.id.value not in existing]
        if not missing:
            return
        for spec in missing:
            try:
                async with session.begin_nested():
                    session.add(
                        AICapability(
                            id=spec.id.value,
                            name=spec.name,
                            description=spec.description,
                            input_formats_json=list(spec.input_formats),
                            output_formats_json=list(spec.output_formats),
                        )
                    )
                    await session.flush()
            except IntegrityError:
                pass
            except DBAPIError as exc:
                if getattr(exc.orig, "sqlstate", None) == "42501":
                    raise RuntimeError(
                        "ai_capabilities catalog is missing required rows and the runtime "
                        "database role lacks INSERT privilege; seed ai_capabilities with the "
                        "database owner/migrator role before running icpe_app_runtime."
                    ) from exc
                raise
