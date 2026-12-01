"""TypeSafe Jev adapter tests: Noul, Choice, Score, strict validation, timeouts, and rate limits."""

from __future__ import annotations

import httpx
import pytest
import respx

from icpe.ai import (
    ChoiceQuestion,
    IncompatibleCapabilityError,
    MalformedProviderOutputError,
    NoulQuestion,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ScoreQuestion,
)
from icpe.ai.adapters import JevDecisionAdapter, NineRouterProviderAdapter


@pytest.mark.asyncio
async def test_jev_noul_choice_score_parsing_and_distributions() -> None:
    with respx.mock() as mock:
        mock.post("https://api.typesafe.ai/v1/systemone").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "jev-latest",
                    "choices": {
                        "intent": {
                            "type": "choice",
                            "choice": "commercial",
                            "confidence": 0.86,
                            "probabilities": {
                                "informational": 0.1,
                                "commercial": 0.86,
                                "transactional": 0.03,
                                "navigational": 0.01,
                            },
                        }
                    },
                    "scores": {
                        "fit": {
                            "type": "score",
                            "score": 3.4,
                            "confidence": 0.81,
                            "probabilities": {"0": 0.02, "1": 0.05, "2": 0.15, "3": 0.5, "4": 0.28},
                        }
                    },
                    "nouls": {"escalate": {"type": "noul", "noul": 0.12}},
                    "usage": {"input_tokens": 95, "output_tokens": 0},
                },
            )
        )

        jev = JevDecisionAdapter(api_key="jev-secret-key")
        resp = await jev.decide(
            model_key="jev-latest",
            state={"keyword": "بهترین کفش کوهنوردی"},
            questions={
                "intent": ChoiceQuestion(
                    instructions="Classify intent",
                    criteria={
                        "informational": "Learn",
                        "commercial": "Compare",
                        "transactional": "Buy",
                        "navigational": "Brand",
                    },
                ),
                "fit": ScoreQuestion(
                    instructions="Fit score",
                    criteria=["Poor", "Weak", "Fair", "Strong", "Exact"],
                ),
                "escalate": NoulQuestion(instructions="Needs human review?"),
            },
        )
        assert resp.choices["intent"].choice == "commercial"
        assert resp.choices["intent"].confidence == 0.86
        assert resp.choices["intent"].probabilities["commercial"] == 0.86
        assert resp.scores["fit"].score == 3.4
        assert resp.nouls["escalate"].probability == 0.12
        assert resp.nouls["escalate"].decision is False
        assert resp.nouls["escalate"].confidence == 0.88
        assert resp.usage.input_tokens == 95


@pytest.mark.asyncio
async def test_jev_rejects_malformed_choice_and_invalid_state() -> None:
    jev = JevDecisionAdapter(api_key="jev-secret-key")

    with pytest.raises(IncompatibleCapabilityError):
        await jev.decide(
            model_key="jev-latest",
            state=b"binary-image-bytes",  # type: ignore[arg-type]
            questions={"q": NoulQuestion(instructions="Check")},
        )

    with respx.mock() as mock:
        mock.post("https://api.typesafe.ai/v1/systemone").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "jev-latest",
                    "choices": {"intent": {"choice": "hallucinated_category", "confidence": 0.99}},
                },
            )
        )
        with pytest.raises(MalformedProviderOutputError):
            await jev.decide(
                model_key="jev-latest",
                state="query",
                questions={
                    "intent": ChoiceQuestion(
                        instructions="Classify",
                        criteria={"informational": "Info", "commercial": "Comm"},
                    )
                },
            )


@pytest.mark.asyncio
async def test_jev_rate_limit_and_timeout_handling() -> None:
    jev = JevDecisionAdapter(api_key="jev-secret-key")
    with respx.mock() as mock:
        mock.post("https://api.typesafe.ai/v1/systemone").mock(
            return_value=httpx.Response(429, json={"error": "rate_limited"})
        )
        with pytest.raises(ProviderRateLimitError):
            await jev.decide(
                model_key="jev-latest",
                state="query",
                questions={"q": NoulQuestion(instructions="Yes?")},
            )

    with respx.mock() as mock:
        mock.post("https://api.typesafe.ai/v1/systemone").mock(
            side_effect=httpx.ReadTimeout("timed out")
        )
        with pytest.raises(ProviderTimeoutError):
            await jev.decide(
                model_key="jev-latest",
                state="query",
                questions={"q": NoulQuestion(instructions="Yes?")},
            )


@pytest.mark.asyncio
async def test_jev_dict_legend_and_nine_router_stream_false_json_fences() -> None:
    jev = JevDecisionAdapter(api_key="jev-secret-key")
    with respx.mock() as mock:
        mock.post("https://api.typesafe.ai/v1/systemone").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "jev-1.14.0",
                    "answers": {
                        "sc": {
                            "type": "score",
                            "score": 1.85,
                            "confidence": 0.88,
                            "legend": {"0": "0 - Unrelated", "1": "1 - Weak", "2": "2 - Exact"},
                            "probabilities": {"0": 0.05, "1": 0.05, "2": 0.9},
                        }
                    },
                },
            )
        )
        res = await jev.decide(
            model_key="jev-latest",
            state={"keyword": "کابل درایو تست"},
            questions={
                "sc": ScoreQuestion(
                    instructions="Rate", criteria=["0 - Unrelated", "1 - Weak", "2 - Exact"]
                )
            },
        )
        assert res.scores["sc"].legend == ["0 - Unrelated", "1 - Weak", "2 - Exact"]

    nr = NineRouterProviderAdapter(
        api_key="nr-key",
        base_url="https://router.example/v1",
        default_model="Claude-Gemini",
    )
    with respx.mock() as mock:
        route = mock.post("https://router.example/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "gemini-3-flash",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": (
                                    '```json\n{"intent": "informational", "confidence": 0.95}\n```'
                                ),
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 12},
                },
            )
        )
        out = await nr.generate_text(
            model_key="Claude-Gemini",
            system_prompt="Return JSON",
            user_prompt="test",
            json_mode=True,
        )
        assert out.parsed_json == {"intent": "informational", "confidence": 0.95}
        assert (
            b'"stream":false' in route.calls[0].request.content
            or b'"stream": false' in route.calls[0].request.content
        )

    with respx.mock() as mock:
        mock.post("https://router.example/v1/chat/completions").mock(
            side_effect=httpx.ReadTimeout("")
        )
        with pytest.raises(ProviderTimeoutError, match="ReadTimeout"):
            await nr.generate_text(model_key="Claude-Gemini", system_prompt="s", user_prompt="u")
