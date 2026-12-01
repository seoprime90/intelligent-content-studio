"""Provider capability contracts, Jev decision primitives, and execution DTOs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from icpe.ai.capabilities import AICapabilityType


@dataclass(frozen=True, slots=True)
class ProviderCapabilityDecl:
    capability: AICapabilityType
    input_formats: tuple[str, ...]
    output_formats: tuple[str, ...]


@dataclass(slots=True)
class TokenUsage:
    """Actual provider-reported token usage. Never fabricated."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    measured_cost_usd: float | None = None


@dataclass(slots=True)
class ProviderHealthResult:
    ok: bool
    status: Literal["healthy", "degraded", "not_configured", "error"]
    message: str
    latency_ms: int = 0


# ---------- Decision Intelligence Primitives (TypeSafe Jev & compatible adapters) ----------
@dataclass(frozen=True, slots=True)
class NoulQuestion:
    instructions: str
    true_label: str | None = None
    false_label: str | None = None


@dataclass(frozen=True, slots=True)
class ChoiceQuestion:
    instructions: str
    criteria: dict[str, str]


@dataclass(frozen=True, slots=True)
class ScoreQuestion:
    instructions: str
    criteria: list[str] | dict[str, str]


DecisionQuestion = NoulQuestion | ChoiceQuestion | ScoreQuestion


@dataclass(slots=True)
class NoulAnswer:
    probability: float  # P(yes) in [0.0, 1.0]

    @property
    def decision(self) -> bool:
        return self.probability >= 0.5

    @property
    def confidence(self) -> float:
        return round(max(self.probability, 1.0 - self.probability), 4)


@dataclass(slots=True)
class ChoiceAnswer:
    choice: str
    confidence: float
    probabilities: dict[str, float]


@dataclass(slots=True)
class ScoreAnswer:
    score: float
    confidence: float
    probabilities: dict[str, float] = field(default_factory=dict)
    legend: list[str] = field(default_factory=list)


@dataclass(slots=True)
class DecisionResponse:
    model_used: str
    nouls: dict[str, NoulAnswer] = field(default_factory=dict)
    choices: dict[str, ChoiceAnswer] = field(default_factory=dict)
    scores: dict[str, ScoreAnswer] = field(default_factory=dict)
    usage: TokenUsage = field(default_factory=TokenUsage)


@dataclass(slots=True)
class LLMTextResponse:
    text: str
    parsed_json: dict[str, Any] | None
    model_used: str
    usage: TokenUsage = field(default_factory=TokenUsage)


@dataclass(slots=True)
class EmbeddingResponse:
    vectors: list[list[float]]
    model_used: str
    usage: TokenUsage = field(default_factory=TokenUsage)


@dataclass(slots=True)
class WebSearchResultItem:
    title: str
    url: str
    snippet: str


@dataclass(slots=True)
class WebSearchResponse:
    items: list[WebSearchResultItem]
    model_used: str


@dataclass(slots=True)
class ImageGenerationResponse:
    image_urls: list[str]
    model_used: str


# ---------- Specialized Provider Protocols ----------
class BaseProviderAdapter(Protocol):
    vendor: str

    def declared_capabilities(self) -> list[ProviderCapabilityDecl]: ...
    async def health_check(self, model_key: str | None = None) -> ProviderHealthResult: ...


@runtime_checkable
class LLMProvider(BaseProviderAdapter, Protocol):
    async def generate_text(
        self,
        *,
        model_key: str,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float = 0.2,
        timeout_seconds: float = 20.0,
    ) -> LLMTextResponse: ...


@runtime_checkable
class DecisionProvider(BaseProviderAdapter, Protocol):
    async def decide(
        self,
        *,
        model_key: str,
        state: str | dict[str, Any],
        questions: dict[str, DecisionQuestion],
        timeout_seconds: float = 20.0,
    ) -> DecisionResponse: ...


class EmbeddingProvider(BaseProviderAdapter, Protocol):
    async def embed(
        self,
        *,
        model_key: str,
        texts: list[str],
        timeout_seconds: float = 20.0,
    ) -> EmbeddingResponse: ...


class SearchProvider(BaseProviderAdapter, Protocol):
    async def search(
        self,
        *,
        model_key: str,
        query: str,
        limit: int = 10,
        timeout_seconds: float = 20.0,
    ) -> WebSearchResponse: ...


class ImageProvider(BaseProviderAdapter, Protocol):
    async def generate_image(
        self,
        *,
        model_key: str,
        prompt: str,
        size: str = "1024x1024",
        timeout_seconds: float = 30.0,
    ) -> ImageGenerationResponse: ...
