"""Unit and security regression tests for the SEI Trusted Controller."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CONTROLLER_PATH = _REPO_ROOT / "deploy" / "sei" / "controller" / "sei_controller.py"
_SPEC = importlib.util.spec_from_file_location("sei_controller", _CONTROLLER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MOD = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = _MOD
_SPEC.loader.exec_module(_MOD)

ControllerConfig = _MOD.ControllerConfig
GitHubAppClient = _MOD.GitHubAppClient
AuditLogger = _MOD.AuditLogger
StateStore = _MOD.StateStore
SeiController = _MOD.SeiController
RECENT_JOB_DEDUP_TTL_SEC = _MOD.RECENT_JOB_DEDUP_TTL_SEC
_BASE = "/repos/seoprime90/intelligent-content-studio/actions"


def _runs_url(page: int = 1) -> str:
    return f"{_BASE}/runs?per_page=50&page={page}"


def _jobs_url(run_id: int, page: int = 1) -> str:
    return f"{_BASE}/runs/{run_id}/jobs?filter=latest&per_page=100&page={page}"


def _make_config(tmp_dir: Path) -> Any:
    pem = tmp_dir / "app.pem"
    pem.write_text("dummy-pem", encoding="utf-8")
    return ControllerConfig(
        github_app_id="12345",
        github_installation_id="67890",
        github_owner="seoprime90",
        github_repo="intelligent-content-studio",
        private_key_path=str(pem),
        state_dir=str(tmp_dir / "state"),
        audit_log_path=str(tmp_dir / "audit.jsonl"),
        poll_interval_sec=5,
        idle_runner_timeout_sec=10,
    )


class _StubGitHubClient(GitHubAppClient):
    """In-memory stub for GitHub REST API responses."""

    def __init__(
        self,
        config: Any,
        routes: dict[str, dict[str, Any]],
    ) -> None:
        super().__init__(config, jwt_builder=lambda _app_id, _pem: "stub-jwt")
        self._cached_token = "stub-inst-token"
        self._token_expires_epoch = time.time() + 3600
        self.routes = routes
        self.calls: list[tuple[str, str]] = []

    def _request(
        self,
        method: str,
        path: str,
        bearer_token: str,
        body: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> dict[str, Any] | None:
        self.calls.append((method, path))
        if path in self.routes:
            return self.routes[path]
        if allow_404:
            return None
        return {"workflow_runs": [], "total_count": 0, "jobs": []}


class _LifecycleStubGitHub(_StubGitHubClient):
    """Stub GitHub client for full run_one_ephemeral_job lifecycle tests."""

    def __init__(
        self,
        config: Any,
        routes: dict[str, dict[str, Any]] | None = None,
        job_responses: list[dict[str, Any] | Exception | None] | None = None,
    ) -> None:
        super().__init__(config, routes or {})
        self.jit_calls = 0
        self._job_responses = list(job_responses or [])

    def create_jit_runner(self, runner_name: str) -> dict[str, Any]:
        self.jit_calls += 1
        return {
            "runner": {"id": 888, "ephemeral": True},
            "encoded_jit_config": "jit-secret-value",
        }

    def get_runner(self, runner_id: int) -> dict[str, Any] | None:
        return None  # consumed by GitHub

    def delete_runner(self, runner_id: int) -> bool:
        return False

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        if not self._job_responses:
            return {"id": job_id, "status": "completed", "runner_id": 888}
        nxt = self._job_responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class _FakeProcess:
    def __init__(self, returncode: int = 0) -> None:
        self._rc = returncode
        self.stdout = None
        self.stderr = None

    def poll(self) -> int:
        return self._rc

    def terminate(self) -> None:
        pass

    def kill(self) -> None:
        pass

    def wait(self, timeout: float | None = None) -> int:
        return self._rc


class TestSeiControllerJobDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.config = _make_config(self.tmp_path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_discovers_queued_job_in_pending_workflow_run(self) -> None:
        routes = {
            _runs_url(1): {
                "total_count": 1,
                "workflow_runs": [
                    {"id": 49712781624, "status": "pending"},
                ],
            },
            _jobs_url(49712781624, 1): {
                "jobs": [
                    {
                        "id": 153142162186,
                        "name": "Build and Push Backend & Frontend Images",
                        "status": "queued",
                        "runner_id": 0,
                        "labels": ["self-hosted", "linux", "x64", "sei-ephemeral"],
                    }
                ]
            },
        }
        client = _StubGitHubClient(self.config, routes)
        job = client.find_queued_matching_job()
        self.assertEqual(
            job,
            {
                "run_id": 49712781624,
                "github_job_id": 153142162186,
                "name": "Build and Push Backend & Frontend Images",
            },
        )

    def test_discovers_queued_job_in_in_progress_and_waiting_runs(self) -> None:
        for run_status in ("in_progress", "waiting"):
            with self.subTest(run_status=run_status):
                routes = {
                    _runs_url(1): {
                        "total_count": 1,
                        "workflow_runs": [{"id": 9001, "status": run_status}],
                    },
                    _jobs_url(9001, 1): {
                        "jobs": [
                            {
                                "id": 1001,
                                "name": "Already running",
                                "status": "in_progress",
                                "runner_id": 77,
                                "labels": ["self-hosted", "linux", "x64", "sei-ephemeral"],
                            },
                            {
                                "id": 1002,
                                "name": "Second job queued",
                                "status": "queued",
                                "runner_id": None,
                                "labels": ["self-hosted", "sei-ephemeral"],
                            },
                        ]
                    },
                }
                client = _StubGitHubClient(self.config, routes)
                job = client.find_queued_matching_job()
                self.assertEqual(
                    job,
                    {
                        "run_id": 9001,
                        "github_job_id": 1002,
                        "name": "Second job queued",
                    },
                )

    def test_skips_completed_runs_without_fetching_jobs(self) -> None:
        routes = {
            "/repos/seoprime90/intelligent-content-studio/actions/runs?per_page=50&page=1": {
                "total_count": 2,
                "workflow_runs": [
                    {"id": 101, "status": "completed"},
                    {"id": 102, "status": "cancelled"},
                ],
            },
        }
        client = _StubGitHubClient(self.config, routes)
        self.assertIsNone(client.find_queued_matching_job())
        self.assertEqual(
            client.calls,
            [
                (
                    "GET",
                    "/repos/seoprime90/intelligent-content-studio/actions/runs?per_page=50&page=1",
                )
            ],
        )

    def test_rejects_label_mismatch_and_already_assigned_jobs(self) -> None:
        routes = {
            _runs_url(1): {
                "total_count": 1,
                "workflow_runs": [{"id": 201, "status": "queued"}],
            },
            _jobs_url(201, 1): {
                "jobs": [
                    {
                        "id": 301,
                        "name": "Hosted job",
                        "status": "queued",
                        "runner_id": 0,
                        "labels": ["ubuntu-latest"],
                    },
                    {
                        "id": 302,
                        "name": "Extra label job",
                        "status": "queued",
                        "runner_id": 0,
                        "labels": ["self-hosted", "linux", "x64", "sei-ephemeral", "gpu"],
                    },
                    {
                        "id": 303,
                        "name": "Empty labels job",
                        "status": "queued",
                        "runner_id": 0,
                        "labels": [],
                    },
                    {
                        "id": 304,
                        "name": "Already assigned runner",
                        "status": "queued",
                        "runner_id": 555,
                        "labels": ["self-hosted", "linux", "x64", "sei-ephemeral"],
                    },
                ]
            },
        }
        client = _StubGitHubClient(self.config, routes)
        self.assertIsNone(client.find_queued_matching_job())

    def test_rejects_jobs_missing_sei_ephemeral_label_and_accepts_valid_sei_labels(
        self,
    ) -> None:
        for labels in (["self-hosted"], ["self-hosted", "linux", "x64"]):
            with self.subTest(rejected_labels=labels):
                routes = {
                    _runs_url(1): {
                        "total_count": 1,
                        "workflow_runs": [{"id": 210, "status": "pending"}],
                    },
                    _jobs_url(210, 1): {
                        "jobs": [
                            {
                                "id": 310,
                                "name": "Generic self-hosted job",
                                "status": "queued",
                                "runner_id": 0,
                                "labels": labels,
                            }
                        ]
                    },
                }
                client = _StubGitHubClient(self.config, routes)
                self.assertIsNone(client.find_queued_matching_job())

        for labels in (
            ["sei-ephemeral"],
            ["self-hosted", "sei-ephemeral"],
            ["self-hosted", "linux", "x64", "sei-ephemeral"],
        ):
            with self.subTest(accepted_labels=labels):
                routes = {
                    _runs_url(1): {
                        "total_count": 1,
                        "workflow_runs": [{"id": 211, "status": "pending"}],
                    },
                    _jobs_url(211, 1): {
                        "jobs": [
                            {
                                "id": 311,
                                "name": "Explicit SEI job",
                                "status": "queued",
                                "runner_id": 0,
                                "labels": labels,
                            }
                        ]
                    },
                }
                client = _StubGitHubClient(self.config, routes)
                job = client.find_queued_matching_job()
                self.assertIsNotNone(job)
                assert job is not None
                self.assertEqual(job["github_job_id"], 311)

    def test_paginates_workflow_runs_and_jobs(self) -> None:
        page1_runs = [{"id": i, "status": "completed"} for i in range(1, 51)]
        page2_runs = [
            {"id": 50, "status": "completed"},  # duplicate across page boundary
            {"id": 51, "status": "pending"},
        ]
        job_page1 = [
            {
                "id": 2000 + i,
                "name": f"Done {i}",
                "status": "completed",
                "runner_id": 10,
                "labels": ["self-hosted"],
            }
            for i in range(1, 101)
        ]
        job_page2 = [
            {
                "id": 9999,
                "name": "Target queued job on page 2",
                "status": "queued",
                "runner_id": 0,
                "labels": ["self-hosted", "linux", "x64", "sei-ephemeral"],
            }
        ]
        routes = {
            _runs_url(1): {
                "total_count": 52,
                "workflow_runs": page1_runs,
            },
            _runs_url(2): {
                "total_count": 52,
                "workflow_runs": page2_runs,
            },
            _jobs_url(51, 1): {
                "jobs": job_page1,
            },
            _jobs_url(51, 2): {
                "jobs": job_page2,
            },
        }
        client = _StubGitHubClient(self.config, routes)
        job = client.find_queued_matching_job()
        self.assertEqual(
            job,
            {
                "run_id": 51,
                "github_job_id": 9999,
                "name": "Target queued job on page 2",
            },
        )

    def test_dedup_prevents_reprovisioning_recently_consumed_job_until_ttl(self) -> None:
        now = [1000.0]
        routes = {
            _runs_url(1): {
                "total_count": 1,
                "workflow_runs": [{"id": 700, "status": "pending"}],
            },
            _jobs_url(700, 1): {
                "jobs": [
                    {
                        "id": 7001,
                        "name": "Target job",
                        "status": "queued",
                        "runner_id": 0,
                        "labels": ["self-hosted", "linux", "x64", "sei-ephemeral"],
                    }
                ]
            },
        }
        client = _StubGitHubClient(self.config, routes)
        audit = AuditLogger(self.config.audit_log_path)
        state = StateStore(self.config.state_dir)
        controller = SeiController(
            self.config,
            client,
            audit,
            state,
            monotonic_fn=lambda: now[0],
        )

        # Simulate successful consumption of job 7001
        controller._record_consumed_job({"run_id": 700, "github_job_id": 7001})
        self.assertIsNone(
            client.find_queued_matching_job(exclude_job_ids=controller._active_excluded_job_ids())
        )

        # After TTL expires, job can be discovered again if still queued
        now[0] += RECENT_JOB_DEDUP_TTL_SEC + 1.0
        discovered = client.find_queued_matching_job(
            exclude_job_ids=controller._active_excluded_job_ids()
        )
        self.assertIsNotNone(discovered)
        assert discovered is not None
        self.assertEqual(discovered["github_job_id"], 7001)

    def test_concurrent_provisioning_is_blocked_by_provision_lock(self) -> None:
        entered_popen = threading.Event()
        release_popen = threading.Event()

        class _LifecycleGitHub(_StubGitHubClient):
            def __init__(self, config: Any) -> None:
                super().__init__(config, {})
                self.jit_calls = 0

            def create_jit_runner(self, runner_name: str) -> dict[str, Any]:
                self.jit_calls += 1
                return {
                    "runner": {"id": 888, "ephemeral": True},
                    "encoded_jit_config": "jit-secret-value",
                }

            def get_runner(self, runner_id: int) -> dict[str, Any] | None:
                return None  # consumed by GitHub

            def delete_runner(self, runner_id: int) -> bool:
                return False

        def fake_popen(*_args: Any, **_kwargs: Any) -> _FakeProcess:
            entered_popen.set()
            release_popen.wait(timeout=5)
            return _FakeProcess(returncode=0)

        def fake_cleanup(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        gh = _LifecycleGitHub(self.config)
        audit = AuditLogger(self.config.audit_log_path)
        state = StateStore(self.config.state_dir)
        controller = SeiController(
            self.config,
            gh,
            audit,
            state,
            runner_fn=fake_cleanup,
            popen_fn=fake_popen,
        )

        results: list[Any] = []
        t1 = threading.Thread(
            target=lambda: results.append(
                controller.run_one_ephemeral_job({"run_id": 1, "github_job_id": 5001})
            )
        )
        t1.start()
        self.assertTrue(entered_popen.wait(timeout=5))

        with self.assertRaisesRegex(RuntimeError, "Provisioning already in progress"):
            controller.run_one_ephemeral_job({"run_id": 1, "github_job_id": 5001})

        release_popen.set()
        t1.join(timeout=5)
        self.assertEqual(results, [0])
        self.assertEqual(gh.jit_calls, 1)

    def test_validate_jit_rejects_non_ephemeral_and_cleanup_failure_fails_closed(
        self,
    ) -> None:
        with self.assertRaisesRegex(ValueError, "non-ephemeral"):
            SeiController.validate_jit_response(
                {
                    "runner": {"id": 10, "ephemeral": False},
                    "encoded_jit_config": "abc",
                }
            )

        class _CleanupFailGitHub(_StubGitHubClient):
            def create_jit_runner(self, runner_name: str) -> dict[str, Any]:
                return {
                    "runner": {"id": 999, "ephemeral": True},
                    "encoded_jit_config": "jit-secret-value",
                }

            def get_runner(self, runner_id: int) -> dict[str, Any] | None:
                return None

        def failing_cleanup(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr="cleanup error"
            )

        gh = _CleanupFailGitHub(self.config, {})
        audit = AuditLogger(self.config.audit_log_path)
        state = StateStore(self.config.state_dir)
        controller = SeiController(
            self.config,
            gh,
            audit,
            state,
            runner_fn=failing_cleanup,
            popen_fn=lambda *_a, **_kw: _FakeProcess(returncode=0),
        )
        with self.assertRaisesRegex(RuntimeError, "Post-job cleanup failed"):
            controller.run_one_ephemeral_job({"run_id": 1, "github_job_id": 6001})
        self.assertTrue(state.is_unhealthy())

    def test_runner_consumed_by_different_job_does_not_suppress_selected_job(
        self,
    ) -> None:
        routes = {
            _runs_url(1): {
                "total_count": 1,
                "workflow_runs": [{"id": 800, "status": "pending"}],
            },
            _jobs_url(800, 1): {
                "jobs": [
                    {
                        "id": 7001,
                        "name": "Selected job still queued",
                        "status": "queued",
                        "runner_id": 0,
                        "labels": ["self-hosted", "linux", "x64", "sei-ephemeral"],
                    }
                ]
            },
        }
        gh = _LifecycleStubGitHub(
            self.config,
            routes=routes,
            job_responses=[
                {"id": 7001, "status": "queued", "runner_id": 0},
                {"id": 7001, "status": "queued", "runner_id": 0},
            ],
        )
        controller = SeiController(
            self.config,
            gh,
            AuditLogger(self.config.audit_log_path),
            StateStore(self.config.state_dir),
            runner_fn=lambda *_a, **_kw: subprocess.CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            ),
            popen_fn=lambda *_a, **_kw: _FakeProcess(returncode=0),
            sleep_fn=lambda _s: None,
        )

        rc = controller.run_one_ephemeral_job({"run_id": 800, "github_job_id": 7001})
        self.assertEqual(rc, 0)
        self.assertEqual(controller._active_excluded_job_ids(), set())
        rediscovered = gh.find_queued_matching_job(
            exclude_job_ids=controller._active_excluded_job_ids()
        )
        self.assertIsNotNone(rediscovered)
        assert rediscovered is not None
        self.assertEqual(rediscovered["github_job_id"], 7001)

    def test_job_consumption_handles_eventual_consistency(self) -> None:
        gh = _LifecycleStubGitHub(
            self.config,
            job_responses=[
                {"id": 7002, "status": "queued", "runner_id": 0},
                {"id": 7002, "status": "completed", "runner_id": 888},
            ],
        )
        controller = SeiController(
            self.config,
            gh,
            AuditLogger(self.config.audit_log_path),
            StateStore(self.config.state_dir),
            runner_fn=lambda *_a, **_kw: subprocess.CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            ),
            popen_fn=lambda *_a, **_kw: _FakeProcess(returncode=0),
            sleep_fn=lambda _s: None,
        )

        rc = controller.run_one_ephemeral_job({"run_id": 801, "github_job_id": 7002})
        self.assertEqual(rc, 0)
        self.assertIn(7002, controller._active_excluded_job_ids())

    def test_failed_verification_and_failed_provisioning_remain_retryable(
        self,
    ) -> None:
        for job_responses in (
            [RuntimeError("GitHub API 502"), RuntimeError("GitHub API 502")],
            [None, None],
        ):
            with self.subTest(job_responses=job_responses):
                gh = _LifecycleStubGitHub(self.config, job_responses=job_responses)
                controller = SeiController(
                    self.config,
                    gh,
                    AuditLogger(self.config.audit_log_path),
                    StateStore(self.config.state_dir),
                    runner_fn=lambda *_a, **_kw: subprocess.CompletedProcess(
                        args=[], returncode=0, stdout="", stderr=""
                    ),
                    popen_fn=lambda *_a, **_kw: _FakeProcess(returncode=0),
                    sleep_fn=lambda _s: None,
                )
                rc = controller.run_one_ephemeral_job({"run_id": 802, "github_job_id": 7003})
                self.assertEqual(rc, 0)
                self.assertEqual(controller._active_excluded_job_ids(), set())

        # Failed provisioning (exit_code != 0) must also remain retryable
        gh_fail = _LifecycleStubGitHub(self.config)
        controller_fail = SeiController(
            self.config,
            gh_fail,
            AuditLogger(self.config.audit_log_path),
            StateStore(self.config.state_dir),
            runner_fn=lambda *_a, **_kw: subprocess.CompletedProcess(
                args=[], returncode=0, stdout="", stderr=""
            ),
            popen_fn=lambda *_a, **_kw: _FakeProcess(returncode=1),
            sleep_fn=lambda _s: None,
        )
        with self.assertRaises(_MOD.ProvisioningFailureError):
            controller_fail.run_one_ephemeral_job({"run_id": 803, "github_job_id": 7004})
        self.assertEqual(controller_fail._active_excluded_job_ids(), set())


if __name__ == "__main__":
    unittest.main()
