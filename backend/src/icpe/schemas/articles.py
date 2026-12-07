"""Schemas for CP-02 Articles and canonical Gutenberg-compatible blocks."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from icpe.schemas.projects import CostBasis

ArticleStatus = Literal["draft", "pending_approval", "approved", "rejected"]
ArticleDecision = Literal["approved", "rejected"]


class HeadingBlock(BaseModel):
    type: Literal["core/heading"] = "core/heading"
    level: Literal[2, 3, 4] = 2
    content: str = Field(min_length=1, max_length=500)


class ParagraphBlock(BaseModel):
    type: Literal["core/paragraph"] = "core/paragraph"
    content: str = Field(min_length=1, max_length=10000)


class ListBlock(BaseModel):
    type: Literal["core/list"] = "core/list"
    ordered: bool = False
    items: list[str] = Field(min_length=1, max_length=100)


class QuoteBlock(BaseModel):
    type: Literal["core/quote"] = "core/quote"
    content: str = Field(min_length=1, max_length=3000)
    citation: str = Field(default="", max_length=300)


class CodeBlock(BaseModel):
    type: Literal["core/code"] = "core/code"
    content: str = Field(min_length=1, max_length=20000)
    language: str = Field(default="", max_length=64)


class SeparatorBlock(BaseModel):
    type: Literal["core/separator"] = "core/separator"
    style: Literal["default", "wide", "dots"] = "default"


class ImageBlock(BaseModel):
    type: Literal["core/image"] = "core/image"
    src: str = Field(default="", max_length=2000)
    media_asset_id: str | None = Field(default=None, max_length=64)
    alt: str = Field(default="", max_length=500)
    caption: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def _require_src_or_media_asset(self) -> ImageBlock:
        if not self.src.strip() and not (self.media_asset_id and self.media_asset_id.strip()):
            raise ValueError("ImageBlock requires either 'src' or 'media_asset_id'.")
        return self


class TableBlock(BaseModel):
    type: Literal["core/table"] = "core/table"
    headers: list[str] = Field(default_factory=list, max_length=20)
    rows: list[list[str]] = Field(min_length=1, max_length=200)
    caption: str = Field(default="", max_length=500)


class FaqItem(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    answer: str = Field(min_length=1, max_length=5000)


class FaqBlock(BaseModel):
    type: Literal["core/faq"] = "core/faq"
    title: str = Field(default="", max_length=300)
    items: list[FaqItem] = Field(min_length=1, max_length=50)


GutenbergBlock = Annotated[
    HeadingBlock
    | ParagraphBlock
    | ListBlock
    | QuoteBlock
    | CodeBlock
    | SeparatorBlock
    | ImageBlock
    | TableBlock
    | FaqBlock,
    Field(discriminator="type"),
]


class GeneratedArticlePayload(BaseModel):
    title: str = Field(min_length=1, max_length=400)
    excerpt: str = Field(default="", max_length=1000)
    blocks: list[GutenbergBlock] = Field(min_length=1, max_length=300)


class ArticleUpdateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=400)
    slug: str | None = Field(default=None, max_length=255)
    excerpt: str | None = Field(default=None, max_length=1000)
    blocks: list[GutenbergBlock] = Field(min_length=1, max_length=300)


class ArticleDecisionRequest(BaseModel):
    decision: ArticleDecision
    note: str | None = Field(default=None, max_length=1000)


class ArticleRead(BaseModel):
    id: str
    project_id: str
    site_id: str
    tenant_id: str
    brief_id: str
    version: int
    status: ArticleStatus
    ready_for_handoff: bool
    title: str
    slug: str | None = None
    excerpt: str | None = None
    language: str
    blocks: list[GutenbergBlock]
    serialized_html: str
    word_count: int
    ai_provider_name: str | None = None
    ai_model_key: str | None = None
    ai_correlation_id: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    measured_cost_usd: float | None = None
    estimated_cost_usd: float | None = None
    cost_basis: CostBasis = "unknown"
    submitted_by: str | None = None
    submitted_at: datetime | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    decision_note: str | None = None
    created_at: datetime
    updated_at: datetime
