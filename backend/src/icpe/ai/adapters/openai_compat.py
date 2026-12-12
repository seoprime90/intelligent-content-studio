"""Shared OpenAI-compatible HTTP adapter for 9Router and Direct OpenAI APIs."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from icpe.ai.capabilities import AICapabilityType
from icpe.ai.contracts import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionQuestion,
    DecisionResponse,
    EmbeddingResponse,
    LLMTextResponse,
    NoulAnswer,
    NoulQuestion,
    ProviderCapabilityDecl,
    ProviderHealthResult,
    ScoreAnswer,
    ScoreQuestion,
    TokenUsage,
)
from icpe.ai.exceptions import (
    AIProviderError,
    MalformedProviderOutputError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)


class OpenAICompatibleAdapter:
    """Adapter supporting OpenAI Chat Completions + Embeddings + compatible Decision fallback."""

    def __init__(
        self,
        *,
        vendor: str,
        api_key: str,
        base_url: str,
        default_model: str,
        capabilities: list[ProviderCapabilityDecl],
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.vendor = vendor
        self._api_key = api_key.strip()
        self._base_url = base_url.strip().rstrip("/")
        self._default_model = default_model
        self._capabilities = capabilities
        self._external_client = client

    def declared_capabilities(self) -> list[ProviderCapabilityDecl]:
        return self._capabilities

    def _chat_url(self) -> str:
        if self._base_url.endswith("/v1"):
            return f"{self._base_url}/chat/completions"
        return f"{self._base_url}/v1/chat/completions"

    def _embeddings_url(self) -> str:
        if self._base_url.endswith("/v1"):
            return f"{self._base_url}/embeddings"
        return f"{self._base_url}/v1/embeddings"

    def _models_url(self) -> str:
        if self._base_url.endswith("/v1"):
            return f"{self._base_url}/models"
        return f"{self._base_url}/v1/models"

    async def health_check(self, model_key: str | None = None) -> ProviderHealthResult:
        if not self._base_url or not self._api_key:
            return ProviderHealthResult(
                ok=False,
                status="not_configured",
                message=f"{self.vendor} base URL or API key not configured",
            )
        t0 = time.monotonic()
        client = self._external_client or httpx.AsyncClient(timeout=15.0)
        owns = self._external_client is None
        try:
            resp = await client.get(
                self._models_url(),
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            ms = int((time.monotonic() - t0) * 1000)
            if resp.status_code == 200:
                return ProviderHealthResult(
                    ok=True, status="healthy", message=f"{self.vendor} reachable", latency_ms=ms
                )
            return ProviderHealthResult(
                ok=False,
                status="error",
                message=f"{self.vendor} returned HTTP {resp.status_code}",
                latency_ms=ms,
            )
        except httpx.HTTPError as exc:
            detail = str(exc) or type(exc).__name__
            return ProviderHealthResult(
                ok=False,
                status="error",
                message=f"{self.vendor} connection error: {detail}",
                latency_ms=int((time.monotonic() - t0) * 1000),
            )
        finally:
            if owns:
                await client.aclose()

    async def discover_models(
        self,
    ) -> tuple[bool, str, str, int, list[dict[str, str | None]]]:
        """Fetch available model IDs from an OpenAI-compatible /models endpoint."""
        if not self._base_url or not self._api_key:
            return (
                False,
                "not_configured",
                f"{self.vendor} base URL or API key not configured",
                0,
                [],
            )
        t0 = time.monotonic()
        client = self._external_client or httpx.AsyncClient(timeout=15.0)
        owns = self._external_client is None
        try:
            resp = await client.get(
                self._models_url(),
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            ms = int((time.monotonic() - t0) * 1000)
            if resp.status_code != 200:
                return (
                    False,
                    "error",
                    f"{self.vendor} returned HTTP {resp.status_code}",
                    ms,
                    [],
                )
            payload = resp.json()
            raw_items = payload.get("data", []) if isinstance(payload, dict) else []
            seen: set[str] = set()
            discovered: list[dict[str, str | None]] = []
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                model_id = str(item.get("id") or "").strip()
                if not model_id or model_id in seen:
                    continue
                seen.add(model_id)
                owned_by_raw = item.get("owned_by")
                owned_by = str(owned_by_raw).strip() if owned_by_raw is not None else None
                discovered.append({"id": model_id, "owned_by": owned_by or None})
            return (
                True,
                "ok",
                f"Discovered {len(discovered)} model(s) from {self.vendor}",
                ms,
                discovered,
            )
        except (httpx.HTTPError, ValueError) as exc:
            detail = str(exc) or type(exc).__name__
            return (
                False,
                "error",
                f"{self.vendor} discovery error: {detail}",
                int((time.monotonic() - t0) * 1000),
                [],
            )
        finally:
            if owns:
                await client.aclose()

    async def generate_text(
        self,
        *,
        model_key: str,
        system_prompt: str,
        user_prompt: str,
        json_mode: bool = False,
        temperature: float = 0.2,
        timeout_seconds: float = 20.0,
    ) -> LLMTextResponse:
        if not self._base_url or not self._api_key:
            raise AIProviderError(f"{self.vendor} is not configured", code="not_configured")

        payload: dict[str, Any] = {
            "model": model_key or self._default_model,
            "stream": False,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        client = self._external_client or httpx.AsyncClient(timeout=timeout_seconds)
        owns = self._external_client is None
        try:
            resp = await client.post(
                self._chat_url(),
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=timeout_seconds,
            )
            if resp.status_code == 429:
                raise ProviderRateLimitError(f"{self.vendor} rate limit exceeded")
            if resp.status_code >= 500:
                raise AIProviderError(
                    f"{self.vendor} upstream error HTTP {resp.status_code}",
                    retryable=True,
                    status_code=resp.status_code,
                )
            if resp.status_code >= 400:
                raise AIProviderError(
                    f"{self.vendor} rejected request HTTP {resp.status_code}",
                    retryable=False,
                    status_code=resp.status_code,
                )
            data = resp.json()
        except httpx.TimeoutException as exc:
            detail = str(exc) or type(exc).__name__
            raise ProviderTimeoutError(f"{self.vendor} timed out: {detail}") from exc
        except httpx.HTTPError as exc:
            detail = str(exc) or type(exc).__name__
            raise AIProviderError(f"{self.vendor} HTTP error: {detail}", retryable=True) from exc
        except ValueError as exc:
            raise MalformedProviderOutputError(f"{self.vendor} returned non-JSON body") from exc
        finally:
            if owns:
                await client.aclose()

        try:
            text = str(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise MalformedProviderOutputError(f"{self.vendor} missing completion content") from exc

        parsed_json: dict[str, Any] | None = None
        if json_mode:
            cleaned = text.strip()
            if cleaned.startswith("```"):
                lines = cleaned.splitlines()
                if lines and lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                cleaned = "\n".join(lines).strip()
            try:
                obj = json.loads(cleaned)
                if not isinstance(obj, dict):
                    raise MalformedProviderOutputError("Expected JSON object in completion")
                parsed_json = obj
            except ValueError as exc:
                raise MalformedProviderOutputError(
                    f"{self.vendor} returned invalid JSON in json_mode"
                ) from exc

        raw_usage = data.get("usage") or {}
        usage = TokenUsage(
            input_tokens=raw_usage.get("prompt_tokens"),
            output_tokens=raw_usage.get("completion_tokens"),
        )
        return LLMTextResponse(
            text=text,
            parsed_json=parsed_json,
            model_used=str(data.get("model") or model_key or self._default_model),
            usage=usage,
        )

    async def decide(
        self,
        *,
        model_key: str,
        state: str | dict[str, Any],
        questions: dict[str, DecisionQuestion],
        timeout_seconds: float = 20.0,
    ) -> DecisionResponse:
        """Fallback structured decision implementation via JSON-mode LLM completion."""
        prompt_questions: dict[str, Any] = {}
        for k, q in questions.items():
            if isinstance(q, NoulQuestion):
                prompt_questions[k] = {"type": "noul", "instructions": q.instructions}
            elif isinstance(q, ChoiceQuestion):
                prompt_questions[k] = {
                    "type": "choice",
                    "instructions": q.instructions,
                    "options": q.criteria,
                }
            elif isinstance(q, ScoreQuestion):
                prompt_questions[k] = {
                    "type": "score",
                    "instructions": q.instructions,
                    "levels": q.criteria,
                }

        res = await self.generate_text(
            model_key=model_key,
            system_prompt=(
                "You are a strict structured decision engine. Return ONLY valid JSON mapping each "
                "question key to: for noul -> {noul: float 0..1}; "
                "for choice -> {choice: exact_option_key, confidence: float 0..1, "
                "probabilities: {...}}; for score -> {score: float, confidence: float 0..1}."
            ),
            user_prompt=json.dumps(
                {"state": state, "questions": prompt_questions}, ensure_ascii=False
            ),
            json_mode=True,
            temperature=0.0,
            timeout_seconds=timeout_seconds,
        )
        body = res.parsed_json or {}
        nouls: dict[str, NoulAnswer] = {}
        choices: dict[str, ChoiceAnswer] = {}
        scores: dict[str, ScoreAnswer] = {}

        for k, q in questions.items():
            ans = body.get(k)
            if not isinstance(ans, dict):
                raise MalformedProviderOutputError(f"Missing JSON answer for '{k}'")
            if isinstance(q, NoulQuestion):
                val = float(ans.get("noul", -1))
                if not 0.0 <= val <= 1.0:
                    raise MalformedProviderOutputError(f"Invalid noul probability for '{k}'")
                nouls[k] = NoulAnswer(probability=val)
            elif isinstance(q, ChoiceQuestion):
                ch = str(ans.get("choice", ""))
                if ch not in q.criteria:
                    raise MalformedProviderOutputError(
                        f"Fallback LLM chose invalid option '{ch}' for '{k}'"
                    )
                conf = float(ans.get("confidence", 0.6))
                probs = {str(pk): float(pv) for pk, pv in (ans.get("probabilities") or {}).items()}
                choices[k] = ChoiceAnswer(
                    choice=ch, confidence=max(0.0, min(1.0, conf)), probabilities=probs
                )
            elif isinstance(q, ScoreQuestion):
                sc = float(ans["score"])
                conf = float(ans.get("confidence", 0.6))
                scores[k] = ScoreAnswer(score=sc, confidence=max(0.0, min(1.0, conf)))

        return DecisionResponse(
            model_used=res.model_used,
            nouls=nouls,
            choices=choices,
            scores=scores,
            usage=res.usage,
        )

    async def embed(
        self,
        *,
        model_key: str,
        texts: list[str],
        timeout_seconds: float = 20.0,
    ) -> EmbeddingResponse:
        if not self._base_url or not self._api_key:
            raise AIProviderError(f"{self.vendor} is not configured", code="not_configured")
        client = self._external_client or httpx.AsyncClient(timeout=timeout_seconds)
        owns = self._external_client is None
        try:
            resp = await client.post(
                self._embeddings_url(),
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={"model": model_key, "input": texts},
                timeout=timeout_seconds,
            )
            resp.raise_for_status()
            data = resp.json()
            vectors = [list(map(float, item["embedding"])) for item in data["data"]]
            raw_usage = data.get("usage") or {}
            return EmbeddingResponse(
                vectors=vectors,
                model_used=str(data.get("model") or model_key),
                usage=TokenUsage(input_tokens=raw_usage.get("prompt_tokens")),
            )
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(f"{self.vendor} embeddings timed out") from exc
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            raise AIProviderError(f"{self.vendor} embedding failure: {exc}") from exc
        finally:
            if owns:
                await client.aclose()


def default_llm_capabilities(
    include_embeddings: bool = True, include_images: bool = False
) -> list[ProviderCapabilityDecl]:
    caps = [
        ProviderCapabilityDecl(
            AICapabilityType.TEXT_GENERATION, ("text", "json"), ("text", "markdown")
        ),
        ProviderCapabilityDecl(AICapabilityType.REASONING, ("text", "json"), ("text", "json")),
        ProviderCapabilityDecl(AICapabilityType.STRUCTURED_EXTRACTION, ("text", "json"), ("json",)),
        ProviderCapabilityDecl(
            AICapabilityType.CLASSIFICATION, ("text", "json"), ("choice", "json")
        ),
        ProviderCapabilityDecl(
            AICapabilityType.DECISION_MAKING, ("text", "json"), ("noul", "choice", "json")
        ),
        ProviderCapabilityDecl(
            AICapabilityType.SCORING_RANKING, ("text", "json"), ("score", "json")
        ),
    ]
    if include_embeddings:
        caps.append(ProviderCapabilityDecl(AICapabilityType.EMBEDDINGS, ("text",), ("vector",)))
    if include_images:
        caps.append(
            ProviderCapabilityDecl(
                AICapabilityType.IMAGE_GENERATION, ("text",), ("image_url", "image_bytes")
            )
        )
    return caps
