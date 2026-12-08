# ADR-013: CP-07 Human Approval, Resume and Recovery

- **Status:** Proposed — awaiting Product Owner approval
- **Date:** 2026-12-08
- **Related:** [CP-07 Blueprint](../architecture/content-production-cp07.md), [ADR-008](ADR-008-async-worker-and-idempotent-drafts.md)

## Context

Multi-step content workflows include high-impact operations and human-dependent decisions. CP-04 already requires explicit human approval for draft creation and preserves a strict WordPress draft-only invariant. A workflow engine must not bypass existing service-level checks.

## Proposed Decision

1. Approval gates are persisted states. The worker releases its lease/compute resources while waiting, and resumes only after an authorized, version-matched decision.
2. Approval records bind tenant, run, step, exact action, actor/role, approved article/SEO/media versions, expected run version, content hash and expiry. Decisions use optimistic concurrency and are append-only audited.
3. Editing the approved material invalidates the approval. Unknown or high-risk actions default to pause/escalate; no implicit approval on timeout. Independent authorized steps may continue where graph dependencies allow.
4. Resume rechecks tenant, RBAC, version pinning, preflight, artifact availability and pending side effects. Retries are allowed only when the operation is provably safe or reconciled; ambiguous external writes become `requires_attention`.
5. Cancellation is cooperative and cannot reverse completed external effects. Cancellation/denial is recorded distinctly from a failed or completed side effect.
6. Existing WordPress draft-only enforcement remains in CP-04 service and adapter, not only in workflow graph configuration. Automatic public publishing is outside CP-07 V1.

## Alternatives Considered

- Hold an HTTP request open for human response: rejected for reliability.
- Auto-approve on expiry: rejected for safety.
- Retry every failed node unconditionally: rejected for duplicate external side effects.

## Acceptance Tests

Concurrent approvers; expired/replayed approvals; changed article versions; role revocation; tenant spoofing; crash between approval and resume; duplicate resume requests; cancellation during external call; unknown WordPress write outcomes; strict draft-only verification. The owner/admin/editor/viewer approval matrix must be frozen with the Product Owner before implementation.
