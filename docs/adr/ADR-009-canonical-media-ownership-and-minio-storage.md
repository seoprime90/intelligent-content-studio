# ADR-009: Canonical Media Asset Ownership, MinIO Storage & Deduplication Boundaries

- **Status:** Accepted (Product Owner Approved — Implementation Not Started)
- **Date:** 2026-12-06
- **Related Blueprint:** [CP-05 Media Library & Asset Management](../architecture/content-production-cp05.md)

## Context
CP-02 introduced `Article.blocks_json` (`core/image`) and CP-04 deferred binary WordPress `/wp-json/wp/v2/media` upload to CP-05. ICPE requires a tenant-isolated Media Library (`/media`) with Persian metadata (`alt_text`, `caption`), image processing (WebP optimization, thumbnails, EXIF stripping), and idempotent synchronization to WordPress sites without exposing private objects publicly or leaking data across tenants.

## Decisions

### 1. Canonical Asset Ownership
- **ICPE owns canonical media assets** in a **private MinIO object-storage bucket** (`no anonymous/public access`).
- **WordPress stores synchronized copies** uploaded asynchronously to `/wp-json/wp/v2/media` and tracked in `wordpress_media_mappings`.
- Internal assets are reusable across multiple sites and projects within the **same tenant** (`tenant_id`).

### 2. Tenant-Scoped Deduplication Boundaries
- **No cross-tenant deduplication** in MinIO or PostgreSQL. Every object key is tenant-prefixed (`tenants/{tenant_id}/assets/{media_asset_id}/...`) and every database row is protected by composite foreign keys and PostgreSQL `FORCE ROW LEVEL SECURITY`.
- **Canonical asset deduplication (`sha256_original`)** is strictly **tenant-scoped** and enforced at the database layer by the partial unique index `uq_media_assets_tenant_sha256_active` on `media_assets (tenant_id, sha256_original) WHERE deleted_at IS NULL`:
  - Concurrent uploads for the same `(tenant_id, sha256_original)` cannot create duplicate canonical assets because PostgreSQL enforces `uq_media_assets_tenant_sha256_active` atomically (`INSERT ... ON CONFLICT DO NOTHING` followed by tenant-scoped `SELECT`).
  - When a duplicate active asset exists for the same tenant, `POST /api/v1/media/upload` returns the existing canonical `media_asset` record idempotently without creating a duplicate database row or duplicate MinIO object.
- **WordPress media deduplication** is strictly scoped to **`(tenant_id, site_id, sha256_uploaded)`** via a database unique constraint (`uq_wp_media_mappings_tenant_site_sha256`) on `wordpress_media_mappings` so each WordPress site receives at most one copy of identical image bytes.

### 3. V1 Direct-Upload Boundary (Remote Import Deferred to V2)
- **V1 accepts direct user-uploaded files only** via authenticated multipart upload (`POST /api/v1/media/upload`).
- **Remote URL image importing (sideloading) is deferred to V2** to avoid SSRF, hotlink, and copyright-fetching attack surfaces in V1.

### 4. Approved V1 Security & Storage Defaults (Configurable Without Weakening Defaults)
- **Allowed formats:** `JPEG`, `PNG`, `WebP` (verified by magic bytes and full Pillow decode, never by client `Content-Type` or filename).
- **Excluded formats:** `SVG` and `GIF` are excluded from V1.
- **Maximum upload size:** `10 MB` (configurable via settings, bounded by strict upper guard).
- **Maximum decoded image size:** `25 megapixels` (`Image.MAX_IMAGE_PIXELS` guard against decompression bombs).
- **Soft-delete retention:** `7 days` grace period before permanent MinIO + DB purge (blocked with `409 Conflict` while referenced by active/approved articles).
- **MinIO bucket access:** Private; no anonymous/public bucket policy.
- **Presigned preview URL TTL:** Maximum `300 seconds`, minted only after tenant-scoped authorization checks.

## Consequences
- Multi-site tenants can curate, search, and reuse Persian-captioned assets before or across WordPress connections.
- Private MinIO + short-lived presigned URLs + EXIF stripping prevent unauthorized object exposure and metadata PII leakage.
- Deferring remote URL import keeps V1 focused and eliminates unauthenticated fetch vectors.
