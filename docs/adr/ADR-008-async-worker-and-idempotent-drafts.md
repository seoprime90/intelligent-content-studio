# ADR-008: Asynchronous Worker, Job Recovery & Idempotent Draft Creation

- **Status:** Accepted (Implemented in CP04-PR3)
- **Date:** 2026-12-06

## Context
WordPress draft creation and Rank Math synchronization involve external network calls that must not block FastAPI HTTP request handlers, must survive worker crashes, must never create duplicate WordPress drafts on retry or timeout, and must strictly enforce draft-only delivery (`requested_status = 'draft'`).

## Decision
1. **PostgreSQL as Source of Truth + Transactional Dispatch Index (`wordpress_sync_dispatch`):**
   - Persist all job state in `wordpress_sync_jobs` (PostgreSQL, tenant-scoped with `FORCE ROW LEVEL SECURITY` and composite FKs).
   - Because `tenants` also enforces `tenants_app_runtime_select` (`0004_internal_auth.py`), `icpe_app_runtime` cannot enumerate all tenants globally. A 5th table, `wordpress_sync_dispatch`, acts as an explicit control-plane exception to tenant RLS (`job_id, tenant_id, status, available_at, lease_expires_at`, zero content/credentials, composite FK `(job_id, tenant_id) -> wordpress_sync_jobs (id, tenant_id)` `ON DELETE CASCADE`, not RLS-filtered on `SELECT`, `icpe_app_runtime` `SELECT/INSERT/UPDATE/DELETE` only, zero `icpe_mcp_readonly` grants) updated **atomically in the same PostgreSQL transaction** as `wordpress_sync_jobs` (with `60s` stale-dispatch reconciliation).
   - Redis `(job_id, tenant_id)` wakeups are strictly untrusted hints: the worker sets `SET LOCAL app.current_tenant_id = :tenant_id` and validates ownership on `tenants` + `wordpress_sync_jobs` under `FORCE RLS` (`NOBYPASSRLS`, no `SECURITY DEFINER`).
2. **Leased Job Claiming, Heartbeat, Fencing & Lock-Free HTTP:**
   - `wp_sync_worker` sets `SET LOCAL app.current_tenant_id = :tenant_id`, claims a queued job using `SELECT ... FOR UPDATE SKIP LOCKED`, increments `fencing_token` (`BigInteger`), sets `worker_id` + `lease_expires_at = now() + 120s`, and **commits immediately** so zero DB row locks are held during external WordPress HTTP calls.
   - Worker renews `lease_expires_at` via heartbeat every `30s` (`WHERE id = :id AND worker_id = :wid AND fencing_token = :tok`).
   - Every subsequent job state transition enforces `WHERE id = :id AND fencing_token = :tok` so stale workers cannot overwrite reclaimed jobs.
   - Periodic lease sweeper reclaims expired `running` jobs (`lease_expires_at < now()`), and graceful shutdown (`SIGTERM`/`SIGINT`) stops claiming new jobs and drains in-flight requests within timeout.
3. **Idempotency, Draft Protection, Update Concurrency & `requires_attention`:**
   - Compute deterministic `idempotency_key` from `(tenant_id, site_id, project_id, article_id, article_version, seo_enrichment_id, seo_version)` enforced by `UniqueConstraint("tenant_id", "idempotency_key")`, plus `UniqueConstraint("project_id", "site_id")` on `wordpress_post_mappings` (at most one WordPress draft per `(project_id, site_id)`).
   - Separate endpoints: `POST .../drafts` (`create_draft`), `POST .../drafts/update` (`update_draft` for an approved newer `article_version`), and `POST .../seo-sync` (`retry_seo_sync` for SEO-only updates). CP04-PR3 constrains draft creation/updates and manual attachment strictly to standard WordPress posts (`post` / `posts` allowlisted in `_endpoint_for_post_type`); `page`, custom post types, slashes, and encoded path segments are rejected.
   - **Never** place internal correlation tokens in user-visible `excerpt` or article content. `icpe_correlation_meta_verified` starts `False` (even if advertised during discovery) and is promoted to `True` in `wordpress_site_capabilities` only after an authenticated draft write + `context=edit` read-back confirms both `_icpe_idempotency_key` and `_icpe_article_version` persisted. Failure to round-trip correlation meta leaves `icpe_correlation_meta_verified=False` without failing ordinary draft creation, and disables correlation-meta recovery lookup until verified. When verified, correlation lookup paginates exhaustively (`per_page=100`, respecting `X-WP-TotalPages` up to `max_pages=50`) and **fails closed** into `requires_attention` (`correlation_lookup_failed`) on any timeout, 5xx, auth error, or incomplete pagination—never proceeding to `create_draft` unless lookup conclusively returns no match. Consequently, an ambiguous first `POST` or failed correlation lookup **always** enters `requires_attention` with zero blind retries.
   - **Post-Create Verification:** After every `create_draft` `POST /wp-json/wp/v2/posts`, the worker performs an authenticated `GET /wp-json/wp/v2/posts/{wp_post_id}?context=edit` read-back to confirm the post exists, matches the created `wp_post_id`, and has `remote_status == "draft"`; any non-draft status, missing post, or read-back error transitions to `requires_attention`.
   - **Before & After Every `update_draft`:** Never send a `status` field in `update_draft` (never demote a published post). Pre-check `GET /wp-json/wp/v2/posts/{wp_post_id}?context=edit` (`remote_status == "draft"` and matching `remote_modified_gmt`), then execute `POST` without `status`, then perform a **post-update read-back** verifying matching `wp_post_id`, `remote_status == "draft"`, `title`, deterministically normalized serialized Gutenberg content (`normalize_gutenberg_content` normalizing CRLF/LF and blank-line whitespace), and `_icpe_article_version` (when correlation metadata is verified or present). Because standard WordPress REST lacks atomic `ETag`/`If-Match` conditional writes (creating an inherent GET-to-POST race window), any ambiguous outcome, pre-check failure, or read-back mismatch transitions to `requires_attention` without blind retries.
   - **Safe Manual Attach (`resolve_job`):** `POST /wordpress/jobs/{job_id}/resolve` with `action="attach_existing"` requires a numeric `wp_post_id` and performs an SSRF-guarded, authenticated `GET /wp-json/wp/v2/posts/{wp_post_id}?context=edit` check to verify the post exists, has `type == "post"`, `remote_status == "draft"`, and matches the configured site domain before creating the mapping; failures retain `requires_attention`.
4. **Strict Draft-Only Invariant:**
   - `requested_status` is constrained to `'draft'` (`CheckConstraint("requested_status = 'draft'")`).
   - `remote_status` records the actual status returned by WordPress; external publication in WordPress is recorded for visibility without granting ICPE publish authority.

## Alternatives Considered
- **Celery / RabbitMQ:** Rejected to avoid introducing heavy broker dependencies when PostgreSQL + `redis.asyncio` are already in `backend/pyproject.toml`.
- **Redis-only queue (e.g., RQ/ARQ without DB state machine):** Rejected because Redis restarts or evictions would lose job auditability and idempotency guarantees.

## Consequences
- Zero new external broker dependencies; full ACID durability, crash recovery, and tenant RLS on job state.
- Ambiguous remote POST outcomes require explicit human resolution (`requires_attention`), guaranteeing zero silent duplicate drafts.

## Security & Testing Requirements
- Worker transactions must set `app.current_tenant_id` and run under non-owner `NOBYPASSRLS` role in production.
- Integration tests must cover transactional `wordpress_sync_jobs` + `wordpress_sync_dispatch` consistency, composite FK `(job_id, tenant_id)` cross-tenant rejection, `icpe_mcp_readonly` exclusion from `wordpress_sync_dispatch`, stale-dispatch cleanup, `FOR UPDATE SKIP LOCKED` under `NOBYPASSRLS`, untrusted Redis hint validation, `fencing_token` stale-worker rejection, heartbeat renewal, first-write `POST` timeout → `requires_attention` (no blind retry, no token in `excerpt`), `update_draft` omitting `status`, `update_draft` blocked on `publish`/`trash`/missing/`remote_modified_gmt` drift, post-update read-back verification, ambiguous `update_draft` timeout → `requires_attention`, `resolve`, and `remote_status` mismatch recording.
