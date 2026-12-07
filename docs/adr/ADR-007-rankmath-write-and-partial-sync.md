# ADR-007: Rank Math Metadata Write & Partial-Sync Strategy

- **Status:** Accepted (Implemented in CP04-PR4)
- **Date:** 2026-12-06

## Context
As documented in [ADR-003](ADR-003-rankmath-metadata.md), standard WordPress REST API endpoints (`/wp-json/wp/v2/posts`) do not expose or accept writes to protected `rank_math_*` post meta keys unless explicitly registered for REST (`show_in_rest => true` with an `auth_callback`) or handled via Rank Math's REST API. Furthermore, a WordPress draft may be created successfully while Rank Math metadata transfer fails or is unsupported on the target site.

## Decision
1. **No Mandatory Custom Plugin:** CP-04 must not require a custom ICPE WordPress plugin to create Gutenberg drafts.
2. **Advertised vs. Verified Capability Detection:** Read-only `discover` only records `rankmath_advertised_mode` (`"rest_meta" | "rankmath_api" | "none"`) and leaves `rankmath_write_verified = False`. Read-only discovery must never claim write permissions are proven; only a successful authenticated write + read-back verification (`GET /wp-json/wp/v2/posts/{id}?context=edit`) sets `rankmath_write_verified = True`.
3. **Separate Draft & SEO Sync Phases + Schema Ownership (V1):**
   - Phase 1 creates the WordPress draft (`requested_status="draft"`) and records `wp_post_id` in `wordpress_post_mappings`.
   - **No Duplicate Schema Output:** Rank Math is the primary JSON-LD `@graph` emitter on WordPress. ICPE must never inject `<script type="application/ld+json">` into Gutenberg post content (`serialized_html`).
   - Phase 2 transfers the five approved V1 Rank Math core fields (`rank_math_title`, `rank_math_description`, `rank_math_focus_keyword`, `rank_math_canonical_url`, `rank_math_robots`) without transferring `schema_json_ld` or `rank_math_schema_*` in V1 (preserving CP-03 `schema_json` as ICPE's canonical reference), and performs **read-back verification** (`GET /wp-json/wp/v2/posts/{id}?context=edit`). Fallback from `rest_meta` to `POST /wp-json/rankmath/v1/updateMeta` is permitted **only** when BOTH conditions are satisfied: (1) WordPress explicitly returns `400 rest_invalid_param` identifying `meta` as the incompatible parameter, AND (2) Rank Math API availability is independently and explicitly advertised or verified. Rank Math plugin detection alone (`rankmath_detected=True`) is never sufficient authorization for fallback, and generic `400`, `401`/`403`, and `5xx`/timeout responses never trigger fallback. Because `wordpress_site_capabilities` currently stores a single `rankmath_advertised_mode` enum (`rest_meta | rankmath_api | none`), sites configured as `rest_meta` fail closed (`rankmath_api_available=False`) unless a dedicated API-availability capability is persisted.
4. **Explicit Partial-Sync State:** If draft creation succeeds but Rank Math write or read-back verification fails (or `rankmath_advertised_mode == "none"`), ICPE records `job.status = "partial_failure"` and `mapping.sync_status = "partial_seo_failed"` with actionable remediation instructions (e.g., adding the optional `register_post_meta` snippet).
5. **Idempotent SEO-Only Retry:** Retrying a `partial_failure` job executes `job_type = "retry_seo_sync"` against the existing `wp_post_id` without creating a duplicate draft.

## Alternatives Considered
- **Require a custom ICPE WordPress plugin:** Rejected for V1 because it creates an adoption barrier; can be offered later as an optional companion plugin.
- **Treat Rank Math failure as full draft failure:** Rejected because it would hide an already-created WordPress draft or risk duplicate draft creation on retry.

## Consequences
- Every WordPress site works immediately for Gutenberg draft creation.
- Partial SEO failures are transparent, auditable, and safely retryable without duplicating posts.

## Security & Testing Requirements
- Read-back verification must use authenticated `context=edit` over HTTPS with SSRF-guarded transport.
- Tests (`respx`) must cover read-only discovery leaving `rankmath_write_verified=False`, `rest_meta` write + read-back setting `rankmath_write_verified=True`, `rankmath_api` fallback, no `<script type="application/ld+json">` in serialized Gutenberg HTML, read-back mismatch -> `partial_seo_failed`, and `retry_seo_sync` verifying zero duplicate `POST /posts` calls.
