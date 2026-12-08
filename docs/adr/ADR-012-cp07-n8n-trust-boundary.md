# ADR-012: CP-07 n8n Integration and Trust Boundary

- **Status:** Accepted for Contract Freeze (CP07-PR1) — Pending Principal Architect Review
- **Date:** 2026-12-08
- **Related:** [CP-07 Blueprint](../architecture/content-production-cp07.md), [ADR-006](ADR-006-wordpress-ssrf-network-isolation.md), [ADR-008](ADR-008-async-worker-and-idempotent-drafts.md)

## Context

n8n can automate peripheral external notifications and triggers, but must never become an authority for tenant identity, content approvals, workflow state, or WordPress publication.

## Decision

1. **Optional & Disabled by Default:** `CP07_N8N_ENABLED=false` by default. Core V1 workflows execute completely without n8n. No n8n container or public webhook is deployed in `CP07-PR1`.
2. **Gateway-Only Boundary:** n8n has zero direct access to PostgreSQL, Redis, MinIO, or ICPE's credential vault.
3. **Outbound Egress Security:** Outbound webhooks use an outbox (`CP07-PR4` migration `0015_cp07_n8n_integrations`) and ICPE's `SSRFNetworkBackend` (`backend/src/icpe/security/network.py`), enforcing allowlisted destinations, DNS pinning, TLS verification, bounded timeouts, and `_SENSITIVE_KEYS` redaction.
4. **Inbound Callback Security:** `POST /api/v1/integrations/n8n/callbacks/{integration_id}` requires constant-time `HMAC-SHA256` verification over `(timestamp, nonce, raw_body)`, a bounded replay window (`±300s`), nonce deduplication, and server-side `integration_id → tenant_id` lookup. Payload `tenant_id` is never trusted.
5. **Non-Privileged Scope:** n8n callbacks cannot approve `workflow_approval_requests`, override `wp_draft_gate`, or trigger public WordPress publishing.

## Consequences

- n8n schema and runtime adapter are cleanly isolated to `CP07-PR4`, keeping `0014_cp07_workflow_core` minimal.
