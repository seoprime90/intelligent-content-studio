# ADR-010: Media Processing & WordPress Media-Sync Worker Topology

- **Status:** Accepted (Product Owner Approved — Implementation Not Started)
- **Date:** 2026-12-06
- **Related Blueprint:** [CP-05 Media Library & Asset Management](../architecture/content-production-cp05.md)
- **Supersedes / Extends:** Extends the worker pattern established in [ADR-008](ADR-008-async-worker-and-idempotent-drafts.md).

## Context
CP-05 introduces two asynchronous workloads:
1. **CPU-bound image processing:** Decoding user-uploaded bytes from MinIO, stripping EXIF GPS/PII after orientation normalization, and generating `thumb.webp` and `web.webp` variants.
2. **Network-bound WordPress media synchronization:** Uploading processed assets to `POST /wp-json/wp/v2/media` via CP-04's SSRF-guarded transport (`SSRFNetworkBackend`), performing `context=edit` read-back verification, and handling ambiguous first writes.

## Decision
1. **Reuse Independent Worker Architecture:** CP-05 reuses ICPE's existing Modular Monolith + Independent Async Worker architecture rather than introducing a separate container/deployment unit or external broker in V1.
2. **Logical Separation of Job Queues:** Image-processing jobs (`media_jobs` / `media_job_dispatch`) and WordPress media-sync jobs (`wordpress_media_sync` / `wordpress_sync_jobs`) are kept **logically separated** so CPU-bound Pillow processing never blocks or couples to WordPress HTTP sync state transitions.
3. **Reliability & Tenant-Isolation Invariants:**
   - Both job types use PostgreSQL `FORCE ROW LEVEL SECURITY` (`icpe_app_runtime`, `NOBYPASSRLS`), `SELECT ... FOR UPDATE SKIP LOCKED`, atomic `fencing_token` increments, `120s` leases with `30s` heartbeats, and Redis wakeup hints (treated strictly as untrusted wakeups).
   - Database row locks are released **before** any MinIO streaming, Pillow CPU processing, or external WordPress HTTP request.
   - Ambiguous WordPress `/wp/v2/media` first-write timeouts enter `requires_attention` rather than blindly retrying and creating duplicate media library entries.

## Consequences
- Zero new broker or worker deployment infrastructure is required for V1.
- Image processing and WordPress media sync scale and fail independently while sharing proven fencing, lease-reclaim, and RLS guarantees.
- Future extraction of CPU-intensive Pillow workers into a dedicated worker pool remains straightforward because the queues and dispatch tables are logically separated.
