# Multi-Provider AI & Decision Intelligence Architecture

## 1. Capability-Based Design

ICPE does not treat all AI endpoints as generic chat completions. Each provider and model explicitly declares its supported capabilities from `AICapabilityType`:

- `text_generation`, `reasoning`, `structured_extraction`
- `classification`, `decision_making`, `scoring_ranking`
- `web_search`, `image_generation`, `image_editing`, `embeddings`, `seo_data`

## 2. TypeSafe Jev Decision Intelligence (`backend/src/icpe/ai/adapters/jev.py`)

- Connects to `POST https://api.typesafe.ai/v1/systemone` (`Authorization: Bearer <key>`).
- Supports Jev's three core primitives: **Noul** (`[0.0, 1.0]` probability), **Choice** (discrete option + distribution + confidence), and **Score** (ordered 2–10 level rubric + confidence).
- Strictly declares only `classification`, `decision_making`, and `scoring_ranking` over `text` and `json`. Rejects binary/image inputs and never gets routed prose article generation or embeddings.
- Integrated into `IntentService` (`intent_classification`) and `DecisionIntelligenceService` (`keyword_mapping_eval`, `content_quality_eval`, `opportunity_scoring`, `human_escalation`), escalating low-confidence or ambiguous outputs to human review.

## 3. Routing, Fallbacks, Reliability & Cost (`backend/src/icpe/ai/`)

- `ProviderRegistry`, `ModelRegistry`, `CapabilityRegistry`, `TaskProfileRegistry`: tenant-scoped configuration in PostgreSQL (`0002_multi_provider_ai`).
- `TaskRouter` + `FallbackManager`: enforces capability compatibility on both primary and fallback rules, supports `quality_first`, `cost_first`, `latency_first`, and `balanced` preferences, bounded exponential backoff on retryable errors (`429`, timeouts, `5xx`), and `ProviderHealthMonitor` circuit breaker.
- `CostCalculator` & `UsageTracker`: separates `measured_cost_usd` from `estimated_cost_usd` (or `unknown` when tokens/pricing are absent) without inventing token counts, and enforces daily task budgets.
- `AIRequestLogger`: logs correlation IDs, latencies, and statuses with encrypted server-side credentials (`CredentialVault`).

## 4. Management UI (`/integrations`)

The **اتصال‌ها و ارائه‌دهندگان هوش مصنوعی** page (`src/features/ai-providers/AiProvidersPage.tsx`) manages providers, models, capability badges, task routing preferences, fallbacks, connection testing, and usage/cost dashboards (with safe demo preview when FastAPI is offline).
