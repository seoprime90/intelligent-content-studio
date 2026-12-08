# ADR-011: CP-07 Workflow State, Checkpointing and Execution Ownership

- **Status:** Proposed — awaiting Product Owner approval
- **Date:** 2026-12-08
- **Related:** [CP-07 Blueprint](../architecture/content-production-cp07.md), [ADR-008](ADR-008-async-worker-and-idempotent-drafts.md), [ADR-010](ADR-010-media-processing-and-wordpress-media-sync-workers.md)

## Context

ICPE already uses PostgreSQL-backed tenant-scoped jobs, narrow global dispatch tables, Redis wakeup hints, leases, fencing and recovery for WordPress and media operations. CP-07 needs durable multi-step execution, approvals and replay without weakening those invariants. The current `/workflows` route is a placeholder and LangGraph is not yet a backend dependency.

## Proposed Decision

1. **Separate ownership:** PostgreSQL owns canonical run state, immutable template versions, approval state, audit events and dispatch; LangGraph is the internal execution engine. Use a persistent PostgreSQL-backed checkpointer or a proven atomic reconciliation adapter. Redis notifications are non-authoritative.
2. **Transactional enqueue:** create/update run and dispatch atomically; cross-tenant dispatch holds only identifiers, scheduling metadata and lease state, never payloads or secrets. Tenant-scoped domain tables enforce composite foreign keys and `FORCE RLS`.
3. **Lease/fencing:** claim under tenant context, `FOR UPDATE SKIP LOCKED`, increment fencing token, commit before external work; heartbeat and fence all canonical state writes. Reconcile lost notifications, expired leases and stale dispatch entries.
4. **Replay safety:** step identity and pinned artifact versions are stable across retries. No blind retry of ambiguous non-idempotent remote writes. Existing WordPress draft-only and media recovery contracts remain authoritative.
5. **Versioned templates:** runs pin immutable template version; any template edit creates a new version. Unrestricted custom code nodes are excluded from V1.
6. **State machine:** explicit queued/running/waiting_approval/waiting_external/retry_scheduled/completed/failed/requires_attention/cancelled states with validated transitions and append-only audit events.

## Alternatives Considered

- Redis as sole workflow queue/state: rejected due to loss/recovery and tenant authorization requirements.
- n8n as canonical engine: rejected because it would duplicate ICPE domain authorization and durable state ownership.
- In-memory LangGraph checkpointing: rejected for production because crash/restart recovery is required.
- New broker/platform for V1: deferred; existing PostgreSQL dispatch + Redis wakeups can be reused subject to load tests.

## Required Proof Before Acceptance

Freeze LangGraph version and checkpointer schema/migration compatibility; test concurrent claims, crash recovery, checkpoint/run reconciliation, Redis outage, cross-tenant isolation, stale fencing tokens and ambiguous WordPress side effects. Audit operational supervision of media workers and reconcile ADR-010 status with implementation. No code is authorized by this ADR.
