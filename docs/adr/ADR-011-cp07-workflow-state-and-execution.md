# ADR-011: CP-07 Workflow State, Checkpointing and Execution Ownership

- **Status:** Accepted for Contract Freeze (CP07-PR1) — Pending Principal Architect Review
- **Date:** 2026-12-08
- **Related:** [CP-07 Blueprint](../architecture/content-production-cp07.md), [ADR-008](ADR-008-async-worker-and-idempotent-drafts.md), [ADR-010](ADR-010-media-processing-and-wordpress-media-sync-workers.md), [Checkpointer PoC Report](../architecture/cp-07/CP07-PR1-Checkpointer-PoC-Report.md)

## Context

ICPE enforces `ENABLE` + `FORCE ROW LEVEL SECURITY` (`app.current_tenant_id`), `NOBYPASSRLS` runtime roles (`icpe_app_runtime`), composite tenant-aware foreign keys, and Alembic-only DDL. Upstream `langgraph-checkpoint-postgres` (`AsyncPostgresSaver`) creates global un-tenanted tables via runtime `setup()`, conflicting with ICPE's security and migration model.

## Decision

1. **PostgreSQL Canonical State + LangGraph Runtime:** PostgreSQL owns `workflow_definitions`, `workflow_definition_versions`, `workflow_runs`, `workflow_step_runs`, `workflow_approval_requests`, `workflow_events`, and `workflow_dispatch`. LangGraph (`langgraph==1.0.5`) runs inside `workflow-coordinator` supervised by `CP07-PR0`'s `WorkerRunner`. Redis (`icpe:workflow:wakeup`) is an untrusted wakeup hint only.
2. **ICPE `TenantPostgresCheckpointSaver(BaseCheckpointSaver)`:** Rather than adapting upstream `AsyncPostgresSaver`, ICPE implements `TenantPostgresCheckpointSaver` bound to a single `(tenant_id, run_id)` and backed by Alembic-owned `workflow_checkpoints` and `workflow_checkpoint_writes` (`ENABLE` + `FORCE RLS`, `CHECK (thread_id = tenant_id || ':' || run_id)`, composite FK `(run_id, tenant_id) -> workflow_runs(id, tenant_id) ON DELETE CASCADE`, `metadata_type` column for `JsonPlusSerializer` msgpack/json fidelity, zero runtime DDL). Both the saver and DB `CHECK` constraint reject same-tenant cross-run `thread_id` reuse.
3. **State Minimization & Payload Guardrails:** Graph state stores only IDs, version numbers, cursors, and bounded error codes; `_SENSITIVE_KEYS` and payloads exceeding `65,536` bytes (`64 KB`) are rejected before persistence.
4. **Leases, Fencing & `waiting_external` Parking:** Claim via `FOR UPDATE SKIP LOCKED`, `120s` lease / `30s` heartbeat, `fencing_token` checked on every canonical write. When awaiting CP-04/05 jobs, the coordinator parks the run in `waiting_external` and releases DB locks/leases.
5. **Reconciliation & Recovery:** Expired leases, stale dispatch rows, and checkpoint/run divergence transition ambiguous external writes to `requires_attention` rather than blindly retrying.

## Consequences

- Zero runtime DDL or cross-tenant checkpointer tables; `icpe_app_runtime` (`NOBYPASSRLS`) and `icpe_mcp_readonly` boundaries remain intact.
- `langgraph` is **not** added to `backend/pyproject.toml` until `CP07-PR3` implementation authorization.
