"""Prepared capability-declared stubs for Anthropic, Google AI, Search, and Image providers.

These declare explicit capability contracts and graceful unconfigured/mockable behavior
so additional vendors plug in cleanly without changing routing or business services.
"""

from __future__ import annotations

from icpe.ai.capabilities import AICapabilityType
from icpe.ai.contracts import (
    ImageGenerationResponse,
    LLMTextResponse,
    ProviderCapabilityDecl,
    ProviderHealthResult,
    WebSearchResponse,
)
from icpe.ai.exceptions import AIProviderError


class UnconfiguredStubAdapter:
    """Explicitly reports not_configured until full vendor transport is wired."""

    def __init__(self, *, vendor: str, capabilities: list[ProviderCapabilityDecl]) -> None:
        self.vendor = vendor
        self._capabilities = capabilities

    def declared_capabilities(self) -> list[ProviderCapabilityDecl]:
        return self._capabilities

    async def health_check(self, model_key: str | None = None) -> ProviderHealthResult:
        return ProviderHealthResult(
            ok=False,
            status="not_configured",
            message=f"{self.vendor} adapter interface prepared; credentials/transport not enabled",
        )

    async def generate_text(self, **_kwargs: object) -> LLMTextResponse:
        raise AIProviderError(
            f"{self.vendor} text generation not configured", code="not_configured"
        )

    async def search(self, **_kwargs: object) -> WebSearchResponse:
        raise AIProviderError(f"{self.vendor} web search not configured", code="not_configured")

    async def generate_image(self, **_kwargs: object) -> ImageGenerationResponse:
        raise AIProviderError(
            f"{self.vendor} image generation not configured", code="not_configured"
        )


def build_prepared_stub(vendor: str) -> UnconfiguredStubAdapter:
    mapping: dict[str, list[ProviderCapabilityDecl]] = {
        "anthropic": [
            ProviderCapabilityDecl(
                AICapabilityType.TEXT_GENERATION, ("text", "json"), ("text", "markdown")
            ),
            ProviderCapabilityDecl(AICapabilityType.REASONING, ("text", "json"), ("text", "json")),
            ProviderCapabilityDecl(
                AICapabilityType.STRUCTURED_EXTRACTION, ("text", "json"), ("json",)
            ),
        ],
        "google": [
            ProviderCapabilityDecl(
                AICapabilityType.TEXT_GENERATION, ("text", "json"), ("text", "markdown")
            ),
            ProviderCapabilityDecl(AICapabilityType.REASONING, ("text", "json"), ("text", "json")),
            ProviderCapabilityDecl(AICapabilityType.EMBEDDINGS, ("text",), ("vector",)),
        ],
        "search": [
            ProviderCapabilityDecl(
                AICapabilityType.WEB_SEARCH, ("text",), ("search_results", "json")
            ),
        ],
        "image": [
            ProviderCapabilityDecl(
                AICapabilityType.IMAGE_GENERATION, ("text",), ("image_url", "image_bytes")
            ),
            ProviderCapabilityDecl(
                AICapabilityType.IMAGE_EDITING,
                ("image_bytes", "text"),
                ("image_url", "image_bytes"),
            ),
        ],
        "embedding": [
            ProviderCapabilityDecl(AICapabilityType.EMBEDDINGS, ("text",), ("vector",)),
        ],
    }
    caps = mapping.get(vendor, [])
    return UnconfiguredStubAdapter(vendor=vendor, capabilities=caps)
