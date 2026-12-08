# ADR-012: CP-07 n8n Integration and Trust Boundary

- **Status:** Proposed — awaiting Product Owner approval
- **Date:** 2026-12-08
- **Related:** [CP-07 Blueprint](../architecture/content-production-cp07.md)

## Context

n8n can automate third-party interactions but must not become an alternative authority for tenant access, content approval, workflow state or WordPress publication. The current development compose does not include n8n.

## Proposed Decision

1. n8n is **optional** for V1 and disabled unless a tenant integration is explicitly configured; no installation or public webhook exposure is part of this proposal.
2. FastAPI's integration gateway is the only supported boundary. n8n has no direct PostgreSQL/Redis access, no arbitrary ICPE service credentials, and no unrestricted network reachability into internal services.
3. Outbound requests enforce validated destinations, SSRF controls, strict timeouts, payload size limits, secret redaction and least-privilege short-lived credentials.
4. Callbacks use signed payload authentication (or equivalent strong authentication), timestamps, nonces/replay protection, constant-time signature validation, server-side run/step correlation and idempotent processing. Tenant identity is derived from trusted canonical records, never callback claims.
5. Each external execution is recorded with an idempotency/correlation key. Unknown timeout outcome transitions to reconciliation or `requires_attention`, not blind resubmission.
6. n8n cannot override human approval, rewrite approved artifact versions or publish WordPress posts. External actions are allowlisted per workflow template and tenant policy.

## Alternatives Considered

- Direct n8n database access: rejected for tenant isolation and auditability.
- n8n as the only workflow engine: rejected for canonical state and authorization ownership.
- Unauthenticated webhooks: rejected for forgery and replay risk.

## Acceptance Tests

Forged signatures, expired timestamps, replayed nonces, duplicate callbacks, tenant spoofing, cross-tenant run references, SSRF attempts, internal address resolution, lost responses and callback reordering must fail safely. n8n-specific operational runbook and secret rotation procedure required before production enablement.
