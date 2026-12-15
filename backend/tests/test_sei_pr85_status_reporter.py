"""Unit tests for the SEI PR #85 GitHub commit status reporter."""

from __future__ import annotations

import importlib.util
import sys
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest.mock import patch

_REPORTER_PATH = (
    Path(__file__).resolve().parents[2] / ".github" / "scripts" / "sei_pr85_status_reporter.py"
)
_SPEC = importlib.util.spec_from_file_location("sei_pr85_status_reporter", _REPORTER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)

PublishedStatus = _MOD.PublishedStatus
ReporterConfig = _MOD.ReporterConfig
STATUS_CONTEXT_BACKEND = _MOD.STATUS_CONTEXT_BACKEND
STATUS_CONTEXT_COMBINED = _MOD.STATUS_CONTEXT_COMBINED
STATUS_CONTEXT_FRONTEND = _MOD.STATUS_CONTEXT_FRONTEND
UrllibGitHubClient = _MOD.UrllibGitHubClient
evaluate_and_report = _MOD.evaluate_and_report

_REPO = "seoprime90/intelligent-content-studio"
_PR_HEAD_SHA = "47427b51d4c3db008230f73816a8e59d140077bf"
_VAL_SHA = "53d068aeebab0058607c511210ff79e858d01ffa"
_OTHER_SHA = "3ec731ee08eec9a3a2f9e0fb3b48336c4356fd35"


def _make_run(
    *,
    run_id: int,
    name: str,
    path: str,
    status: str = "completed",
    conclusion: str | None = "success",
    head_branch: str = "infra/sei-pr85-validation",
    head_sha: str = _VAL_SHA,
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


_VALID_BACKEND_YAML = "\n".join(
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

_VALID_FRONTEND_YAML = "\n".join(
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


class _FakeGitHubClient:
    def __init__(
        self,
        *,
        pr: dict[str, Any] | None = None,
        compare: dict[str, Any] | None = None,
        runs: list[dict[str, Any]] | None = None,
        files: dict[str, tuple[str, str | None]] | None = None,
    ) -> None:
        self.pr = pr or {
            "number": 85,
            "state": "open",
            "head": {
                "ref": "fix/gsc-seo-rankmath-integrations",
                "sha": _PR_HEAD_SHA,
                "repo": {"full_name": _REPO},
            },
            "base": {"ref": "main", "repo": {"full_name": _REPO}},
        }
        self.compare = compare or {
            "status": "ahead",
            "behind_by": 0,
            "files": [
                {
                    "filename": ".github/workflows/sei-pr85-backend.yml",
                    "status": "added",
                    "sha": "blob-backend-1",
                },
                {
                    "filename": ".github/workflows/sei-pr85-frontend.yml",
                    "status": "added",
                    "sha": "blob-frontend-1",
                },
            ],
        }
        self.runs = runs or []
        self.files = files or {
            ".github/workflows/sei-pr85-backend.yml": (_VALID_BACKEND_YAML, "blob-backend-1"),
            ".github/workflows/sei-pr85-frontend.yml": (_VALID_FRONTEND_YAML, "blob-frontend-1"),
        }
        self.published_statuses: list[Any] = []

    def get_pull_request(self, pr_number: int) -> dict[str, Any]:
        assert pr_number == 85
        return self.pr

    def compare_commits(self, base_sha: str, head_sha: str) -> dict[str, Any]:
        assert base_sha == _PR_HEAD_SHA
        assert head_sha == _VAL_SHA
        return self.compare

    def get_file_content(self, path: str, *, ref: str) -> tuple[str, str | None]:
        assert ref == _VAL_SHA
        return self.files[path]

    def list_workflow_runs(self, *, branch: str, head_sha: str) -> list[dict[str, Any]]:
        return [
            r for r in self.runs if r.get("head_branch") == branch and r.get("head_sha") == head_sha
        ]

    def create_commit_status(self, status: Any) -> None:
        self.published_statuses.append(status)


class SeiPr85StatusReporterTests(unittest.TestCase):
    def test_publishes_all_success_statuses_when_both_workflows_succeed(self) -> None:
        backend_run = _make_run(
            run_id=49514288426,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
        )
        frontend_run = _make_run(
            run_id=49514288516,
            name="SEI PR85 Frontend Validation",
            path=".github/workflows/sei-pr85-frontend.yml",
        )
        client = _FakeGitHubClient(runs=[backend_run, frontend_run])

        outcome = evaluate_and_report(_make_event(frontend_run), client)

        self.assertTrue(outcome.published)
        self.assertEqual(outcome.pr_head_sha, _PR_HEAD_SHA)
        self.assertEqual(outcome.validation_sha, _VAL_SHA)
        self.assertEqual(len(client.published_statuses), 3)

        by_ctx = {s.context: s for s in client.published_statuses}
        self.assertEqual(by_ctx[STATUS_CONTEXT_BACKEND].state, "success")
        self.assertEqual(by_ctx[STATUS_CONTEXT_BACKEND].sha, _PR_HEAD_SHA)
        self.assertEqual(
            by_ctx[STATUS_CONTEXT_BACKEND].target_url,
            f"https://github.com/{_REPO}/actions/runs/49514288426",
        )
        self.assertEqual(by_ctx[STATUS_CONTEXT_FRONTEND].state, "success")
        self.assertEqual(
            by_ctx[STATUS_CONTEXT_FRONTEND].target_url,
            f"https://github.com/{_REPO}/actions/runs/49514288516",
        )
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].state, "success")

    def test_rejects_invalid_workflow_name_and_missing_or_spoofed_path(self) -> None:
        invalid_name_run = _make_run(
            run_id=101,
            name="Arbitrary Workflow",
            path=".github/workflows/sei-pr85-backend.yml",
        )
        client_a = _FakeGitHubClient()
        res_a = evaluate_and_report(_make_event(invalid_name_run), client_a)
        self.assertFalse(res_a.published)
        self.assertEqual(client_a.published_statuses, [])

        spoofed_path_run = _make_run(
            run_id=102,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/untrusted.yml",
        )
        client_b = _FakeGitHubClient()
        res_b = evaluate_and_report(_make_event(spoofed_path_run), client_b)
        self.assertFalse(res_b.published)
        self.assertEqual(client_b.published_statuses, [])

        # Missing workflow path in both workflow_run and workflow must fail closed.
        missing_path_run = _make_run(
            run_id=103,
            name="SEI PR85 Backend Validation",
            path="",
        )
        missing_path_run.pop("path")
        missing_path_event = _make_event(
            _make_run(
                run_id=103,
                name="SEI PR85 Backend Validation",
                path=".github/workflows/sei-pr85-backend.yml",
            )
        )
        missing_path_event["workflow_run"] = missing_path_run
        missing_path_event["workflow"] = {"name": "SEI PR85 Backend Validation"}
        client_c = _FakeGitHubClient()
        res_c = evaluate_and_report(missing_path_event, client_c)
        self.assertFalse(res_c.published)
        self.assertEqual(client_c.published_statuses, [])

        # Listed sibling run missing path must be ignored (pending, never success).
        ok_backend = _make_run(
            run_id=104,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
        )
        frontend_no_path = _make_run(
            run_id=105,
            name="SEI PR85 Frontend Validation",
            path="",
        )
        frontend_no_path.pop("path")
        client_d = _FakeGitHubClient(runs=[ok_backend, frontend_no_path])
        res_d = evaluate_and_report(_make_event(ok_backend), client_d)
        self.assertTrue(res_d.published)
        by_ctx = {s.context: s for s in client_d.published_statuses}
        self.assertEqual(by_ctx[STATUS_CONTEXT_FRONTEND].state, "pending")
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].state, "pending")

    def test_rejects_missing_or_wrong_repository_identity_branch_and_event(self) -> None:
        wrong_branch = _make_run(
            run_id=201,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
            head_branch="fix/gsc-seo-rankmath-integrations",
        )
        client_a = _FakeGitHubClient()
        self.assertFalse(evaluate_and_report(_make_event(wrong_branch), client_a).published)
        self.assertEqual(client_a.published_statuses, [])

        non_push = _make_run(
            run_id=202,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
            event="pull_request",
        )
        client_b = _FakeGitHubClient()
        self.assertFalse(evaluate_and_report(_make_event(non_push), client_b).published)
        self.assertEqual(client_b.published_statuses, [])

        wrong_repo_run = _make_run(
            run_id=203,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
            head_repo="evil/fork-repo",
        )
        client_c = _FakeGitHubClient()
        self.assertFalse(evaluate_and_report(_make_event(wrong_repo_run), client_c).published)
        self.assertEqual(client_c.published_statuses, [])

        client_d = _FakeGitHubClient()
        res_d = evaluate_and_report(_make_event(wrong_repo_run, repo="evil/fork-repo"), client_d)
        self.assertFalse(res_d.published)
        self.assertEqual(client_d.published_statuses, [])

        # Missing workflow_run.repository or workflow_run.head_repository must fail closed.
        missing_run_repo = _make_run(
            run_id=204,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
        )
        missing_run_repo.pop("repository")
        client_e = _FakeGitHubClient()
        self.assertFalse(evaluate_and_report(_make_event(missing_run_repo), client_e).published)
        self.assertEqual(client_e.published_statuses, [])

        missing_head_repo = _make_run(
            run_id=205,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
        )
        missing_head_repo.pop("head_repository")
        client_f = _FakeGitHubClient()
        self.assertFalse(evaluate_and_report(_make_event(missing_head_repo), client_f).published)
        self.assertEqual(client_f.published_statuses, [])

        # Listed sibling run missing repository identity must be rejected (pending, never success).
        valid_backend = _make_run(
            run_id=206,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
        )
        frontend_no_head_repo = _make_run(
            run_id=207,
            name="SEI PR85 Frontend Validation",
            path=".github/workflows/sei-pr85-frontend.yml",
        )
        frontend_no_head_repo.pop("head_repository")
        client_g = _FakeGitHubClient(runs=[valid_backend, frontend_no_head_repo])
        res_g = evaluate_and_report(_make_event(valid_backend), client_g)
        self.assertTrue(res_g.published)
        by_ctx_g = {s.context: s for s in client_g.published_statuses}
        self.assertEqual(by_ctx_g[STATUS_CONTEXT_FRONTEND].state, "pending")
        self.assertEqual(by_ctx_g[STATUS_CONTEXT_COMBINED].state, "pending")

    def test_mismatched_validation_commits_never_publish_combined_success(self) -> None:
        backend_run = _make_run(
            run_id=301,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
            head_sha=_VAL_SHA,
        )
        # Frontend succeeded only on an older validation SHA, not _VAL_SHA.
        older_frontend_run = _make_run(
            run_id=300,
            name="SEI PR85 Frontend Validation",
            path=".github/workflows/sei-pr85-frontend.yml",
            head_sha=_OTHER_SHA,
        )
        client_a = _FakeGitHubClient(runs=[backend_run, older_frontend_run])
        res_a = evaluate_and_report(_make_event(backend_run), client_a)
        self.assertTrue(res_a.published)
        by_ctx = {s.context: s for s in client_a.published_statuses}
        self.assertEqual(by_ctx[STATUS_CONTEXT_BACKEND].state, "success")
        self.assertEqual(by_ctx[STATUS_CONTEXT_FRONTEND].state, "pending")
        self.assertEqual(by_ctx[STATUS_CONTEXT_COMBINED].state, "pending")

        # Stale validation commit (PR head moved ahead after validation).
        client_b = _FakeGitHubClient(
            runs=[backend_run],
            compare={"status": "diverged", "behind_by": 1, "files": []},
        )
        res_b = evaluate_and_report(_make_event(backend_run), client_b)
        self.assertFalse(res_b.published)
        self.assertEqual(client_b.published_statuses, [])

        # Validation commit alters non-workflow code vs PR head.
        client_c = _FakeGitHubClient(
            runs=[backend_run],
            compare={
                "status": "ahead",
                "behind_by": 0,
                "files": [
                    {"filename": ".github/workflows/sei-pr85-backend.yml", "status": "added"},
                    {"filename": ".github/workflows/sei-pr85-frontend.yml", "status": "added"},
                    {"filename": "backend/src/icpe/main.py", "status": "modified"},
                ],
            },
        )
        res_c = evaluate_and_report(_make_event(backend_run), client_c)
        self.assertFalse(res_c.published)
        self.assertEqual(client_c.published_statuses, [])

        # Missing, malformed, or incomplete compare API files must fail closed.
        invalid_compares: list[dict[str, Any]] = [
            {"status": "ahead", "behind_by": 0},
            {"status": "ahead", "behind_by": 0, "files": []},
            {"status": "ahead", "behind_by": 0, "files": "not-a-list"},
            {"status": "ahead", "behind_by": 0, "files": ["bad-entry"]},
            {
                "status": "ahead",
                "behind_by": 0,
                "files": [
                    {"filename": ".github/workflows/sei-pr85-backend.yml", "status": "added"},
                ],
            },
            {
                "status": "ahead",
                "behind_by": 0,
                "files": [
                    {"filename": ".github/workflows/sei-pr85-backend.yml", "status": "added"},
                    {"filename": ".github/workflows/sei-pr85-backend.yml", "status": "added"},
                ],
            },
            {
                "status": "ahead",
                "behind_by": 0,
                "files": [
                    {"filename": ".github/workflows/sei-pr85-backend.yml", "status": "removed"},
                    {"filename": ".github/workflows/sei-pr85-frontend.yml", "status": "added"},
                ],
            },
        ]
        for bad_compare in invalid_compares:
            bad_client = _FakeGitHubClient(runs=[backend_run], compare=bad_compare)
            res_bad = evaluate_and_report(_make_event(backend_run), bad_client)
            self.assertFalse(res_bad.published, f"Expected rejection for {bad_compare!r}")
            self.assertEqual(bad_client.published_statuses, [])

    def test_rejects_closed_or_mismatched_pr(self) -> None:
        backend_run = _make_run(
            run_id=401,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
        )
        closed_pr_client = _FakeGitHubClient(
            pr={
                "number": 85,
                "state": "closed",
                "head": {
                    "ref": "fix/gsc-seo-rankmath-integrations",
                    "sha": _PR_HEAD_SHA,
                    "repo": {"full_name": _REPO},
                },
                "base": {"ref": "main", "repo": {"full_name": _REPO}},
            }
        )
        res_closed = evaluate_and_report(_make_event(backend_run), closed_pr_client)
        self.assertFalse(res_closed.published)
        self.assertEqual(closed_pr_client.published_statuses, [])

        wrong_branch_pr_client = _FakeGitHubClient(
            pr={
                "number": 85,
                "state": "open",
                "head": {
                    "ref": "other-branch",
                    "sha": _PR_HEAD_SHA,
                    "repo": {"full_name": _REPO},
                },
                "base": {"ref": "main", "repo": {"full_name": _REPO}},
            }
        )
        res_wrong = evaluate_and_report(_make_event(backend_run), wrong_branch_pr_client)
        self.assertFalse(res_wrong.published)
        self.assertEqual(wrong_branch_pr_client.published_statuses, [])

    def test_failed_and_pending_workflow_cases(self) -> None:
        failed_backend = _make_run(
            run_id=501,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
            status="completed",
            conclusion="failure",
        )
        ok_frontend = _make_run(
            run_id=502,
            name="SEI PR85 Frontend Validation",
            path=".github/workflows/sei-pr85-frontend.yml",
            status="completed",
            conclusion="success",
        )
        client_fail = _FakeGitHubClient(runs=[failed_backend, ok_frontend])
        res_fail = evaluate_and_report(_make_event(ok_frontend), client_fail)
        self.assertTrue(res_fail.published)
        by_ctx_fail = {s.context: s for s in client_fail.published_statuses}
        self.assertEqual(by_ctx_fail[STATUS_CONTEXT_BACKEND].state, "failure")
        self.assertEqual(by_ctx_fail[STATUS_CONTEXT_FRONTEND].state, "success")
        self.assertEqual(by_ctx_fail[STATUS_CONTEXT_COMBINED].state, "failure")

        # Cancelled run also maps fail-closed to failure.
        cancelled_frontend = _make_run(
            run_id=503,
            name="SEI PR85 Frontend Validation",
            path=".github/workflows/sei-pr85-frontend.yml",
            status="completed",
            conclusion="cancelled",
        )
        ok_backend = _make_run(
            run_id=504,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
            status="completed",
            conclusion="success",
        )
        client_cancel = _FakeGitHubClient(runs=[ok_backend, cancelled_frontend])
        evaluate_and_report(_make_event(cancelled_frontend), client_cancel)
        by_ctx_cancel = {s.context: s for s in client_cancel.published_statuses}
        self.assertEqual(by_ctx_cancel[STATUS_CONTEXT_FRONTEND].state, "failure")
        self.assertEqual(by_ctx_cancel[STATUS_CONTEXT_COMBINED].state, "failure")

        # In-progress sibling reports pending for sibling and combined status.
        running_frontend = _make_run(
            run_id=505,
            name="SEI PR85 Frontend Validation",
            path=".github/workflows/sei-pr85-frontend.yml",
            status="in_progress",
            conclusion=None,
        )
        client_pending = _FakeGitHubClient(runs=[ok_backend, running_frontend])
        evaluate_and_report(_make_event(ok_backend), client_pending)
        by_ctx_pending = {s.context: s for s in client_pending.published_statuses}
        self.assertEqual(by_ctx_pending[STATUS_CONTEXT_BACKEND].state, "success")
        self.assertEqual(by_ctx_pending[STATUS_CONTEXT_FRONTEND].state, "pending")
        self.assertEqual(by_ctx_pending[STATUS_CONTEXT_COMBINED].state, "pending")

    def test_rejects_tampered_or_weakened_validation_workflows(self) -> None:
        backend_run = _make_run(
            run_id=601,
            name="SEI PR85 Backend Validation",
            path=".github/workflows/sei-pr85-backend.yml",
        )
        tampered_backends = [
            # Move required commands into env or echo instead of executing real checks.
            _VALID_BACKEND_YAML.replace(
                "run: uv run pytest -v",
                'env:\n          FAKE_CMD: "uv run pytest -v"\n        run: echo skipped',
            ),
            _VALID_BACKEND_YAML.replace(
                "run: uv run pytest -v",
                'run: echo "uv run pytest -v"',
            ),
            _VALID_BACKEND_YAML.replace(
                "name: Run mypy strict type check\n",
                "name: uv run mypy src\n",
            ).replace("run: uv run mypy src", "run: echo skipped"),
            _VALID_BACKEND_YAML.replace(
                "[self-hosted, linux, x64, sei-ephemeral]",
                "ubuntu-latest",
            ),
            _VALID_BACKEND_YAML.replace("push:", "pull_request:\n  push:"),
            _VALID_BACKEND_YAML.replace("contents: read", "contents: read\n  statuses: write"),
            _VALID_BACKEND_YAML + "\n      - run: ls /var/run/docker.sock\n",
        ]
        for bad_yaml in tampered_backends:
            self.assertNotEqual(bad_yaml, _VALID_BACKEND_YAML)
            client = _FakeGitHubClient(
                runs=[backend_run],
                files={
                    ".github/workflows/sei-pr85-backend.yml": (bad_yaml, "blob-backend-1"),
                    ".github/workflows/sei-pr85-frontend.yml": (
                        _VALID_FRONTEND_YAML,
                        "blob-frontend-1",
                    ),
                },
            )
            res = evaluate_and_report(_make_event(backend_run), client)
            self.assertFalse(res.published)
            self.assertEqual(client.published_statuses, [])

        # Tampered frontend workflow (command moved to echo/env or altered) must fail closed.
        tampered_frontends = [
            _VALID_FRONTEND_YAML.replace(
                "run: bun run build",
                'env:\n          FAKE_CMD: "bun run build"\n        run: echo skipped',
            ),
            _VALID_FRONTEND_YAML.replace("run: bun run test", 'run: echo "bun run test"'),
        ]
        for bad_fe_yaml in tampered_frontends:
            self.assertNotEqual(bad_fe_yaml, _VALID_FRONTEND_YAML)
            bad_fe_client = _FakeGitHubClient(
                runs=[backend_run],
                files={
                    ".github/workflows/sei-pr85-backend.yml": (
                        _VALID_BACKEND_YAML,
                        "blob-backend-1",
                    ),
                    ".github/workflows/sei-pr85-frontend.yml": (bad_fe_yaml, "blob-frontend-1"),
                },
            )
            res_fe = evaluate_and_report(_make_event(backend_run), bad_fe_client)
            self.assertFalse(res_fe.published)
            self.assertEqual(bad_fe_client.published_statuses, [])

        # Blob SHA mismatch between compare and contents API must fail closed.
        sha_mismatch_client = _FakeGitHubClient(
            runs=[backend_run],
            files={
                ".github/workflows/sei-pr85-backend.yml": (_VALID_BACKEND_YAML, "blob-tampered"),
                ".github/workflows/sei-pr85-frontend.yml": (
                    _VALID_FRONTEND_YAML,
                    "blob-frontend-1",
                ),
            },
        )
        res_sha = evaluate_and_report(_make_event(backend_run), sha_mismatch_client)
        self.assertFalse(res_sha.published)
        self.assertEqual(sha_mismatch_client.published_statuses, [])

    def test_http_errors_never_leak_token(self) -> None:
        secret_token = "ghs_super_secret_token_never_log"
        client = UrllibGitHubClient(repo=_REPO, token=secret_token)
        err = urllib.error.HTTPError(
            url=f"https://api.github.com/repos/{_REPO}/pulls/85",
            code=403,
            msg="Forbidden",
            hdrs=None,  # type: ignore[arg-type]
            fp=None,
        )
        with (
            patch("urllib.request.urlopen", side_effect=err),
            self.assertRaises(RuntimeError) as ctx,
        ):
            client.get_pull_request(85)
        self.assertIn("HTTP 403", str(ctx.exception))
        self.assertNotIn(secret_token, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
