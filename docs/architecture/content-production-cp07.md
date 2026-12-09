# CP-07: Multi-Step Content Workflow Orchestration — Technical Architecture & Contract Freeze (v2.0)

- **Status:** Accepted (PR #53 Merged; CP07-PR2-A in progress)
- **Date:** 2026-12-08 (Synced: 2026-12-09)
- **Verified `main` Baseline:** `a3d0edcc6c5b8bf153be42d6049ce53fe21f34ea` (`CP07-PR1` merged in PR #53)
- **Prerequisites:** `CP-01`–`CP-06` completed; `CP07-PR0` merged (`icpe worker run`, `WorkerRunner`, `/livez` & `/readyz`, Compose worker profiles, reconciled `ADR-010`)
- **Related ADRs:** [ADR-008](../adr/ADR-008-async-worker-and-idempotent-drafts.md), [ADR-010](../adr/ADR-010-media-processing-and-wordpress-media-sync-workers.md), [ADR-011](../adr/ADR-011-cp07-workflow-state-and-execution.md), [ADR-012](../adr/ADR-012-cp07-n8n-trust-boundary.md), [ADR-013](../adr/ADR-013-cp07-human-approval-and-recovery.md)
- **Checkpointer PoC Evidence:** [CP07-PR1-Checkpointer-PoC-Report.md](cp-07/CP07-PR1-Checkpointer-PoC-Report.md)

---

## 1. Verified Baseline & Resolution of Review Findings

Verified on `origin/main` (`1b7626bdffb3fe94995300952e8a26a014eeef24`):
- `CP07-PR0` (#52) delivered `icpe.cli.worker` (`icpe worker run <wp-sync|wp-media-sync|media-process|media-retention|all>`), shared `WorkerRunner` with centralized signal ownership and bounded `30s` drain, loopback `/livez` & `/readyz`, Docker Compose `workers`/`workers-all` profiles, and reconciled `ADR-010`.
- All 5 existing domain `decide_*` methods (`ContentProjectService.decide_brief`, `ArticleService.decide_article`, `SeoEnrichmentService.decide_links`, `SeoEnrichmentService.decide_enrichment`, `ApprovalService.decide_recommendation`) accept a shared `AsyncSession`, call `flush()` + `event_bus.publish(...)` (no internal `commit()`), and are committed by their route handlers.
- `WpPreflightService.run_preflight(...)` is a deterministic PostgreSQL-read validator (zero network I/O); `WordPressPublishService.enqueue_create_draft(...)` enforces `confirm_draft_only=True`, preflight pass, deterministic idempotency key, and draft-only dispatch.
- `src/routes/workflows.tsx` is a `PlaceholderPage` registered in `src/config/navigation.ts`.

Resolved `CP-07` architecture review findings:
- **HIGH-01 (Checkpointer Persistence & RLS):** Resolved via `TenantPostgresCheckpointSaver(BaseCheckpointSaver)` backed by Alembic-owned `workflow_checkpoints` and `workflow_checkpoint_writes` (`ENABLE` + `FORCE RLS`, composite FK `(run_id, tenant_id)`), proven against `langgraph==1.0.5` and PostgreSQL 17 under `NOBYPASSRLS`.
- **HIGH-02 (Worker Operational Topology):** Resolved by merged `CP07-PR0` (#52); `CP07-PR3` will register `workflow-coordinator` in `WorkerRunner` and `icpe.cli.worker`.
- **HIGH-03 (Approval Consistency):** Resolved via acyclic `API → WorkflowApprovalService → Domain Services` composition sharing one outer `AsyncSession` transaction (`FOR UPDATE` + `expected_version` + `409 Conflict`).
- **HIGH-04 (Contract Freeze):** All schema, RLS, state machine, RBAC, API, and TypeScript contracts are frozen in §3–§8 and `src/types/workflows.ts` without runtime feature code or Alembic migrations in this PR.

---

## 2. Scope & Architecture Boundaries

- **V1 In Scope:** Versioned, curated templates (`content_v1_keyword_to_wp_draft`: `keyword → brief → article → SEO → media_readiness → wp_draft_gate → wp_draft_create`); run initiation, listing, step timeline, pause/resume/cancel, bounded retries, `requires_attention` recovery; unified approval sync; optional disabled-by-default n8n gateway; `/workflows` UI.
- **V1 Out of Scope:** Arbitrary user DAG builder; custom Python/JS execution; autonomous public WordPress publishing; direct n8n DB/Redis access; retrofitting CP-04/05 jobs into LangGraph.
- **Authoritative Ownership:** PostgreSQL owns canonical workflow state, template versions, approvals, audit events, and dispatch. LangGraph (`langgraph==1.0.5`) is the internal coordinator runtime. Redis is an untrusted wakeup hint only (`icpe:workflow:wakeup`).

---

## 3. Frozen Database & Migration Contract (`0014_cp07_workflow_core`, Deferred to `CP07-PR2`)

- **Down Revision:** `0013_cp06_workspace_settings` (Alembic-only DDL; zero runtime DDL).
- **All tenant-scoped tables** enforce `tenant_id` (`tenants.id`, `RESTRICT`), `UniqueConstraint("id", "tenant_id")`, composite `(..., tenant_id)` foreign keys, `ENABLE ROW LEVEL SECURITY`, `FORCE ROW LEVEL SECURITY` (`app.current_tenant_id`), `GRANT SELECT, INSERT, UPDATE, DELETE TO icpe_app_runtime`, and `GRANT SELECT TO icpe_mcp_readonly` (except dispatch & checkpoints).

| Table | Key Columns & Constraints (Frozen) |
| :--- | :--- |
| `workflow_definitions` | `id`, `tenant_id`, `template_key`, `name`, `current_version`, `enabled`, `created_at`, `updated_at`; `UNIQUE (tenant_id, template_key)`, `UNIQUE (id, tenant_id)`. *(V1 templates are code-defined/seeded per tenant on enablement.)* |
| `workflow_definition_versions` | `id`, `tenant_id`, `definition_id`, `version`, `graph_json` (immutable), `config_json`, `created_by`, `created_at`; `UNIQUE (id, tenant_id)` (`uq_wf_def_versions_id_tenant`), `UNIQUE (tenant_id, definition_id, version)`, `FK (definition_id, tenant_id)`. |
| `workflow_runs` | `id`, `tenant_id`, `definition_version_id`, `project_id`, `site_id`, `status`, `current_step_key`, `version` (`INTEGER NOT NULL DEFAULT 1`, optimistic lock), `idempotency_key`, `worker_id`, `fencing_token`, `lease_expires_at`, `attempt_count`, `next_retry_at`, `error_code`, `error_message`, `started_at`, `finished_at`, `created_at`, `updated_at`; `UNIQUE (tenant_id, idempotency_key)`, `UNIQUE (id, tenant_id)`, `FK (definition_version_id, tenant_id)`, `FK (project_id, tenant_id)`, `FK (site_id, tenant_id)`. |
| `workflow_step_runs` | `id`, `tenant_id`, `run_id`, `step_key`, `attempt`, `status`, `input_ref_json`, `output_ref_json`, `domain_job_id`, `error_code`, `started_at`, `finished_at`, `created_at`, `updated_at`; `UNIQUE (tenant_id, run_id, step_key, attempt)`, `FK (run_id, tenant_id) ON DELETE CASCADE`. |
| `workflow_approval_requests` | `id`, `tenant_id`, `run_id`, `step_key`, `target_type` (`brief` \| `article` \| `seo_links` \| `seo_enrichment` \| `recommendation` \| `wp_draft_gate`), `target_id`, `required_role` (`editor` \| `admin` \| `owner`), `status` (`pending` \| `approved` \| `rejected` \| `cancelled` \| `expired`), `version` (`INTEGER NOT NULL DEFAULT 1`), `approval_context_hash`, `requested_at`, `expires_at` (`NOT NULL`), `decided_by`, `decided_at`, `decision_reason`; `UNIQUE (tenant_id, run_id, step_key) WHERE status = 'pending'`, `UNIQUE (tenant_id, target_type, target_id) WHERE status = 'pending'` (guarantees unambiguous domain-to-workflow correlation), `FK (run_id, tenant_id) ON DELETE CASCADE`. |
| `workflow_events` | `id`, `tenant_id`, `run_id`, `step_key`, `event_type`, `actor_type`, `actor_id`, `details_json` (redacted via `_SENSITIVE_KEYS`), `created_at`; append-only, `FK (run_id, tenant_id) ON DELETE CASCADE`. |
| `workflow_dispatch` | Global control-plane index (ADR-008 exception): `run_id`, `tenant_id`, `status`, `available_at`, `lease_expires_at`; `PRIMARY KEY (run_id)`, `FK (run_id, tenant_id) REFERENCES workflow_runs(id, tenant_id) ON DELETE CASCADE`. `GRANT SELECT, INSERT, UPDATE, DELETE TO icpe_app_runtime` ONLY (**no** `icpe_mcp_readonly` grant). |
| `workflow_checkpoints` | `tenant_id`, `run_id`, `thread_id`, `checkpoint_ns`, `checkpoint_id`, `parent_checkpoint_id`, `type`, `checkpoint_blob` (`BYTEA`), `metadata_type`, `metadata_blob` (`BYTEA`), `created_at`; `PK (tenant_id, thread_id, checkpoint_ns, checkpoint_id)`, `CHECK (thread_id = tenant_id || ':' || run_id)` (binds `(tenant_id, thread_id)` to a single `run_id`), `FK (run_id, tenant_id) ON DELETE CASCADE`. **No** `icpe_mcp_readonly` grant. |
| `workflow_checkpoint_writes` | `tenant_id`, `run_id`, `thread_id`, `checkpoint_ns`, `checkpoint_id`, `task_id`, `idx`, `channel`, `type`, `value_blob` (`BYTEA`); `PK (tenant_id, thread_id, checkpoint_ns, checkpoint_id, task_id, idx)`, `CHECK (thread_id = tenant_id || ':' || run_id)`, `FK (run_id, tenant_id) ON DELETE CASCADE`. **No** `icpe_mcp_readonly` grant. |

*(Optional `n8n` integration registry and outbox tables are deferred to `CP07-PR4` migration `0015_cp07_n8n_integrations` so `0014` remains minimal and reversible pre-production.)*

---

## 4. Frozen State Machines, Leases & Operational Thresholds

- **Run Status:** `queued`, `running`, `waiting_approval`, `waiting_external`, `retry_scheduled`, `paused`, `completed`, `failed`, `requires_attention`, `cancelled`.
  - Terminal states (`completed`, `failed`, `requires_attention`, `cancelled`) are immutable except via explicit operator recovery creating a new retry/run.
  - `paused` is reachable from `queued | running | waiting_approval | waiting_external`; `resume` transitions `paused → queued` (re-enqueuing `workflow_dispatch`) after revalidating tenant, RBAC, and artifact versions; `cancel` transitions `paused → cancelled`.
- **Step Status:** `pending`, `running`, `completed`, `waiting_approval`, `waiting_external`, `retry_scheduled`, `failed`, `skipped`, `requires_attention`, `cancelled`.
- **Leases, Fencing & Operational Defaults (V1 Frozen Baselines):**
  - Lease duration: `120s`; heartbeat: `30s` (inherited from `ADR-008`).
  - Fencing: Every canonical state update asserts `WHERE id = :run_id AND tenant_id = :tid AND worker_id = :wid AND fencing_token = :token`.
  - Per-tenant max concurrent active runs: `10` (configurable upper bound).
  - Step execution timeout (non-external): `300s`; max transient retries per step: `3` (exponential backoff); ambiguous external writes never retry automatically → `requires_attention`.
  - Checkpoint & event retention default: `90` days for terminal runs (enforced via tenant-scoped sweep); max serialized checkpoint payload: `65,536` bytes (`64 KB`); `_SENSITIVE_KEYS` and raw HTML/media binaries strictly excluded from graph state.

---

## 5. Approval Consistency & WordPress Draft Gate (`wp_draft_gate`)

- **Acyclic Dependency Graph:** `API Routers → WorkflowApprovalService → {ContentProjectService, ArticleService, SeoEnrichmentService, ApprovalService, WpPreflightService, WordPressPublishService}`. Domain services never import workflow services.
- **Unified Transaction (`get_tenant_db`):**
  - Via `POST /api/v1/workflow-approvals/{approval_id}/decision`: performs a non-locking read on `workflow_approval_requests` to resolve `(target_type, target_id, run_id)` (and runs `WpPreflightService.run_preflight()` outside locks for `wp_draft_gate`), acquires row locks in canonical order (`ContentProject → Target Domain Entity → WorkflowRun → WorkflowApprovalRequest (id ASC) → WorkflowStepRun (id ASC) → WorkflowDispatch`, all with `populate_existing=True`), validates `status == 'pending'`, `version == expected_version`, `required_role`, and expiry, delegates to domain `decide_*` (or revalidates `wp_draft_gate`) in the **same `AsyncSession`**, updates approval/step/run/dispatch/events, commits once, then publishes Redis wakeup **only** if `should_wakeup` is true.
  - Via existing domain `/decide` routes (`projects.py`, `articles.py`, `seo.py`, `intelligence.py`): uses two-phase synchronization (`prepare_domain_decision_sync` → `domain_svc.decide_*` → `apply_domain_decision_sync`) in the **same `AsyncSession`** before `await db.commit()`.
  - Duplicate or stale decisions return `409 Conflict`. Cancelling or rejecting a run atomically marks pending sibling approvals `cancelled`.
- **Approval Consistency, Multiple Approvals, Correlation, Role Mapping & Expiry:**
  - **Unambiguous Correlation:** `UNIQUE (tenant_id, target_type, target_id) WHERE status = 'pending'` guarantees at most one pending workflow approval per domain target. `prepare_domain_decision_sync(...)` acquires domain locks first, then checks pending approvals (`>1` fails closed with `409`; `1` locks `WorkflowRun → WorkflowApprovalRequest`; `0` checks latest historical row and fails closed with `409` if `cancelled` or `expired` so cancelled/expired workflows are never silently converted into standalone decisions; `0` total rows = standalone domain decision).
  - **Multiple Pending Approvals in One Run:** When an approval is `approved`, the run remains `waiting_approval` (no `workflow_dispatch` update, no Redis wakeup) if any other `pending` approval remains in `workflow_approval_requests` for that `run_id`; `waiting_approval → queued` and dispatch/wakeup occur **only** when `0` pending approvals remain. Rejecting any approval marks that approval `rejected`, its step `failed`, all sibling `pending` approvals and their active steps `cancelled`, the run `failed`, and dispatch `cancelled`.
  - **Role Mapping (`auth.py`):** `required_role = "editor"` → `EDITOR_ROLES` (`owner`, `admin`, `editor`); `required_role = "admin"` → `ADMIN_ROLES` (`owner`, `admin`); `required_role = "owner"` → `("owner",)` only. `viewer` is always denied (`403`).
  - **Approval Expiry (Frozen V1 Policy):** Default TTL is `72` hours (`259,200s`, configurable within `[1h, 30d]`). `WorkflowCoordinatorWorker.reconcile_expired_approvals()` (every `60s`) and lazy check on `/decision` transition expired approvals `pending → expired` (never auto-approve), their step(s) `waiting_approval → requires_attention` (`approval_expired`), sibling `pending` approvals and their active steps → `cancelled`, run `waiting_approval → requires_attention` (`version += 1`), dispatch → `cancelled`, and append `workflow_events` (`approval.expired`, `actor_type = "system"`). Lazy expiry flushes in-session and returns a structured `expired` result so the route commits the `expired` / `requires_attention` state before returning `409 Conflict`. Recovery via `POST /workflow-runs/{id}/recover` (`reopen_approval`) creates fresh `pending` approval(s) with a fresh `72h` TTL, or operator cancels the run.
- **Canonical Lock-Order Contract (`CP07-PR2-B`):**
  - *Resolved canonical top-down lock order:* `ContentProject (if project-scoped) → Target Domain Entity (if applicable) → WorkflowRun → WorkflowApprovalRequest rows (id ASC) → WorkflowStepRun rows (id ASC) → WorkflowDispatch` (with `populate_existing=True` and bounded `lock_timeout`).
- **`wp_draft_gate` & WordPress Draft Sequence:**
  1. Run preflight (`WpPreflightService.run_preflight(...)`) **outside** transactions holding row locks (`target_type = 'wp_draft_gate'`, `target_id = project.id`).
  2. Open short transaction in canonical lock order (`ContentProject → WorkflowRun → WorkflowApprovalRequest → WorkflowStepRun → WorkflowDispatch`), revalidate `article_version`, `seo_version`, approval state, and preflight pass, update approval + transition run (to `queued` only if no pending approvals remain) + dispatch, and commit.
  3. Coordinator claims run and calls `WordPressPublishService.enqueue_create_draft(..., confirm_draft_only=True)` (draft-only invariant preserved in CP-04).

---

## 6. Frozen API & RBAC Contract

| Endpoint | Method | Role Gate | Optimistic Lock / Notes |
| :--- | :--- | :--- | :--- |
| `/api/v1/workflows` | `GET` | `ALL_ROLES` | List enabled versioned templates for tenant |
| `/api/v1/workflows/{definition_id}` | `GET` | `ALL_ROLES` | Read template + pinned version metadata |
| `/api/v1/workflow-runs` | `POST` | `EDITOR_ROLES` | Requires `idempotency_key`, `definition_id`, `version`, `project_id`, `site_id` |
| `/api/v1/workflow-runs` | `GET` | `ALL_ROLES` | Paginated tenant-filtered list (`status`, `project_id`, `site_id`) |
| `/api/v1/workflow-runs/{run_id}` | `GET` | `ALL_ROLES` | Run detail + step runs + active approvals |
| `/api/v1/workflow-runs/{run_id}/events` | `GET` | `ALL_ROLES` | Paginated redacted audit timeline |
| `/api/v1/workflow-runs/{run_id}/pause` | `POST` | `EDITOR_ROLES` | Requires `expected_version`; `409` on conflict |
| `/api/v1/workflow-runs/{run_id}/resume` | `POST` | `EDITOR_ROLES` | Requires `expected_version`; revalidates authz & artifacts |
| `/api/v1/workflow-runs/{run_id}/cancel` | `POST` | `EDITOR_ROLES` | Requires `expected_version`; cooperative cancel |
| `/api/v1/workflow-runs/{run_id}/recover` | `POST` | `ADMIN_ROLES` | `requires_attention` operator recovery only |
| `/api/v1/workflow-approvals/{approval_id}/decision` | `POST` | `EDITOR_ROLES` / `ADMIN_ROLES` | Enforces `required_role` + `expected_version` (`409` on stale/duplicate) |
| `/api/v1/integrations/n8n/callbacks/{integration_id}` | `POST` | HMAC + Nonce | Disabled by default (`CP07_N8N_ENABLED=false`); cannot approve or publish |

- **Feature Flags & Rollback Safety:** `CP07_WORKFLOWS_ENABLED=false` and `CP07_N8N_ENABLED=false` by default. Destructive `alembic downgrade` is prohibited once live workflow data exists; production rollback uses feature-flag disablement + forward-fix migrations.

---

## 7. Implementation PR Plan (Frozen)

- **`CP07-PR0`** *(Merged #52)*: Unified `icpe worker run` CLI, `WorkerRunner`, health probes, Compose profiles, `ADR-010`.
- **`CP07-PR1`** *(This PR)*: Architecture & Contract Freeze (`content-production-cp07.md`, `ADR-011`–`013`, Checkpointer PoC Report, `src/types/workflows.ts`, `project-status.md`).
- **`CP07-PR2`**: Migration `0014_cp07_workflow_core`, SQLAlchemy ORM, Pydantic schemas, repositories, `WorkflowService`, `WorkflowApprovalService`, API v1 routers, domain `/decide` sync hooks, RLS/idempotency/concurrency tests.
- **`CP07-PR3`**: Pin `langgraph==1.0.5`, `TenantPostgresCheckpointSaver`, V1 graph, `WorkflowCoordinatorWorker` (`icpe worker run workflow-coordinator`), `waiting_external` parking, crash/fencing/recovery tests.
- **`CP07-PR4`**: Migration `0015_cp07_n8n_integrations`, encrypted integration config, `SSRFNetworkBackend` outbox, HMAC + replay-protected callbacks.
- **`CP07-PR5`**: `/workflows` frontend (Persian RTL, `shouldUseDemoMode` gating, Vitest).
- **`CP07-PR6`**: Live-stack E2E, fault injection, runbooks.
