# CP-02: Article Generation & Immutable Article Revisions

## Overview
CP-02 generates structured, Gutenberg-compatible articles strictly from an **approved** `ContentBrief` revision (`project.approved_brief_id`), tracks AI usage/cost via `TaskRouter` + `UsageTracker`, and enforces immutable article revisions with explicit human-in-the-loop (HITL) approval.

## Canonical Gutenberg Block Schema (`blocks_json`)
`Article.blocks_json` stores a validated list of typed blocks (`backend/src/icpe/schemas/articles.py`):
- `core/heading`: `{ "type": "core/heading", "level": 2 | 3 | 4, "content": "..." }`
- `core/paragraph`: `{ "type": "core/paragraph", "content": "..." }`
- `core/list`: `{ "type": "core/list", "ordered": bool, "items": ["..."] }`
- `core/quote`: `{ "type": "core/quote", "content": "...", "citation": "..." }`
- `core/code`: `{ "type": "core/code", "content": "...", "language": "..." }`
- `core/separator`: `{ "type": "core/separator", "style": "default" | "wide" | "dots" }`

`serialize_gutenberg_blocks()` (`backend/src/icpe/services/gutenberg.py`) deterministically serializes `blocks_json` into HTML-escaped WordPress Gutenberg block comments (`serialized_html`) and `compute_word_count()` computes `word_count`.

## Revision & Approval Semantics
- Every `Article` row is **immutable** (`uq_articles_project_version` on `(project_id, version)`). Concurrent `generate_article` and `update_article` calls serialize version allocation via `SELECT ... FOR UPDATE` on `content_projects` (`get_project_for_update`), and duplicate-key conflicts map to `ValidationConflictError` (`409 Conflict`).
- `POST /api/v1/projects/{project_id}/articles/generate` (`EDITOR_ROLES`) requires `project.approved_brief_id` to reference an `approved` brief with `eligible_for_production = True` (otherwise `409 Conflict`).
- `PATCH /api/v1/projects/{project_id}/articles/{article_id}` (`EDITOR_ROLES`) creates a **new** `draft` revision (`ready_for_handoff = False`, `cost_basis = "unknown"`) without mutating prior revisions.
- `POST /api/v1/projects/{project_id}/articles/{article_id}/submit` (`EDITOR_ROLES`) transitions `draft`/`rejected` → `pending_approval`.
- `POST /api/v1/projects/{project_id}/articles/{article_id}/decide` (`EDITOR_ROLES`: `owner`, `admin`, `editor`; consistent with ICPE's existing CP-01 and Intelligence approval policy where `viewer` is read-only `403` and editors/admins may submit and approve) approves or rejects a `pending_approval` revision. Approving sets `ready_for_handoff = True` on that exact revision, clears `ready_for_handoff` on any previously approved revision (enforced by partial unique index `uq_articles_one_ready_per_project`, while preserving historical `approved` status and audit trail), and updates `content_projects.approved_article_id`. Rejecting an older revision leaves any currently approved revision's `ready_for_handoff` and `approved_article_id` untouched.

## Security & Tenant Isolation
- `articles` enforces `FOR ALL` PostgreSQL RLS (`articles_tenant_isolation`) and composite foreign keys to `content_projects (id, tenant_id, site_id)`, `content_briefs (id, project_id, tenant_id)`, and `sites (id, tenant_id)`.
- `content_projects.approved_article_id` enforces a composite FK `(approved_article_id, id, tenant_id)` → `articles (id, project_id, tenant_id)`.
