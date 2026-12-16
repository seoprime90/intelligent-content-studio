#!/usr/bin/env python3
"""SEI Trusted Controller for ephemeral GitHub Actions self-hosted runners."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LOG = logging.getLogger("sei-controller")

DEFAULT_CONFIG_PATH = "/etc/sei/controller.json"
GITHUB_API_VERSION = "2022-11-28"
JOB_ID_RE = re.compile(r"^sei-[0-9a-f]{32}$")
ACTIVE_RUN_STATUSES = frozenset({"queued", "pending", "waiting", "in_progress"})
REQUIRED_RUNNER_LABEL = "sei-ephemeral"
RECENT_JOB_DEDUP_TTL_SEC = 60.0


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ControllerConfig:
    """Configuration for the SEI Controller."""

    github_app_id: str
    github_installation_id: str
    github_owner: str
    github_repo: str
    private_key_path: str
    executor_cmd: str = "/opt/sei/bin/sei-executor.sh"
    cleanup_cmd: str = "/opt/sei/bin/sei-cleanup.sh"
    state_dir: str = "/var/lib/sei/controller"
    audit_log_path: str = "/var/log/sei/audit.jsonl"
    runner_name_prefix: str = "sei-debian"
    runner_group_id: int = 1
    runner_labels: list[str] = field(
        default_factory=lambda: ["self-hosted", "linux", "x64", "sei-ephemeral"]
    )
    poll_interval_sec: int = 15
    job_timeout_sec: int = 3600
    idle_runner_timeout_sec: int = 180
    backoff_base_sec: int = 15
    backoff_max_sec: int = 300
    circuit_breaker_threshold: int = 3
    api_base_url: str = "https://api.github.com"
    use_sudo: bool = False

    @classmethod
    def from_file(cls, path: str | Path) -> ControllerConfig:
        """Load and validate controller configuration from a JSON file."""
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        required = [
            "github_app_id",
            "github_installation_id",
            "github_owner",
            "github_repo",
        ]
        missing = [k for k in required if not str(raw.get(k, "")).strip()]
        if missing:
            raise ValueError(f"Missing required config keys: {', '.join(missing)}")

        cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
        default_key = (
            str(Path(cred_dir) / "github-app.pem") if cred_dir else "/etc/sei/github-app.pem"
        )
        key_path = str(raw.get("private_key_path") or default_key)

        backoff_base = max(1, int(raw.get("backoff_base_sec", 15)))
        backoff_max = max(backoff_base, int(raw.get("backoff_max_sec", 300)))

        return cls(
            github_app_id=str(raw["github_app_id"]).strip(),
            github_installation_id=str(raw["github_installation_id"]).strip(),
            github_owner=str(raw["github_owner"]).strip(),
            github_repo=str(raw["github_repo"]).strip(),
            private_key_path=key_path,
            executor_cmd=str(raw.get("executor_cmd", "/opt/sei/bin/sei-executor.sh")),
            cleanup_cmd=str(raw.get("cleanup_cmd", "/opt/sei/bin/sei-cleanup.sh")),
            state_dir=str(raw.get("state_dir", "/var/lib/sei/controller")),
            audit_log_path=str(raw.get("audit_log_path", "/var/log/sei/audit.jsonl")),
            runner_name_prefix=str(raw.get("runner_name_prefix", "sei-debian")),
            runner_group_id=int(raw.get("runner_group_id", 1)),
            runner_labels=list(
                raw.get(
                    "runner_labels",
                    ["self-hosted", "linux", "x64", "sei-ephemeral"],
                )
            ),
            poll_interval_sec=max(5, int(raw.get("poll_interval_sec", 15))),
            job_timeout_sec=max(60, int(raw.get("job_timeout_sec", 3600))),
            idle_runner_timeout_sec=max(10, int(raw.get("idle_runner_timeout_sec", 180))),
            backoff_base_sec=backoff_base,
            backoff_max_sec=backoff_max,
            circuit_breaker_threshold=max(1, int(raw.get("circuit_breaker_threshold", 3))),
            api_base_url=str(raw.get("api_base_url", "https://api.github.com")).rstrip("/"),
            use_sudo=bool(raw.get("use_sudo", False)),
        )


class AuditLogger:
    """Append-only JSONL audit logger that strips sensitive fields."""

    REDACTED_KEYS = frozenset(
        {
            "token",
            "jwt",
            "private_key",
            "encoded_jit_config",
            "jitconfig",
            "jit",
            "authorization",
        }
    )

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event: str, **fields: Any) -> None:
        """Write a sanitized JSON line to the audit log."""
        sanitized: dict[str, Any] = {"ts": utc_now_iso(), "event": event}
        for key, value in fields.items():
            if key.lower() in self.REDACTED_KEYS:
                sanitized[key] = "[REDACTED]"
            else:
                sanitized[key] = value
        line = json.dumps(sanitized, sort_keys=True) + "\n"
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line)


def build_app_jwt(app_id: str, private_key_pem: str, now: int | None = None) -> str:
    """Create a short-lived RS256 GitHub App JWT."""
    try:
        import jwt
    except ImportError as exc:
        raise RuntimeError(
            "PyJWT (python3-jwt) and cryptography are required for GitHub App auth"
        ) from exc

    ts = int(time.time()) if now is None else now
    payload = {
        "iat": ts - 60,
        "exp": ts + 540,
        "iss": app_id,
    }
    token = jwt.encode(payload, private_key_pem, algorithm="RS256")
    return token if isinstance(token, str) else token.decode("utf-8")


class GitHubAppClient:
    """Minimal GitHub REST API client using GitHub App installation tokens."""

    def __init__(
        self,
        config: ControllerConfig,
        jwt_builder: Callable[[str, str], str] = build_app_jwt,
    ) -> None:
        self.config = config
        self.jwt_builder = jwt_builder
        self._cached_token: str | None = None
        self._token_expires_epoch: float = 0.0

    def _request(
        self,
        method: str,
        path: str,
        bearer_token: str,
        body: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> dict[str, Any] | None:
        url = f"{self.config.api_base_url}{path}"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {bearer_token}",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "sei-controller/1.0",
        }
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as err:
            if allow_404 and err.code == 404:
                return None
            detail = err.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"GitHub API {method} {path} failed ({err.code}): {detail}") from err

    def get_installation_token(self) -> str:
        """Obtain or reuse a short-lived GitHub App installation token."""
        now = time.time()
        if self._cached_token and now < (self._token_expires_epoch - 120):
            return self._cached_token

        pem = Path(self.config.private_key_path).read_text(encoding="utf-8")
        app_jwt = self.jwt_builder(self.config.github_app_id, pem)
        resp = self._request(
            "POST",
            f"/app/installations/{self.config.github_installation_id}/access_tokens",
            bearer_token=app_jwt,
            body={},
        )
        assert resp is not None
        token = str(resp["token"])
        self._cached_token = token
        # Installation tokens last 1 hour; refresh conservatively at 45 min.
        self._token_expires_epoch = now + 2700
        return token

    def find_queued_matching_job(
        self,
        exclude_job_ids: set[int] | frozenset[int] | None = None,
        max_run_pages: int = 10,
        max_job_pages: int = 5,
    ) -> dict[str, Any] | None:
        """Return metadata of first queued job matching our labels across active runs."""
        token = self.get_installation_token()
        owner = self.config.github_owner
        repo = self.config.github_repo
        runner_label_set = {lbl.lower() for lbl in self.config.runner_labels}
        if REQUIRED_RUNNER_LABEL not in runner_label_set:
            raise ValueError(
                f"Controller runner_labels must include required label {REQUIRED_RUNNER_LABEL!r}"
            )
        excluded = exclude_job_ids or frozenset()
        seen_run_ids: set[int] = set()
        runs_per_page = 50
        jobs_per_page = 100

        for run_page in range(1, max(1, max_run_pages) + 1):
            runs_resp = self._request(
                "GET",
                f"/repos/{owner}/{repo}/actions/runs?per_page={runs_per_page}&page={run_page}",
                bearer_token=token,
            )
            assert runs_resp is not None
            runs = runs_resp.get("workflow_runs", [])
            if not runs:
                break

            for run in runs:
                run_id = run.get("id")
                if not isinstance(run_id, int) or isinstance(run_id, bool):
                    continue
                if run_id in seen_run_ids:
                    continue
                seen_run_ids.add(run_id)

                run_status = str(run.get("status", "")).strip().lower()
                if run_status not in ACTIVE_RUN_STATUSES:
                    continue

                for job_page in range(1, max(1, max_job_pages) + 1):
                    jobs_resp = self._request(
                        "GET",
                        f"/repos/{owner}/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page={jobs_per_page}&page={job_page}",
                        bearer_token=token,
                    )
                    assert jobs_resp is not None
                    jobs = jobs_resp.get("jobs", [])
                    if not jobs:
                        break

                    for job in jobs:
                        if str(job.get("status", "")).strip().lower() != "queued":
                            continue
                        assigned_runner_id = job.get("runner_id")
                        if assigned_runner_id not in (None, 0):
                            continue
                        github_job_id = job.get("id")
                        if isinstance(github_job_id, int) and github_job_id in excluded:
                            continue
                        job_labels = {
                            str(lbl).strip().lower()
                            for lbl in job.get("labels", [])
                            if str(lbl).strip()
                        }
                        if (
                            job_labels
                            and REQUIRED_RUNNER_LABEL in job_labels
                            and job_labels.issubset(runner_label_set)
                        ):
                            return {
                                "run_id": run_id,
                                "github_job_id": github_job_id,
                                "name": job.get("name"),
                            }

                    if len(jobs) < jobs_per_page:
                        break

            total_count = runs_resp.get("total_count")
            if isinstance(total_count, int) and run_page * runs_per_page >= total_count:
                break
            if len(runs) < runs_per_page:
                break

        return None

    def has_queued_matching_job(self) -> bool:
        """Return True if the target repo has a queued job matching our runner labels."""
        return self.find_queued_matching_job() is not None

    def create_jit_runner(self, runner_name: str) -> dict[str, Any]:
        """Register an ephemeral self-hosted runner via JIT config."""
        token = self.get_installation_token()
        owner = self.config.github_owner
        repo = self.config.github_repo
        resp = self._request(
            "POST",
            f"/repos/{owner}/{repo}/actions/runners/generate-jitconfig",
            bearer_token=token,
            body={
                "name": runner_name,
                "runner_group_id": self.config.runner_group_id,
                "labels": self.config.runner_labels,
                "work_folder": "_work",
            },
        )
        assert resp is not None
        return resp

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        """Return workflow job metadata from GitHub, or None if not found."""
        token = self.get_installation_token()
        owner = self.config.github_owner
        repo = self.config.github_repo
        return self._request(
            "GET",
            f"/repos/{owner}/{repo}/actions/jobs/{job_id}",
            bearer_token=token,
            allow_404=True,
        )

    def get_runner(self, runner_id: int) -> dict[str, Any] | None:
        """Return runner metadata from GitHub, or None if already deregistered."""
        token = self.get_installation_token()
        owner = self.config.github_owner
        repo = self.config.github_repo
        return self._request(
            "GET",
            f"/repos/{owner}/{repo}/actions/runners/{runner_id}",
            bearer_token=token,
            allow_404=True,
        )

    def delete_runner(self, runner_id: int) -> bool:
        """Deregister a runner by ID if it still exists on GitHub."""
        token = self.get_installation_token()
        owner = self.config.github_owner
        repo = self.config.github_repo
        resp = self._request(
            "DELETE",
            f"/repos/{owner}/{repo}/actions/runners/{runner_id}",
            bearer_token=token,
            allow_404=True,
        )
        return resp is not None


class StateStore:
    """Atomic state persistence for crash recovery and failure circuit breaker."""

    def __init__(self, state_dir: str | Path) -> None:
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.active_path = self.state_dir / "active_job.json"
        self.unhealthy_path = self.state_dir / "unhealthy.lock"
        self.failure_state_path = self.state_dir / "failure_state.json"

    def _atomic_write_json(self, target: Path, payload: dict[str, Any]) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.state_dir, prefix=f".{target.stem}-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, sort_keys=True)
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def read_active(self) -> dict[str, Any] | None:
        if not self.active_path.exists():
            return None
        data = json.loads(self.active_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None

    def write_active(self, payload: dict[str, Any]) -> None:
        self._atomic_write_json(self.active_path, payload)

    def clear_active(self) -> None:
        if self.active_path.exists():
            self.active_path.unlink()

    def read_failure_state(self) -> dict[str, Any]:
        if not self.failure_state_path.exists():
            return {"consecutive_failures": 0}
        try:
            data = json.loads(self.failure_state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {"consecutive_failures": 0}

    def record_failure(self, reason: str, target_job: dict[str, Any] | None = None) -> int:
        state = self.read_failure_state()
        count = int(state.get("consecutive_failures", 0)) + 1
        payload: dict[str, Any] = {
            "consecutive_failures": count,
            "last_failure_at": utc_now_iso(),
            "last_reason": reason[:200],
        }
        if target_job:
            payload["last_github_job_id"] = target_job.get("github_job_id")
            payload["last_run_id"] = target_job.get("run_id")
        self._atomic_write_json(self.failure_state_path, payload)
        return count

    def reset_failures(self) -> None:
        if self.failure_state_path.exists():
            self.failure_state_path.unlink()

    def mark_unhealthy(self, reason: str) -> None:
        self._atomic_write_json(self.unhealthy_path, {"ts": utc_now_iso(), "reason": reason})

    def is_unhealthy(self) -> bool:
        return self.unhealthy_path.exists()


class ProvisioningFailureError(RuntimeError):
    """Raised when a runner provisioning or startup attempt fails."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class SeiController:
    """Main lifecycle orchestrator for Trusted Controller -> Ephemeral Executor."""

    def __init__(
        self,
        config: ControllerConfig,
        github: GitHubAppClient,
        audit: AuditLogger,
        state: StateStore,
        runner_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
        popen_fn: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.github = github
        self.audit = audit
        self.state = state
        self.run_cmd = runner_fn
        self.popen_fn = popen_fn or subprocess.Popen
        self.sleep_fn = sleep_fn
        self.monotonic_fn = monotonic_fn
        self._stop_requested = False
        self._provision_lock = threading.Lock()
        self._recently_consumed_jobs: dict[int, float] = {}

    def request_stop(self) -> None:
        self._stop_requested = True

    def _build_cmd(self, base_cmd: str, *args: str) -> list[str]:
        prefix = ["sudo", "-n", base_cmd] if self.config.use_sudo else [base_cmd]
        return prefix + list(args)

    @staticmethod
    def validate_jit_response(jit_resp: Any) -> tuple[int, str]:
        """Validate GitHub generate-jitconfig response and return (runner_id, encoded_jit)."""
        if not isinstance(jit_resp, dict):
            raise ValueError("Invalid JIT response: expected JSON object")

        runner_info = jit_resp.get("runner")
        if not isinstance(runner_info, dict):
            raise ValueError("Invalid JIT response: missing runner object")

        runner_id = runner_info.get("id")
        if not isinstance(runner_id, int) or isinstance(runner_id, bool) or runner_id <= 0:
            raise ValueError(f"Invalid runner.id in JIT response: {runner_id!r}")

        # Missing optional runner.ephemeral metadata is normal for generate-jitconfig,
        # but an explicit ephemeral=False must be rejected.
        if runner_info.get("ephemeral") is False:
            raise ValueError("Refusing non-ephemeral runner (runner.ephemeral=false)")

        raw_jit = jit_resp.get("encoded_jit_config")
        if not isinstance(raw_jit, str) or not raw_jit.strip():
            raise ValueError("Invalid JIT response: missing or empty encoded_jit_config")

        return runner_id, raw_jit.strip()

    def _run_cleanup(self, job_id: str, unit_name: str) -> bool:
        """Invoke executor cleanup and return True only if exit code == 0."""
        res = self.run_cmd(
            self._build_cmd(self.config.cleanup_cmd, job_id, unit_name),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if res.returncode != 0:
            LOG.error("Cleanup failed for %s: %s", job_id, (res.stderr or "").strip())
            return False
        return True

    def recover_on_startup(self) -> None:
        """Recover from interrupted jobs before accepting new work (fail-closed)."""
        if self.state.is_unhealthy():
            raise RuntimeError(
                f"Controller is marked unhealthy ({self.state.unhealthy_path}); "
                "manual intervention required."
            )

        active = self.state.read_active()
        if not active:
            self.audit.record("recovery_checked", active_found=False)
            return

        raw_job_id = str(active.get("job_id", "")).strip()
        if not JOB_ID_RE.match(raw_job_id):
            reason = f"Corrupt or invalid job_id in active_job.json: {raw_job_id!r}"
            self.state.mark_unhealthy(reason)
            self.audit.record("recovery_invalid_state", job_id=raw_job_id)
            raise RuntimeError(reason)

        job_id = raw_job_id
        unit_name = f"sei-exec-{job_id}.service"
        runner_id = active.get("runner_id")
        runner_name = active.get("runner_name")
        LOG.warning("Found interrupted job %s (runner=%s); recovering", job_id, runner_name)

        cleaned = self._run_cleanup(job_id, unit_name)
        if not cleaned:
            self.state.mark_unhealthy(f"Startup recovery cleanup failed for {job_id}")
            self.audit.record(
                "cleanup_failed", phase="recovery", job_id=job_id, runner_id=runner_id
            )
            raise RuntimeError(f"Recovery cleanup failed for {job_id}")

        deregistered = False
        if isinstance(runner_id, int) and not isinstance(runner_id, bool):
            try:
                deregistered = self.github.delete_runner(runner_id)
            except Exception as exc:
                LOG.warning("Failed to deregister stale runner %s: %s", runner_id, exc)

        self.state.clear_active()
        self.audit.record(
            "recovery_cleanup",
            job_id=job_id,
            runner_id=runner_id,
            runner_name=runner_name,
            deregistered=deregistered,
        )

    def _terminate_process(self, proc: Any) -> None:
        """Terminate executor wrapper process cleanly before cleanup takes over."""
        if proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass

    def _monitor_executor(
        self,
        proc: Any,
        job_id: str,
        runner_id: int | None,
        started_mon: float,
        redacted_secrets: tuple[str, ...] = (),
    ) -> tuple[int, bool]:
        """Monitor executor, draining pipes, and return (exit_code, picked_up)."""
        stderr_tail: list[str] = []
        readers: list[threading.Thread] = []
        tail_limit = 8192

        def drain(stream: Any, keep: bool = False) -> None:
            if stream is None:
                return
            try:
                while True:
                    chunk = os.read(stream.fileno(), 4096)
                    if not chunk:
                        break
                    if keep:
                        stderr_tail.append(chunk.decode("utf-8", errors="replace"))
                        combined = "".join(stderr_tail)
                        if len(combined) > tail_limit:
                            stderr_tail[:] = [combined[-tail_limit:]]
            except (OSError, ValueError):
                pass

        for stream, keep in (
            (getattr(proc, "stdout", None), False),
            (getattr(proc, "stderr", None), True),
        ):
            if stream is not None:
                thread = threading.Thread(target=drain, args=(stream, keep), daemon=True)
                thread.start()
                readers.append(thread)

        def finish_output(rc: int) -> None:
            for thread in readers:
                thread.join(timeout=2)
            if rc != 0 and stderr_tail:
                diagnostic = "".join(stderr_tail)[-tail_limit:]
                for secret in redacted_secrets:
                    if secret:
                        diagnostic = diagnostic.replace(secret, "[REDACTED_JIT]")
                diagnostic = re.sub(
                    r"(--jitconfig\s+)\S+",
                    r"\1[REDACTED_JIT]",
                    diagnostic,
                )
                diagnostic = re.sub(
                    r"(?i)(authorization\s*[:=]\s*bearer\s+)\S+",
                    r"\1[REDACTED]",
                    diagnostic,
                )
                diagnostic = re.sub(
                    r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b",
                    "[REDACTED_TOKEN]",
                    diagnostic,
                )
                diagnostic = re.sub(
                    r"-----BEGIN [^-]+-----.*?-----END [^-]+-----",
                    "[REDACTED_PRIVATE_KEY]",
                    diagnostic,
                    flags=re.S,
                )
                LOG.error(
                    "Executor stderr for %s (last %d chars): %s",
                    job_id,
                    len(diagnostic),
                    diagnostic.strip(),
                )

        picked_up = False
        last_idle_check = started_mon
        total_limit = self.config.job_timeout_sec + 120

        while True:
            rc = proc.poll()
            if rc is not None:
                finish_output(int(rc))
                return int(rc), picked_up

            now = self.monotonic_fn()
            elapsed = now - started_mon

            if elapsed >= total_limit:
                LOG.error("Executor exceeded hard job timeout for %s", job_id)
                self._terminate_process(proc)
                finish_output(124)
                self.audit.record(
                    "job_timeout",
                    job_id=job_id,
                    runner_id=runner_id,
                    timeout_sec=total_limit,
                )
                return 124, picked_up

            if (
                not picked_up
                and elapsed >= self.config.idle_runner_timeout_sec
                and (now - last_idle_check) >= 5.0
            ):
                last_idle_check = now
                if isinstance(runner_id, int):
                    try:
                        info = self.github.get_runner(runner_id)
                        if info is None or info.get("busy") is True:
                            picked_up = True
                        else:
                            LOG.warning(
                                "Idle runner timeout reached for %s (runner=%s); terminating",
                                job_id,
                                runner_id,
                            )
                            self._terminate_process(proc)
                            finish_output(125)
                            self.audit.record(
                                "idle_runner_timeout",
                                job_id=job_id,
                                runner_id=runner_id,
                                idle_timeout_sec=self.config.idle_runner_timeout_sec,
                            )
                            return 125, picked_up
                    except Exception as exc:
                        LOG.warning("Idle runner check failed (%s): %s", runner_id, exc)
                else:
                    self._terminate_process(proc)
                    finish_output(125)
                    self.audit.record(
                        "idle_runner_timeout",
                        job_id=job_id,
                        runner_id=runner_id,
                        idle_timeout_sec=self.config.idle_runner_timeout_sec,
                    )
                    return 125, picked_up

            self.sleep_fn(1.0)

    def _was_runner_consumed(self, runner_id: int, picked_up_during_run: bool) -> bool:
        """Return True if GitHub consumed/deleted the ephemeral runner for a real job."""
        if picked_up_during_run:
            return True
        for attempt in range(2):
            try:
                state = self.github.get_runner(runner_id)
                if state is None:
                    return True
                if state.get("busy") is True:
                    return True
            except Exception as exc:
                LOG.warning(
                    "Unable to verify runner %s consumption status (attempt %d): %s",
                    runner_id,
                    attempt + 1,
                    exc,
                )
            if attempt == 0 and not self._stop_requested:
                self._interruptible_sleep(1.0)
        return False

    def _was_target_job_consumed(self, target_job: dict[str, Any] | None, runner_id: int) -> bool:
        """Verify whether the selected github_job_id was actually consumed."""
        if not target_job:
            return False
        github_job_id = target_job.get("github_job_id")
        if not isinstance(github_job_id, int) or isinstance(github_job_id, bool):
            return False

        for attempt in range(2):
            try:
                job_info = self.github.get_job(github_job_id)
                if job_info is not None:
                    job_status = str(job_info.get("status", "")).strip().lower()
                    assigned_runner_id = job_info.get("runner_id")
                    if job_status in {"in_progress", "completed"}:
                        return True
                    if assigned_runner_id == runner_id:
                        return True
            except Exception as exc:
                LOG.warning(
                    "Unable to verify target job %s consumption (attempt %d): %s",
                    github_job_id,
                    attempt + 1,
                    exc,
                )
            if attempt == 0 and not self._stop_requested:
                self._interruptible_sleep(1.0)
        return False

    def _active_excluded_job_ids(self) -> set[int]:
        """Prune expired dedup entries and return recently consumed job IDs."""
        now = self.monotonic_fn()
        expired = [
            jid for jid, expires_at in self._recently_consumed_jobs.items() if now >= expires_at
        ]
        for jid in expired:
            del self._recently_consumed_jobs[jid]
        return set(self._recently_consumed_jobs)

    def _record_consumed_job(self, target_job: dict[str, Any] | None) -> None:
        if not target_job:
            return
        github_job_id = target_job.get("github_job_id")
        if isinstance(github_job_id, int) and not isinstance(github_job_id, bool):
            self._recently_consumed_jobs[github_job_id] = (
                self.monotonic_fn() + RECENT_JOB_DEDUP_TTL_SEC
            )

    def run_one_ephemeral_job(self, target_job: dict[str, Any] | None = None) -> int:
        """Provision one ephemeral runner, execute one job, verify cleanup."""
        if not self._provision_lock.acquire(blocking=False):
            raise RuntimeError(
                "Provisioning already in progress; refusing concurrent provisioning."
            )
        try:
            return self._run_one_ephemeral_job_locked(target_job=target_job)
        finally:
            self._provision_lock.release()

    def _run_one_ephemeral_job_locked(self, target_job: dict[str, Any] | None = None) -> int:
        """Execute single-job provisioning lifecycle while holding _provision_lock."""
        if self.state.is_unhealthy():
            raise RuntimeError("Controller is unhealthy; refusing to schedule job.")
        if self.state.read_active() is not None:
            raise RuntimeError(
                "Active job attempt already recorded; refusing concurrent provisioning."
            )

        job_id = f"sei-{uuid.uuid4().hex}"
        runner_name = f"{self.config.runner_name_prefix}-{job_id}"
        unit_name = f"sei-exec-{job_id}.service"

        jit_resp = self.github.create_jit_runner(runner_name)
        try:
            runner_id, encoded_jit = self.validate_jit_response(jit_resp)
        except ValueError:
            if isinstance(jit_resp, dict):
                r_info = jit_resp.get("runner")
                if isinstance(r_info, dict):
                    rid = r_info.get("id")
                    if isinstance(rid, int) and not isinstance(rid, bool) and rid > 0:
                        with contextlib.suppress(Exception):
                            self.github.delete_runner(rid)
            raise

        self.state.write_active(
            {
                "job_id": job_id,
                "runner_id": runner_id,
                "runner_name": runner_name,
                "unit_name": unit_name,
                "started_at": utc_now_iso(),
                "github_job_id": (target_job or {}).get("github_job_id"),
            }
        )
        self.audit.record(
            "jit_created",
            job_id=job_id,
            runner_id=runner_id,
            runner_name=runner_name,
            github_job_id=(target_job or {}).get("github_job_id"),
        )

        # Pass JIT config via an ephemeral 0600 file — never via argv, env, or logs.
        jit_fd, jit_tmp = tempfile.mkstemp(
            dir=self.state.state_dir, prefix=f".jit-{job_id}-", suffix=".txt"
        )
        started_mon = self.monotonic_fn()
        exit_code = 1
        picked_up = False
        try:
            os.chmod(jit_tmp, 0o600)
            with os.fdopen(jit_fd, "w", encoding="utf-8") as fh:
                fh.write(encoded_jit)

            self.audit.record(
                "executor_started",
                job_id=job_id,
                runner_id=runner_id,
                unit_name=unit_name,
            )
            cmd = self._build_cmd(self.config.executor_cmd, job_id, unit_name, jit_tmp)
            proc = self.popen_fn(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            exit_code, picked_up = self._monitor_executor(
                proc,
                job_id,
                runner_id,
                started_mon,
                redacted_secrets=(encoded_jit,),
            )
        finally:
            if os.path.exists(jit_tmp):
                os.unlink(jit_tmp)

        duration_sec = round(self.monotonic_fn() - started_mon, 2)
        self.audit.record(
            "executor_finished",
            job_id=job_id,
            runner_id=runner_id,
            exit_code=exit_code,
            duration_sec=duration_sec,
        )

        runner_consumed = (
            False if exit_code != 0 else self._was_runner_consumed(runner_id, picked_up)
        )

        # Always run job-scoped cleanup first (terminates unit/dockerd/workspace)
        # before clearing state, then ensure runner registration is removed if unused.
        cleaned = self._run_cleanup(job_id, unit_name)
        if not cleaned:
            self.state.mark_unhealthy(f"Post-job cleanup failed for {job_id}")
            self.audit.record(
                "cleanup_failed", phase="post_job", job_id=job_id, runner_id=runner_id
            )
            raise RuntimeError(f"Post-job cleanup failed for {job_id}")

        try:
            removed = self.github.delete_runner(runner_id)
            if removed:
                self.audit.record("runner_deregistered", job_id=job_id, runner_id=runner_id)
        except Exception as exc:
            LOG.warning("Runner cleanup API check failed (%s): %s", runner_id, exc)

        self.state.clear_active()
        self.audit.record("cleanup_verified", job_id=job_id, runner_id=runner_id)

        if exit_code != 0:
            raise ProvisioningFailureError(
                f"Executor/runner exited with status {exit_code} for {job_id}",
                exit_code=exit_code,
            )
        if not runner_consumed:
            raise ProvisioningFailureError(
                f"Runner {runner_id} exited 0 without consuming a GitHub job ({job_id})",
                exit_code=10,
            )

        self.state.reset_failures()
        target_job_consumed = self._was_target_job_consumed(target_job, runner_id)
        if target_job_consumed:
            self._record_consumed_job(target_job)
        self.audit.record(
            "provisioning_succeeded",
            job_id=job_id,
            runner_id=runner_id,
            target_job_consumed=target_job_consumed,
        )
        return exit_code

    def _interruptible_sleep(self, seconds: float) -> None:
        deadline = self.monotonic_fn() + max(0.0, seconds)
        while not self._stop_requested and self.monotonic_fn() < deadline:
            self.sleep_fn(min(1.0, max(0.0, deadline - self.monotonic_fn())))

    def handle_provisioning_failure(
        self, reason: str, target_job: dict[str, Any] | None = None
    ) -> int:
        """Record failure, trip circuit breaker if threshold reached, else return backoff sec."""
        count = self.state.record_failure(reason, target_job=target_job)
        self.audit.record(
            "provisioning_failed",
            consecutive_failures=count,
            reason=reason[:200],
            github_job_id=(target_job or {}).get("github_job_id"),
        )
        if count >= self.config.circuit_breaker_threshold:
            cb_reason = (
                f"Circuit breaker tripped after {count} consecutive provisioning failures: "
                f"{reason[:150]}"
            )
            self.state.mark_unhealthy(cb_reason)
            self.audit.record(
                "circuit_breaker_tripped",
                consecutive_failures=count,
                threshold=self.config.circuit_breaker_threshold,
            )
            raise RuntimeError(cb_reason)

        backoff = int(
            min(
                self.config.backoff_max_sec,
                self.config.backoff_base_sec * (2 ** (count - 1)),
            )
        )
        self.audit.record(
            "provisioning_backoff",
            consecutive_failures=count,
            backoff_sec=backoff,
        )
        return backoff

    def run_forever(self) -> None:
        """Main polling loop."""
        self.audit.record(
            "controller_started",
            repo=f"{self.config.github_owner}/{self.config.github_repo}",
            labels=self.config.runner_labels,
        )
        self.recover_on_startup()

        poll_errors = 0
        while not self._stop_requested:
            if self.state.is_unhealthy():
                raise RuntimeError("Controller unhealthy lock present; stopping.")
            target_job: dict[str, Any] | None = None
            try:
                target_job = self.github.find_queued_matching_job(
                    exclude_job_ids=self._active_excluded_job_ids()
                )
                poll_errors = 0
                if target_job is not None:
                    self.run_one_ephemeral_job(target_job=target_job)
                    continue
            except Exception as exc:
                LOG.exception("Controller loop error: %s", exc)
                if self.state.is_unhealthy():
                    self.audit.record("controller_error", detail=str(exc)[:300])
                    raise
                if target_job is None and not isinstance(exc, ProvisioningFailureError):
                    poll_errors += 1
                    poll_backoff = min(
                        self.config.backoff_max_sec,
                        self.config.backoff_base_sec * (2 ** min(poll_errors - 1, 5)),
                    )
                    self.audit.record(
                        "poll_error",
                        consecutive_poll_errors=poll_errors,
                        backoff_sec=poll_backoff,
                        detail=str(exc)[:300],
                    )
                    self._interruptible_sleep(poll_backoff)
                    continue
                self.audit.record("controller_error", detail=str(exc)[:300])
                backoff = self.handle_provisioning_failure(str(exc), target_job=target_job)
                self._interruptible_sleep(backoff)
                continue

            self._interruptible_sleep(self.config.poll_interval_sec)


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("SEI_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg_path = os.environ.get("SEI_CONFIG_PATH", DEFAULT_CONFIG_PATH)
    config = ControllerConfig.from_file(cfg_path)
    github = GitHubAppClient(config)
    audit = AuditLogger(config.audit_log_path)
    state = StateStore(config.state_dir)
    controller = SeiController(config, github, audit, state)

    def _handle_signal(signum: int, _frame: Any) -> None:
        LOG.info("Received signal %s; stopping controller gracefully", signum)
        controller.request_stop()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    if "--once" in sys.argv:
        controller.recover_on_startup()
        job = github.find_queued_matching_job()
        if job is not None:
            return int(controller.run_one_ephemeral_job(target_job=job))
        return 0

    try:
        controller.run_forever()
    except RuntimeError as exc:
        if state.is_unhealthy():
            LOG.error("Controller halted in unhealthy/circuit-breaker state: %s", exc)
            return 78
        raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
