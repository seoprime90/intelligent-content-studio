# ICPE — Stage C: External Integration Readiness Plan

**Status:** Stage C **CLOSED** (`C1`, `C2`, `C2.2`, `C3` — `PASS`)  
**Verified Baseline / Staging Commit:** `db9a67b721fbff0b17b45701b455009ccb6e7d16`  
**Invariants:** `CP07_WORKFLOWS_ENABLED=false`, no workflow coordinator, WordPress draft-only (public publishing disabled), loopback-only staging HTTPS (`127.0.0.1:8443`).

---

## 1. Operation Boundary Classification (Mandatory Architecture Rule)

All Stage C operations are strictly separated into four distinct categories:

1. **WordPress Read-Only External Discovery**
   - Strictly `GET` requests via `WordPressRestAdapter` (`backend/src/icpe/integrations/wordpress.py`) to `/wp-json/wp/v2/users/me`, `/wp-json/wp/v2/posts`, `/wp-json/wp/v2/pages`, and `/wp-json/rankmath/v1/getHead`.
   - Zero remote state mutations on the WordPress instance.
2. **Internal ICPE Database Writes & Job/Event Creation**
   - Tenant-scoped PostgreSQL writes inside ICPE only: `ai_providers`, `ai_models`, `ai_request_logs`, `ai_usage_records`, `site_integrations`, `content_pages`, `sync_jobs`, `wp_sync_jobs`, `wp_sync_events`, `domain_events`.
   - Protected by tenant context (`get_tenant_db`) and PostgreSQL RLS.
3. **External WordPress Mutations**
   - Outbound `POST` requests from `worker-wp-media-sync` (`/wp-json/wp/v2/media`) and `worker-wp-sync` (`/wp-json/wp/v2/{posts|pages}`).
   - Subject to `SSRFNetworkBackend` IP validation, DNS pinning, TLS SNI verification (`verify_ssl=true`), and explicit PO gate authorization.
4. **Draft Creation vs. Draft Update Operations**
   - **Draft Creation (`create_draft`):** `WordPressDraftAdapter.create_draft()` sends `status="draft"` and optional `_icpe_idempotency_key` / `_icpe_article_version` correlation meta, followed by `context=edit` read-back verifying `remote_status == "draft"`.
   - **Draft Update (`update_draft`):** `WordPressDraftAdapter.update_draft()` omits `status` so ICPE cannot alter publication state, updates content and approved 5-field Rank Math metadata (`rankmath.py`), and verifies via `context=edit` read-back.

---

## 2. Authoritative Secret Management Approach

**Single Source of Truth:** `CredentialVault` (`backend/src/icpe/security/secrets.py`), backed by Fernet symmetric encryption using `ICPE_CREDENTIAL_ENCRYPTION_KEY` in `.env.staging` (`0600`).

- **No Credential Duplication:**
  - **C1 (9Router):** Store the 9Router API key **only** in PostgreSQL `ai_providers.encrypted_credentials` via `PATCH /api/v1/ai/providers/{provider_id}` (or `POST /api/v1/ai/providers`). Do **not** duplicate `NINE_ROUTER_API_KEY` into `.env.staging`, logs, or secondary configs.
  - **C2/C3 (WordPress):** Store the WordPress username and Application Password **only** in PostgreSQL `site_integrations.encrypted_credentials` via `PUT /api/v1/sites/{site_id}/integrations/wordpress`.
- **Bootstrap & Key Dependencies:**
  - `ICPE_CREDENTIAL_ENCRYPTION_KEY` must remain set and unchanged in `.env.staging` (`0600`) across `api`, `worker-wp-sync`, and `worker-wp-media-sync`.
  - On first AI access for a tenant, `ProviderRegistry` seeds a disabled `9router` provider row; an Owner/Admin enables and configures it via `PATCH /api/v1/ai/providers/{provider_id}`.
- **Rotation & Revocation:**
  - **9Router:** Rotate by calling `PATCH /api/v1/ai/providers/{provider_id}` with the new `api_key` and revoking the old key at 9Router; disable immediately via `is_enabled=false`.
  - **WordPress:** Rotate by generating a new Application Password in WordPress Admin, calling `PUT /api/v1/sites/{site_id}/integrations/wordpress`, and revoking the old Application Password in WordPress Admin.
- **Redaction:** Never print, log, or return plaintext secrets. `AIProviderRead` and `SiteIntegrationRead` mask credentials; `redact_sensitive_dict` and `AIRequestLogger` sanitize headers/payloads.

---

## 3. WordPress Test-Target Requirements (C2 / C3)

Before any WordPress connection is authorized:
- Dedicated **non-production** WordPress instance (explicit PO confirmation required that target is not production).
- **Public IP address** and **valid HTTPS certificate** (`verify_ssl=true`). Private/loopback IPs (`127.0.0.1`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`) remain strictly blocked.
- **Dedicated least-privilege WordPress user** (non-administrator) with a **dedicated Application Password**.
- `SSRFNetworkBackend` and DNS-pinning protections remain enabled without bypasses.

---

## 4. C1 — 9Router Integration Readiness & Bounded Test Plan

### Verified Code Contract
- **Adapter:** `NineRouterProviderAdapter` (`backend/src/icpe/ai/adapters/nine_router.py`) → `OpenAICompatibleAdapter` (`backend/src/icpe/ai/adapters/openai_compat.py`).
- **Authentication:** `Authorization: Bearer <api_key>` decrypted at runtime from `ai_providers.encrypted_credentials` via `CredentialVault`.
- **Endpoints:** `{base_url}/v1/models` (or `{base_url}/models` if `base_url` ends with `/v1`) for health/model discovery; `{base_url}/v1/chat/completions` for text/JSON generation; `{base_url}/v1/embeddings` for embeddings.
- **Resilience:** `TaskRouter` (`router.py`) enforces capability matching, bounded retries with exponential backoff (`0.05s` base), HTTP `429` rate-limit handling, and `ProviderHealthMonitor` (`health.py`) circuit breaker (`open_circuit` cooldown).
- **Cost & Usage:** `CostCalculator` (`cost.py`) records `measured` cost if provided by upstream, `estimated` cost when `AIModel.input_cost_per_1m` / `output_cost_per_1m` are configured, or `unknown` otherwise (never fabricating token counts or pricing).
- **Code Changes Required:** **None.** C1 can be executed using existing API endpoints and `CredentialVault` without modifying application code, DB schema, or `.env.staging`.

### Bounded C1 Test Cases
1. **TC-C1-01 (Configure & Connectivity):** Update tenant's `9router` provider via `PATCH /api/v1/ai/providers/{id}` (`base_url`, `api_key`, `is_enabled=true`, `config.default_model`), then call `POST /api/v1/ai/providers/{id}/test` → expect `ok=true, status="healthy"` (`GET /v1/models` returns `200`).
2. **TC-C1-02 (Model Test & Small Completion):** Register/select a non-production model (`POST /api/v1/ai/models` with optional pricing if testing `estimated` cost), then call `POST /api/v1/ai/models/{model_id}/test` → expect `ok=true, status="healthy"`, latency recorded.
3. **TC-C1-03 (Usage & Cost Tracking):** Verify `GET /api/v1/ai/usage` and `GET /api/v1/ai/logs` record real token usage/latency without fabricated pricing.
4. **TC-C1-04 (Error Handling & Secret Redaction):** Test invalid/disabled credential or unreachable model handling cleanly (`status="error"`), and scan `api` logs + `ai_request_logs` + `domain_events` to confirm zero plaintext API key exposure.

---

## 5. C2–C4 Summary & Execution Sequence

1. **C1-EXEC (Next, after PO Gate 1):** Execute bounded 9Router tests (`TC-C1-01`..`04`) in staging test tenant using `CredentialVault`.
2. **C2-EXEC (After PO Gate 2):** Configure isolated non-prod WordPress target, run read-only discovery (`POST /wordpress/test`, `POST /wordpress/discover`, `POST /sync`), and verify SSRF rejection on private/loopback URLs.
3. **C3-EXEC (After PO Gate 3):** Run `create_draft`, idempotent retry, `update_draft` + Rank Math 5-field read-back, and verify `confirm_draft_only=false` fails closed.
4. **C4-POST:** Verify cross-tenant isolation (`404`), container log secret-scan (`0` leaks), and credential rotation/revocation.

### Rollback
- **C1:** Disable `9router` provider (`PATCH /api/v1/ai/providers/{id}` with `is_enabled=false`) and revoke the test key at 9Router.
- **C2/C3:** Revoke the WordPress Application Password in WordPress Admin and reset `site_integrations.status="not_connected"`. No container rebuild, DB migration, or volume change required.

---

## 6. C1 Staging Execution & TaskRouter Validation Record (PASS)

Executed in staging on commit `18bc351bb0b768df2a3c146cff16db0d16ac9b0a` using dedicated test tenant `tenant-e2e-c1-20261210b` (zero `.env.staging`, code, schema, container, or WordPress changes):

- **Provider Connectivity & `CredentialVault`:** Configured provider `aip_7ed81f3b3d554cfa` (`vendor="9router"`, `base_url="https://router.bynara.id/v1"`). Key stored Fernet-encrypted at rest (`ai_providers.encrypted_credentials`, prefix `gAAAAABr`); masked in API responses (`has_credentials=true`). `POST /api/v1/ai/providers/aip_7ed81f3b3d554cfa/test` succeeded (`ok=true, status="healthy", latency_ms=726`).
- **Model Discovery & Direct Completion:** `/v1/models` returned `52` models including `glm-5.3-abliterated` (registered as `aim_cca052a1b4124d58`). Direct `adapter.generate_text` (`timeout_seconds=60.0`) succeeded in `6056ms` (`"OK"`, `input_tokens=60`, `output_tokens=3`, `cost_source="unknown"` with no model pricing configured).
- **25-Second Model-Test Timeout Observation:** `POST /api/v1/ai/models/aim_cca052a1b4124d58/test` timed out cleanly at `25085ms` (`ReadTimeout`) due to its fixed `25.0s` timeout.
- **Invalid-Key Error Handling:** Isolated provider `aip_abc66078af7e491d` returned `ok=false, status="error", message="9router returned HTTP 401"` (`260ms`) and was immediately disabled (`is_enabled=false`).
- **`TaskRouter` Completion & Persistence:** Bounded `TaskRouter.run_text` (`task_key="content_generation"`, `correlation_id="c546a5b353bb40fc"`) succeeded in `5336ms` (`"OK"`), persisting `AIUsageRecord` (`usg_fcc35e7ebd404dff`) and `AIRequestLog` (`rlog_474123ccab354a07`, `attempt_number=1`, `is_fallback=false`, `status="success"`).
- **Token Accounting & Estimated Cost:** Under temporary test pricing (`input_cost_per_1m=1.0`, `output_cost_per_1m=2.0`), recorded `input_tokens=39`, `output_tokens=126`, `measured_cost_usd=NULL`, `estimated_cost_usd=0.000291`, `cost_basis="estimated"`.
- **Configuration Restoration:** Verified `aim_cca052a1b4124d58` pricing restored to `input_cost_per_1m=NULL`, `output_cost_per_1m=NULL` and primary routing rule restored to original `provider_id`/`model_id`.
- **Tenant Attribution & Secret Redaction:** `AIUsageRecord` and `AIRequestLog` scoped to `tenant_id="tenant-e2e-c1-20261210b"`; `api_log_secret_leaks=0`, `domain_events_secret_leaks=0`, `ai_request_logs_secret_leaks=0`.
- **Invariants Confirmed:** `CP07_WORKFLOWS_ENABLED=false`, no workflow coordinator running; C3 remains unauthorized.

---

## 7. C2 Staging Execution & Capability Discovery Record (PASS)

Executed in staging on commit `18bc351bb0b768df2a3c146cff16db0d16ac9b0a` using dedicated test tenants `tenant-e2e-c2-20261211091358-b587` (Tenant A) and `tenant-e2e-b-c2-20261211091358-b587` (Tenant B):

- **CredentialVault & WordPress Auth:** Created site `site_c3ae644758664332` (`tele-tools.com`) and encrypted integration `int_e220437ebc914c8b` (`provider="wordpress"`, `status="connected"`, `has_credentials=true` via `CredentialVault`). `POST /api/v1/sites/site_c3ae644758664332/wordpress/test` passed (`ok=true`).
- **Read-Only Capability & Rank Math Discovery:** `POST /wordpress/discover` + `GET /wordpress/capabilities` persisted `wpc_2ce1999d413b4097`:
  - `rest_api_available=true`, `media_upload_supported=true`, `post_types_count=13`
  - `rankmath_detected=true`, `rankmath_advertised_mode="rest_meta"`
  - `gutenberg_supported=false`, `icpe_correlation_meta_advertised=false`, `wp_version=null` (unavailable)
- **Discovered Capability Limitations & C3 Implications:**
  - **`gutenberg_supported=false`:** Target `/wp/v2/types` does not advertise Gutenberg `supports.editor`; C3 preflight/draft generation must account for classic/HTML fallback or target configuration before C3.
  - **`icpe_correlation_meta_advertised=false`:** Target does not advertise `_icpe_idempotency_key` / `_icpe_article_version` in `OPTIONS /wp/v2/posts` schema; C3 cannot rely on remote correlation-meta deduplication on ambiguous first-write timeouts unless the correlation schema is registered on the test site.
  - **`wp_version=null`:** WordPress version disclosure is disabled/unavailable on the target (non-blocking for REST v2).
- **SSRF Negative Tests:** Tested `http://127.0.0.1:8080` (`site_e931ee929fdb4885`), `http://169.254.169.254` (`site_a1e4a7803a874acd`), and `https://172.28.0.10:8443` (`site_f060d52fa329441b`); all blocked before connection (`put_status="error"`, `test_error_code="ssrf_blocked"`, `discover_http=400`).
- **Cross-Tenant Isolation:** Tenant B (`usr_98358c89770e4981`) received HTTP `404` for both `GET /sites/site_c3ae644758664332` and `GET /sites/site_c3ae644758664332/wordpress/capabilities`.
- **Log Secret-Redaction Scan:** Streamed `docker logs --since 2026-12-11T09:13:58Z` across all 7 staging containers (`api`, `proxy`, `frontend`, `worker-wp-sync`, `worker-wp-media-sync`, `worker-media-process`, `worker-media-retention`) with `pass_matches=0`.
- **Scope & Invariants Confirmed:** `wordpress_sync_jobs_count=0`, `sync_jobs_count=0`, `CP07_WORKFLOWS_ENABLED=false`, zero WordPress content mutations, zero code/schema/deploy changes; C3 remains unauthorized.

---

## 8. C2.1 Read-Only Capability Re-Discovery Record (`2026-12-11T10:01Z`)

Re-ran `POST /api/v1/sites/site_c3ae644758664332/wordpress/discover` and `GET /api/v1/sites/site_c3ae644758664332/wordpress/capabilities` (`wpc_2ce1999d413b4097`, `updated_at=2026-12-11T10:01:38.193300Z`) after Gutenberg plugin installation on `tele-tools.com`:

- **Persisted Capability Comparison (C2 → C2.1):** No persisted field changed (`rest_api_available=true`, `media_upload_supported=true`, `rankmath_detected=true`, `rankmath_advertised_mode="rest_meta"`, `gutenberg_supported=false`, `icpe_correlation_meta_advertised=false`, `wp_version=null`, `post_types_count=13`: `post`, `page`, `attachment`, `nav_menu_item`, `wp_block`, `wp_template`, `wp_template_part`, `wp_global_styles`, `wp_navigation`, `wp_font_family`, `wp_font_face`, `blocks`, `product`).
- **Root-Cause Verification on `/wp-json/wp/v2/types`:**
  - `GET /wp-json/wp/v2/types` (default `context=view`, currently called by `WordPressRestAdapter.discover_capabilities()`) omits the `supports` key (`types_view_post_supports=null`), causing `gutenberg_supported=false`.
  - Authenticated `GET /wp-json/wp/v2/types?context=edit` returns `supports.editor=[{"notes": true}]` for both `post` and `page`, confirming Gutenberg/editor support is active on the WordPress target.
- **Correlation Meta:** `_icpe_idempotency_key` and `_icpe_article_version` remain unadvertised (`icpe_correlation_meta_advertised=false`).
- **Invariants Confirmed:** `wordpress_sync_jobs_count=0`, `sync_jobs_count=0`, `CP07_WORKFLOWS_ENABLED=false`, zero WordPress mutations, zero credential/code/schema/deploy changes; C3 remains unauthorized.

---

## 9. C2.2 & C3 WordPress Draft-Only E2E + Remediation Record (`PASS`)

Executed on `https://tele-tools.com/` (`site_c3ae644758664332`, `int_e220437ebc914c8b`) in Tenant A (`tenant-e2e-c2-20261211091358-b587`) and Tenant B (`tenant-e2e-b-c2-20261211091358-b587`) across PR #71, PR #72, and PR #73:

- **C2.2 Gutenberg Capability Detection (PR #71, `5dd455ea5a388e812e3c4487670a9faa0716651d`):**
  - `WordPressRestAdapter.discover_capabilities()` now uses authenticated `GET /wp-json/wp/v2/types?context=edit` for per-post-type editor capability detection.
  - Staging re-discovery confirmed `gutenberg_supported=true`, `post_editor_supported=true`, `page_editor_supported=true`, `attachment_editor_supported=false`, `rankmath_detected=true`, `rankmath_advertised_mode="rest_meta"`, `icpe_correlation_meta_advertised=false`.
- **Worker `CredentialVault` Fix (PR #72, `9b85dd2ab2314237920b220c78e37af7d29bc06d`):**
  - Initial C3 draft execution uncovered `InvalidToken` in `wp-sync` because `WordPressSyncWorker` and `WordPressMediaSyncWorker` instantiated `CredentialVault()` without `ICPE_CREDENTIAL_ENCRYPTION_KEY`.
  - Fixed via `build_credential_vault(...)` wired from `get_settings()`; `wp-sync` decrypted integration credentials and authenticated to `tele-tools.com`.
- **C3 Initial Findings & Remediation (PR #73, `db9a67b721fbff0b17b45701b455009ccb6e7d16`):**
  - Initial C3 run created draft `3255` (`proj_c3_ebcdc308`, `wpj_fe560fed90b941f6`), verified `confirm_draft_only=false` rejection and `409 Conflict` duplicate-draft guard, and identified two defects:
    1. `WordPressSyncWorker._execute_rankmath_sync()` did not persist `modified_gmt` back to `WordPressPostMapping.remote_modified_gmt` after `rankmath_sync`, causing subsequent `update_draft` (`wpj_7a4485b2080a45fa`) to false-positive with `remote_modified_drift`.
    2. `tele-tools.com` exposes `rank_math_title` and `rank_math_description` in `OPTIONS /wp/v2/posts` (`schema.properties.meta.properties`) and `context=edit` read-back, but not `rank_math_focus_keyword` or `rank_math_robots`.
  - **PR #73 Fixes:** `RankMathSyncResult.remote_modified_gmt` is now persisted on both completion and `partial_failure` (preserving genuine external drift detection), and `RankMathAdapter` uses `OPTIONS /wp/v2/posts` to verify REST-exposed fields while explicitly tracking unexposed fields in `unverified_fields` (`verified=false`).
- **Post-Remediation Staging Verification (`db9a67b721fbff0b17b45701b455009ccb6e7d16`):**
  - **Preflight & Draft Create (`proj_c3r_7750051f`, `wpj_4d053bb36b864ab9`):** `preflight` `ok=true`; `create_draft` `status="completed"`, `wp_post_id="3257"`, `verified=false`, `verified_fields=["rank_math_title", "rank_math_description"]`, `unverified_fields=["rank_math_focus_keyword", "rank_math_robots"]`.
  - **Duplicate Guard:** Repeat `POST /drafts` returned `409 Conflict`.
  - **Draft Update & Remote Read-Back (`wpj_b00d270471804e91`):** `update_draft` `status="completed"` (no false `remote_modified_drift`), `mapping.sync_status="synced"`, `mapping.remote_modified_gmt="2026-12-11T14:08:30"`. Remote `context=edit` read-back confirmed `remote_status="draft"`, `remote_modified_gmt="2026-12-11T14:08:30"`, updated title/Gutenberg content, and updated `rank_math_title` / `rank_math_description`.
  - **Cross-Tenant Isolation:** Tenant B (`usr_98358c89770e4981`) received HTTP `404` on `/preflight`, `/drafts`, `/mapping`, and `/wordpress/jobs/wpj_4d053bb36b864ab9`.
  - **Secret-Redaction Log Scan:** Streaming scan since `2026-12-11T14:04:42Z` across all 7 staging containers returned `pass_matches=0` (`STATUS=CLEAN`).
  - **Invariants Confirmed:** Zero published posts (`remote_status="draft"` only), `CP07_WORKFLOWS_ENABLED=false`.

---

## 10. Formal Stage C Closure Decision

- **Decision:** **Stage C (External Integration Readiness) is formally CLOSED as `PASS`.**
- **Verified Scope:** C1 (9Router + `TaskRouter` usage/cost), C2 (WordPress discovery + SSRF + Tenant isolation), C2.2 (Gutenberg `context=edit` discovery), and C3 (WordPress draft-only create, idempotency/duplicate guard, update, Rank Math capability-driven verification, and drift protection) are all verified on staging commit `db9a67b721fbff0b17b45701b455009ccb6e7d16`.
- **Accepted Remaining Limitations:**
  - `rank_math_focus_keyword` and `rank_math_robots` remain `unverified` on `tele-tools.com` until the target WordPress site registers them with `show_in_rest=true` (or exposes `/rankmath/v1/updateMeta`).
  - `icpe_correlation_meta_advertised=false` on `tele-tools.com` unless custom ICPE correlation meta keys are registered on the WordPress site.
  - `CP07_WORKFLOWS_ENABLED` remains `false` and public WordPress publishing remains disabled.
