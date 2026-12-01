"""9Router OpenAI-compatible external model gateway adapter."""

from __future__ import annotations

import json
from typing import Any

import httpx


class NineRouterAdapter:
    """Thin async client for the external 9Router gateway.

    Never starts local models. Gracefully degrades when unconfigured.
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        default_model: str = "gpt-4o-mini",
        timeout_seconds: float = 25.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.strip().rstrip("/")
        self._api_key = api_key.strip()
        self._default_model = default_model
        self._timeout = timeout_seconds
        self._external_client = client

    @property
    def is_configured(self) -> bool:
        return bool(self._base_url and self._api_key)

    async def complete_json(
        self, *, system_prompt: str, user_prompt: str, model: str | None = None
    ) -> dict[str, Any] | None:
        if not self.is_configured:
            return None

        endpoint = (
            f"{self._base_url}/chat/completions"
            if self._base_url.endswith("/v1")
            else f"{self._base_url}/v1/chat/completions"
        )
        client = self._external_client or httpx.AsyncClient(timeout=self._timeout)
        owns = self._external_client is None
        try:
            resp = await client.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model or self._default_model,
                    "response_format": {"type": "json_object"},
                    "temperature": 0.2,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            return parsed if isinstance(parsed, dict) else None
        except (httpx.HTTPError, KeyError, IndexError, ValueError):
            return None
        finally:
            if owns:
                await client.aclose()
