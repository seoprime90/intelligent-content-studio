"""Automated safety tests for OPS-BACKUP-02 backup and restore runbook scripts."""

from __future__ import annotations

import os
import pathlib
import re
import subprocess

import pytest

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_PROD_DOC = _REPO_ROOT / "docs/operations/production-deployment.md"
_ROLLBACK_DOC = _REPO_ROOT / "docs/operations/rollback-procedure.md"
_RELEASE_DOC = _REPO_ROOT / "docs/operations/release-process.md"


def _extract_section_bash(doc: pathlib.Path, heading_prefix: str) -> str:
    text = doc.read_text(encoding="utf-8")
    match = re.search(rf"{re.escape(heading_prefix)}.*?```bash\n(.*?)```", text, re.S)
    assert match is not None, f"Could not find bash block under {heading_prefix} in {doc}"
    return match.group(1)


def _make_exec(path: pathlib.Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)


def _patch_paths(script: str, stack_dir: pathlib.Path, backup_dir: pathlib.Path) -> str:
    return (
        script.replace(
            'STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"',
            f'STACK_DIR="{stack_dir}"',
        )
        .replace('BACKUP_DIR="/var/backups/icpe-plesk"', f'BACKUP_DIR="{backup_dir}"')
        .replace('TS="$(date -u +%Y%m%dT%H%M%SZ)"', 'TS="20261220T050000Z"')
        .replace(
            '[[ "$(stat -c \'%a\' "$BACKUP_DIR")" == "700" ]]',
            '[[ "$(stat -c \'%a\' "$BACKUP_DIR")" == "700" ]]',
        )
    )


def _run_mocked(
    tmp_path: pathlib.Path,
    script: str,
    *,
    docker_body: str,
    extra_bins: dict[str, str] | None = None,
    extra_env: dict[str, str] | None = None,
    precreate_files: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], pathlib.Path, str]:
    stack_dir = tmp_path / "stack"
    backup_dir = tmp_path / "backups"
    bin_dir = tmp_path / "bin"
    stack_dir.mkdir()
    backup_dir.mkdir(mode=0o700)
    backup_dir.chmod(0o700)
    bin_dir.mkdir()
    (stack_dir / "docker-compose.plesk.yml").write_text("", encoding="utf-8")
    (stack_dir / ".env").write_text("", encoding="utf-8")

    if precreate_files:
        for rel, content in precreate_files.items():
            (backup_dir / rel).write_text(content, encoding="utf-8")

    _make_exec(bin_dir / "docker", docker_body)
    if extra_bins:
        for name, body in extra_bins.items():
            _make_exec(bin_dir / name, body)

    mock_log = tmp_path / "mock.log"
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["MOCK_LOG"] = str(mock_log)
    if extra_env:
        env.update(extra_env)

    proc = subprocess.run(
        ["bash", "-c", _patch_paths(script, stack_dir, backup_dir)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    log_text = mock_log.read_text(encoding="utf-8") if mock_log.exists() else ""
    return proc, backup_dir, log_text


_DEFAULT_DOCKER = r"""
case "$*" in
  *"exec -T postgres pg_dump"*)
    if [[ "${FAIL_PG_DUMP:-0}" == "1" ]]; then exit 42; fi
    echo "MOCK_PG_DUMP_CONTENT"
    ;;
  *"exec -T postgres pg_restore --list"*)
    cat >/dev/null
    if [[ "${FAIL_PG_RESTORE_LIST:-0}" == "1" ]]; then exit 13; fi
    exit 0
    ;;
  *"volume inspect"*"com.docker.compose.project"*)
    echo "${MOCK_PROJECT:-icpe-plesk}"
    ;;
  *"volume inspect"*"com.docker.compose.volume"*)
    echo "${MOCK_VOL_KEY:-icpe_plesk_minio_data}"
    ;;
  *"volume inspect"*".Mountpoint"*)
    echo "${MOCK_MOUNT}"
    ;;
  *"stop "*)
    echo "STOPPED" >> "${MOCK_LOG}"
    ;;
  *"up -d --no-deps"*)
    echo "UP_CALLED" >> "${MOCK_LOG}"
    if [[ "${FAIL_RECOVER_CMD:-0}" == "1" ]]; then exit 5; fi
    ;;
  *"ps --status running --services"*)
    if [[ "${FAIL_RECOVER_VERIFY:-0}" == "1" ]]; then
      printf "minio\napi\n"
    else
      printf "minio\napi\nworker-media-process\nworker-media-retention\n"
    fi
    ;;
esac
"""


def test_all_runbook_bash_blocks_parse_cleanly() -> None:
    for doc in (_RELEASE_DOC, _PROD_DOC, _ROLLBACK_DOC):
        blocks = re.findall(r"```bash\n(.*?)```", doc.read_text(encoding="utf-8"), re.S)
        assert blocks
        for block in blocks:
            sanitized = re.sub(r"<[A-Z0-9_]+>", "PLACEHOLDER", block)
            subprocess.run(["bash", "-n"], input=sanitized, text=True, check=True)


def test_no_alpine_or_rm_rf_target_in_backup_or_restore_commands() -> None:
    prod_text = _PROD_DOC.read_text(encoding="utf-8")
    rollback_text = _ROLLBACK_DOC.read_text(encoding="utf-8")
    pg_script = _extract_section_bash(_PROD_DOC, "### 3.3 ")
    minio_script = _extract_section_bash(_PROD_DOC, "### 3.4 ")
    restore_script = _extract_section_bash(_ROLLBACK_DOC, "## 5. ")

    def _active(script: str) -> str:
        return "\n".join(ln for ln in script.splitlines() if not ln.strip().startswith("#"))

    assert "alpine:3.21" not in _active(minio_script)
    assert "alpine:3.21" not in _active(restore_script)
    assert "rm -rf /target" not in rollback_text
    assert "exec -T postgres pg_restore --list" in pg_script
    assert "exec -T postgres pg_restore --list" in rollback_text
    assert "/var/lib/minio" in prod_text and "/var/lib/minio" in rollback_text


def test_pg_backup_happy_path_and_sha256_validation(tmp_path: pathlib.Path) -> None:
    script = _extract_section_bash(_PROD_DOC, "### 3.3 ")
    proc, bdir, _ = _run_mocked(tmp_path, script, docker_body=_DEFAULT_DOCKER)
    assert proc.returncode == 0, proc.stderr
    assert sorted(p.name for p in bdir.iterdir()) == [
        "icpe_prod_20261220T050000Z.dump",
        "icpe_prod_20261220T050000Z.dump.sha256",
    ]


@pytest.mark.parametrize(
    ("extra_env", "extra_bins", "expected_rc"),
    [
        ({"FAIL_PG_DUMP": "1"}, None, 42),
        ({"FAIL_PG_RESTORE_LIST": "1"}, None, 13),
        (None, {"sha256sum": "exit 7"}, 7),
        (None, {"mktemp": "exit 9"}, 9),
        (None, {"ln": 'if [[ "$2" == *.sha256 ]]; then exit 8; fi\n/usr/bin/ln "$@"'}, 8),
    ],
)
def test_pg_backup_failures_preserve_exit_code_and_cleanup(
    tmp_path: pathlib.Path,
    extra_env: dict[str, str] | None,
    extra_bins: dict[str, str] | None,
    expected_rc: int,
) -> None:
    script = _extract_section_bash(_PROD_DOC, "### 3.3 ")
    proc, bdir, _ = _run_mocked(
        tmp_path, script, docker_body=_DEFAULT_DOCKER, extra_env=extra_env, extra_bins=extra_bins
    )
    assert proc.returncode == expected_rc, proc.stderr
    assert list(bdir.iterdir()) == []


def test_pg_backup_refuses_to_overwrite_existing_file(tmp_path: pathlib.Path) -> None:
    script = _extract_section_bash(_PROD_DOC, "### 3.3 ")
    existing = "icpe_prod_20261220T050000Z.dump"
    proc, bdir, _ = _run_mocked(
        tmp_path,
        script,
        docker_body=_DEFAULT_DOCKER,
        precreate_files={existing: "PRESERVE_ME"},
    )
    assert proc.returncode == 1
    assert (bdir / existing).read_text(encoding="utf-8") == "PRESERVE_ME"


@pytest.mark.parametrize(
    ("project", "vol_key", "mount_override"),
    [
        ("wrong-project", "icpe_plesk_minio_data", None),
        ("icpe-plesk", "wrong_volume_key", None),
        ("icpe-plesk", "icpe_plesk_minio_data", "/var/lib/minio"),
    ],
)
def test_minio_backup_aborts_on_bad_volume_before_stopping_services(
    tmp_path: pathlib.Path,
    project: str,
    vol_key: str,
    mount_override: str | None,
) -> None:
    src_dir = tmp_path / "minio_src"
    src_dir.mkdir()
    script = _extract_section_bash(_PROD_DOC, "### 3.4 ")
    proc, bdir, log_text = _run_mocked(
        tmp_path,
        script,
        docker_body=_DEFAULT_DOCKER,
        extra_env={
            "VERIFIED_MINIO_VOL": "icpe_plesk_minio_data",
            "MOCK_PROJECT": project,
            "MOCK_VOL_KEY": vol_key,
            "MOCK_MOUNT": mount_override or str(src_dir),
        },
    )
    assert proc.returncode == 1
    assert "STOPPED" not in log_text
    assert list(bdir.iterdir()) == []


def test_minio_backup_tar_failure_recovers_services_and_preserves_rc(
    tmp_path: pathlib.Path,
) -> None:
    src_dir = tmp_path / "minio_src"
    src_dir.mkdir()
    script = _extract_section_bash(_PROD_DOC, "### 3.4 ")
    proc, bdir, log_text = _run_mocked(
        tmp_path,
        script,
        docker_body=_DEFAULT_DOCKER,
        extra_bins={"tar": "exit 19"},
        extra_env={"VERIFIED_MINIO_VOL": "icpe_plesk_minio_data", "MOCK_MOUNT": str(src_dir)},
    )
    assert proc.returncode == 19
    assert "STOPPED" in log_text and "UP_CALLED" in log_text
    assert list(bdir.iterdir()) == []


def test_minio_backup_recovery_failure_alerts_and_fails_closed(tmp_path: pathlib.Path) -> None:
    src_dir = tmp_path / "minio_src"
    src_dir.mkdir()
    script = _extract_section_bash(_PROD_DOC, "### 3.4 ")
    proc, bdir, _ = _run_mocked(
        tmp_path,
        script,
        docker_body=_DEFAULT_DOCKER,
        extra_env={
            "VERIFIED_MINIO_VOL": "icpe_plesk_minio_data",
            "MOCK_MOUNT": str(src_dir),
            "FAIL_RECOVER_VERIFY": "1",
        },
    )
    assert proc.returncode != 0
    assert "operator intervention required" in proc.stderr.lower()
    assert list(bdir.iterdir()) == []


def test_minio_restore_rejects_non_empty_target_and_host_minio(tmp_path: pathlib.Path) -> None:
    script = _extract_section_bash(_ROLLBACK_DOC, "## 5. ")
    non_empty = tmp_path / "non_empty"
    non_empty.mkdir()
    (non_empty / "existing_file").write_text("KEEP", encoding="utf-8")

    proc1, _, _ = _run_mocked(
        tmp_path,
        script,
        docker_body=_DEFAULT_DOCKER,
        extra_env={"RESTORE_TARGET_VOL": "v1", "MOCK_MOUNT": str(non_empty)},
    )
    assert proc1.returncode == 1
    assert (non_empty / "existing_file").read_text(encoding="utf-8") == "KEEP"

    tmp2 = tmp_path / "case2"
    tmp2.mkdir()
    proc2, _, _ = _run_mocked(
        tmp2,
        script,
        docker_body=_DEFAULT_DOCKER,
        extra_env={"RESTORE_TARGET_VOL": "v2", "MOCK_MOUNT": "/var/lib/minio"},
    )
    assert proc2.returncode == 1
