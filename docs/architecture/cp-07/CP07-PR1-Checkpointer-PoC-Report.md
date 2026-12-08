# CP07-PR1 Checkpointer Compatibility Proof Report

- **Date:** 2026-12-08
- **Pinned Versions Tested (Isolated `/tmp/lg-poc-venv`):** `langgraph==1.0.5`, `langgraph-checkpoint==3.0.1`, `sqlalchemy==2.1.10`, `asyncpg`
- **Database:** PostgreSQL 17 (`localhost:5433/icpe_test`) using non-owner `NOBYPASSRLS` role (`icpe_poc_runtime`)
- **Production Dependency Impact:** Zero changes to `backend/pyproject.toml` or `backend/uv.lock`
- **Reproducible Harness:** [`poc/test_langgraph_checkpointer_poc.py`](poc/test_langgraph_checkpointer_poc.py) | Setup & Run Guide: [`poc/README.md`](poc/README.md)

## Verified Scenarios & Observed Results (`1 passed in 0.43s`)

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
| **8** | Sensitive key & `64 KB` payload limits | **PASSED** | `app_password` key and `70,000`-byte blob both raised `ValueError` before DB write. |
| **9** | Retention (`adelete_thread` / `ON DELETE CASCADE`) | **PASSED** | `adelete_thread` removed tenant-scoped checkpoints; `aget_tuple` returned `None`. |

## Critical Implementation Findings Captured in Frozen Schema

1. **`metadata_type` Column Required:** `JsonPlusSerializer.dumps_typed(metadata)` returns `('msgpack', bytes)` rather than `'json'`. `workflow_checkpoints` must include `metadata_type TEXT NOT NULL` alongside `metadata_blob BYTEA NOT NULL` (frozen in `content-production-cp07.md` §3).
2. **`asyncpg` Nullable Parameter Cast:** In `alist`, optional `:before_cid` requires explicit `CAST(:before_cid AS TEXT) IS NULL` to avoid `asyncpg.exceptions.AmbiguousParameterError`.
