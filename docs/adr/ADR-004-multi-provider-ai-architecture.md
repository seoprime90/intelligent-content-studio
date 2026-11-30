# ADR-004: Capability-Based Multi-Provider AI & Decision Intelligence Architecture

- **Status:** Accepted
- **Date:** 2026-11-30
- **Context:** ICPE requires multiple AI capabilities (Persian article generation, structured extraction, search intent classification, keyword-to-page evaluation, scoring/ranking, web research, image generation, embeddings). Treating all AI APIs as interchangeable text-generation LLMs couples business logic to a single vendor and misuses specialized models such as **TypeSafe Jev** (a System One Decision Intelligence engine).
- **Decision:**
  1. **Capability-Based Routing:** Define explicit capability contracts (`text_generation`, `reasoning`, `structured_extraction`, `classification`, `decision_making`, `scoring_ranking`, `web_search`, `image_generation`, `image_editing`, `embeddings`, `seo_data`). Providers and models must declare supported capabilities and compatible input/output formats before routing.
  2. **Specialized Decision Provider (TypeSafe Jev):** Implement `JevDecisionAdapter` targeting `POST https://api.typesafe.ai/v1/systemone` supporting Jev's three primitives:
     - `Noul` (binary probability `[0, 1]`)
     - `Choice` (discrete option selection with probability distribution and confidence)
     - `Score` (ordered rubric evaluation with continuous/level score and confidence)
     Jev is strictly scoped to `classification`, `decision_making`, and `scoring_ranking` over text/JSON state. It is never assumed to generate prose articles, images, embeddings, or accept image inputs.
  3. **Task Profiles, Routing Preferences & Safe Fallbacks:** `TaskRouter` selects compatible providers/models using task profiles and routing preferences (`quality_first`, `cost_first`, `latency_first`, `balanced`). `FallbackManager` only falls back to providers declaring the **same required capability**.
  4. **Deterministic Guardrails & Human Escalation:** Deterministic SEO rules (primary keyword uniqueness, URL canonicalization, tenant/site isolation, security checks) remain in deterministic Python. AI/Jev outputs are validated against strict schemas and confidence thresholds; low-confidence or ambiguous results escalate to `suggested` / `pending` human review.
  5. **Encrypted Credentials & Cost Transparency:** Provider API keys are encrypted via `CredentialVault` (Fernet) in `ai_providers.encrypted_credentials`, never exposed to frontend JS or logs. Usage records track provider-reported tokens vs estimated costs explicitly without fabricating missing counts.
- **Consequences:** ICPE can combine Jev (decision intelligence), 9Router (multi-model gateway), and direct vendor APIs (OpenAI, Anthropic, Google AI, Search, Image, Embeddings) behind a single tenant-isolated registry and router while running locally with zero external API keys required.
