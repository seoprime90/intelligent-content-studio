# ICPE Risk Register

This register tracks known technical, security, and operational governance risks for the `seoprime90/intelligent-content-studio` repository, together with approved compensating controls and residual risk acceptance.

---

## Summary Table

| ID | Title | Status | Temporary Mitigation | Residual Risk |
| --- | --- | --- | --- | --- |
| [`RISK-GIT-001`](#risk-git-001) | GitHub main branch protection unavailable | Open | Operational Git governance and CI checks | These controls are not equivalent to server-enforced branch protection. |

---

## Risk Entries

### RISK-GIT-001

- **ID:** `RISK-GIT-001`
- **Title:** GitHub main branch protection unavailable
- **Cause:** GitHub Free does not support branch protection for this private repository (`seoprime90/intelligent-content-studio`). The Product Owner has explicitly decided to remain on GitHub Free and keep the repository private.
- **Impact:** Direct pushes, force pushes, or branch deletion cannot currently be technically blocked at GitHub level (`main` remains technically unprotected on GitHub).
- **Status:** `Open`
- **Temporary mitigation:** Operational Git governance ([`docs/development/git-workflow.md`](../development/git-workflow.md)), agent guardrails ([`AGENTS.md`](../../AGENTS.md)), push-only SEI validation ([`.github/workflows/sei-backend-ci.yml`](../../.github/workflows/sei-backend-ci.yml), [`.github/workflows/sei-frontend-ci.yml`](../../.github/workflows/sei-frontend-ci.yml)) with trusted `main`-only commit status reporting ([`.github/workflows/sei-pr-status-reporter.yml`](../../.github/workflows/sei-pr-status-reporter.yml), [ADR-015](../adr/ADR-015-generalized-sei-pr-ci-and-status-reporting.md)), and manual hosted fallback ([`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)).
- **Residual risk:** These controls are not equivalent to server-enforced branch protection. Operational workflow rules, agent instructions, and any local Git hooks rely on contributor and automation discipline and cannot technically prevent an authenticated writer from pushing directly, force-pushing, or deleting `main` on the remote.
- **Reassessment trigger:** Upgrading the owning GitHub account/organization to a plan that supports private branch protection/rulesets, or making the repository public.
