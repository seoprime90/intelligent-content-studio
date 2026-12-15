"""Unit and security regression tests for the generalized SEI PR status reporter."""

from __future__ import annotations

import importlib.util
import sys
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import patch

_REPO_ROOT = Path(__file__).resolve().parents[2]
_REPORTER_PATH = _REPO_ROOT / ".github" / "scripts" / "sei_pr_status_reporter.py"
_SPEC = importlib.util.spec_from_file_location("sei_pr_status_reporter", _REPORTER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)

ReporterConfig = _MOD.ReporterConfig
STATUS_CONTEXT_BACKEND = _MOD.STATUS_CONTEXT_BACKEND
STATUS_CONTEXT_COMBINED = _MOD.STATUS_CONTEXT_COMBINED
STATUS_CONTEXT_FRONTEND = _MOD.STATUS_CONTEXT_FRONTEND
UrllibGitHubClient = _MOD.UrllibGitHubClient
_merge_trigger_run = _MOD._merge_trigger_run
evaluate_and_report = _MOD.evaluate_and_report

_REPO = "seoprime90/intelligent-content-studio"
_PR99_HEAD_SHA = "1111111111111111111111111111111111111111"
_PR85_HEAD_SHA = "47427b51d4c3db008230f73816a8e59d140077bf"
_VAL85_SHA = "53d068aeebab0058607c511210ff79e858d01ffa"
_OTHER_SHA = "3ec731ee08eec9a3a2f9e0fb3b48336c4356fd35"

_GENERAL_BACKEND_YAML = (_REPO_ROOT / ".github" / "workflows" / "sei-backend-ci.yml").read_text(
    encoding="utf-8"
)
_GENERAL_FRONTEND_YAML = (_REPO_ROOT / ".github" / "workflows" / "sei-frontend-ci.yml").read_text(
    encoding="utf-8"
)

_PR85_BACKEND_YAML = "\n".join(
    [
        "name: SEI PR85 Backend Validation",
        "",
        "# Dedicated push-only validation branch based on PR #85.",
        "# Never use pull_request events on the private self-hosted runner.",
        "on:",
        "  push:",
        "    branches:",
        "      - infra/sei-pr85-validation",
        "",
        "permissions:",
        "  contents: read",
        "",
        "concurrency:",
        "  group: sei-pr85-backend-${{ github.ref }}",
        "  cancel-in-progress: false",
        "",
        "jobs:",
        "  backend:",
        "    name: PR85 backend checks on ephemeral SEI runner",
        "    runs-on: [self-hosted, linux, x64, sei-ephemeral]",
        "    timeout-minutes: 30",
        "    services:",
        "      postgres:",
        "        image: postgres:17-alpine",
        "        env:",
        "          POSTGRES_USER: icpe",
        "          POSTGRES_PASSWORD: icpe_ci_test_password",
        "          POSTGRES_DB: icpe_test",
        "        ports:",
        "          - 5432:5432",
        "        options: >-",
        '          --health-cmd "pg_isready -U icpe -d icpe_test"',
        "          --health-interval 5s",
        "          --health-timeout 5s",
        "          --health-retries 10",
        "      redis:",
        "        image: redis:7-alpine",
        "        ports:",
        "          - 6379:6379",
        "        options: >-",
        '          --health-cmd "redis-cli ping"',
        "          --health-interval 5s",
        "          --health-timeout 5s",
        "          --health-retries 10",
        "    env:",
        "      # CI-only values; no production credentials or repository secrets.",
        "      ICPE_ENV: test",
        "      ICPE_AUTH_MODE: dev_header",
        '      ICPE_CREDENTIAL_ENCRYPTION_KEY: ""',
        (
            "      ICPE_TEST_DATABASE_URL: postgresql+asyncpg://"
            "icpe:icpe_ci_test_password@localhost:5432/icpe_test"
        ),
        "      REDIS_URL: redis://localhost:6379/0",
        "      MINIO_ENDPOINT: localhost:9000",
        "      MINIO_ACCESS_KEY: icpe_minio_ci",
        "      MINIO_SECRET_KEY: icpe_minio_ci_password",
        "      MINIO_BUCKET: icpe-media-ci",
        '      MINIO_USE_SSL: "false"',
        "    steps:",
        "      - name: Checkout exact validation commit",
        "        uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4",
        "",
        "      - name: Setup uv and Python 3.13",
        "        uses: astral-sh/setup-uv@d4b2f3b6ecc6e67c4457f6d3e41ec42d3d0fcb86 # v5",
        "        with:",
        '          python-version: "3.13"',
        "",
        "      - name: Install backend dependencies",
        "        working-directory: backend",
        "        run: uv sync --frozen --dev",
        "",
        "      - name: Run Ruff format check",
        "        working-directory: backend",
        "        run: uv run ruff format --check src tests",
        "",
        "      - name: Run Ruff lint check",
        "        working-directory: backend",
        "        run: uv run ruff check src tests",
        "",
        "      - name: Run mypy strict type check",
        "        working-directory: backend",
        "        run: uv run mypy src",
        "",
        "      - name: Validate Alembic upgrade and downgrade cycle",
        "        working-directory: backend",
        "        env:",
        "          MIG_ADMIN_URL: postgresql://icpe:icpe_ci_test_password@localhost:5432/icpe_test",
        (
            "          DATABASE_URL_SYNC: postgresql+psycopg://"
            "icpe:icpe_ci_test_password@localhost:5432/icpe_mig_ci"
        ),
        (
            "          DATABASE_URL: postgresql+asyncpg://"
            "icpe:icpe_ci_test_password@localhost:5432/icpe_mig_ci"
        ),
        "        run: |",
        '          uv run python -c "',
        "          import os, psycopg",
        "          with psycopg.connect(os.environ['MIG_ADMIN_URL'], autocommit=True) as conn:",
        "              conn.execute('DROP DATABASE IF EXISTS icpe_mig_ci')",
        "              conn.execute('CREATE DATABASE icpe_mig_ci OWNER icpe')",
        '          "',
        "          uv run alembic upgrade head",
        "          uv run alembic downgrade base",
        "          uv run alembic upgrade head",
        "",
        "      - name: Drop temporary Alembic validation database",
        "        if: always()",
        "        working-directory: backend",
        "        env:",
        "          MIG_ADMIN_URL: postgresql://icpe:icpe_ci_test_password@localhost:5432/icpe_test",
        "        run: |",
        '          uv run python -c "',
        "          import os, psycopg",
        "          with psycopg.connect(os.environ['MIG_ADMIN_URL'], autocommit=True) as conn:",
        "              conn.execute('DROP DATABASE IF EXISTS icpe_mig_ci WITH (FORCE)')",
        '          "',
        "",
        "      - name: Start isolated MinIO CI service",
        "        run: |",
        "          docker run -d --name icpe-ci-minio \\",
        "            -p 127.0.0.1:9000:9000 \\",
        "            -e MINIO_ROOT_USER=icpe_minio_ci \\",
        "            -e MINIO_ROOT_PASSWORD=icpe_minio_ci_password \\",
        (
            "            cgr.dev/chainguard/minio@sha256:a297e7c5e7f9f28dc7915c"
            "ccf952f9a0acda26a1e22f667a502b1c751eee7096 server /data"
        ),
        "          for i in $(seq 1 30); do",
        "            if curl -sf http://127.0.0.1:9000/minio/health/live; then",
        "              exit 0",
        "            fi",
        "            sleep 1",
        "          done",
        "          docker logs icpe-ci-minio",
        "          exit 1",
        "",
        "      - name: Run pytest suite against isolated PostgreSQL and MinIO",
        "        working-directory: backend",
        "        run: uv run pytest -v",
        "",
        "      - name: Stop isolated MinIO CI service",
        "        if: always()",
        "        run: docker rm -f icpe-ci-minio || true",
        "",
    ]
)

_PR85_FRONTEND_YAML = "\n".join(
    [
        "name: SEI PR85 Frontend Validation",
        "",
        "# Dedicated push-only validation branch based on PR #85.",
        "# Never use pull_request events on the private self-hosted runner.",
        "on:",
        "  push:",
        "    branches:",
        "      - infra/sei-pr85-validation",
        "",
        "permissions:",
        "  contents: read",
        "",
        "concurrency:",
        "  group: sei-pr85-frontend-${{ github.ref }}",
        "  cancel-in-progress: false",
        "",
        "jobs:",
        "  frontend:",
        "    name: PR85 frontend checks on ephemeral SEI runner",
        "    runs-on: [self-hosted, linux, x64, sei-ephemeral]",
        "    timeout-minutes: 20",
        "    steps:",
        "      - name: Checkout exact validation commit",
        "        uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4",
        "",
        "      - name: Setup Node.js 22",
        "        uses: actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020 # v4",
        "        with:",
        '          node-version: "22"',
        "",
        "      - name: Setup Bun",
        "        uses: oven-sh/setup-bun@0c5077e51419868618aeaa5fe8019c62421857d6 # v2.2.0",
        "",
        "      - name: Install frontend dependencies from frozen lockfile",
        "        run: bun install --frozen-lockfile",
        "",
        "      - name: Run ESLint",
        "        run: bun run lint",
        "",
        "      - name: Run TypeScript type check",
        "        run: bunx tsc --noEmit",
        "",
        "      - name: Run Vitest unit tests",
        "        run: bun run test",
        "",
        "      - name: Run production Vite + Nitro build",
        "        run: bun run build",
        "",
    ]
)


def _make_run(
    *,
    run_id: int,
    name: str,
    path: str,
    status: str = "completed",
    conclusion: str | None = "success",
    head_branch: str = "feat/example-pr",
    head_sha: str = _PR99_HEAD_SHA,
    event: str = "push",
    repo: str = _REPO,
    head_repo: str = _REPO,
    run_number: int = 1,
) -> dict[str, Any]:
    return {
        "id": run_id,
        "run_number": run_number,
        "name": name,
        "path": path,
        "status": status,
        "conclusion": conclusion,
        "head_branch": head_branch,
        "head_sha": head_sha,
        "event": event,
        "repository": {"full_name": repo},
        "head_repository": {"full_name": head_repo},
        "html_url": f"https://github.com/{repo}/actions/runs/{run_id}",
    }


def _make_event(run: dict[str, Any], *, repo: str = _REPO) -> dict[str, Any]:
    return {
        "action": "completed",
        "repository": {"full_name": repo},
        "workflow": {"name": run["name"], "path": run["path"]},
        "workflow_run": run,
    }


def _make_pr(
    *,
    number: int = 99,
    state: str = "open",
    head_ref: str = "feat/example-pr",
    head_sha: str = _PR99_HEAD_SHA,
    head_repo: str = _REPO,
    base_ref: str = "main",
    base_repo: str = _REPO,
) -> dict[str, Any]:
    return {
        "number": number,
        "state": state,
        "head": {"ref": head_ref, "sha": head_sha, "repo": {"full_name": head_repo}},
        "base": {"ref": base_ref, "repo": {"full_name": base_repo}},
    }


class _FakeGitHubClient:
    def __init__(
        self,
        *,
        prs_by_number: dict[int, dict[str, Any]] | None = None,
        open_prs: list[dict[str, Any]] | None = None,
        compare: dict[str, Any] | None = None,
        runs: list[Any] | None = None,
        files: dict[str, tuple[str, str | None]] | None = None,
        existing_statuses: dict[str, tuple[str, str, str | None]] | None = None,
    ) -> None:
        default_pr = _make_pr()
        self.prs_by_number = prs_by_number or {default_pr["number"]: default_pr}
        self.open_prs = open_prs if open_prs is not None else [default_pr]
        self.compare = compare or {
            "status": "identical",
            "behind_by": 0,
            "files": [],
        }
        self.runs = runs or []
        self.files = files or {
            ".github/workflows/sei-backend-ci.yml": (_GENERAL_BACKEND_YAML, "blob-gen-be"),
            ".github/workflows/sei-frontend-ci.yml": (_GENERAL_FRONTEND_YAML, "blob-gen-fe"),
            ".github/workflows/sei-pr85-backend.yml": (_PR85_BACKEND_YAML, "blob-pr85-be"),
            ".github/workflows/sei-pr85-frontend.yml": (_PR85_FRONTEND_YAML, "blob-pr85-fe"),
        }
        self.existing_statuses = dict(existing_statuses or {})
        self.published_statuses: list[Any] = []

    def get_pull_request(self, pr_number: int) -> dict[str, Any]:
        return self.prs_by_number[pr_number]

    def list_open_pull_requests(self, *, head: str) -> list[dict[str, Any]]:
        owner, branch = head.split(":", 1)
        return [
            pr
            for pr in self.open_prs
            if pr.get("state") == "open"
            and pr.get("head", {}).get("ref") == branch
            and pr.get("head", {}).get("repo", {}).get("full_name", "").startswith(f"{owner}/")
        ]

    def compare_commits(self, base_sha: str, head_sha: str) -> dict[str, Any]:
        return self.compare

    def get_file_content(self, path: str, *, ref: str) -> tuple[str, str | None]:
        return self.files[path]

    def list_workflow_runs(self, *, branch: str, head_sha: str) -> list[dict[str, Any]]:
        return [
            r
            for r in self.runs
            if not isinstance(r, dict)
            or (r.get("head_branch") == branch and r.get("head_sha") == head_sha)
        ]

    def get_commit_statuses(self, sha: str) -> dict[str, tuple[str, str, str | None]]:
        return dict(self.existing_statuses)

    def create_commit_status(self, status: Any) -> None:
        self.published_statuses.append(status)
        self.existing_statuses[status.context] = (
            status.state,
            status.description[:140],
            status.target_url,
        )


class SeiPrStatusReporterTests(unittest.TestCase):
    def test_general_pr_publishes_independent_and_aggregate_statuses(self) -> None:
        be_run = _make_run(
            run_id=7001,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
        )
        fe_run = _make_run(
            run_id=7002,
            name="SEI Frontend CI",
            path=".github/workflows/sei-frontend-ci.yml",
        )
        client = _FakeGitHubClient(runs=[be_run, fe_run])

        outcome = evaluate_and_report(_make_event(fe_run), client)

        self.assertTrue(outcome.published)
        self.assertEqual(outcome.pr_number, 99)
        self.assertEqual(outcome.pr_head_sha, _PR99_HEAD_SHA)
        self.assertEqual(outcome.validation_sha, _PR99_HEAD_SHA)
        self.assertEqual(len(client.published_statuses), 3)

        by_ctx = {s.context: s for s in client.published_statuses}
        self.assertEqual(by_ctx[STATUS_CONTEXT_BACKEND].state, "success")
        self.assertEqual(by_ctx[STATUS_CONTEXT_FRONTEND].state, "success")
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].state, "success")
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].sha, _PR99_HEAD_SHA)

    def test_dedicated_validation_branch_and_legacy_pr85_compatibility(self) -> None:
        pr85 = _make_pr(
            number=85,
            head_ref="fix/gsc-seo-rankmath-integrations",
            head_sha=_PR85_HEAD_SHA,
        )
        be_85 = _make_run(
            run_id=49514288426,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
            head_branch="infra/sei-pr85-validation",
            head_sha=_VAL85_SHA,
        )
        fe_85 = _make_run(
            run_id=49514288516,
            name="SEI PR85 Frontend Validation",
            path=".github/workflows/sei-pr85-frontend.yml",
            head_branch="infra/sei-pr85-validation",
            head_sha=_VAL85_SHA,
        )
        client = _FakeGitHubClient(
            prs_by_number={85: pr85},
            open_prs=[pr85],
            runs=[be_85, fe_85],
            compare={
                "status": "ahead",
                "behind_by": 0,
                "files": [
                    {
                        "filename": ".github/workflows/sei-pr85-backend.yml",
                        "status": "added",
                        "sha": "blob-pr85-be",
                    },
                    {
                        "filename": ".github/workflows/sei-pr85-frontend.yml",
                        "status": "added",
                        "sha": "blob-pr85-fe",
                    },
                ],
            },
        )
        outcome = evaluate_and_report(_make_event(fe_85), client)
        self.assertTrue(outcome.published)
        self.assertEqual(outcome.pr_number, 85)
        self.assertEqual(outcome.pr_head_sha, _PR85_HEAD_SHA)
        self.assertEqual(
            {s.context: s.state for s in client.published_statuses},
            {
                STATUS_CONTEXT_BACKEND: "success",
                STATUS_CONTEXT_FRONTEND: "success",
                STATUS_CONTEXT_COMBINED: "success",
            },
        )

        # Generalized validation branch infra/sei-validation/pr-105 also resolves PR #105.
        pr105 = _make_pr(number=105, head_ref="feat/old-branch", head_sha=_PR99_HEAD_SHA)
        be_105 = _make_run(
            run_id=8101,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
            head_branch="infra/sei-validation/pr-105",
            head_sha=_VAL85_SHA,
        )
        fe_105 = _make_run(
            run_id=8102,
            name="SEI Frontend CI",
            path=".github/workflows/sei-frontend-ci.yml",
            head_branch="infra/sei-validation/pr-105",
            head_sha=_VAL85_SHA,
        )
        client_105 = _FakeGitHubClient(
            prs_by_number={105: pr105},
            open_prs=[pr105],
            runs=[be_105, fe_105],
            compare={
                "status": "ahead",
                "behind_by": 0,
                "files": [
                    {
                        "filename": ".github/workflows/sei-backend-ci.yml",
                        "status": "added",
                        "sha": "blob-gen-be",
                    }
                ],
            },
        )
        res_105 = evaluate_and_report(_make_event(fe_105), client_105)
        self.assertTrue(res_105.published)
        self.assertEqual(res_105.pr_number, 105)
        self.assertEqual(res_105.pr_head_sha, _PR99_HEAD_SHA)

    def test_rejects_stale_pr_sha_and_mismatched_validation_commits(self) -> None:
        # Direct branch push is stale when PR moved ahead to a newer commit.
        stale_be = _make_run(
            run_id=7101,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
            head_sha=_OTHER_SHA,
        )
        client_stale = _FakeGitHubClient(runs=[stale_be])
        res_stale = evaluate_and_report(_make_event(stale_be), client_stale)
        self.assertFalse(res_stale.published)
        self.assertEqual(client_stale.published_statuses, [])

        # Mismatched backend vs frontend validation commits never publish combined success.
        be_ok = _make_run(
            run_id=7102,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
            head_sha=_PR99_HEAD_SHA,
        )
        fe_old = _make_run(
            run_id=7100,
            name="SEI Frontend CI",
            path=".github/workflows/sei-frontend-ci.yml",
            head_sha=_OTHER_SHA,
        )
        client_mismatch = _FakeGitHubClient(runs=[be_ok, fe_old])
        res_mismatch = evaluate_and_report(_make_event(be_ok), client_mismatch)
        self.assertTrue(res_mismatch.published)
        by_ctx = {s.context: s for s in client_mismatch.published_statuses}
        self.assertEqual(by_ctx[STATUS_CONTEXT_BACKEND].state, "success")
        self.assertEqual(by_ctx[STATUS_CONTEXT_FRONTEND].state, "pending")
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].state, "pending")

    def test_handles_duplicate_and_out_of_order_events_safely(self) -> None:
        be_run = _make_run(
            run_id=7201,
            run_number=2,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
        )
        fe_run = _make_run(
            run_id=7202,
            run_number=2,
            name="SEI Frontend CI",
            path=".github/workflows/sei-frontend-ci.yml",
        )
        client = _FakeGitHubClient(runs=[be_run, fe_run])

        first = evaluate_and_report(_make_event(fe_run), client)
        self.assertTrue(first.published)
        self.assertEqual(len(client.published_statuses), 3)
        self.assertEqual(first.skipped_duplicates, 0)

        # Duplicate delivery skips redundant POSTs without error.
        second = evaluate_and_report(_make_event(fe_run), client)
        self.assertTrue(second.published)
        self.assertEqual(len(client.published_statuses), 3)
        self.assertEqual(second.skipped_duplicates, 3)

        # Out-of-order delayed failed run (run_number=1) cannot downgrade newer run (run_number=2).
        older_failed_be = _make_run(
            run_id=7199,
            run_number=1,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
            conclusion="failure",
        )
        client_ooo = _FakeGitHubClient(runs=[older_failed_be, be_run, fe_run])
        res_ooo = evaluate_and_report(_make_event(older_failed_be), client_ooo)
        self.assertTrue(res_ooo.published)
        by_ctx = {s.context: s for s in client_ooo.published_statuses}
        self.assertEqual(by_ctx[STATUS_CONTEXT_BACKEND].state, "success")
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].state, "success")

        # Out-of-order re-run attempt (attempt 1 failed after attempt 2 passed).
        attempt1_failed = dict(be_run, run_attempt=1, conclusion="failure")
        attempt2_passed = dict(be_run, run_attempt=2, conclusion="success")
        client_attempt = _FakeGitHubClient(runs=[attempt2_passed, fe_run])
        res_attempt = evaluate_and_report(_make_event(attempt1_failed), client_attempt)
        self.assertTrue(res_attempt.published)
        by_ctx_attempt = {s.context: s for s in client_attempt.published_statuses}
        self.assertEqual(by_ctx_attempt[STATUS_CONTEXT_BACKEND].state, "success")
        self.assertEqual(by_ctx_attempt[STATUS_CONTEXT_COMBINED].state, "success")

        # Concurrent completion: backend reporter sees both done -> frontend reporter skips all 3.
        client_conc = _FakeGitHubClient(runs=[be_run, fe_run])
        conc_1 = evaluate_and_report(_make_event(be_run), client_conc)
        conc_2 = evaluate_and_report(_make_event(fe_run), client_conc)
        self.assertTrue(conc_1.published)
        self.assertTrue(conc_2.published)
        self.assertEqual(len(client_conc.published_statuses), 3)
        self.assertEqual(conc_2.skipped_duplicates, 3)

        # Non-completed event action is rejected fail-closed.
        non_completed_event = _make_event(be_run)
        non_completed_event["action"] = "requested"
        client_action = _FakeGitHubClient(runs=[be_run, fe_run])
        self.assertFalse(evaluate_and_report(non_completed_event, client_action).published)
        self.assertEqual(client_action.published_statuses, [])

    def test_rejects_invalid_workflow_branch_repo_event_and_closed_pr(self) -> None:
        bad_runs = [
            _make_run(run_id=1, name="Evil CI", path=".github/workflows/sei-backend-ci.yml"),
            _make_run(run_id=2, name="SEI Backend CI", path=".github/workflows/untrusted.yml"),
            _make_run(run_id=3, name="SEI Backend CI", path=""),
            _make_run(
                run_id=4,
                name="SEI Backend CI",
                path=".github/workflows/sei-backend-ci.yml",
                head_branch="main",
            ),
            _make_run(
                run_id=5,
                name="SEI Backend CI",
                path=".github/workflows/sei-backend-ci.yml",
                event="pull_request",
            ),
            _make_run(
                run_id=6,
                name="SEI Backend CI",
                path=".github/workflows/sei-backend-ci.yml",
                head_repo="evil/fork",
            ),
            _make_run(
                run_id=7,
                name="SEI Backend CI",
                path=".github/workflows/sei-backend-ci.yml",
                repo="evil/fork",
            ),
        ]
        for run in bad_runs:
            client = _FakeGitHubClient()
            res = evaluate_and_report(_make_event(run), client)
            self.assertFalse(res.published, f"Expected rejection for run {run['id']}")
            self.assertEqual(client.published_statuses, [])

        # Missing repository / head_repository keys fail closed.
        missing_repo_run = _make_run(
            run_id=8,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
        )
        missing_repo_run.pop("head_repository")
        client_missing = _FakeGitHubClient()
        res_missing = evaluate_and_report(_make_event(missing_repo_run), client_missing)
        self.assertFalse(res_missing.published)
        self.assertEqual(client_missing.published_statuses, [])

        # Mixing general backend with legacy PR85 frontend is ignored (frontend remains pending).
        gen_be = _make_run(
            run_id=9,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
        )
        legacy_fe = _make_run(
            run_id=10,
            name="SEI PR85 Frontend Validation",
            path=".github/workflows/sei-pr85-frontend.yml",
        )
        client_mix = _FakeGitHubClient(runs=[gen_be, legacy_fe])
        res_mix = evaluate_and_report(_make_event(gen_be), client_mix)
        self.assertTrue(res_mix.published)
        by_ctx = {s.context: s for s in client_mix.published_statuses}
        self.assertEqual(by_ctx[STATUS_CONTEXT_FRONTEND].state, "pending")
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].state, "pending")

        # No open PR or fork PR -> zero statuses published.
        client_no_pr = _FakeGitHubClient(open_prs=[], runs=[gen_be])
        self.assertFalse(evaluate_and_report(_make_event(gen_be), client_no_pr).published)
        self.assertEqual(client_no_pr.published_statuses, [])

        closed_pr = _make_pr(state="closed")
        client_closed = _FakeGitHubClient(open_prs=[closed_pr], runs=[gen_be])
        self.assertFalse(evaluate_and_report(_make_event(gen_be), client_closed).published)
        self.assertEqual(client_closed.published_statuses, [])

    def test_rejects_tampered_general_and_legacy_workflows(self) -> None:
        be_run = _make_run(
            run_id=7301,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
        )
        tampered_general = [
            _GENERAL_BACKEND_YAML.replace(
                "run: uv run pytest -v",
                'env:\n          FAKE_CMD: "uv run pytest -v"\n        run: echo skipped',
            ),
            _GENERAL_BACKEND_YAML.replace(
                "run: uv run pytest -v",
                'run: echo "uv run pytest -v"',
            ),
            _GENERAL_BACKEND_YAML.replace("contents: read", "contents: read\n  statuses: write"),
            _GENERAL_BACKEND_YAML.replace("push:", "pull_request:\n  push:"),
        ]
        for bad_yaml in tampered_general:
            self.assertNotEqual(bad_yaml, _GENERAL_BACKEND_YAML)
            client = _FakeGitHubClient(
                runs=[be_run],
                files={
                    ".github/workflows/sei-backend-ci.yml": (bad_yaml, "blob-gen-be"),
                    ".github/workflows/sei-frontend-ci.yml": (
                        _GENERAL_FRONTEND_YAML,
                        "blob-gen-fe",
                    ),
                },
            )
            res = evaluate_and_report(_make_event(be_run), client)
            self.assertFalse(res.published)
            self.assertEqual(client.published_statuses, [])

        # Missing baseline workflow on disk also fails closed.
        missing_cfg = ReporterConfig(repo_root=Path("/nonexistent-icpe-path"))
        client_missing_cfg = _FakeGitHubClient(runs=[be_run])
        res_missing = evaluate_and_report(_make_event(be_run), client_missing_cfg, missing_cfg)
        self.assertFalse(res_missing.published)
        self.assertEqual(client_missing_cfg.published_statuses, [])

    def test_failed_cancelled_and_pending_states_and_token_redaction(self) -> None:
        failed_be = _make_run(
            run_id=7401,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
            conclusion="failure",
        )
        ok_fe = _make_run(
            run_id=7402,
            name="SEI Frontend CI",
            path=".github/workflows/sei-frontend-ci.yml",
            conclusion="success",
        )
        client_fail = _FakeGitHubClient(runs=[failed_be, ok_fe])
        evaluate_and_report(_make_event(ok_fe), client_fail)
        by_ctx = {s.context: s for s in client_fail.published_statuses}
        self.assertEqual(by_ctx[STATUS_CONTEXT_BACKEND].state, "failure")
        self.assertEqual(by_ctx[STATUS_CONTEXT_FRONTEND].state, "success")
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].state, "failure")

        secret_token = "ghs_super_secret_token_never_log"
        api_client = UrllibGitHubClient(repo=_REPO, token=secret_token)
        err = urllib.error.HTTPError(
            url=f"https://api.github.com/repos/{_REPO}/pulls/99",
            code=403,
            msg="Forbidden",
            hdrs=None,  # type: ignore[arg-type]
            fp=None,
        )
        with (
            patch("urllib.request.urlopen", side_effect=err),
            self.assertRaises(RuntimeError) as ctx,
        ):
            api_client.get_pull_request(99)
        self.assertIn("HTTP 403", str(ctx.exception))
        self.assertNotIn(secret_token, str(ctx.exception))

        # Malformed JSON or base64 API responses fail closed with sanitized RuntimeError.
        class _BadResp:
            def __init__(self, body: bytes) -> None:
                self._body = body

            def __enter__(self) -> _BadResp:
                return self

            def __exit__(self, *args: Any) -> None:
                return None

            def read(self) -> bytes:
                return self._body

        with (
            patch("urllib.request.urlopen", return_value=_BadResp(b"{not-json")),
            self.assertRaises(RuntimeError) as bad_json_ctx,
        ):
            api_client.get_pull_request(99)
        self.assertIn("malformed response", str(bad_json_ctx.exception))
        self.assertNotIn(secret_token, str(bad_json_ctx.exception))

        bad_b64_payload = b'{"type":"file","encoding":"base64","content":"!!!","sha":"abc"}'
        with (
            patch("urllib.request.urlopen", return_value=_BadResp(bad_b64_payload)),
            self.assertRaises(RuntimeError) as bad_b64_ctx,
        ):
            api_client.get_file_content(".github/workflows/sei-backend-ci.yml", ref="main")
        self.assertIn("Invalid contents payload", str(bad_b64_ctx.exception))
        self.assertNotIn(secret_token, str(bad_b64_ctx.exception))

        malformed_runs_payload = b'{"workflow_runs": ["not-a-dict"]}'
        with (
            patch("urllib.request.urlopen", return_value=_BadResp(malformed_runs_payload)),
            self.assertRaises(RuntimeError) as bad_runs_ctx,
        ):
            api_client.list_workflow_runs(branch="feat/example-pr", head_sha=_PR99_HEAD_SHA)
        self.assertIn("Malformed run entry", str(bad_runs_ctx.exception))
        self.assertNotIn(secret_token, str(bad_runs_ctx.exception))

    def test_rejects_missing_or_non_completed_trigger_run_status(self) -> None:
        valid_be = _make_run(
            run_id=7501,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
        )
        valid_fe = _make_run(
            run_id=7502,
            name="SEI Frontend CI",
            path=".github/workflows/sei-frontend-ci.yml",
        )

        # Missing or None/empty trigger_run.status fails closed.
        missing_status_run = _make_run(
            run_id=7503,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
        )
        missing_status_run.pop("status")
        for bad_trigger in (
            missing_status_run,
            dict(valid_be, status=None),
            dict(valid_be, status=""),
        ):
            client = _FakeGitHubClient(runs=[valid_be, valid_fe])
            res = evaluate_and_report(_make_event(bad_trigger), client)
            self.assertFalse(res.published)
            self.assertEqual(client.published_statuses, [])

        # Non-completed trigger_run.status fails closed even when event.action is omitted.
        for non_completed_status in ("in_progress", "queued", "requested"):
            trigger = dict(valid_be, status=non_completed_status, conclusion=None)
            for include_action in (True, False):
                event = _make_event(trigger)
                if not include_action:
                    event.pop("action")
                client = _FakeGitHubClient(runs=[valid_be, valid_fe])
                res = evaluate_and_report(event, client)
                self.assertFalse(res.published)
                self.assertEqual(client.published_statuses, [])
            with self.assertRaises(ValueError):
                _merge_trigger_run(valid_be, trigger)

    def test_rejects_invalid_run_id_run_number_run_attempt_and_malformed_runs(self) -> None:
        valid_be = _make_run(
            run_id=7601,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
        )
        valid_fe = _make_run(
            run_id=7602,
            name="SEI Frontend CI",
            path=".github/workflows/sei-frontend-ci.yml",
        )

        no_id_run = dict(valid_be)
        no_id_run.pop("id")
        no_num_run = dict(valid_be)
        no_num_run.pop("run_number")

        invalid_triggers: list[dict[str, Any]] = [
            no_id_run,
            dict(valid_be, id=0),
            dict(valid_be, id=-1),
            dict(valid_be, id=True),
            dict(valid_be, id="7601"),
            no_num_run,
            dict(valid_be, run_number=0),
            dict(valid_be, run_number=-2),
            dict(valid_be, run_number=False),
            dict(valid_be, run_number="1"),
            dict(valid_be, run_attempt=0),
            dict(valid_be, run_attempt=-1),
            dict(valid_be, run_attempt=True),
            dict(valid_be, run_attempt="2"),
            dict(valid_be, run_attempt=None),
        ]
        for bad_trigger in invalid_triggers:
            client = _FakeGitHubClient(runs=[valid_be, valid_fe])
            res = evaluate_and_report(_make_event(bad_trigger), client)
            self.assertFalse(res.published)
            self.assertEqual(client.published_statuses, [])

        # Listed API responses containing malformed run objects also fail closed.
        malformed_listed_cases: list[list[Any]] = [
            ["not-a-dict"],
            [valid_be, None],
            [valid_be, dict(valid_fe, id=0)],
            [valid_be, dict(valid_fe, run_number=0)],
            [valid_be, dict(valid_fe, run_attempt=0)],
            [valid_be, dict(valid_fe, status="bogus")],
            [valid_be, dict(valid_fe, conclusion=123)],
        ]
        for bad_runs in malformed_listed_cases:
            client_bad_api = _FakeGitHubClient(runs=bad_runs)
            res = evaluate_and_report(_make_event(valid_be), client_bad_api)
            self.assertFalse(res.published)
            self.assertEqual(client_bad_api.published_statuses, [])

    def test_out_of_order_events_after_newer_successful_attempt_do_not_regress(self) -> None:
        attempt1_failed = _make_run(
            run_id=7701,
            run_number=3,
            name="SEI Backend CI",
            path=".github/workflows/sei-backend-ci.yml",
            conclusion="failure",
        )
        attempt1_failed["run_attempt"] = 1
        attempt2_passed = dict(attempt1_failed, run_attempt=2, conclusion="success")
        fe_run = _make_run(
            run_id=7702,
            run_number=3,
            name="SEI Frontend CI",
            path=".github/workflows/sei-frontend-ci.yml",
        )

        # Reporter publishes success on attempt 2, then delayed attempt 1 event arrives.
        client = _FakeGitHubClient(runs=[attempt2_passed, fe_run])
        newer = evaluate_and_report(_make_event(attempt2_passed), client)
        self.assertTrue(newer.published)
        self.assertEqual(len(client.published_statuses), 3)

        delayed_older = evaluate_and_report(_make_event(attempt1_failed), client)
        self.assertTrue(delayed_older.published)
        self.assertEqual(delayed_older.skipped_duplicates, 3)
        self.assertEqual(len(client.published_statuses), 3)
        self.assertEqual(client.existing_statuses[STATUS_CONTEXT_BACKEND][0], "success")
        self.assertEqual(client.existing_statuses[STATUS_CONTEXT_COMBINED][0], "success")

        # Delayed failed attempt 1 cannot replace an active in_progress attempt 2.
        attempt2_running = dict(
            attempt1_failed,
            run_attempt=2,
            status="in_progress",
            conclusion=None,
        )
        client_running = _FakeGitHubClient(runs=[attempt2_running, fe_run])
        res_running = evaluate_and_report(_make_event(attempt1_failed), client_running)
        self.assertTrue(res_running.published)
        by_ctx = {s.context: s for s in client_running.published_statuses}
        self.assertEqual(by_ctx[STATUS_CONTEXT_BACKEND].state, "pending")
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].state, "pending")


if __name__ == "__main__":
    unittest.main()
