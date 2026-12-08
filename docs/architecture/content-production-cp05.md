# CP-05: Media Library & Asset Management — Technical Architecture Blueprint v1.0

- **Status:** Completed (`CP05-PR1` through `CP05-PR4` **Merged** — final `main` SHA `8224cfb67b59e633984451c99751268b9968b62d`; post-merge `ICPE CI` run `48016111196` passed)
- **Date:** 2026-12-06
- **Prerequisites:** CP-02 (`dbd298d`), CP-04 (PRs #31–#35, `1ded743bb1b5732159e9e3069996fb44864a60c8`)
- **Governing ADRs:**
  - [ADR-006: WordPress SSRF & Outbound Network Isolation Policy](../adr/ADR-006-wordpress-ssrf-network-isolation.md)
  - [ADR-008: Asynchronous Worker, Job Recovery & Idempotent Draft Creation](../adr/ADR-008-async-worker-and-idempotent-drafts.md)
  - [ADR-009: Canonical Media Asset Ownership, MinIO Storage & Deduplication Boundaries](../adr/ADR-009-canonical-media-ownership-and-minio-storage.md) *(Accepted)*
  - [ADR-010: Media Processing & WordPress Media-Sync Worker Topology](../adr/ADR-010-media-processing-and-wordpress-media-sync-workers.md) *(Accepted)*

---

## 1. Approved Product Scope & V1/V2 Boundaries

### 1.1 Approved V1 Scope
- **A. Internal Media Library (`/media`):** Direct multipart file upload, asset lifecycle (`uploading` → `processing` → `ready` | `failed` | `archived` | `deleting`), categorization/tagging, search/filtering, Persian `alt_text`, `caption`, `title`, and usage tracking with safe deletion (`409 Conflict` when referenced by active/approved articles).
- **B. Storage (MinIO):** Private S3-compatible bucket (`icpe-media`), tenant-prefixed object keys, original + derived WebP variants (`thumb`, `web`), short-lived presigned `GET` URLs, per-tenant byte/count quotas, and 7-day soft-delete retention.
- **C. Image Processing:** Magic-byte + full Pillow decode verification, dimension/megapixel limits, EXIF orientation normalization (`exif_transpose`) + GPS/camera PII stripping, thumbnail & WebP optimization, and retryable failure handling.
- **D. WordPress Media Integration:** Idempotent asynchronous upload to `POST /wp-json/wp/v2/media` via CP-04 `SSRFNetworkBackend`, tenant+site+SHA-256 deduplication (`wordpress_media_mappings`), `context=edit` read-back verification (`wp_media_id`, `source_url`), and `requires_attention` recovery for ambiguous outcomes.
- **E. Article Integration:** Reference internal `media_asset_id` in `Article.blocks_json` (`core/image`), resolve to verified WordPress `source_url` + `wp-image-{wp_media_id}` during Gutenberg serialization, and enforce CP-04 preflight blocking if an attached asset is not `ready` or not yet synced to the target WordPress site.

### 1.2 Approved V1 Defaults (Configurable Without Weakening Security Defaults)
| Parameter | Approved V1 Default |
| --- | --- |
| Allowed Formats | `JPEG`, `PNG`, `WebP` (magic-byte + Pillow verified) |
| Excluded Formats | `SVG`, `GIF` |
| Max Upload Size | `10 MB` |
| Max Decoded Image Size | `25 megapixels` (`Image.MAX_IMAGE_PIXELS`) |
| Soft-Delete Retention | `7 days` |
| MinIO Bucket Policy | Private (no anonymous/public access) |
| Presigned Preview URL TTL | Max `300 seconds` |
| Tenant Storage Byte Quota | `1073741824` bytes (`1 GiB`, strictly positive) |
| Tenant Active Asset Count Quota | `500` active assets (strictly positive) |

### 1.3 Deferred to V2
- Remote URL image importing / sideloading (V1 accepts direct user uploads only).
- Video, audio, and PDF asset management; AI image generation; bulk WordPress Media Library backfill/import.

---

## 2. Dependency Map (CP-02 & CP-04)

```
CP-02 (Article & Blocks)
  ├─ Article.blocks_json (core/image) ──► optional `media_asset_id` alongside `alt`/`caption`
  └─ Article revision immutability   ──► `media_asset_usages` pins `(article_id, article_version)`

CP-04 (WordPress Publisher)
  ├─ security/network.py             ──► reused verbatim for `/wp-json/wp/v2/media` & read-back
  ├─ wordpress_site_capabilities     ──► gates upload on `media_upload_supported == True`
  ├─ services/gutenberg.py           ──► resolves `media_asset_id` -> WP `source_url` + `wp-image-{id}`
  ├─ services/wp_preflight_service   ──► blocks if asset not `ready` or WP upload missing/unverified
  └─ workers/wp_sync_worker.py       ──► reuses SKIP LOCKED + fencing_token + 120s lease + Redis wakeup
```

---

## 3. Component Architecture & Data Flow

```mermaid
flowchart LR
  UI["/media & Article/SEO UI"] -->|"1. Multipart Upload / Metadata"| API["FastAPI /api/v1/media"]
  API -->|"2. Magic-Byte + Size Check + Stream"| MinIO["MinIO (Private Bucket)"]
  API -->|"3. Insert media_assets + dispatch"| PG["PostgreSQL (FORCE RLS)"]
  API -->|"4. Wakeup hint"| Redis["Redis"]
  ProcW["Worker: Image Processing"] -->|"5. Claim SKIP LOCKED + fencing"| PG
  ProcW -->|"6. Decode, EXIF Strip, WebP/Thumb"| MinIO
  WpW["Worker: WP Media Sync"] -->|"7. POST /wp/v2/media (SSRF-guarded)"| WP["WordPress REST API"]
  WpW -->|"8. GET /wp/v2/media/{id}?context=edit"| WP
  WpW -->|"9. Persist wordpress_media_mappings"| PG
```

---

## 4. Proposed ERD & Tenant-Aware Data Model (`0010_cp05_media_library` + `0011_cp05_media_derived_bytes`)

All tenant-scoped tables inherit `TenantScopedMixin` + `TimestampMixin`, enforce composite foreign keys `(..., tenant_id)`, and enable `ENABLE` + `FORCE ROW LEVEL SECURITY` (`FOR ALL`) under `icpe_app_runtime` (`NOBYPASSRLS`).

1. **`media_assets`**
   - `id` (`med_...`), `tenant_id`, `site_id` (nullable composite FK `(site_id, tenant_id) -> sites (id, tenant_id)` with `ON DELETE SET NULL (site_id)` so deleting a `Site` nulls only `site_id` and preserves `tenant_id`).
   - `sha256_original` (`String(64)`), `original_filename`, `mime_type`, `byte_size`, `derived_byte_size` (added in `0011_cp05_media_derived_bytes`, tracks total bytes of stored derived variants `web.webp` + `thumb.webp`), `width`, `height`.
   - `storage_bucket`, `original_object_key`, `variants_json` (`thumb`, `web`).
   - `title`, `alt_text` (Persian), `caption` (Persian), `category`, `tags_json`.
   - `status` (`uploading | processing | ready | failed | archived | deleting`), `error_code`, `error_message`, `deleted_at`.
   - `UniqueConstraint("id", "tenant_id")` and partial unique index `uq_media_assets_tenant_sha256_active` on `(tenant_id, sha256_original) WHERE deleted_at IS NULL` (guarantees concurrent uploads cannot create duplicate active canonical assets for the same tenant; duplicate uploads return the existing active record idempotently without cross-tenant deduplication).
2. **`media_asset_usages`**
   - `id`, `tenant_id`, `media_asset_id`, `project_id`, `article_id`, `article_version` (`int`), `block_index` (`int`).
   - Composite FKs to `media_assets (id, tenant_id)` and `articles (id, project_id, tenant_id)`.
   - `UniqueConstraint("tenant_id", "media_asset_id", "article_id", "article_version", "block_index")`.
3. **`wordpress_media_objects` & `wordpress_media_mappings` (`0012_cp05_wp_media_objects`)**
   - `wordpress_media_objects` (`wmo_...`): canonical WordPress Media Library object per `(tenant_id, site_id, sha256_uploaded)` with `UniqueConstraint("tenant_id", "site_id", "sha256_uploaded")`, `UniqueConstraint("id", "tenant_id")`, composite FK to `sites (id, tenant_id)`, `claiming_job_id`, `claiming_fencing_token`, `wp_media_id`, `wp_source_url`, `wp_mime_type`, `sync_status`, `FORCE RLS`. Prevents concurrent duplicate `POST /wp/v2/media` uploads without holding DB locks during HTTP, and fences stale worker attempts on lease reclaim.
   - `wordpress_media_mappings` (`wmm_...`): per-asset mapping with `wp_media_object_id` (composite FK to `wordpress_media_objects (id, tenant_id)` `ON DELETE NO ACTION` to prevent deleting referenced objects while allowing `Site` cascade), `sha256_uploaded` (indexed), `wp_media_id`, `wp_source_url`, `wp_mime_type`, `sync_status`, `UniqueConstraint("tenant_id", "site_id", "media_asset_id")`, and `FORCE RLS`. Allows multiple `media_asset_id`s with identical uploaded bytes to share one canonical WordPress media object while each asset resolves independently during preflight and Gutenberg serialization.
4. **`media_processing_jobs` & `media_processing_dispatch`**
   - Logically separated image-processing queue following `0009` (`FOR UPDATE SKIP LOCKED`, `fencing_token`, `lease_expires_at`, composite FK to `media_assets (id, tenant_id)`, and non-sensitive `media_processing_dispatch` outbox index with composite FK `(job_id, tenant_id) -> media_processing_jobs (id, tenant_id)` and no `icpe_mcp_readonly` grant).
5. **`wordpress_media_sync_jobs` & `wordpress_media_sync_dispatch`**
   - Logically separated WordPress media-upload queue (distinct from CP-04's `wordpress_sync_jobs` / `wordpress_sync_dispatch` draft-sync tables while sharing the same independent worker runtime, `FOR UPDATE SKIP LOCKED`, `fencing_token`, and `lease_expires_at`). Enforces `FORCE RLS`, composite FKs to `sites (id, tenant_id)` and `media_assets (id, tenant_id)`, and pairs with `wordpress_media_sync_dispatch` (composite FK `(job_id, tenant_id) -> wordpress_media_sync_jobs (id, tenant_id)`, no `icpe_mcp_readonly` grant). Updates `wordpress_media_mappings` after `context=edit` read-back verification.
6. **`media_audit_events`**
   - Append-only audit log (`SELECT, INSERT` only for `icpe_app_runtime`) with `FK (tenant_id) -> tenants (id) ON DELETE RESTRICT` (no FK or cascade on `media_assets`: `media_asset_id` is a historical identifier preserved unchanged when assets are permanently purged) recording `upload`, `process`, `metadata_update`, `wp_upload`, `archive`, `delete`.

---

## 5. MinIO Object-Storage Architecture

- **Bucket:** Single private bucket (`icpe-media` by default; no anonymous/public policy; TLS in production; dev/CI pinned to `cgr.dev/chainguard/minio@sha256:83122beb6ea4e23e8c7d7f8732bb3a8eacbf5c3e929c6f2baa5b4dcdf17dd237`).
- **Object Key Layout:**
  - Original: `tenants/{tenant_id}/assets/{media_asset_id}/original.{ext}`
  - Derived variants: `tenants/{tenant_id}/assets/{media_asset_id}/thumb.webp`, `tenants/{tenant_id}/assets/{media_asset_id}/web.webp`
- **Access & Quotas:** Backend validates magic bytes, size (`<= 10 MB`), and tenant quotas (`1 GiB` / `500` active assets by default).
  - **Byte-Accounting Definition & Lifecycle:** Tenant storage usage equals `SUM(byte_size + derived_byte_size)` across active assets (`deleted_at IS NULL`), covering both the original uploaded object and all successfully stored derived variant objects (`web.webp` + `thumb.webp`).
  - **Upload vs. Worker Enforcement:** `MediaService.upload_asset()` checks `used_bytes + len(data)` and active count before writing `original.{ext}` to MinIO; `MediaProcessingWorker.process_job()` re-checks `used_bytes + (derived_bytes - current.derived_byte_size)` alongside `fencing_token` and `deleted_at IS NULL` before writing `web.webp`/`thumb.webp` to MinIO (refusing derived writes and failing with `tenant_quota_exceeded` if quota would be exceeded).
  - **Deduplication & Soft Delete:** Deduplicated uploads return the existing active record without re-charging original or derived bytes; soft-deleted assets (`deleted_at IS NOT NULL`) are excluded from both byte and asset-count quotas; failed MinIO writes/commits run compensating object cleanup so retries and lost fencing tokens never double-count or orphan derived objects.
  - **Concurrency Serialization:** Both upload quota checks and worker derived-byte completion serialize per tenant via `pg_advisory_xact_lock(hashtext('media_quota'), hashtext(:tid))`. Because PostgreSQL `hashtext` produces 32-bit hashes, rare hash collisions can theoretically cause unrelated tenants to serialize unnecessarily; this only affects lock wait and never compromises tenant isolation (enforced by `FORCE RLS`) or quota correctness.
  - **Presigned URLs:** Presigned `GET` URLs (`TTL <= 300s`) are minted only after `FORCE RLS` ownership verification.

---

## 6. API Contract Proposal (`/api/v1`)

- `POST /media/upload` (`EDITOR_ROLES`, `201/202`) — Multipart upload, magic-byte/size/quota validation, MinIO write, enqueue processing job.
- `GET /media` (`ALL_ROLES`) — Paginated search/filter (`site_id`, `category`, `status`, `q`).
- `GET /media/{asset_id}` (`ALL_ROLES`) — Metadata, usages, WordPress mappings, short-lived presigned preview URLs.
- `PATCH /media/{asset_id}` (`EDITOR_ROLES`) — Update `title`, `alt_text`, `caption`, `category`, `tags`.
- `DELETE /media/{asset_id}` (`EDITOR_ROLES`) — `409 Conflict` if referenced in `media_asset_usages`; otherwise soft-delete (`7-day` retention).
- `POST /sites/{site_id}/media/{asset_id}/wordpress-upload` (`EDITOR_ROLES`, `202`) — Enqueue idempotent upload to `/wp-json/wp/v2/media`.
- `GET /sites/{site_id}/wordpress/media-mappings` (`ALL_ROLES`) — List site WordPress media mappings (`pending | uploading | synced | requires_attention | failed`).
- `POST /wordpress/media-mappings/{mapping_id}/resolve` (`EDITOR_ROLES`) — Resolve `requires_attention` (`attach_existing` / `confirm_no_remote_media`).
- `GET /wordpress/media-jobs/{job_id}` (`ALL_ROLES`) & `POST /wordpress/media-jobs/{job_id}/retry` (`EDITOR_ROLES`) — Inspect media sync job status or retry non-ambiguous `failed` jobs.

---

## 7. Security, Idempotency & Cleanup

- **Security:** Reject `SVG`/`GIF`; validate magic bytes + Pillow `verify()` + `Image.MAX_IMAGE_PIXELS` (`25 MP`); run `exif_transpose()` then strip all EXIF/GPS/XMP metadata; enforce `FORCE RLS` and composite FKs; reuse `SSRFNetworkBackend` for WordPress media calls; redact all credentials/signed URLs from audit logs.
- **Idempotency & Recovery:** Canonical uploads deduplicate atomically per `(tenant_id, sha256_original)` via `uq_media_assets_tenant_sha256_active` (`INSERT ... ON CONFLICT DO NOTHING` + re-select existing active row); WordPress uploads deduplicate per `(tenant_id, site_id, sha256_uploaded)` via `uq_wp_media_mappings_tenant_site_sha256`. Require `GET /wp-json/wp/v2/media/{id}?context=edit` read-back verification; transition ambiguous first-write timeouts to `requires_attention`.
- **Cleanup & Canonical Lock Order:** `MediaRetentionSweeper` runs tenant-scoped (under `FORCE RLS`, no broad bucket scans) with `FOR UPDATE SKIP LOCKED`, `deleting` state + 120s `lease_tag` fencing, and lock-free MinIO deletion. All media/worker/sweeper transactions acquire row locks in the canonical order `advisory_lock(tenant) → MediaAsset → MediaProcessingJob → MediaProcessingDispatch` to prevent deadlocks between expired-job reclamation and retention sweeping. Eligible candidates: `failed` uploads (>24h), soft-deleted assets (>7 days), and orphaned `uploading`/`processing` assets (>24h with no active job), all verified at both claim and finalization to have **zero total `media_asset_usages` records** (`count_all_usages == 0`, not merely zero protected usages) so historical revision references are never cascade-deleted. On claim, `claim_asset_for_sweep()` fences/invalidates any expired non-terminal `media_processing_jobs` (`fencing_token + 1`, `status="failed"`), and `MediaProcessingWorker` / `complete_processing_job()` / `fail_processing_job()` reject `status == "deleting"` or `deleted_at IS NOT NULL` so stale workers cannot write derived objects or overwrite `deleting` back to `ready`/`failed`. Partial MinIO deletion failures keep `status="deleting"` with incomplete-cleanup details for retry; successful purge writes an append-only `delete` audit event before removing the `media_assets` row.
- **Usage & Deletion Lifecycle:** `ArticleService.generate_article()` and `update_article()` idempotently record `media_asset_usages` (`ON CONFLICT DO NOTHING`) for `core/image` `media_asset_id` blocks in the same transaction (locking referenced `media_assets` rows in `id` order with `FOR KEY SHARE` so concurrent usage registrations share locks while serializing against `MediaRetentionSweeper`'s `FOR UPDATE` claim, preserving previous immutable revisions and external URL blocks). `DELETE /api/v1/media/{asset_id}` returns `409 Conflict` when referenced by protected active/approved revisions (`approved`, `ready_for_handoff`, `pending_approval`, or the latest `draft` revision of a project), while superseded historical revisions allow soft-deletion and retain their historical usage records.

---

## 8. PR Implementation Plan

| PR | Task ID | Scope | Dependencies | Risk | Test Plan | Status |
| --- | --- | --- | --- | --- | --- | --- |
| **1** | `CP05-PR1` | MinIO client/config, `0010` + `0011` migrations (`FORCE RLS`, composite FKs, `derived_byte_size`), `media_assets` upload/list/update/delete APIs, presigned URLs (`<= 300s`), async image-processing worker (EXIF strip, WebP/thumb), actual original+derived quota & magic-byte guards | CP-04 | Med | Alembic cycle, RLS cross-tenant tests, magic-byte/size/SVG/GIF rejection, image bomb (`>25 MP`), EXIF GPS strip, concurrent upload/worker quota & retry tests | **Merged** (PR #38, `a3a58d98`) |
| **2** | `CP05-PR2` | `media_asset_usages` article-revision tracking, protected `409` vs. historical deletion rules, and `MediaRetentionSweeper` (`failed` >24h, soft-deleted >7d, orphan cleanup) | `CP05-PR1` | Med | Usage sync, idempotency, immutability, `409` protected vs. historical deletion, sweeper retention/partial-failure/concurrency & RLS tests | **Merged** (PR #40, `df4d87a`) |
| **3** | `CP05-PR3` | WordPress `/wp/v2/media` adapter (`SSRFNetworkBackend`), `0012_cp05_wp_media_objects` canonical `wordpress_media_objects` + fencing-token ownership, SHA-256 dedup, `context=edit` read-back, `requires_attention` recovery, `gutenberg.py` + `WpPreflightService` `media_asset_id` resolution | `CP05-PR2`, CP-04 | High | `respx` WP media upload/read-back/timeout tests, SSRF tests, PG17 concurrent fencing-token reclaim tests, preflight integration | **Merged** (PR #41, `109bef04`) |
| **4** | `CP05-PR4` | `/media` library UI, `MediaUploadDropzone` (with SHA-256 ambiguous recovery check), Persian alt/caption editor, article `MediaPickerDialog` (with synchronous `useRef` sync guard), WP media status & recovery UI | `CP05-PR3` | Low–Med | Vitest component & regression tests (18 files), ESLint (0 errors), `tsc --noEmit`, `vite build`, post-merge `ICPE CI` (`48016111196`) | **Merged** (PR #42, `8224cfb6`) |

### 8.1 Closure Verification & Outstanding Items
- **Verified `main` SHA:** `8224cfb67b59e633984451c99751268b9968b62d` (PR #42 merged `2026-12-08T08:04:07Z`; `ICPE CI` run `48016111196` succeeded for both Backend and Frontend suites).
- **Genuine Outstanding Items:** None in application code. Production deployment requires provisioning the private MinIO bucket (`icpe-media` over TLS) + Secret-Manager MinIO credentials and running the `MediaProcessingWorker`, `WordPressMediaSyncWorker`, and `MediaRetentionSweeper` worker processes alongside the FastAPI service. V2 media features (remote URL sideloading, video/audio/PDF, AI image generation, bulk WP backfill) remain deferred.

---

## 9. Engineering Validation Items
1. ~~Confirm MinIO SDK choice and local/CI `docker-compose` MinIO service wiring.~~ **Completed (`CP05-PR1`):** Selected `minio` wrapped in `asyncio.to_thread` with Chainguard MinIO pinned in `docker-compose.dev.yml` and `.github/workflows/ci.yml`.
2. ~~Confirm exact `ImageBlock` schema migration/backwards-compatibility so existing CP-02/CP-04 `core/image` blocks with external `src` continue passing preflight alongside new `media_asset_id`-backed blocks (`CP05-PR3`).~~ **Completed (`CP05-PR3`):** `gutenberg.py`, `WpPreflightService`, and `WordPressSyncWorker` resolve `media_asset_id` to verified WordPress `wp_source_url` + `wp-image-{wp_media_id}` while preserving existing external `src` `core/image` blocks.
3. ~~Confirm per-tenant default storage quota (`bytes` and `asset_count`) configuration keys in `config.py`.~~ **Completed (`CP05-PR1`):** `MEDIA_TENANT_QUOTA_BYTES = 1073741824` (`1 GiB`) and `MEDIA_TENANT_QUOTA_COUNT = 500` active assets (strictly positive).
