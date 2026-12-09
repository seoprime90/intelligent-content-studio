# CP-07 Workflow Operations & Incident Runbooks

- **Implementation Baseline:** `678269d` (`CP07-PR0` through `CP07-PR6b` merged)
- **Feature Flag Invariant:** `CP07_WORKFLOWS_ENABLED=false` by default (`backend/src/icpe/config.py`); `CP07_N8N_ENABLED` is not defined/enabled; public WordPress publishing remains disabled.
- **Related Docs:** [worker-runtime.md](worker-runtime.md), [content-production-cp07.md](../architecture/content-production-cp07.md), [ADR-011](../adr/ADR-011-cp07-workflow-state-and-execution.md), [ADR-013](../adr/ADR-013-cp07-human-approval-and-recovery.md)

---

## 1. Authority, Permissions & Safety Model

Every procedure below strictly separates **Read-Only Diagnostics** from **State-Changing / Destructive Actions**:

| Tier | Allowed Operators | Mechanism | Approval Gate |
| :--- | :--- | :--- | :--- |
| **Read-Only Diagnostics** | On-call engineer / `ALL_ROLES` | Worker `/livez`, `/readyz`, `GET /api/v1/workflow-runs*`, `icpe_mcp_readonly` SQL `SELECT` | None |
| **API Control Actions** | `EDITOR_ROLES` (`owner`, `admin`, `editor`) | `POST /api/v1/workflow-runs/{id}/pause\|resume\|cancel` (`expected_version`) | Standard incident ticket; RBAC-enforced |
| **API Operator Recovery** | `ADMIN_ROLES` (`owner`, `admin`) / `EDITOR_ROLES` (WP resolve) | `POST /api/v1/workflow-runs/{id}/recover` (`ADMIN_ROLES`, `expected_version`), `POST /api/v1/wordpress/jobs/{id}/resolve` (`EDITOR_ROLES`) | Explicit operator verification |
| **High-Risk / Destructive** | Infrastructure / DB Admin | Feature-flag toggles (`CP07_WORKFLOWS_ENABLED`), direct SQL on `workflow_dispatch` / `workflow_checkpoints`, DB restore | **Explicit Product Owner approval required** |

> [!CAUTION]
> **Prohibited Operations:**
> - **Never** run destructive `alembic downgrade` once live workflow data exists; rollback uses `CP07_WORKFLOWS_ENABLED=false` + forward-fix migrations.
> - **Never** manually edit `BYTEA` blobs in `workflow_checkpoints` or `workflow_checkpoint_writes`.
> - **Database Role Note:** `icpe_mcp_readonly` has `SELECT` on tenant-scoped workflow tables (`workflow_definitions`, `workflow_definition_versions`, `workflow_runs`, `workflow_step_runs`, `workflow_approval_requests`, `workflow_events`) under RLS, and has **no** grant on `workflow_dispatch`, `workflow_checkpoints`, or `workflow_checkpoint_writes`.

---

## 2. Operational Parameters (Verified Defaults)

- **Coordinator Worker (`WorkflowCoordinatorWorker`):**
  - Lease duration: `120s` | Heartbeat interval: `30s`
  - Dispatch poll interval: `15.0s` | Reconciliation interval: `60.0s`
  - Lock timeout: `5000ms` | Max transient retries per step: `3`
  - Graceful drain timeout (`WorkerRunner`): `30.0s` (`--drain-timeout`)
  - Redis wakeup channel: `icpe:workflow:wakeup` (untrusted hint only)
- **Approval TTL:** `72` hours (`expires_at = requested_at + 72h`)

---

## 3. Runbooks

### 3.1 Coordinator Startup, Shutdown & Health Checks

- **Preconditions:** PostgreSQL 17 reachable; `CP07_WORKFLOWS_ENABLED=true` (when enabled — worker no-ops safely when `false`).
- **Read-Only Diagnostics:**
  ```bash
  cd backend
  uv run icpe worker healthcheck --url http://127.0.0.1:8081/readyz
  ```
  - `GET /livez`: `200 OK` when event loop is healthy; `503` on fatal failure.
  - `GET /readyz`: Checks PostgreSQL `SELECT 1` only (Redis is **not** required for readiness). Returns `503` (`"status": "stopping"`) during shutdown.
- **State-Changing Action (Graceful Restart):**
  - Send `SIGTERM` to `icpe worker run workflow-coordinator`. `WorkerRunner` marks `/readyz` `503`, stops claiming new runs, and drains in-flight tasks up to `30.0s` before cancelling stragglers and disposing the SQLAlchemy engine.
  - Avoid `SIGKILL` unless the `30s` drain hangs; an ungraceful kill leaves active leases to expire after `120s`.

---

### 3.2 Stuck or Expired Worker Leases & Stale Fencing

- **Symptoms:** A `WorkflowRun` remains in `running` beyond `120s` after worker crash or `SIGKILL`, or logs show `Lost fencing` / `StaleFencingTokenError`.
- **Read-Only Diagnostics (Tenant-Scoped `icpe_mcp_readonly` or API):**
  - Via API (`ALL_ROLES`): `GET /api/v1/workflow-runs?status=running` and `GET /api/v1/workflow-runs/{run_id}/events`.
  - Via SQL (tenant session with `SET LOCAL app.current_tenant_id = '<tenant_id>'`):
    ```sql
    SELECT id, status, current_step_key, worker_id, fencing_token, lease_expires_at, attempt_count
    FROM workflow_runs
    WHERE status = 'running' AND lease_expires_at < NOW();
    ```
- **Automated Recovery (No Manual DB Edit):**
  - `WorkflowCoordinatorWorker.reconcile_once()` runs every `60.0s`, reclaims expired leases (`retry_scheduled` with exponential backoff up to `max_retries=3`, or `requires_attention` / `failed` when exhausted), and increments `fencing_token` on next claim.
  - Stale workers holding an old `(worker_id, fencing_token)` are automatically rejected by `fenced_update_run` and `StaleFencingTokenError`.
- **State-Changing Action (If Worker Process Is Hung):**
  - Restart the hung worker container via `SIGTERM` (Section 3.1). Do not manually clear `worker_id` or `fencing_token` in SQL.

---

### 3.3 Workflow Stuck in `waiting_external`

`WorkflowCoordinatorWorker.reconcile_external_jobs()` reconciles two external wait paths every `60.0s`:

1. **`media_readiness` (`MediaAsset` + `WordPressMediaSyncJob` / `WordPressMediaMapping`):**
   - **Read-Only Diagnostics:** Inspect `GET /api/v1/workflow-runs/{run_id}` (`steps` where `step_key = 'media_readiness'`) and `GET /api/v1/media` / `GET /api/v1/wordpress/media-jobs/{job_id}`.
   - Verify `media-process` and `wp-media-sync` workers are healthy (`/readyz` `200`).
   - Reconciler requires `ContentProject.approved_article_id` and `WpPreflightReport.article_id` to match under lock; otherwise it fails closed without queueing.
2. **`wp_draft_create` (`WordPressSyncJob` via `domain_job_id`):**
   - **Read-Only Diagnostics:** Read `domain_job_id` from `GET /api/v1/workflow-runs/{run_id}`, then inspect `GET /api/v1/wordpress/jobs/{job_id}`.
   - Verify `wp-sync` worker is healthy (`/readyz` `200`).
   - Terminal job mapping: `completed` -> run `completed`; `partial_failure` / `requires_attention` / `preflight_failed` -> run `requires_attention`; `failed` -> run `failed`; `cancelled` -> run `cancelled`.
- **State-Changing Action (`EDITOR_ROLES`):**
  - If the underlying `WordPressSyncJob` is in `requires_attention`, resolve it via `POST /api/v1/wordpress/jobs/{job_id}/resolve` (`EDITOR_ROLES`); if `failed`, retry via `POST /api/v1/wordpress/jobs/{job_id}/retry` (`EDITOR_ROLES`; note `partial_failure` cannot be retried via `/retry` and returns `409 Conflict`), or cancel the workflow via `POST /api/v1/workflow-runs/{run_id}/cancel` (`EDITOR_ROLES`, `expected_version`).

---

### 3.4 Workflows in `requires_attention` (Including `approval_expired`)

- **Read-Only Diagnostics:**
  - `GET /api/v1/workflow-runs?status=requires_attention`
  - `GET /api/v1/workflow-runs/{run_id}` and `GET /api/v1/workflow-runs/{run_id}/events`
  - Inspect `error_code` (e.g., `approval_expired`, `approval_target_conflict`, `media_readiness_failed`, `wp_media_requires_attention`, `ambiguous_external_write`, `checkpoint_corrupted`).
- **State-Changing Recovery (`ADMIN_ROLES` only):**
  - After resolving the underlying blocker (or deciding to abort), call:
    ```text
    POST /api/v1/workflow-runs/{run_id}/recover
    Body: {"action": "reopen_approval" | "cancel", "expected_version": <int>, "reason": "..."}
    ```
  - `reopen_approval` issues fresh `pending` approval(s) with a new `72h` TTL. `cancel` transitions the run and dispatch to `cancelled`.

---

### 3.5 Checkpoint Corruption (`checkpoint_corrupted`)

- **Behavior:** `TenantPostgresCheckpointSaver.aget_tuple()` raises `CheckpointCorruptionError` if `checkpoint_blob`, `metadata_blob`, or `value_blob` fails deserialization. The coordinator fences and quarantines the run (`status = "requires_attention"`, `error_code = "checkpoint_corrupted"`, `dispatch_status = "cancelled"`, event `workflow.run.checkpoint_corrupted`) so it never crash-loops.
- **Read-Only Diagnostics:**
  - `GET /api/v1/workflow-runs/{run_id}` and `GET /api/v1/workflow-runs/{run_id}/events` (confirm `error_code = "checkpoint_corrupted"`).
- **State-Changing Recovery (`ADMIN_ROLES`):**
  - **Do not** attempt to edit `workflow_checkpoints` or `workflow_checkpoint_writes`.
  - Cancel the quarantined run via `POST /api/v1/workflow-runs/{run_id}/recover` with `{"action": "cancel", "expected_version": <int>, "reason": "checkpoint_corrupted"}`.
  - Start a new run (`POST /api/v1/workflow-runs`, `EDITOR_ROLES`) with a fresh `idempotency_key`.

---

### 3.6 Redis Outage

- **Impact:** Redis is an untrusted wakeup hint (`icpe:workflow:wakeup`) only. `WordPressWakeupBus.publish_wakeup()` logs and returns `False` on `RedisError`. `workflow-coordinator` `/readyz` remains `200 OK` and continues claiming and reconciling via PostgreSQL polling (`15.0s` poll, `60.0s` reconcile).
- **Read-Only Diagnostics:** Verify Redis connectivity (`ping` / container health) and confirm coordinator `/readyz` is `200 OK`.
- **State-Changing Action:** Restore the Redis service. No workflow state is lost or duplicated.

---

### 3.7 PostgreSQL Unavailability or Lock Contention

- **Impact:** PostgreSQL is the canonical state store. When PG17 is unreachable, `/readyz` returns `503 Service Unavailable`. Transient `OperationalError` / `DBAPIError` (including `5000ms` `lock_timeout` / `LockNotAvailableError`) rolls back cleanly without partial mutations.
- **Read-Only Diagnostics:** Check `/readyz` (`503`), PostgreSQL health/connections, and coordinator logs for `lock timeout` or connection errors.
- **State-Changing Action:** Restore PostgreSQL / connection pool health. Workers automatically resume polling once PG17 recovers. Any direct DB intervention requires **explicit Product Owner approval**.

---

### 3.8 Safe Workflow Shutdown & Feature-Flag Disablement

- **Preconditions:** **Explicit Product Owner approval** is required before changing `CP07_WORKFLOWS_ENABLED` in staging or production.
- **Configuration & Process Behavior (Verified in Code):**
  - `get_settings()` (`backend/src/icpe/config.py`) uses `@lru_cache`; there is **no** hot-reload of `CP07_WORKFLOWS_ENABLED`. A process restart is required for the new value to take effect.
  - Sending `SIGTERM` to `workflow-coordinator` triggers `WorkerRunner` graceful shutdown: `/readyz` returns `503` (`"status": "stopping"`), `process_once()` stops claiming new runs (`self._stopping = True`), and in-flight tasks drain up to `--drain-timeout` (`30.0s`) before stragglers are cancelled.
- **Read-Only Diagnostics:**
  - Check active runs via `GET /api/v1/workflow-runs?status=running`, `status=waiting_approval`, and `status=waiting_external`.
- **Safe Shutdown Sequence (Verified Order):**
  1. **Gracefully drain and stop `workflow-coordinator` first** via `SIGTERM` so in-flight steps finish within the `30.0s` drain window without claiming new runs.
  2. **Restart the API (and keep `workflow-coordinator` stopped or restart it) with `CP07_WORKFLOWS_ENABLED=false`.**
     - API `/api/v1/workflows*`, `/api/v1/workflow-runs*`, and `/api/v1/workflow-approvals*` fail closed with `404`.
     - Domain `/decide` routes skip workflow sync (`execute_with_optional_workflow_sync` becomes pass-through).
     - `WorkflowCoordinatorWorker` no-ops on `process_once()`, `reconcile_once()`, and wakeup messages.
  3. **Limitation / Escalation:** If an in-flight run exceeds the `30.0s` drain and is cancelled by `WorkerRunner`, its `120s` lease remains until expiry, and any `waiting_approval` / `waiting_external` runs remain parked in PostgreSQL. Escalate to the Engineering Manager / Product Owner before re-enabling or running manual recovery.
  4. **Never** run destructive `alembic downgrade` on live workflow data; use forward-fix migrations instead.
