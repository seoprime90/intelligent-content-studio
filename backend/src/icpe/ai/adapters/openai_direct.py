"""Direct OpenAI API adapter."""

from __future__ import annotations

import httpx

from icpe.ai.adapters.openai_compat import OpenAICompatibleAdapter, default_llm_capabilities
from icpe.ai.contracts import ImageGenerationResponse
from icpe.ai.exceptions import AIProviderError, ProviderRateLimitError, ProviderTimeoutError


class OpenAIDirectAdapter(OpenAICompatibleAdapter):
    """Direct OpenAI API provider supporting text, structured JSON, embeddings, and images."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        default_model: str = "gpt-4o-mini",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            vendor="openai",
            api_key=api_key,
            base_url=base_url or "https://api.openai.com/v1",
            default_model=default_model,
            capabilities=default_llm_capabilities(include_embeddings=True, include_images=True),
            client=client,
        )

    async def generate_image(
        self,
        *,
        model_key: str,
        prompt: str,
        size: str = "1024x1024",
        timeout_seconds: float = 30.0,
    ) -> ImageGenerationResponse:
        if not self._api_key:
            raise AIProviderError("OpenAI API key is not configured", code="not_configured")
        url = f"{self._base_url.rstrip('/')}/images/generations"
        client = self._external_client or httpx.AsyncClient(timeout=timeout_seconds)
        owns = self._external_client is None
        try:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={"model": model_key or "gpt-image-1", "prompt": prompt, "size": size},
                timeout=timeout_seconds,
            )
            if resp.status_code == 429:
                raise ProviderRateLimitError("OpenAI image generation rate limited")
            resp.raise_for_status()
            data = resp.json()
            urls = [str(item.get("url") or "") for item in data.get("data", []) if item.get("url")]
            return ImageGenerationResponse(image_urls=urls, model_used=model_key or "gpt-image-1")
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError("OpenAI image generation timed out") from exc
        except httpx.HTTPError as exc:
            raise AIProviderError(f"OpenAI image generation error: {exc}", retryable=True) from exc
        finally:
            if owns:
                await client.aclose()
