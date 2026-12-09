# ADR-013: CP-07 Human Approval Synchronization, `wp_draft_gate` and Recovery

- **Status:** Accepted (PR #53 Merged)
- **Date:** 2026-12-08
- **Related:** [CP-07 Blueprint](../architecture/content-production-cp07.md), [ADR-008](ADR-008-async-worker-and-idempotent-drafts.md)

## Context

ICPE already enforces human approval gates in `ContentProjectService.decide_brief`, `ArticleService.decide_article`, `SeoEnrichmentService.decide_links`, `SeoEnrichmentService.decide_enrichment`, and `ApprovalService.decide_recommendation`. Audit confirmed all 5 methods accept a shared `AsyncSession` and call `flush()` (never `commit()`), while their route handlers call `await db.commit()`.

## Decision

1. **Acyclic Service Composition:** `API Routers → WorkflowApprovalService → Domain Services`. Domain services never import `WorkflowApprovalService`.
2. **Single Atomic Approval Transaction & Canonical Lock Order:**
   - All approval, `/decide`, cancellation, and expiry paths enforce the canonical top-down lock hierarchy: `ContentProject (if project-scoped) → Target Domain Entity (if applicable) → WorkflowRun → WorkflowApprovalRequest rows (id ASC) → WorkflowStepRun rows (id ASC) → WorkflowDispatch` (using `populate_existing=True` and bounded `lock_timeout`).
   - `POST /api/v1/workflow-approvals/{approval_id}/decision` performs a non-locking lookup on `workflow_approval_requests` to resolve `(target_type, target_id, run_id)` (running `WpPreflightService.run_preflight()` outside locks for `wp_draft_gate`), acquires locks in canonical order, validates `status == 'pending'`, `expected_version`, `required_role`, and expiry, delegates to the domain `decide_*` service (or `wp_draft_gate` revalidation) in the **same `AsyncSession`**, transitions `workflow_approval_requests` / `workflow_step_runs` / `workflow_runs` / `workflow_dispatch` / `workflow_events`, and commits once at the route layer before publishing any Redis wakeup.
   - Existing domain `/decide` routes use two-phase synchronization (`prepare_domain_decision_sync` → `domain_svc.decide_*` → `apply_domain_decision_sync`) in the **same `AsyncSession`** before `await db.commit()`.
3. **Correlation, Multiple Approvals, Concurrency, Role Mapping & Expiry:**
   - Partial unique index `UNIQUE (tenant_id, target_type, target_id) WHERE status = 'pending'` guarantees at most one pending workflow approval per domain target. `prepare_domain_decision_sync` acquires domain locks first, then inspects pending approvals (`>1` = fail closed `409`; `1` = lock `WorkflowRun → WorkflowApprovalRequest`; `0` = check latest historical row and fail closed `409` if `cancelled`/`expired` so cancelled/expired workflows never convert silently into standalone decisions; `0` total = standalone domain decision).
   - **Multiple Pending Approvals:** Approving one request completes its step, but `WorkflowRun` remains `waiting_approval` (no dispatch update, no Redis wakeup) while any other `pending` approval exists in that run; `waiting_approval → queued` and dispatch/wakeup happen only when `0` pending approvals remain. Rejecting one approval rejects that approval, marks its step `failed`, cancels all sibling `pending` approvals and their active steps, marks the run `failed`, and cancels dispatch.
   - Role mapping aligns with `icpe.security.auth`: `required_role = "editor"` permits `EDITOR_ROLES` (`owner`, `admin`, `editor`); `required_role = "admin"` permits `ADMIN_ROLES` (`owner`, `admin`); `required_role = "owner"` permits `("owner",)` only.
   - `FOR UPDATE` + `expected_version` returns `409 Conflict` on duplicate/stale decisions. Cancelling a run locks `WorkflowRun` then all `pending` approvals (`id ASC`) and atomically marks them `cancelled`.
   - **Expiration Policy:** Default `72h` TTL (`expires_at = requested_at + 72h`). `WorkflowCoordinatorWorker.reconcile_expired_approvals()` (`60s` reconcile) and lazy check on `/decision` transition expired requests `pending → expired` (never auto-approve), their step(s) to `requires_attention` (`approval_expired`), sibling `pending` approvals and their active steps to `cancelled`, run to `requires_attention` (`version += 1`), dispatch to `cancelled`, and append `workflow_events` (`approval.expired`). Lazy expiry flushes and returns a structured `expired` result so the route commits the `expired`/`requires_attention` state before raising `409 Conflict`. Operators recover via `POST /workflow-runs/{id}/recover` (`reopen_approval`, issuing fresh `pending` approval(s)) or `cancel`.
4. **`wp_draft_gate` & Preflight Sequence:**
   - `WpPreflightService.run_preflight(...)` executes **outside** transactions holding row locks (`target_id = project.id`).
   - A short transaction in canonical lock order revalidates pinned `article_version`, `seo_version`, approval state, and preflight pass before transitioning to `queued` (when no pending approvals remain) and dispatching `WordPressPublishService.enqueue_create_draft(..., confirm_draft_only=True)`.
   - Public WordPress publishing remains strictly out of scope.

## Consequences

- Zero split-brain between `/workflows` approvals and `/production` / `/seo` / `/keywords` approvals, with zero duplicated domain approval logic.
