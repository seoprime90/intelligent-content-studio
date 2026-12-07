# CP04-PR4: Rank Math Synchronization — Technical Architecture & Design

- **Status:** Approved and Implemented (CP04-PR4)
- **Date:** 2026-12-06
- **Branch Context:** `feat/cp-04-rankmath-sync` (based on `main` `551c7f2`)
- **Authoritative References:**
  - [content-production-cp04.md](content-production-cp04.md)
  - [ADR-003: Rank Math Metadata Retrieval Strategy](../adr/ADR-003-rankmath-metadata.md)
  - [ADR-006: WordPress SSRF & Outbound Network Isolation Policy](../adr/ADR-006-wordpress-ssrf-network-isolation.md)
  - [ADR-007: Rank Math Metadata Write & Partial-Sync Strategy](../adr/ADR-007-rankmath-write-and-partial-sync.md) *(Accepted — Implemented in CP04-PR4)*
  - [ADR-008: Asynchronous Worker, Job Recovery & Idempotent Draft Creation](../adr/ADR-008-async-worker-and-idempotent-drafts.md)

---

## 1. Existing Architecture Findings

1. **Database Schema (`0009_cp04_wordpress_publisher.py` & `wp_models.py`):**
   - **No migration is required for CP04-PR4.** All five tables from `0009` already include the required columns and constraints:
     - `wordpress_site_capabilities`: `rankmath_detected`, `rankmath_advertised_mode` (`'rest_meta' | 'rankmath_api' | 'none'`), `rankmath_write_verified` (`bool`, default `False`).
     - `wordpress_post_mappings`: `seo_enrichment_id`, `seo_version`, `sync_status` (`pending | draft_created | partial_seo_failed | synced | requires_attention | failed`), `seo_sync_error`, `last_synced_at`, `requested_status = 'draft'` check constraint.
     - `wordpress_sync_jobs`: `job_type` (supports `retry_seo_sync`), `status` (supports `partial_failure`, `completed`), `wp_post_id`, `fencing_token`, `lease_expires_at`, `error_code`, `error_message`.
     - `wordpress_sync_events` & `wordpress_sync_dispatch`: append-only audit log and transactional outbox index.
2. **CP-03 SEO Payload (`seo_validation.py`):**
   - `ArticleSeoEnrichment.rank_math_payload_json` already produces `rank_math_title`, `rank_math_description`, `rank_math_focus_keyword` (comma-separated, primary first), `rank_math_canonical_url`, `rank_math_robots` (`["index"|"noindex", "follow"|"nofollow"]`), `rank_math_seo_score`, `slug`, and `schema_json_ld`.
   - `ArticleSeoEnrichment.schema_json` holds the canonical Schema.org `@graph`. Per `ADR-007` and `content-production-cp04.md`, ICPE **never** injects `<script type="application/ld+json">` into Gutenberg HTML.
3. **CP04-PR1 / PR2 / PR3 Foundation:**
   - `build_ssrf_safe_async_client` (`security/network.py`) enforces SSRF, DNS-pinning, TLS/SNI preservation, `follow_redirects=False`, `trust_env=False`, and fail-closed proxy rejection.
   - `WordPressSyncWorker` (`workers/wp_sync_worker.py`) already claims jobs under `FORCE RLS` + `FOR UPDATE SKIP LOCKED`, commits before HTTP calls, renews `120s` leases every `30s`, and fences all state transitions via `fencing_token`.

---

## 2. Component Architecture & Sequence

```
POST /projects/{id}/wordpress/drafts (or /drafts/update, or /seo-sync, or /jobs/{id}/retry)
   │
   ▼
WpPublishService ──► PostgreSQL (wordpress_sync_jobs + wordpress_sync_dispatch) ──► Redis wakeup (hint)
                                                                                         │
                                                                                         ▼
WordPressSyncWorker (open_tenant_session + FORCE RLS + SKIP LOCKED + fencing_token)
   │
   ├─► Phase 1 (create_draft / update_draft): WordPressDraftAdapter ──► Draft + read-back ──► mapping(draft_created)
   │                                          (skipped for job_type = retry_seo_sync)
   │
   └─► Phase 2 (Rank Math Sync): RankMathAdapter
          ├─► Write via rest_meta (POST /wp/v2/posts/{id} {"meta": ...}) OR rankmath/v1/updateMeta
          ├─► Mandatory Read-back: GET /wp/v2/posts/{id}?context=edit
          │
          ├─► All verified ──► mark_rankmath_write_verified(True) + mapping(synced) + job(completed)
          └─► Unsupported / mismatch / error ──► mapping(partial_seo_failed) + job(partial_failure)
```

---

## 3. Capability Detection & `rankmath_write_verified` Lifecycle

| Stage | Signal | `rankmath_detected` | `rankmath_advertised_mode` | `rankmath_write_verified` |
| --- | --- | --- | --- | --- |
| Read-only `discover` (no Rank Math) | No `rankmath/v1` & no `rank_math_*` meta | `False` | `"none"` | `False` |
| Read-only `discover` (`rankmath/v1` only) | `rankmath/v1` namespace/routes | `True` | `"rankmath_api"` | `False` |
| Read-only `discover` (REST meta exposed) | `OPTIONS /wp/v2/posts` or sample `meta` has `rank_math_*` | `True` | `"rest_meta"` | `False` |
| Authenticated write + `context=edit` read-back mismatch/fail | Write 4xx/5xx or read-back missing/mismatched | unchanged | unchanged | **`False`** |
| Authenticated write + `context=edit` read-back exact match | All submitted core `rank_math_*` fields confirmed | `True` | `"rest_meta"` or `"rankmath_api"` | **`True`** |

**Rule:** Read-only `discover` **never** sets `rankmath_write_verified = True`. Only `RankMathAdapter` completing an authenticated write followed by `GET /wp-json/wp/v2/posts/{wp_post_id}?context=edit` confirming all submitted core fields promotes `rankmath_write_verified = True` via `WordPressCapabilityRepository.mark_rankmath_write_verified(...)` inside a tenant-scoped session.

---

## 4. Metadata Contract (V1)

Source of truth: `ArticleSeoEnrichment` (`seo_title`, `meta_description`, `focus_keyword`, `secondary_keywords_json`, `canonical_url`, `robots_json`, `schema_json`).

| Rank Math Key | Source Field | V1 Type & Constraints | Serialization | Read-Back Verification Rule |
| --- | --- | --- | --- | --- |
| `rank_math_title` | `seo_title` | `str`, non-empty, `<= 400` chars | `.strip()` | Exact `.strip()` equality |
| `rank_math_description` | `meta_description` | `str`, `<= 1000` chars | `.strip()` | Exact `.strip()` equality |
| `rank_math_focus_keyword` | `focus_keyword`, `secondary_keywords_json` | `str`, comma-joined, primary first | `", ".join(dedup_nonempty)` | Normalized comma-separated list equality |
| `rank_math_canonical_url` | `canonical_url` | `str \| None`, valid `http(s)` URL | Included only if non-empty | Exact `.strip()` equality (if sent) |
| `rank_math_robots` | `robots_json` | `list[str]` (`index\|noindex`, `follow\|nofollow`) | `["index"\|"noindex", "follow"\|"nofollow"]` | Set equality on tokens (accepts WP `list[str]` or comma-joined `str`) |
| `rank_math_schema_*` / `schema_json_ld` | `schema_json` | **Excluded in V1** | Not transferred in V1 | `schema_json` remains canonical in ICPE; never inject `<script type="application/ld+json">` into Gutenberg HTML |

> **Note:** `rank_math_seo_score` is informational/computed by Rank Math and is **not** forced on write in V1.

---

## 5. Write Strategies & Fallback Policy

1. **Strategy 1 — `rest_meta` (Primary when `rankmath_advertised_mode == "rest_meta"`):**
   - **Preconditions:** Validated `wp_post_id` (standard `post`), `Application Password` auth, SSRF-guarded client.
   - **Request:** `POST /wp-json/wp/v2/posts/{wp_post_id}` with `json={"meta": <core_meta_dict>}` (**omits** `status`, `title`, `content`, `slug`).
   - **Expected Response:** HTTP `200`, JSON post object.
   - **Read-Back:** `GET /wp-json/wp/v2/posts/{wp_post_id}?context=edit`.
   - **Failure:** If WordPress explicitly reports REST `meta` registration incompatibility (`400 rest_invalid_param` on `meta`) **AND** Rank Math API capability is explicitly advertised or verified as available (`rankmath_api_available`), fall back to Strategy 2 (`rankmath_api`). Rank Math plugin detection alone (`rankmath_detected=True`), generic `400`, `401`/`403`, and `5xx`/timeouts **never** trigger fallback; fail closed to `partial_failure` (`partial_seo_failed`).
2. **Strategy 2 — `rankmath_api` (When `rankmath_advertised_mode == "rankmath_api"`, or authorized fallback):**
   - **Preconditions:** `rankmath_detected` is `True`.
   - **Request:** `POST /wp-json/rankmath/v1/updateMeta` with `json={"objectType": "post", "objectID": int(wp_post_id), "meta": <core_meta_dict>}`.
   - **Expected Response:** HTTP `200` (e.g., `{"success": true}` or slug/array response).
   - **Read-Back:** Mandatory `GET /wp-json/wp/v2/posts/{wp_post_id}?context=edit`. If `meta` is empty or does not expose the written `rank_math_*` keys, verification **fails closed** (`partial_failure` / `partial_seo_failed`, `rankmath_write_verified=False`) with remediation guidance to expose `rank_math_*` via `register_post_meta`.
3. **`none` Mode (`rankmath_advertised_mode == "none"`):**
   - Skip external Rank Math write; record `job.status = "partial_failure"` and `mapping.sync_status = "partial_seo_failed"` with remediation guidance.

---

## 6. Read-Back Verification & Failure Handling

- **Missing Metadata / Unsupported Meta:** Recorded as `partial_failure` (`error_code="rankmath_meta_unwritable"`) with actionable remediation message.
- **Partial Write / Value Mismatch:** If any submitted core field fails verification on `context=edit` read-back, record `partial_failure` (`error_code="rankmath_readback_mismatch"`), include field-level diff in `wordpress_sync_events`, and keep `rankmath_write_verified = False`.
- **Auth Failure (`401`/`403`):** Record `partial_failure` (`error_code="rankmath_auth_failed"`), preserve existing draft, redact any auth headers.
- **Timeout / 5xx / Network Error:** Record `partial_failure` (`error_code="rankmath_sync_error"`), preserve existing draft, allow safe `retry_seo_sync`.
- **Draft-Only & Content Preservation Invariant:** `RankMathAdapter` and `retry_seo_sync` **never** send `status`, `title`, or `content`, and **never** call `POST /wp-json/wp/v2/posts` (collection create).

---

## 7. State Transitions & Retry Semantics

- **`create_draft` / `update_draft`:**
  - Draft succeeds + Rank Math verified -> `job.status = "completed"`, `mapping.sync_status = "synced"`, `mapping.seo_sync_error = None`.
  - Draft succeeds + Rank Math fails/unsupported -> `job.status = "partial_failure"`, `mapping.sync_status = "partial_seo_failed"`, `mapping.seo_sync_error = <message>`.
- **`POST /wordpress/jobs/{job_id}/retry` on `partial_failure`:**
  - Converts `job_type = "retry_seo_sync"` (targeting existing `wp_post_id`), resets `status = "queued"`, updates `wordpress_sync_dispatch` in the same transaction, and wakes worker.
- **`POST /api/v1/projects/{project_id}/wordpress/seo-sync` (`EDITOR_ROLES`, `202 Accepted`):**
  - Requires existing `WordPressPostMapping` (`409` if missing).
  - Revalidates `ContentProject.approved_seo_enrichment_id` (`status == "approved"`, `ready_for_handoff == True`, `validation_passed == True`, matching `mapping.article_id`).
  - Enqueues `job_type = "retry_seo_sync"` bound to `(mapping.article_id, mapping.article_version, seo.id, seo.version, wp_post_id=mapping.wp_post_id)`.

---

## 8. CP04-PR4 Task Breakdown

| Task ID | Scope | Owner | Dependencies | Acceptance Criteria | Risk | Test Plan |
| --- | --- | --- | --- | --- | --- | --- |
| `CP04-PR4-T1` | `RankMathAdapter` (`backend/src/icpe/integrations/rankmath.py`) | Eng Lead | `CP04-PR1`, `CP04-PR3` | SSRF-guarded `rest_meta` & `rankmath/v1/updateMeta` writes, mandatory `context=edit` read-back, deterministic field comparison, `rank_math_*` payload builder | Medium | `respx` unit tests for `rest_meta`, `updateMeta` fallback, read-back mismatch, partial write, 401/403, timeout |
| `CP04-PR4-T2` | `WordPressCapabilityRepository.mark_rankmath_write_verified` | Eng Lead | `CP04-PR1` | Tenant-scoped update promoting `rankmath_write_verified=True` only on verified read-back | Low | PostgreSQL RLS test confirming tenant isolation & false when unverified |
| `CP04-PR4-T3` | Worker Phase 2 + `retry_seo_sync` (`wp_sync_worker.py`) | Eng Lead | `T1`, `T2` | `create_draft`/`update_draft` run Rank Math sync after draft verification; failures enter `partial_failure`/`partial_seo_failed`; `retry_seo_sync` skips draft creation & never mutates content; lock-free HTTP + `fencing_token` | High | Worker tests: draft+RM success -> `synced`, RM fail -> `partial_failure`, `retry_seo_sync` makes 0 `POST /posts` calls |
| `CP04-PR4-T4` | `WpPublishService` + `POST .../seo-sync` + `retry` (`retry_seo_sync`) | Eng Lead | `T3` | `POST /projects/{id}/wordpress/seo-sync` (`EDITOR_ROLES`, `202`), `POST /wordpress/jobs/{id}/retry` transitions `partial_failure` to `retry_seo_sync` | Medium | API integration tests for RBAC, tenant isolation (`404`), missing mapping (`409`), stale SEO (`409`), retry idempotency |
| `CP04-PR4-T5` | Update `ADR-007` status & PR verification | Eng Lead | `T1`–`T4` | `ADR-007` marked `Accepted (Implemented in CP04-PR4)`, full Ruff/Mypy/pytest + CI green | Low | Full backend suite + CI verification |

---

## 9. Final Approved Decisions (CP04-PR4)

1. **Five-Field V1 Metadata Scope:** V1 transfers only these five Rank Math core fields:
   - `rank_math_title`
   - `rank_math_description`
   - `rank_math_focus_keyword`
   - `rank_math_canonical_url`
   - `rank_math_robots`
2. **Schema Canonical Ownership:** `schema_json` remains canonical in ICPE. ICPE must never inject `<script type="application/ld+json">` into Gutenberg content and must not transfer `schema_json_ld` or `rank_math_schema_*` in V1.
3. **Mandatory Authenticated Read-Back Verification:** A successful HTTP `200` response from `rankmath/v1/updateMeta` (or `rest_meta`) is not sufficient proof of persistence. Authenticated `GET /wp-json/wp/v2/posts/{id}?context=edit` read-back verification is mandatory; missing or mismatched fields result in `job.status = "partial_failure"` and `mapping.sync_status = "partial_seo_failed"`, and `rankmath_write_verified` remains `False` unless read-back verification succeeds.
4. **Strict Fallback Authorization:** Fallback from `rest_meta` to `POST /wp-json/rankmath/v1/updateMeta` is allowed only when WordPress explicitly reports REST `meta` registration incompatibility (`400 rest_invalid_param` on `meta`) **and** Rank Math API availability is independently and explicitly advertised or verified (`rankmath_detected=True` alone is never sufficient). Because `wordpress_site_capabilities` (`0009`) stores a single `rankmath_advertised_mode` enum (`rest_meta | rankmath_api | none`), the Worker passes `rankmath_api_available = (rankmath_advertised_mode == "rankmath_api")`, keeping `rest_meta` sites fail-closed (`rankmath_api_available=False`) unless a future migration adds a dedicated API-availability column.
5. **`ADR-007` Accepted:** [ADR-007](../adr/ADR-007-rankmath-write-and-partial-sync.md) is promoted to `Accepted (Implemented in CP04-PR4)`.
