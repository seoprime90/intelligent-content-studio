# ADR-010: Media Processing & WordPress Media-Sync Worker Topology

- **Status:** Accepted & Implemented (Reconciled in CP07-PR0)
- **Date:** 2026-12-06 (Reconciled: 2026-12-08)
- **Related Blueprint:** [CP-05 Media Library & Asset Management](../architecture/content-production-cp05.md)
- **Supersedes / Extends:** Extends the worker pattern established in [ADR-008](ADR-008-async-worker-and-idempotent-drafts.md).

## Context
CP-05 introduces two asynchronous workloads:
1. **CPU-bound image processing:** Decoding user-uploaded bytes from MinIO, stripping EXIF GPS/PII after orientation normalization, and generating `thumb.webp` and `web.webp` variants.
2. **Network-bound WordPress media synchronization:** Uploading processed assets to `POST /wp-json/wp/v2/media` via CP-04's SSRF-guarded transport (`SSRFNetworkBackend`), performing `context=edit` read-back verification, and handling ambiguous first writes.

## Decision
1. **Reuse Independent Worker Architecture:** CP-05 reuses ICPE's existing Modular Monolith + Independent Async Worker architecture rather than introducing a separate container/deployment unit or external broker in V1.
2. **Logical Separation of Job & Dispatch Tables:** Image-processing jobs and WordPress media-sync jobs are kept **logically separated** from each other and from CP-04's `wordpress_sync_jobs` / `wordpress_sync_dispatch` (draft/Rank Math sync) so CPU-bound Pillow processing never blocks or couples to WordPress HTTP sync state transitions:
   - **Image processing:** `media_processing_jobs` (tenant-scoped, `FORCE RLS`, composite FK to `media_assets (id, tenant_id)`) paired with `media_processing_dispatch` (global non-sensitive outbox index with composite FK `(job_id, tenant_id) -> media_processing_jobs (id, tenant_id)` and no `icpe_mcp_readonly` grant).
   - **WordPress media synchronization:** `wordpress_media_sync_jobs` (tenant-scoped, `FORCE RLS`, composite FKs to `sites (id, tenant_id)` and `media_assets (id, tenant_id)`) paired with `wordpress_media_sync_dispatch` (global non-sensitive outbox index with composite FK `(job_id, tenant_id) -> wordpress_media_sync_jobs (id, tenant_id)` and no `icpe_mcp_readonly` grant). On verified `context=edit` read-back, `wordpress_media_sync_jobs` updates `wordpress_media_mappings` with `wp_media_id` and `wp_source_url`.
3. **Reliability & Tenant-Isolation Invariants:**
   - Both job types use PostgreSQL `FORCE ROW LEVEL SECURITY` (`icpe_app_runtime`, `NOBYPASSRLS`), `SELECT ... FOR UPDATE SKIP LOCKED`, atomic `fencing_token` increments, `120s` leases with `30s` heartbeats, and Redis wakeup hints (treated strictly as untrusted wakeups).
   - Database row locks are released **before** any MinIO streaming, Pillow CPU processing, or external WordPress HTTP request.
   - Ambiguous WordPress `/wp/v2/media` first-write timeouts enter `requires_attention` rather than blindly retrying and creating duplicate media library entries.

## Consequences
- Zero new broker or worker deployment infrastructure is required for V1.
- Image processing and WordPress media sync scale and fail independently while sharing proven fencing, lease-reclaim, and RLS guarantees.
- Future extraction of CPU-intensive Pillow workers into a dedicated worker pool remains straightforward because the queues and dispatch tables are logically separated.
- **Operational Entrypoint (CP07-PR0):** All CP-04/05 workers are launched via `icpe worker run <wp-sync|wp-media-sync|media-process|media-retention>` (with `all` restricted to local development/testing) backed by `WorkerRunner`, loopback `/livez` & `/readyz` probes, and bounded 30-second shutdown drain.
