# CP-07: Configurable Content Workflows — Technical Architecture Blueprint v1.0 (PROPOSAL)

- **Status:** Proposed — Product Owner architecture review required; implementation not authorized.
- **Date:** 2026-12-08
- **Base `main` SHA:** `5c3d83adb76fd8a5dbdc3bb1be2d60ed1a5571e7` (Phase 3B documentation sync PR #50).
- **Prerequisites:** CP-01 through CP-06 completed; CP-04 WordPress draft-only publisher; CP-05 Media Library; CP-06 workspace and reporting.
- **Related decisions:** [ADR-008](../adr/ADR-008-async-worker-and-idempotent-drafts.md), [ADR-010](../adr/ADR-010-media-processing-and-wordpress-media-sync-workers.md), [ADR-011](../adr/ADR-011-cp07-workflow-state-and-execution.md), [ADR-012](../adr/ADR-012-cp07-n8n-trust-boundary.md), [ADR-013](../adr/ADR-013-cp07-human-approval-and-recovery.md).

## 1. Evidence and Baseline

Verified against the repository on the stated baseline:
- `src/routes/workflows.tsx` is a `PlaceholderPage`, not a workflow implementation; navigation already exposes `/workflows`.
- `backend/pyproject.toml` includes Redis but no LangGraph dependency.
- `docker-compose.dev.yml` defines PostgreSQL, Redis, and MinIO; no n8n service.
- `backend/src/icpe/workers/wp_sync_worker.py` and `backend/src/icpe/workers/wp_media_sync_worker.py` implement independent PostgreSQL-backed WordPress workers.
- `backend/src/icpe/services/media_service.py` contains `MediaProcessingWorker` and `MediaRetentionSweeper`.
- Migration `backend/alembic/versions/0010_cp05_media_library.py` already defines separate media job and dispatch tables.
- ADR-010's header still says "Implementation Not Started" although relevant implementation exists; reconcile the documentary status and confirm process supervision/deployment before using worker patterns as an operational guarantee.
- No CP-07-specific blueprint or open CP-07 issue was located in the inspection. This is a proposal, not an assertion that all runtime entrypoints or production deployments were exhaustively audited.

## 2. Product Scope

**V1 goal:** Operators configure and run a bounded catalog of versioned content-production workflow templates, monitor progress, approve high-impact steps, and safely resume or recover failed executions.

**First template (proposed):** Keyword opportunity -> approved brief -> article generation -> SEO enrichment -> media preparation -> human review -> **WordPress draft only**.

**In scope:** versioned template selection/configuration; run initiation and status; deterministic step transitions; approved-domain service adapters; durable audit and checkpoints; pause/resume/cancel; retries and operator recovery; tenant/RBAC enforcement; controlled external automation via n8n; basic workflow UI.

**Out of scope V1:** unrestricted user-authored DAG builder; arbitrary Python/JS node execution; autonomous public WordPress publishing; cross-tenant workflows; direct n8n database writes; n8n as authoritative workflow engine; unconstrained dynamic tool execution; scheduled campaign automation unless separately approved.

**Scope constraint:** CP-07 orchestrates existing domain capabilities and must not bypass their approval/version invariants. Reuse CP-04 draft-only semantics and CP-05 media upload/verification rather than rebuilding them.

## 3. Architecture and Ownership

```mermaid
flowchart TD
  UI["/workflows UI"] --> API["FastAPI Workflow API (RBAC, tenant scope)"]
  API --> DB[("PostgreSQL: workflow definitions, runs, events, checkpoints, outbox")]
  API --> WAKE["Redis: untrusted wakeup hints"]
  WAKE --> W["Independent Workflow Worker"]
  DB --> W
  W --> LG["LangGraph: internal step orchestration"]
  LG --> AD["Domain adapters: Brief / Article / SEO / Media / WP Draft"]
  LG --> EXT["n8n Gateway: controlled external automation"]
  EXT --> N8N["n8n service (isolated credentials)"]
  N8N --> CB["Signed callback endpoint"]
  CB --> API
  AD --> DB
```

**System of record:** PostgreSQL workflow run rows, immutable definition versions, events and checkpoint records. LangGraph is the internal execution runtime, not an alternative authority for tenant access or domain persistence. Checkpoint storage must be PostgreSQL-backed or transactionally reconciled to canonical run state; an in-memory-only checkpointer is prohibited outside isolated tests. Redis is only a wakeup hint and may be lost without losing jobs. n8n owns external integration execution only; it does not own ICPE run state.

**Transaction rule:** enqueue/update canonical run state and outbox in one PostgreSQL transaction. Never hold row locks across LLM calls, MinIO I/O, n8n HTTP, or WordPress HTTP. Domain actions are called through existing services under tenant context; no direct mutations by generic graph nodes.

## 4. Proposed Data Contract (requires PR1 freeze)

The following names and columns are **proposals**, not implemented schema:
- `workflow_definitions`: `id, tenant_id, name, template_key, active_version, created_by, created_at`.
- `workflow_definition_versions`: `id, tenant_id, definition_id, version, graph_spec_json, config_json, schema_version, created_by, created_at`; immutable once used by a run.
- `workflow_runs`: `id, tenant_id, definition_version_id, project_id, status, current_step, input_snapshot_json, requested_by, started_at, finished_at, worker_id, fencing_token, lease_expires_at, next_retry_at, error_code, created_at, updated_at`.
- `workflow_run_steps`: `id, tenant_id, run_id, step_key, attempt, status, input_hash, output_ref_json, started_at, finished_at, error_code`; uniqueness scoped to run/step/attempt.
- `workflow_run_events`: `id, tenant_id, run_id, event_type, actor_type, actor_id, safe_details_json, created_at`; append-only.
- `workflow_approvals`: `id, tenant_id, run_id, step_key, requested_for_role, status, decision_actor_id, decision_at, expires_at, expected_run_version, approval_context_hash`.
- `workflow_dispatch`: global non-sensitive control-plane outbox `run_id, tenant_id, status, available_at, lease_expires_at` only; composite FK to tenant-scoped run; no domain payload or credentials; no `icpe_mcp_readonly` grant.
- `workflow_external_calls`: `id, tenant_id, run_id, step_key, provider, request_key, state, external_execution_id, callback_nonce_hash, expires_at, last_error_code`; no credentials.

**Isolation:** every domain table has composite tenant-aware FKs, `ENABLE/FORCE ROW LEVEL SECURITY`, least-privilege `icpe_app_runtime` grants, and tenant-scoped sessions. Control-plane outbox is the narrowly defined cross-tenant exception, matching ADR-008, with zero sensitive payloads. Every write must check `tenant_id`, run state/version, and fencing token as applicable. Define explicit retention and PII minimization for snapshots/events before schema freeze.

**Concurrency:** unique run-start idempotency key per tenant/template/version/project/explicit trigger; reject conflicting active runs for the same protected project operation (exact index to be frozen in PR1). Each step uses a deterministic key including tenant, run, step, attempt-independent business operation identity and approved artifact versions. Do not treat a fresh attempt as permission to repeat a non-idempotent external side effect.

## 5. State Machines

Run: `queued -> running -> waiting_approval | waiting_external | retry_scheduled | completed | failed | requires_attention | cancelled`. Waiting states may resume to `queued` after validation. `cancelling` may be introduced if cancellation is asynchronous. A run with an irreversible side effect must not be reported as cancelled until the outcome is reconciled.

Step: `pending -> running -> completed | waiting_approval | waiting_external | retry_scheduled | failed | requires_attention | skipped`.

**Worker:** claim due outbox rows, enter tenant context, lock canonical run using `FOR UPDATE SKIP LOCKED`, increment fencing token, set bounded lease, commit, then execute. Heartbeat while running; fenced state transitions; periodic poll and stale-dispatch reconciliation. External effects cannot be fully fenced by DB tokens: use remote idempotency/read-back where available; ambiguous outcomes transition to `requires_attention` with operator-led reconciliation and no blind retry.

**Checkpointing:** save stable step boundaries, immutable input/version references and execution cursor. Never serialize secrets into checkpoints. On resume validate tenant, permission, artifact version, approval context and pending external side effects; never silently upgrade a running workflow to a new template version.

## 6. Human Interaction and Authorization

A review gate is a persisted state transition, not a long-running HTTP request. The run pauses only dependent work; independent authorized work may continue. Approval records bind actor, role, exact action, content/SEO/media versions, workflow/run version and expiry. Denial, expiration and changed artifacts invalidate the pending approval. A new approval is required for changed material inputs. Default-deny on unknown or high-risk decisions; no auto-approval of WordPress publishing. The final WordPress operation remains **draft-only**, with CP-04 preflight, explicit approval, version pinning and remote read-back intact.

Proposed role policy (freeze with PO): owner/admin can configure templates and handle recovery; editor may start runs and approve content gates if permitted by tenant policy; viewer is read-only. Server-side RBAC always applies regardless of UI visibility.

## 7. n8n Trust Boundary

n8n is optional per-template and disabled by default until a tenant integration is explicitly configured. It is not allowed to read/write ICPE PostgreSQL or Redis directly, access internal tenant secrets, or invoke arbitrary workflow nodes. Use authenticated outbound requests via a dedicated gateway with egress allowlisting/SSRF controls, bounded payloads and scoped short-lived credentials. Callback endpoints require request authentication (signed body + timestamp + nonce/replay defense or equivalent strong authenticated mechanism), run/step correlation, tenant resolution from trusted server-side state, and idempotent deduplication. Never trust a tenant ID supplied by callback as authorization. Treat timeout after external dispatch as ambiguous; reconcile using external execution ID before retry. No n8n installation or public webhook exposure is authorized by this documentation PR.

## 8. API Contract (proposed)

- `GET /api/v1/workflows/templates` — allowed templates and versions.
- `GET /api/v1/workflows` / `POST /api/v1/workflows` — list/create tenant definitions (admin/owner for create).
- `GET /api/v1/workflows/{id}` — definition/version detail.
- `POST /api/v1/workflows/{id}/runs` — start with explicit idempotency key and approved inputs.
- `GET /api/v1/workflows/runs` / `GET /api/v1/workflows/runs/{run_id}` — tenant-filtered list/detail.
- `GET /api/v1/workflows/runs/{run_id}/events` — sanitized event timeline.
- `POST /api/v1/workflows/runs/{run_id}/cancel` — safe cancellation request.
- `POST /api/v1/workflows/runs/{run_id}/retry` — only retry eligible failed operations.
- `POST /api/v1/workflows/approvals/{approval_id}/decide` — approve/reject with expected version and approval-context hash.
- `POST /api/v1/integrations/n8n/callbacks` — dedicated authenticated callback endpoint, not public tenant-scoped action.

Freeze error shapes, pagination, 409 conflict semantics, RBAC matrix, idempotency headers, response redaction and OpenAPI/TypeScript contract before implementation. Routes above are not yet implemented.

## 9. Frontend V1

Replace `/workflows` placeholder with template catalog, run list, detail/timeline, approval queue and retry/recovery UI. Display explicit `waiting_approval`, `waiting_external`, `requires_attention`, `failed` and `cancelled` states. No demo fallback for authenticated API errors (DEF-CP06-01). Respect owner/admin/editor/viewer permissions; viewer cannot mutate. No visual arbitrary graph editor in V1.

## 10. Delivery Plan and Acceptance Gates

| PR | Deliverable | Dependency | Required gates |
| --- | --- | --- | --- |
| CP07-PR1 | Freeze architecture, ADRs, schema/API/state-machine contracts | PO approval of this proposal | Document review, security/tenant/RBAC review, CP-05 worker operations reconciliation |
| CP07-PR2 | Alembic schema, ORM, RLS, repositories, frozen API contracts | PR1 | Migration upgrade/downgrade, RLS isolation, concurrent enqueue/idempotency tests |
| CP07-PR3 | LangGraph adapter, checkpoint/run worker, service APIs | PR2 | Crash/reclaim/fencing, replay, approval waits, domain side-effect ambiguity tests |
| CP07-PR4 | Optional n8n gateway and callbacks | PR3 | HMAC/replay/SSRF/timeout/duplicate callback and tenant-crossing tests |
| CP07-PR5 | `/workflows` UI | PR2 contracts, PR3 API | RTL, RBAC, status/approval UX, API failure handling, Vitest |
| CP07-PR6 | E2E hardening and operations | PR3–PR5 | Integration suite, operational runbook, observability, load/recovery tests |

All PRs use isolated branches/worktrees, target `main`, and require passing existing Ruff, mypy, pytest, frontend lint/typecheck/test/build CI. CP07-PR1 is documentation/contract only; subsequent PRs require separate authorization after contract freeze.

## 11. Open Decisions for Product Owner

1. Approve **curated, versioned templates** for V1 rather than an arbitrary DAG builder?
2. Approve LangGraph as internal engine, PostgreSQL as canonical run/outbox state, Redis as hints, n8n as optional external automation?
3. Approve first template ending in **WordPress draft**, not publish?
4. Approve initial role matrix (owner/admin configure; editor run/approve within policy; viewer read-only)?
5. Approve n8n as optional and disabled by default until integration credentials/egress policy are configured?
6. Resolve checkpoint storage adapter/version compatibility, bounded retries/timeouts, worker deployment/process supervision, event retention and approval expiration during PR1 freeze.

**No code implementation, database migration, infrastructure deployment, or automatic publication is authorized by this proposal.**
