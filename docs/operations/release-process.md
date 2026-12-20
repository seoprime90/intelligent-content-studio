# ICPE Release Process (GHCR → Plesk Production)

> **Scope:** Canonical release lifecycle for `seoprime90/intelligent-content-studio` deployed to `https://icpe.pakzhi.com` (`icpe-plesk` stack on Plesk Obsidian + Docker Compose).
> **Related runbooks:** [Production Deployment](production-deployment.md) · [Rollback Procedure](rollback-procedure.md) · [Plesk Production Runbook](plesk-production-deployment.md) · [Operator Auth CLI](operator-auth-cli.md)

---

## 1. Release Lifecycle Overview

```text
Feature branch / PR
   └─► ICPE CI (.github/workflows/ci.yml)
          ├─ Frontend Lint, Typecheck, Test & Build
          └─ Backend Lint, Mypy, Migrations & Pytest
   └─► Independent technical review + Product Owner merge approval
   └─► Merge to main (commit <FULL_40_CHAR_SHA>)
   └─► Release Container Images (.github/workflows/release-images.yml)
          ├─ ghcr.io/seoprime90/icpe-backend:sha-<FULL_40_CHAR_SHA>
          └─ ghcr.io/seoprime90/icpe-frontend:sha-<FULL_40_CHAR_SHA>
   └─► Pre-deployment classification & Product Owner approval gate
   └─► Controlled production update on icpe-plesk
```

- **No mutable tags:** Production must **never** deploy floating tags such as `latest` or branch names.
- **Registry:** GitHub Container Registry (`ghcr.io`), public packages for `icpe-backend` and `icpe-frontend` (`linux/amd64`).
- **Build-time frontend API URL:** `release-images.yml` builds the frontend with `VITE_ICPE_API_URL=/api/v1` (same-origin topology per ADR-005).

---

## 2. Image Tag & Optional Digest Pinning

`release-images.yml` automatically emits:

- Commit SHA tag (always): `sha-<40-char-commit-sha>`
- Semver tags (only on `v*.*.*` git tags): `<version>`, `<major>.<minor>`

Recommended immutable reference forms in `.env`:

1. **Standard (commit-SHA pinned):**
   ```dotenv
   ICPE_BACKEND_IMAGE=ghcr.io/seoprime90/icpe-backend:sha-<FULL_40_CHAR_SHA>
   ICPE_FRONTEND_IMAGE=ghcr.io/seoprime90/icpe-frontend:sha-<FULL_40_CHAR_SHA>
   ```
2. **Hardened (commit-SHA + immutable manifest digest):**
   ```bash
   docker buildx imagetools inspect ghcr.io/seoprime90/icpe-backend:sha-<FULL_40_CHAR_SHA>
   docker buildx imagetools inspect ghcr.io/seoprime90/icpe-frontend:sha-<FULL_40_CHAR_SHA>
   ```
   ```dotenv
   ICPE_BACKEND_IMAGE=ghcr.io/seoprime90/icpe-backend:sha-<FULL_40_CHAR_SHA>@sha256:<DIGEST>
   ICPE_FRONTEND_IMAGE=ghcr.io/seoprime90/icpe-frontend:sha-<FULL_40_CHAR_SHA>@sha256:<DIGEST>
   ```

Optional `@sha256:<DIGEST>` pinning eliminates registry tag-overwrite risk and guarantees byte-for-byte reproducibility.

---

## 3. Verifying Published Release Images

Before scheduling any production update:

```bash
# Confirm ICPE CI and Release Container Images succeeded for the target commit SHA
gh run list --workflow=release-images.yml --limit 5

# Confirm both images are inspectable and record their manifest digests
docker manifest inspect ghcr.io/seoprime90/icpe-backend:sha-<FULL_40_CHAR_SHA> >/dev/null
docker manifest inspect ghcr.io/seoprime90/icpe-frontend:sha-<FULL_40_CHAR_SHA> >/dev/null
```

If `release-images.yml` has `cancel-in-progress: false` and an older run is stuck `queued`, newer pushes wait in `pending`. Investigate and cancel only the stale run before triggering a new release.

---

## 4. Release Classification (Required Before Approval)

Every release must be classified before requesting Product Owner deployment approval:

| Classification | Criteria | Rollback Strategy |
| --- | --- | --- |
| **App-only** | No new Alembic revision in `backend/alembic/versions/` and no breaking changes to env vars, volumes, or Compose contracts | Switch `ICPE_BACKEND_IMAGE` / `ICPE_FRONTEND_IMAGE` back to previous SHA/digest and recreate app services |
| **Schema-changing** | Adds/modifies Alembic revisions, DB roles, grants, or RLS policies | **Never assume reversible.** Requires verified pre-deploy PostgreSQL + MinIO backups and compatibility assessment (or full restore per [Rollback Procedure](rollback-procedure.md)) |
| **Infra / Compose-changing** | Modifies `docker-compose.plesk.yml`, TLS generation, Nginx rules, or `.env` contract | Requires Compose diff review, `config --quiet`, backup of prior `docker-compose.plesk.yml` and `.env`, and staged validation |

Check whether a release contains new migrations:

```bash
git diff --name-only <CURRENT_PROD_SHA>..<TARGET_SHA> -- backend/alembic/versions/ docker-compose.plesk.yml deploy/plesk/
```

---

## 5. Mandatory Product Owner Approval Gate

**No production deployment may proceed without explicit written Product Owner approval covering:**

- [ ] Target commit SHA and both immutable image references (plus digests if pinned)
- [ ] Previous known-good rollback SHA(s) recorded
- [ ] Release classification (`app-only` / `schema-changing` / `infra-changing`)
- [ ] Confirmation that `ICPE CI` and `Release Container Images` both completed `success`
- [ ] Fail-closed backup plan confirmed for PostgreSQL and `icpe_plesk_minio_data` (host `/var/lib/minio` untouched)
- [ ] Maintenance window approved (if schema-changing or restarting TLS consumers)
- [ ] Named operator and rollback trigger criteria agreed

---

## 6. Known Release Automation Gaps

- `release-images.yml` does not yet emit a downloadable release manifest artifact containing resolved `@sha256:` digests or SBOM/provenance summaries.
- `release-images.yml` uses `cancel-in-progress: false`; stale queued runs must be monitored manually.
- Host-side backup automation is not yet configured specifically for `icpe-plesk` (note: `deploy/prod/backup.sh` defaults to legacy `icpe-prod` paths unless overridden).
