---
name: ai-provider-engineering
description: >-
  Guides ICPE's capability-based multi-provider AI orchestration, TypeSafe Jev
  decision intelligence, 9Router/OpenAI adapters, routing, fallbacks, circuit
  breakers, and cost tracking. Use when editing `backend/src/icpe/ai/` or `/integrations`.
---

# AI Provider Engineering

## Scope & Responsibilities
- Covers `backend/src/icpe/ai/` (`capabilities.py`, `contracts.py`, `registry.py`, `router.py`, `health.py`, `cost.py`, `adapters/*`), `services/decision_service.py`, `api/v1/ai.py`, and `src/features/ai-providers/AiProvidersPage.tsx`.

## When to Use
- Adding a provider adapter, model capability mapping, routing/fallback rule, Jev decision task, or budget/usage tracking update.

## Engineering Standards
- Every provider/model explicitly declares capabilities from `AICapabilityType` (`text_generation`, `reasoning`, `structured_extraction`, `classification`, `decision_making`, `scoring_ranking`, `web_search`, `image_generation`, `image_editing`, `embeddings`, `seo_data`).
- `TaskRouter` and `FallbackManager` must **only** route tasks to capability-compatible primary and fallback candidates (`FallbackManager._supports`).
- TypeSafe Jev (`adapters/jev.py`, `POST .../systemone`) is strictly scoped to `classification`, `decision_making`, and `scoring_ranking` over `text`/`json`; never route article prose generation or embeddings to Jev, and escalate low-confidence/ambiguous Jev results to human review (`DecisionIntelligenceService`).
- Distinguish `measured_cost_usd` from `estimated_cost_usd` (or `unknown`) in `CostCalculator` — never fabricate token counts or pricing.

## Implementation Procedures
1. Implement `BaseProviderAdapter` (`LLMProvider` or `DecisionProvider`) in `backend/src/icpe/ai/adapters/`.
2. Register capability compatibility in `capabilities.py` and wire adapter resolution in `api/deps.py` / `registry.py`.
3. Enforce bounded retries + `ProviderHealthMonitor` circuit breaker in `TaskRouter`, logging sanitized metadata via `AIRequestLogger`.
4. Update `/integrations` management UI (`src/features/ai-providers/`) if new vendor fields or capabilities are exposed.

## Testing Requirements
- Backend AI suite:
  `cd backend && uv run pytest tests/test_jev_adapter.py tests/test_ai_router_and_cost.py tests/test_ai_api_and_security.py`
- Frontend provider UI tests: `npm test -- src/test/ai-providers.test.tsx`.

## Security Constraints
- Store vendor API keys encrypted in PostgreSQL (`CredentialVault`) or gitignored `.env` (`NINE_ROUTER_API_KEY`, `JEV_API_KEY`, `OPENAI_API_KEY`, etc.); never expose plaintext keys in `/api/v1/ai/*` responses, logs, or `src/`.
- Mask sensitive headers and truncate error payloads before saving `AIRequestLog`.

## References
- [docs/architecture/multi-provider-ai.md](../../../docs/architecture/multi-provider-ai.md)
- [docs/adr/ADR-004-multi-provider-ai-architecture.md](../../../docs/adr/ADR-004-multi-provider-ai-architecture.md)
- [backend/src/icpe/ai/router.py](../../../backend/src/icpe/ai/router.py)
- [backend/src/icpe/ai/adapters/jev.py](../../../backend/src/icpe/ai/adapters/jev.py)
