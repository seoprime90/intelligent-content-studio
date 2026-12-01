"""Dedicated adapter for TypeSafe AI's Jev System One Decision Intelligence API."""

from __future__ import annotations

import time
from typing import Any

import httpx
from pydantic import BaseModel, Field

from icpe.ai.capabilities import AICapabilityType
from icpe.ai.contracts import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionQuestion,
    DecisionResponse,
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
    IncompatibleCapabilityError,
    MalformedProviderOutputError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)


class _RawJevUsage(BaseModel):
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None


class _RawJevResponse(BaseModel):
    model: str = "jev-latest"
    answers: dict[str, dict[str, Any]] = Field(default_factory=dict)
    choices: dict[str, dict[str, Any]] = Field(default_factory=dict)
    scores: dict[str, dict[str, Any]] = Field(default_factory=dict)
    nouls: dict[str, dict[str, Any]] = Field(default_factory=dict)
    usage: _RawJevUsage | None = None


class JevDecisionAdapter:
    """Specialized DecisionProvider adapter for TypeSafe Jev (`POST /v1/systemone`).

    Strictly limited to `classification`, `decision_making`, and `scoring_ranking`
    over text/JSON state. Never supports text_generation, embeddings, or image inputs.
    """

    vendor = "jev"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.typesafe.ai/v1",
        default_model: str = "jev-latest",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key.strip()
        self._base_url = (base_url.strip() or "https://api.typesafe.ai/v1").rstrip("/")
        self._default_model = default_model or "jev-latest"
        self._external_client = client

    def declared_capabilities(self) -> list[ProviderCapabilityDecl]:
        return [
            ProviderCapabilityDecl(
                capability=AICapabilityType.CLASSIFICATION,
                input_formats=("text", "json"),
                output_formats=("choice", "json"),
            ),
            ProviderCapabilityDecl(
                capability=AICapabilityType.DECISION_MAKING,
                input_formats=("text", "json"),
                output_formats=("noul", "choice", "json"),
            ),
            ProviderCapabilityDecl(
                capability=AICapabilityType.SCORING_RANKING,
                input_formats=("text", "json"),
                output_formats=("score", "json"),
            ),
        ]

    def _endpoint(self) -> str:
        if self._base_url.endswith("/systemone"):
            return self._base_url
        if self._base_url.endswith("/v1"):
            return f"{self._base_url}/systemone"
        return f"{self._base_url}/v1/systemone"

    async def health_check(self, model_key: str | None = None) -> ProviderHealthResult:
        if not self._api_key:
            return ProviderHealthResult(
                ok=False,
                status="not_configured",
                message="Jev API key is not configured",
            )
        t0 = time.monotonic()
        try:
            resp = await self.decide(
                model_key=model_key or self._default_model,
                state="healthcheck",
                questions={"alive": NoulQuestion(instructions="Is this a valid healthcheck ping?")},
                timeout_seconds=8.0,
            )
            ms = int((time.monotonic() - t0) * 1000)
            return ProviderHealthResult(
                ok="alive" in resp.nouls,
                status="healthy",
                message="Jev System One API responded cleanly",
                latency_ms=ms,
            )
        except AIProviderError as exc:
            return ProviderHealthResult(
                ok=False,
                status="error",
                message=str(exc),
                latency_ms=int((time.monotonic() - t0) * 1000),
            )

    @staticmethod
    def _serialize_question(q: DecisionQuestion) -> dict[str, Any]:
        if isinstance(q, NoulQuestion):
            payload: dict[str, Any] = {"type": "noul", "instructions": q.instructions}
            if q.true_label or q.false_label:
                payload["criteria"] = {
                    "true": q.true_label or "Yes",
                    "false": q.false_label or "No",
                }
            return payload
        if isinstance(q, ChoiceQuestion):
            criteria_dict = (
                dict(q.criteria)
                if isinstance(q.criteria, dict)
                else {str(opt): str(opt) for opt in q.criteria}
            )
            if not criteria_dict or len(criteria_dict) > 255:
                raise IncompatibleCapabilityError(
                    "Jev Choice requires between 1 and 255 criteria options"
                )
            return {
                "type": "choice",
                "instructions": q.instructions,
                "criteria": criteria_dict,
            }
        if isinstance(q, ScoreQuestion):
            if len(q.criteria) < 2 or len(q.criteria) > 10:
                raise IncompatibleCapabilityError(
                    "Jev Score requires between 2 and 10 ordered criteria levels"
                )
            return {
                "type": "score",
                "instructions": q.instructions,
                "criteria": q.criteria,
            }
        raise IncompatibleCapabilityError(f"Unsupported Jev question primitive: {type(q)}")

    async def decide(
        self,
        *,
        model_key: str,
        state: str | dict[str, Any],
        questions: dict[str, DecisionQuestion],
        timeout_seconds: float = 20.0,
    ) -> DecisionResponse:
        if not self._api_key:
            raise AIProviderError("Jev API key is not configured", code="not_configured")
        if not isinstance(state, (str, dict)):
            raise IncompatibleCapabilityError(
                "Jev only accepts text or JSON dict state (images/binary inputs are unsupported)"
            )
        if not questions:
            raise IncompatibleCapabilityError("At least one decision question is required")

        body = {
            "model": model_key or self._default_model,
            "state": state,
            "questions": {k: self._serialize_question(v) for k, v in questions.items()},
        }

        client = self._external_client or httpx.AsyncClient(timeout=timeout_seconds)
        owns = self._external_client is None
        try:
            resp = await client.post(
                self._endpoint(),
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=timeout_seconds,
            )
            if resp.status_code == 429:
                raise ProviderRateLimitError("Jev API rate limit exceeded (HTTP 429)")
            if resp.status_code >= 500:
                raise AIProviderError(
                    f"Jev upstream server error HTTP {resp.status_code}",
                    code="upstream_error",
                    retryable=True,
                    status_code=resp.status_code,
                )
            if resp.status_code >= 400:
                raise AIProviderError(
                    f"Jev rejected request HTTP {resp.status_code}",
                    code="client_error",
                    retryable=False,
                    status_code=resp.status_code,
                )
            raw_json = resp.json()
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(f"Jev request timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise AIProviderError(f"Jev HTTP error: {exc}", retryable=True) from exc
        except ValueError as exc:
            raise MalformedProviderOutputError("Jev returned non-JSON response") from exc
        finally:
            if owns:
                await client.aclose()

        try:
            parsed = _RawJevResponse.model_validate(raw_json)
        except Exception as exc:
            raise MalformedProviderOutputError(f"Invalid Jev response schema: {exc}") from exc

        nouls: dict[str, NoulAnswer] = {}
        choices: dict[str, ChoiceAnswer] = {}
        scores: dict[str, ScoreAnswer] = {}

        for key, q in questions.items():
            # Support both grouped (`nouls`/`choices`/`scores`) and unified (`answers`) Jev shapes
            if isinstance(q, NoulQuestion):
                item = parsed.nouls.get(key) or parsed.answers.get(key)
                if not isinstance(item, dict) or "noul" not in item:
                    raise MalformedProviderOutputError(f"Missing Noul answer for '{key}'")
                prob = float(item["noul"])
                if not 0.0 <= prob <= 1.0:
                    raise MalformedProviderOutputError(
                        f"Noul probability out of [0,1] bounds for '{key}': {prob}"
                    )
                nouls[key] = NoulAnswer(probability=prob)

            elif isinstance(q, ChoiceQuestion):
                item = parsed.choices.get(key) or parsed.answers.get(key)
                if not isinstance(item, dict) or "choice" not in item:
                    raise MalformedProviderOutputError(f"Missing Choice answer for '{key}'")
                chosen = str(item["choice"])
                if chosen not in q.criteria:
                    raise MalformedProviderOutputError(
                        f"Jev returned Choice '{chosen}' outside allowed criteria for '{key}'"
                    )
                probs = {str(k): float(v) for k, v in (item.get("probabilities") or {}).items()}
                conf = float(item.get("confidence", probs.get(chosen, 0.5)))
                choices[key] = ChoiceAnswer(
                    choice=chosen,
                    confidence=max(0.0, min(1.0, conf)),
                    probabilities=probs,
                )

            elif isinstance(q, ScoreQuestion):
                item = parsed.scores.get(key) or parsed.answers.get(key)
                if not isinstance(item, dict) or "score" not in item:
                    raise MalformedProviderOutputError(f"Missing Score answer for '{key}'")
                val = float(item["score"])
                probs = {str(k): float(v) for k, v in (item.get("probabilities") or {}).items()}
                conf = float(item.get("confidence", 0.5))
                raw_legend = item.get("legend")
                if isinstance(raw_legend, dict):
                    legend = [
                        str(raw_legend[k])
                        for k in sorted(
                            raw_legend.keys(),
                            key=lambda x: (0, int(x)) if str(x).isdigit() else (1, str(x)),
                        )
                    ]
                elif isinstance(raw_legend, list):
                    legend = [str(x) for x in raw_legend]
                else:
                    legend = []
                scores[key] = ScoreAnswer(
                    score=val,
                    confidence=max(0.0, min(1.0, conf)),
                    probabilities=probs,
                    legend=legend,
                )

        usage = TokenUsage(
            input_tokens=parsed.usage.input_tokens if parsed.usage else None,
            output_tokens=parsed.usage.output_tokens if parsed.usage else None,
            measured_cost_usd=parsed.usage.cost_usd if parsed.usage else None,
        )
        return DecisionResponse(
            model_used=parsed.model,
            nouls=nouls,
            choices=choices,
            scores=scores,
            usage=usage,
        )
