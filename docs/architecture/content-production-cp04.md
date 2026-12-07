# CP-04: WordPress Integration & Draft Publisher — Technical Architecture Blueprint v1.1

- **Status:** In Progress — CP04-PR1 through CP04-PR4 Merged; CP04-PR5 Pending (CP-04 is not complete until CP04-PR5 is merged)
- **Date:** 2026-12-06
- **Prerequisites:** CP-02 (`dbd298d`), CP-03 (`fe0da7b`, `d3c8682`, `31bf6aa`)
- **PR Status Summary:**
  - `CP04-PR1`: **Merged** (PR #31, `8042131fd5147e9a852976856e19e754b04a354e`)
  - `CP04-PR2`: **Merged** (PR #32, `a0bffb49bdba789b273e45c633b079e8fd492699`)
  - `CP04-PR3`: **Merged** (PR #33, `551c7f26b5113567c11fc79ab73714aa7c3f4a02`)
  - `CP04-PR4`: **Merged** (PR #34, `6667acc82f84feada01f1647881dcbef1b3b92ce`)
  - `CP04-PR5`: **Pending** (`feat/cp-04-frontend-and-e2e`)

---

## 1. Architecture & Module Boundaries (Modular Monolith + Independent Worker)

CP-04 runs inside the existing FastAPI + PostgreSQL + Redis Modular Monolith with an independent async worker process:

- `backend/src/icpe/security/network.py` — Outbound SSRF, DNS-pinning, IP-blocklist, TLS/SNI, redirect, and proxy-bypass guards.
- `backend/src/icpe/integrations/wordpress.py` (or `wordpress_draft_adapter.py`) — Read-only discovery (`WordPressRestAdapter`) + draft-only write adapter (`WordPressDraftAdapter`).
- `backend/src/icpe/integrations/rankmath.py` — Dedicated `RankMathAdapter` (V1 5-field metadata write, strict fallback gating, mandatory `context=edit` read-back verification).
- `backend/src/icpe/services/gutenberg.py` — Extended deterministic Gutenberg block serializer & sanitizer (`heading`, `paragraph`, `list`, `quote`, `code`, `separator`, `image`, `table`, `faq`, safe fallback).
- `backend/src/icpe/services/wp_preflight_service.py` — Deterministic preflight validation.
- `backend/src/icpe/services/wp_publish_service.py` — Human-approval gate, idempotency key creation, job enqueueing, retry, and manual recovery.
- `backend/src/icpe/workers/wp_sync_worker.py` — Independent worker process claiming jobs from PostgreSQL via `SELECT ... FOR UPDATE SKIP LOCKED` with Redis wakeup notifications.

**Boundary Rule:** `api/v1/wordpress.py` → `services/*` → `repositories/*` & `integrations/*`. `SiteIntegration` + `CredentialVault` remain the single source of truth for WordPress/Rank Math credentials and base connection config (no duplicate `wordpress_connections` table).

---

## 2. Database & ERD Plan (`0009_cp04_wordpress_publisher`)

The 4 tenant-scoped domain tables (`wordpress_site_capabilities`, `wordpress_post_mappings`, `wordpress_sync_jobs`, `wordpress_sync_events`) inherit `TenantScopedMixin` and `TimestampMixin`, enforce composite foreign keys, and enable `ENABLE` + `FORCE ROW LEVEL SECURITY` (`FOR ALL`). A 5th table, `wordpress_sync_dispatch`, serves as a global non-sensitive dispatch index.

### 2.1 `wordpress_site_capabilities` (1:1 per `site_id`)
- `id` (`wpc_...`), `tenant_id`, `site_id` (composite FK `sites (id, tenant_id)`), `wp_version`, `rest_api_available` (`bool`), `gutenberg_supported` (`bool`), `post_types_json`, `categories_json`, `tags_json`, `media_upload_supported` (`bool`), `rankmath_detected` (`bool`), `rankmath_advertised_mode` (`"rest_meta" | "rankmath_api" | "none"`), `rankmath_write_verified` (`bool`, default `False`), `icpe_correlation_meta_advertised` (`bool`, default `False`), `icpe_correlation_meta_verified` (`bool`, default `False`), `discovered_at`.
- `UniqueConstraint("site_id", "tenant_id")`.

### 2.2 `wordpress_post_mappings`
- `id` (`wpm_...`), `tenant_id`, `site_id`, `project_id`, `article_id`, `article_version` (`int`), `seo_enrichment_id`, `seo_version` (`int`), `remote_modified_gmt` (`String(64)`, nullable — last observed WordPress `modified_gmt` for external-edit drift detection).
- `wp_post_id` (`String(64)`), `wp_post_type` (`default="post"`).
- **Strict Draft-Only Invariant:**
  - `requested_status` (`String(32)`, `default="draft"`, `CheckConstraint("requested_status = 'draft'")`) — ICPE never requests `'publish'`.
  - `remote_status` (`String(32)`, nullable initially) — Actual status observed from WordPress (`draft`, `pending`, `private`, `publish`, `trash`, etc.). If WordPress users publish externally, ICPE records `remote_status` accurately and flags drift without ever granting ICPE publish capability.
- `wp_edit_url`, `wp_preview_url`.
- `sync_status` (`pending | draft_created | partial_seo_failed | synced | requires_attention | failed`), `seo_sync_error` (`Text`, nullable), `last_synced_at`.
- Composite FKs to `sites (id, tenant_id)`, `content_projects (id, tenant_id, site_id)`, `articles (id, project_id, tenant_id)`, `article_seo_enrichments (id, article_id, project_id, tenant_id)`.
- `UniqueConstraint("site_id", "wp_post_id")` and `UniqueConstraint("project_id", "site_id")`.

### 2.3 `wordpress_sync_jobs` (PostgreSQL Source of Truth)
- `id` (`wpj_...`), `tenant_id`, `site_id`, `project_id`, `article_id`, `article_version`, `seo_enrichment_id`, `seo_version`.
- `idempotency_key` (`String(128)`, deterministic SHA-256 of `(tenant_id, site_id, project_id, article_id, article_version, seo_enrichment_id, seo_version)`).
- `job_type` (`create_draft | update_draft | retry_seo_sync | resolve_mapping`), `requested_status` (`default="draft"`, `CheckConstraint("requested_status = 'draft'")`).
- `status` (`queued | running | preflight_failed | draft_created | partial_failure | completed | requires_attention | failed | cancelled`).
- Worker leasing & recovery: `worker_id`, `fencing_token` (`BigInteger`, default `0`, incremented atomically on every claim/reclaim), `lease_expires_at`, `attempt_count`, `max_attempts` (`default=4`), `next_retry_at`, `approved_by`, `approved_at`, `wp_post_id`, `error_code`, `error_message`, `started_at`, `completed_at`.
- `UniqueConstraint("id", "tenant_id", name="uq_wp_sync_jobs_id_tenant")`, `UniqueConstraint("tenant_id", "idempotency_key")`, partial unique index `uq_wp_sync_one_active_per_project` on `("project_id")` where `status IN ('queued', 'running')`.

### 2.4 `wordpress_sync_events` (Append-Only Audit Log)
- `id` (`wpe_...`), `tenant_id`, `job_id` (composite FK `wordpress_sync_jobs (id, tenant_id)`), `step`, `status`, `details_json`, `created_at`.
- `icpe_app_runtime` grants: `SELECT, INSERT` only (no `UPDATE` or `DELETE`).

### 2.5 `wordpress_sync_dispatch` (Global Control-Plane Dispatch Index)
- **Verified Fact (`0004_internal_auth.py`):** `tenants` enforces RLS (`tenants_app_runtime_select`), so `icpe_app_runtime` cannot enumerate all active tenants without `app.current_tenant_id` set.
- **Composite FK & Schema:** Contains **only** `job_id` (PK), `tenant_id`, `status` (`queued | running | done`), `available_at`, and `lease_expires_at` — **zero** titles, URLs, payloads, credentials, or domain data — with composite FK `(job_id, tenant_id) -> wordpress_sync_jobs (id, tenant_id)` (`ON DELETE CASCADE`) so dispatch rows can never reference another tenant's job.
- **Explicit Control-Plane Exception to Tenant RLS & Minimized Grants:** `wordpress_sync_dispatch` is intentionally **not** RLS-filtered on `SELECT` because the worker must discover due `(job_id, tenant_id)` pairs across tenants before setting `SET LOCAL app.current_tenant_id = :tenant_id` to claim `wordpress_sync_jobs` under `FORCE RLS`. `icpe_app_runtime` (`NOBYPASSRLS`) receives the minimum required privileges (`SELECT, INSERT, UPDATE, DELETE` for transactional enqueue, claim/heartbeat, and stale cleanup); `icpe_mcp_readonly` receives **no** grants on `wordpress_sync_dispatch`.
- **Transactional Outbox Consistency:** Every job creation, claim, heartbeat, retry schedule, and terminal state transition updates `wordpress_sync_jobs` and `wordpress_sync_dispatch` **inside the same PostgreSQL transaction**.
- **Stale / Missing Dispatch Recovery:** A periodic reconciliation sweep (`60s`) deletes stale `wordpress_sync_dispatch` rows whose job is terminal or missing under tenant-scoped `FORCE RLS`, while `POST .../retry` and `/resolve` atomically upsert `wordpress_sync_dispatch` inside the same transaction.

**Downgrade (`0009` → `0008`):** Revokes all grants (including `icpe_app_runtime` on `wordpress_sync_dispatch`), drops RLS policies (`NO FORCE` + `DISABLE`), and drops `wordpress_sync_dispatch`, `wordpress_sync_events`, `wordpress_sync_jobs`, `wordpress_post_mappings`, and `wordpress_site_capabilities`.

---

## 3. Security & SSRF Design (Correction A)

1. **Recommended Approach (V1): Validated-IP Connection with DNS Pinning & TLS/SNI Preservation** (see **ADR-006**), with optional Controlled Egress Proxy (`HTTPS_PROXY` allowlisted) for high-security deployments.
2. **Enforcement Rules:**
   - Require `https://` when `ICPE_ENV=production` (HTTP permitted only in non-prod dev).
   - Resolve target hostname via `socket.getaddrinfo` prior to connecting, unwrap any IPv4-mapped IPv6 address (`ip.ipv4_mapped`), and reject if any resolved IP is private (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), IPv6 Unique Local (`fc00::/7`), loopback (`127.0.0.0/8`, `::1`), link-local/metadata (`169.254.0.0/16`, `fe80::/10`), multicast, unspecified, or reserved.
   - Separate TCP connection pinning from TLS initialization (verified compatible with `httpx==0.29.0` / `httpcore==1.0.9`): override `httpcore.AsyncNetworkBackend.connect_tcp(host, port, ...)` to open the TCP socket strictly to the **validated pinned IP**, while `httpcore` subsequently calls `stream.start_tls(ssl_context=..., server_hostname=original_host)` (preserving TLS SNI) and sends `Host: original_host`. Require an integration test proving the actual connected destination IP (via local TCP/TLS listener or `connect_tcp` socket inspection), not merely mocked DNS resolution.
   - Disable `trust_env=False` (ignore ambient `HTTP_PROXY`/`HTTPS_PROXY` unless explicitly configured via `settings.wp_egress_proxy_url`) and set `follow_redirects=False` (reject 3xx redirects at connection layer).
   - Redact `Authorization`, `app_password`, and cookies from all logs and `wordpress_sync_events`.

---

## 4. WordPress Media Handling Decision (Correction E)

- **CP-04 V1 Decision:** **Exclude automated binary media upload from CP-04 V1** (`media_upload_supported` is still discovered read-only during `discover`).
- **V1 Behavior for `core/image` blocks:**
  - Validate image `src` URL (`http`/`https` + SSRF-safe public domain or already-hosted on the target WordPress `site.domain`), HTML-escape `alt` and `caption`, and serialize as a standard Gutenberg `<!-- wp:image -->` block referencing the external/existing URL.
  - If an article contains an unverified local/data-URI image (`data:...` or relative path), preflight flags a **blocking error** (`invalid_image_src`) rather than silently dropping the image.
  - Binary upload to `/wp-json/wp/v2/media` with `sha256` deduplication (`wordpress_media_mappings`) is deferred cleanly to **CP-05 (Media Library)** without blocking CP-04.

---

## 5. Asynchronous Workflow, Idempotency & Rank Math Partial Sync (Corrections B, C, D, F)

### 5.1 State Machine & Tenant-Safe Worker Execution
`Article approved` + `SEO approved` → `Preflight` → `Human Approval (POST .../drafts)` → `Job queued (PostgreSQL)` + `Redis wakeup` → `Worker claims via tenant-scoped RLS + FOR UPDATE SKIP LOCKED + fencing_token` → `Commit claim (release row lock before HTTP)` → `Revalidate approved versions` → `Gutenberg Serialize` → `Idempotency Check` → `WP Draft Create (requested_status='draft')` → `Rank Math Meta/Schema Sync & Read-back Verify` → `Remote Post Verify` → `completed (synced)` or `partial_failure (partial_seo_failed)` or `requires_attention`.

- **Tenant-Safe Claiming Without Bypassing RLS (Verified `tenants` RLS Constraint):** `wordpress_sync_jobs` retains `FORCE ROW LEVEL SECURITY`, and `tenants` also enforces `tenants_app_runtime_select` (`0004_internal_auth.py`), preventing global `tenants` enumeration by `icpe_app_runtime`. Therefore:
  - Redis wakeup `(job_id, tenant_id)` is treated strictly as an untrusted hint, never an authorization assertion: the worker sets `SET LOCAL app.current_tenant_id = :tenant_id` and validates ownership on `tenants` + `wordpress_sync_jobs` (`WHERE id = :job_id AND tenant_id = :tenant_id AND status = 'queued' FOR UPDATE SKIP LOCKED`) under `icpe_app_runtime` (`NOBYPASSRLS`).
  - Periodic PostgreSQL polling fallback (`15s`) queries `wordpress_sync_dispatch` (which holds zero sensitive payloads, only `(job_id, tenant_id, status, available_at, lease_expires_at)`) to discover due `tenant_id`s, then executes per-tenant `SET LOCAL app.current_tenant_id` claim/sweep transactions on `wordpress_sync_jobs` under `FORCE RLS` (no `SECURITY DEFINER` required).
- **No Row Locks During HTTP + Fencing:** The claim transaction commits immediately (releasing all DB locks before any external WordPress HTTP request), increments `fencing_token`, and sets `lease_expires_at = now() + 120s`. A heartbeat renews `lease_expires_at` every `30s` (`WHERE id = :id AND worker_id = :wid AND fencing_token = :tok`). All subsequent state writes enforce `WHERE id = :id AND fencing_token = :tok` so stale workers cannot overwrite reclaimed jobs. Note: database `fencing_token`s fence PostgreSQL state transitions, not external WordPress HTTP requests.

### 5.2 Idempotency, Draft Protection & Update Concurrency
- **No User-Visible Tokens:** Never place internal correlation tokens in user-visible `excerpt` or article content.
- **First-Write Idempotency Limitation:** `icpe_correlation_meta_verified` cannot be `True` until after a successful authenticated draft write + `context=edit` read-back confirms `_icpe_idempotency_key` persisted. Consequently, an ambiguous first `POST /wp/v2/posts` on a site **always** enters `requires_attention` with zero blind retries.
- **One Draft Per `(project_id, site_id)` & Explicit Update Endpoints:** `wordpress_post_mappings` enforces `UniqueConstraint("project_id", "site_id")`.
  - Initial creation (`POST .../drafts`) requires no existing mapping (returns `409 Conflict` if a draft already exists).
  - SEO-only updates (`POST .../seo-sync`) enqueue `retry_seo_sync` against `wp_post_id` without modifying post body.
  - Approved newer `article_version` updates (`POST .../drafts/update`, requiring `expected_wp_post_id`, `confirm_draft_only: true`, and explicit approval of the new `article_version`) enqueue `update_draft` bound to `(article_id, article_version, seo_enrichment_id, seo_version)`.
- **Protecting Existing WordPress Drafts & External Update Concurrency:**
  - **Never Send `status` on `update_draft`:** `POST /wp-json/wp/v2/posts/{wp_post_id}` for `update_draft` sends title, content, slug, and meta **without** a `status` field, ensuring ICPE never attempts to force or demote a published post back to `draft`.
  - **Pre-Update Check:** Before every `update_draft`, fetch `GET /wp-json/wp/v2/posts/{wp_post_id}?context=edit` and proceed **only** if `remote_status == "draft"`, `remote_modified_gmt` matches `mapping.remote_modified_gmt`, and remote `_icpe_article_version` (if verified) is `< target article_version`. If `publish`, `trash`, missing (`404`), or externally modified, **stop immediately** and transition to `requires_attention`.
  - **Post-Update Read-Back Verification:** After `update_draft` returns, execute `GET /wp-json/wp/v2/posts/{wp_post_id}?context=edit` to verify the expected article version/content and confirm `remote_status` remains `"draft"`.
  - **Ambiguous Outcome & GET-to-POST Race Condition:** Standard WordPress REST does **not** provide atomic conditional writes (`ETag`/`If-Match`). V1's pre-check + post-check reduces risk but **cannot** guarantee atomic protection against concurrent external edits occurring between `GET` and `POST`. If `update_draft` times out, returns an ambiguous outcome, or fails post-update read-back verification, transition immediately to `requires_attention` (`error_code="unknown_update_outcome"` / `"remote_state_mismatch"`) and **never blindly retry**.
  - **Future Enhancement (Not V1):** An optional WordPress-side conditional-update capability (e.g., `If-Match` / `modified_gmt` precondition header) may be added later, but is not a V1 dependency.

### 5.3 Rank Math Capability Detection, Schema Ownership & Partial Sync
- **Advertised vs. Verified Capability:** Read-only `discover` only records `rankmath_advertised_mode` and sets `rankmath_write_verified = False`. Only an authenticated write + read-back verification (`GET /wp-json/wp/v2/posts/{id}?context=edit`) proves `rankmath_write_verified = True`. Every Rank Math write requires authenticated `context=edit` read-back verification.
- **V1 Metadata Scope & Canonical Schema Ownership:** Rank Math is the primary JSON-LD `@graph` emitter on WordPress. ICPE must **never** inject `<script type="application/ld+json">` into Gutenberg post content (`serialized_html`), preventing duplicate schema output. V1 transfers **only** the five core Rank Math fields (`rank_math_title`, `rank_math_description`, `rank_math_focus_keyword`, `rank_math_canonical_url`, `rank_math_robots`). `schema_json_ld` and `rank_math_schema_*` are excluded from V1; `schema_json` remains ICPE's canonical reference.
- **Strict Fallback Policy:** Fallback from `rest_meta` to `POST /wp-json/rankmath/v1/updateMeta` is permitted **only** when BOTH conditions are satisfied: (1) WordPress explicitly returns `400 rest_invalid_param` identifying `meta` as the incompatible parameter, AND (2) Rank Math API availability is independently and explicitly advertised or verified. `rankmath_detected` alone never authorizes fallback, and generic `400`, `401`/`403`, and `5xx`/timeouts never trigger fallback. With the current `0009` `wordpress_site_capabilities` schema (`rankmath_advertised_mode`), `rest_meta` sites fail closed (`rankmath_api_available=False`) when independent Rank Math API availability is not recorded.
- **Partial Sync:** If draft creation (`wp_post_id` with `remote_status="draft"`) succeeds and Rank Math write or read-back verification fails (or `rankmath_advertised_mode == "none"`), record `job.status = "partial_failure"` and `mapping.sync_status = "partial_seo_failed"` with remediation guidance. Retrying runs `job_type = "retry_seo_sync"` against the existing `wp_post_id` without creating another draft.

### 5.4 Worker Crash & Shutdown Recovery
- Periodic sweeper (`15s` polling fallback) reclaims expired `running` leases (`lease_expires_at < now()`) by incrementing `fencing_token`: if `wp_post_id` is already recorded, resume at Rank Math sync; if the crash occurred during `POST /posts` before `wp_post_id` was saved, run correlation-meta lookup or transition to `requires_attention`. Graceful shutdown (`SIGTERM`/`SIGINT`) stops claiming new jobs and awaits in-flight HTTP calls within timeout.

---

## 6. API Contracts (`/api/v1`)

- `POST /sites/{site_id}/wordpress/test` (`owner, admin`) — Read-only SSRF-guarded connection test.
- `POST /sites/{site_id}/wordpress/discover` (`EDITOR_ROLES`) — Read-only capability & Rank Math write-mode discovery.
- `GET /sites/{site_id}/wordpress/capabilities` (`ALL_ROLES`) — Latest `wordpress_site_capabilities`.
- `POST /projects/{project_id}/wordpress/preflight` (`ALL_ROLES`) — Deterministic preflight report.
- `POST /projects/{project_id}/wordpress/drafts` (`EDITOR_ROLES`) — Initial draft creation (`create_draft`); requires `confirm_draft_only: true`; returns `202 Accepted` (or `409 Conflict` if mapping already exists).
- `POST /projects/{project_id}/wordpress/drafts/update` (`EDITOR_ROLES`) — Updates an existing draft (`update_draft`) for an explicitly approved newer `article_version`; requires `expected_wp_post_id` and `confirm_draft_only: true`; returns `202 Accepted`.
- `POST /projects/{project_id}/wordpress/seo-sync` (`EDITOR_ROLES`) — Triggers `retry_seo_sync` for an approved newer `seo_enrichment_id`/`seo_version` on the existing `wp_post_id` without creating or overwriting post content.
- `GET /projects/{project_id}/wordpress/mapping` (`ALL_ROLES`) — Returns `wordpress_post_mappings` (`requested_status`, `remote_status`, `sync_status`, URLs).
- `GET /sites/{site_id}/wordpress/jobs` & `GET /wordpress/jobs/{job_id}` (`ALL_ROLES`) — Job status & `wordpress_sync_events`.
- `POST /wordpress/jobs/{job_id}/retry` (`EDITOR_ROLES`) — Retries `failed` or `partial_failure` (`retry_seo_sync` without duplicate draft).
- `POST /wordpress/jobs/{job_id}/resolve` (`EDITOR_ROLES`) — Resolves `requires_attention` (attach `wp_post_id` or confirm no remote draft exists).

---

## 7. Prioritized PR Implementation Plan

| PR | Task ID & Branch | Status & Ref | Dependencies | Scope & Acceptance Criteria | Risk | Test Plan |
| --- | --- | --- | --- | --- | --- | --- |
| **1** | `CP04-PR1` (`feat/cp-04-wp-ssrf-and-discovery`) | **Merged** — PR #31 (`8042131`) | Merged CP-03 | `network.py` SSRF/DNS-pinning guard, `0009` migration (5 tables: 4 tenant-scoped with `FORCE RLS` + composite FKs, plus global `wordpress_sync_dispatch` with composite FK `(job_id, tenant_id)` and no `icpe_mcp_readonly` grant), read-only WP & Rank Math discovery + APIs, ADR-006. | High | SSRF/private-IP/ULA/redirect & real-TCP-IP integration tests, Alembic 5-table cycle, composite FK rejection on `wordpress_sync_dispatch`, live non-owner RLS & `icpe_mcp_readonly` exclusion tests, `respx` discovery tests. |
| **2** | `CP04-PR2` (`feat/cp-04-preflight-gutenberg`) | **Merged** — PR #32 (`a0bffb4`) | `CP04-PR1` | Extend `gutenberg.py` (`core/image` URL-validated, `core/table`, `faq`, safe fallback, tag balance validation) + `WpPreflightService` + `POST .../preflight`. | Low–Med | XSS escaping, balanced-tag checks, stale-version & unapproved-link preflight tests. |
| **3** | `CP04-PR3` (`feat/cp-04-worker-and-drafts`) | **Merged** — PR #33 (`551c7f2`) | `CP04-PR1`, `CP04-PR2` | `wordpress_sync_dispatch` + `wp_sync_worker` + Redis wakeup, `WpPublishService`, `POST .../drafts` & `/drafts/update`, `context=edit` pre-update draft/drift check + `update_draft` without `status` + **post-update read-back verification**, `requires_attention` + `/resolve`, ADR-008. | High | Crash-lease & `fencing_token` tests, first-write timeout -> `requires_attention`, `update_draft` omitting `status` + blocked if `remote_status != 'draft'` or `remote_modified_gmt` drifted + post-update read-back verification (`remote_status == 'draft'` & article version/content), ambiguous update -> `requires_attention`. |
| **4** | `CP04-PR4` (`feat/cp-04-rankmath-sync`) | **Merged** — PR #34 (`6667acc`) | `CP04-PR3` | `RankMathAdapter` (5-field V1 write, strict fallback gating, mandatory `context=edit` read-back verification), `partial_seo_failed` state, `retry_seo_sync` without duplicate draft, ADR-007. | Medium | `respx` & Worker propagation tests for `rest_meta`, `rankmath_api`, strict fallback denial, read-back mismatch, and draft-preserving retry. |
| **5** | `CP04-PR5` (`feat/cp-04-frontend-and-e2e`) | **Pending** | `CP04-PR4` | Frontend preflight, draft-only approval, live job timeline, `requires_attention` recovery & `partial_seo_failed` UI + site capabilities UI. | Low–Med | Vitest UI tests, `tsc`, `eslint`, `vite build`, full backend verification. |

---

## 8. Remaining Scope & Notes

- **CP-04 Completion Gate:** CP04-PR1 through CP04-PR4 are merged into `main`, and **CP-04 remains incomplete until `CP04-PR5` is merged**.
- **Confirmed Product Scope:** Binary media upload to WordPress Media Library is deferred to CP-05 (V1 supports validated `core/image` URLs only).
- **Target WordPress Readiness:** Sites without writable Rank Math REST meta will still receive Gutenberg drafts cleanly and enter `partial_seo_failed` with instructions to enable the optional `register_post_meta` snippet.
