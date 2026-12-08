# ADR-013: CP-07 Human Approval Synchronization, `wp_draft_gate` and Recovery

- **Status:** Accepted for Contract Freeze (CP07-PR1) — Pending Principal Architect Review
- **Date:** 2026-12-08
- **Related:** [CP-07 Blueprint](../architecture/content-production-cp07.md), [ADR-008](ADR-008-async-worker-and-idempotent-drafts.md)

## Context

ICPE already enforces human approval gates in `ContentProjectService.decide_brief`, `ArticleService.decide_article`, `SeoEnrichmentService.decide_links`, `SeoEnrichmentService.decide_enrichment`, and `ApprovalService.decide_recommendation`. Audit confirmed all 5 methods accept a shared `AsyncSession` and call `flush()` (never `commit()`), while their route handlers call `await db.commit()`.

## Decision

1. **Acyclic Service Composition:** `API Routers → WorkflowApprovalService → Domain Services`. Domain services never import `WorkflowApprovalService`.
2. **Single Atomic Approval Transaction:**
   - `POST /api/v1/workflow-approvals/{approval_id}/decision` locks `workflow_approval_requests` (`FOR UPDATE`), validates `status == 'pending'`, `expected_version`, and `required_role`, delegates to the domain `decide_*` service (or `wp_draft_gate`) in the **same `AsyncSession`**, transitions `workflow_runs` / `workflow_step_runs` / `workflow_dispatch` / `workflow_events`, and commits once.
   - Existing domain `/decide` routes call `domain_svc.decide_*(db, ...)` followed by `workflow_approval_svc.sync_from_domain_decision(db, ...)` in the **same `AsyncSession`** before `await db.commit()`.
3. **Correlation, Concurrency, Role Mapping & Expiry:**
   - Partial unique index `UNIQUE (tenant_id, target_type, target_id) WHERE status = 'pending'` guarantees at most one pending workflow approval per domain target. `sync_from_domain_decision` locks matching rows (`FOR UPDATE`): `0` matches = standalone domain decision (no-op); `1` match = atomic sync; `>1` matches = fail closed (`409 Conflict`).
   - Role mapping aligns with `icpe.security.auth`: `required_role = "editor"` permits `EDITOR_ROLES` (`owner`, `admin`, `editor`); `required_role = "admin"` permits `ADMIN_ROLES` (`owner`, `admin`); `required_role = "owner"` permits `("owner",)` only.
   - `FOR UPDATE` + `expected_version` returns `409 Conflict` on duplicate/stale decisions. Cancelling or failing a run atomically marks pending approvals `cancelled`. Editing an approved artifact invalidates downstream approvals.
   - **Expiration Policy:** Default `72h` TTL (`expires_at = requested_at + 72h`). `WorkflowCoordinatorWorker.reconcile_expired_approvals()` (`60s` reconcile) and lazy check on `/decision` transition expired requests `pending → expired` (never auto-approve), step/run to `requires_attention` (`approval_expired`), and append `workflow_events` (`approval.expired`). Operators recover via `POST /workflow-runs/{id}/recover` (`reopen_approval`, issuing a fresh `pending` approval) or cancel.
4. **`wp_draft_gate` & Preflight Sequence:**
   - `WpPreflightService.run_preflight(...)` executes **outside** transactions holding row locks.
   - A short transaction (`FOR UPDATE`) revalidates pinned `article_version`, `seo_version`, approval state, and preflight pass before transitioning to `queued` and dispatching `WordPressPublishService.enqueue_create_draft(..., confirm_draft_only=True)`.
   - Public WordPress publishing remains strictly out of scope.

## Consequences

- Zero split-brain between `/workflows` approvals and `/production` / `/seo` / `/keywords` approvals, with zero duplicated domain approval logic.
