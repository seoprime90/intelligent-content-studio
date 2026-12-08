# CP07-PR1 Checkpointer Compatibility Proof Report

- **Date:** 2026-12-08
- **Pinned Versions Tested (Isolated `/tmp/lg-poc-venv`):** `langgraph==1.0.5`, `langgraph-checkpoint==3.0.1`, `sqlalchemy==2.1.10`, `asyncpg`
- **Database:** PostgreSQL 17 (`localhost:5433/icpe_test`) using non-owner `NOBYPASSRLS` role (`icpe_poc_runtime`)
- **Production Dependency Impact:** Zero changes to `backend/pyproject.toml` or `backend/uv.lock`
- **Reproducible Harness:** [`poc/test_langgraph_checkpointer_poc.py`](poc/test_langgraph_checkpointer_poc.py) | Setup & Run Guide: [`poc/README.md`](poc/README.md)

## 1. Verified Scenarios & Observed Results (`1 passed`)

| # | Scenario | Result | Observed Evidence |
| :--- | :--- | :--- | :--- |
| **1** | `StateGraph` + `interrupt()` + `Command(resume=True)` | **PASSED** | Graph paused at `approval_gate` (`__interrupt__`), persisted checkpoint, and resumed to `END`. |
| **2** | Crash recovery (fresh saver instance) | **PASSED** | Fresh `TenantPostgresCheckpointSaver` + compiled graph resumed from `approval_gate` without re-executing `step_one`. |
| **3** | Save / load / list (`aput`, `aget_tuple`, `alist`) | **PASSED** | `alist` returned ≥ 3 ordered checkpoints; `aget_tuple` restored latest `channel_values` and `parent_config`. |
| **4** | Pending writes (`aput_writes`) | **PASSED** | Intermediate task writes persisted with `ON CONFLICT DO NOTHING` idempotency. |
| **5** | Concurrent execution | **PASSED** | Parallel `ainvoke` + `aput_writes` across distinct runs succeeded without deadlock or bleed. |
| **6** | `FORCE RLS` + `NOBYPASSRLS` tenant isolation | **PASSED** | Cross-tenant `thread_id` rejected before DB; direct SQL under tenant B returned `0` rows for tenant A. |
| **6b** | Same-tenant cross-run `thread_id` reuse (negative) | **PASSED** | `TenantPostgresCheckpointSaver` raised `PermissionError`; raw SQL `INSERT` using another run's `thread_id` raised `IntegrityError` (`CHECK (thread_id = tenant_id || ':' || run_id)`). |
| **7** | Alembic-only DDL | **PASSED** | `icpe_poc_runtime` holds `USAGE` + `SELECT/INSERT/UPDATE/DELETE` only (`CREATE` denied); `setup()` performs zero DDL. |
| **8** | Sensitive key & `64 KB` payload limits | **PASSED** | Sensitive keys in `channel_values`, `metadata`, and pending-write `channel`/`value` raised `ValueError`; `> 64 KB` checkpoint/metadata blobs raised `ValueError`. |
| **9** | Retention (`adelete_thread` / `ON DELETE CASCADE`) | **PASSED** | `adelete_thread` removed tenant-scoped checkpoints; `aget_tuple` returned `None`. |

## 2. Sensitive-Data Validation Scope

- **Validated (Mirrors `icpe.security.network._SENSITIVE_KEYS`):**
  - Exact 10-key canonical set: `authorization`, `proxy-authorization`, `cookie`, `set-cookie`, `app_password`, `password`, `secret`, `token`, `api_key`, `x-wp-nonce` (mirrored inline in the isolated PoC so it has zero `icpe` package imports).
  - `checkpoint["channel_values"]` (recursive dict/list/tuple scan, max depth `20`).
  - `metadata` (recursive scan with the same key & depth guard; legitimate LangGraph keys `source`, `step`, `parents`, `writes`, etc. are permitted).
  - Pending-write `channel` name and `value` payload in `aput_writes`.
  - Combined `checkpoint_blob + metadata_blob` size `<= 65,536` bytes (`64 KB`) in `aput`, and `value_blob <= 65,536` bytes in `aput_writes`.
- **Intentionally Excluded:**
  - LangGraph internal version maps (`channel_versions`, `versions_seen`) and structural metadata keys (`source`, `step`, `parents`) that do not carry user/credential values.

## 3. Critical Implementation Findings Captured in Frozen Schema

1. **`metadata_type` Column Required:** `JsonPlusSerializer.dumps_typed(metadata)` returns `('msgpack', bytes)` rather than `'json'`. `workflow_checkpoints` must include `metadata_type TEXT NOT NULL` alongside `metadata_blob BYTEA NOT NULL`.
2. **`asyncpg` Nullable Parameter Cast:** In `alist`, optional `:before_cid` requires explicit `CAST(:before_cid AS TEXT) IS NULL` to avoid `asyncpg.exceptions.AmbiguousParameterError`.

## 4. PoC Evidence vs. Limitations (Not Production Code)

- **What This PoC Proves:**
  - `BaseCheckpointSaver` API compatibility with `langgraph==1.0.5` / `langgraph-checkpoint==3.0.1` for `StateGraph`, `interrupt()`, `Command(resume=...)`, `aput_writes`, and crash recovery.
  - That an Alembic-owned, `FORCE RLS` + `CHECK (thread_id = tenant_id || ':' || run_id)` schema works cleanly under a `NOBYPASSRLS` PostgreSQL 17 role without runtime `setup()` DDL.
- **What This PoC Does NOT Prove:**
  - Production throughput, connection-pool contention, or multi-worker lease/fencing races under `WorkerRunner`.
  - Full V1 content workflow orchestration with real CP-04/CP-05 domain services (`WordPressSyncWorker`, `MediaProcessingWorker`, `WpPreflightService`).
  - Alembic `0014_cp07_workflow_core` up/down integration or `AUTH-08` pre-launch security gates.
- **Test-Only Components:**
  - `docs/architecture/cp-07/poc/test_langgraph_checkpointer_poc.py`, `/tmp/lg-poc-venv`, temporary `poc_workflow_*` tables, and `icpe_poc_runtime` are **strictly test-only artifacts**.
- **Explicit Disclaimer:**
  - **This PoC is NOT production-ready code** and **does not replace** `CP07-PR2` (Alembic migration, ORM, RLS, API tests) or `CP07-PR3` (production `TenantPostgresCheckpointSaver`, coordinator worker, crash/recovery, and security integration tests).
