"""9Router multi-model gateway adapter implementing capability contracts."""

from __future__ import annotations

import httpx

from icpe.ai.adapters.openai_compat import OpenAICompatibleAdapter, default_llm_capabilities


class NineRouterProviderAdapter(OpenAICompatibleAdapter):
    """External 9Router gateway provider."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        default_model: str = "gpt-4o-mini",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            vendor="9router",
            api_key=api_key,
            base_url=base_url,
            default_model=default_model,
            capabilities=default_llm_capabilities(include_embeddings=True, include_images=False),
            client=client,
        )
