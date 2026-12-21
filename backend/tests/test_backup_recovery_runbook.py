"""Automated safety tests for OPS-BACKUP-02 backup and restore runbook scripts."""

from __future__ import annotations

import os
import pathlib
import re
import subprocess
import time

import pytest

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
_PROD_DOC = _REPO_ROOT / "docs/operations/production-deployment.md"
_ROLLBACK_DOC = _REPO_ROOT / "docs/operations/rollback-procedure.md"
_RELEASE_DOC = _REPO_ROOT / "docs/operations/release-process.md"
_FIXED_NONCE = "0123456789abcdef0123456789abcdef"


def _extract_section_bash(doc: pathlib.Path, heading_prefix: str) -> str:
    text = doc.read_text(encoding="utf-8")
    match = re.search(rf"{re.escape(heading_prefix)}.*?```bash\n(.*?)```", text, re.S)
    assert match is not None, f"Could not find bash block under {heading_prefix} in {doc}"
    return match.group(1)


def _make_exec(path: pathlib.Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)


def _patch_paths(
    script: str, stack_dir: pathlib.Path, backup_dir: pathlib.Path, lock_file: pathlib.Path
) -> str:
    return (
        script.replace(
            "cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack",
            f'cd "{stack_dir}"',
        )
        .replace(
            'STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"',
            f'STACK_DIR="{stack_dir}"',
        )
        .replace('BACKUP_DIR="/var/backups/icpe-plesk"', f'BACKUP_DIR="{backup_dir}"')
        .replace(
            'MINIO_BACKUP="/var/backups/icpe-plesk/icpe_minio_<TIMESTAMP>.tar.gz"',
            f'MINIO_BACKUP="{backup_dir}/icpe_minio_20261221T090000Z.tar.gz"',
        )
        .replace(
            'LOCK_FILE="${LOCK_FILE:-/var/lock/icpe-restore-drill.lock}"',
            f'LOCK_FILE="{lock_file}"',
        )
        .replace('TS="$(date -u +%Y%m%dT%H%M%SZ)"', 'TS="20261220T050000Z"')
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
    lock_file = tmp_path / "drill.lock"
    stack_dir.mkdir(exist_ok=True)
    backup_dir.mkdir(mode=0o700, exist_ok=True)
    backup_dir.chmod(0o700)
    bin_dir.mkdir(exist_ok=True)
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
    env["LOCK_FILE"] = str(lock_file)
    if extra_env:
        env.update(extra_env)

    proc = subprocess.run(
        ["bash", "-c", _patch_paths(script, stack_dir, backup_dir, lock_file)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    log_text = mock_log.read_text(encoding="utf-8") if mock_log.exists() else ""
    return proc, backup_dir, log_text


_DEFAULT_DOCKER = r"""
echo "DOCKER:$*" >> "${MOCK_LOG}"
STATE_FILE="${MOCK_LOG}.state"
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
    echo "${MOCK_PROJECT-}"
    ;;
  *"volume inspect"*"icpe.restore_drill_id"*)
    echo "${MOCK_DRILL_LABEL-}"
    ;;
  *"volume inspect"*"icpe.restore_run_nonce"*)
    if [[ -n "${MOCK_NONCE_OVERRIDE+x}" ]]; then
      echo "${MOCK_NONCE_OVERRIDE}"
    else
      grep '^VOL_NONCE=' "$STATE_FILE" 2>/dev/null | cut -d= -f2 || true
    fi
    ;;
  *"container inspect"*"icpe.restore_run_nonce"*)
    if [[ -n "${MOCK_CONTAINER_NONCE_OVERRIDE+x}" ]]; then
      echo "${MOCK_CONTAINER_NONCE_OVERRIDE}"
    else
      grep '^CTR_NONCE=' "$STATE_FILE" 2>/dev/null | cut -d= -f2 || true
    fi
    ;;
  *"volume inspect"*"com.docker.compose.volume"*)
    echo "${MOCK_VOL_KEY:-icpe_plesk_minio_data}"
    ;;
  *"volume inspect"*".Driver"*)
    echo "${MOCK_DRIVER:-local}"
    ;;
  *"volume inspect"*".Options"*)
    echo "${MOCK_OPTIONS-map[]}"
    ;;
  *"volume inspect"*".Mountpoint"*)
    echo "${MOCK_MOUNT}"
    ;;
  *"volume inspect "*)
    if [[ "${MOCK_VOL_EXISTS:-0}" == "1" ]]; then exit 0; fi
    if grep -q '^VOL_CREATED=1$' "$STATE_FILE" 2>/dev/null; then exit 0; fi
    exit 1
    ;;
  *"container inspect "*)
    if [[ "${MOCK_CONTAINER_EXISTS:-0}" == "1" ]]; then exit 0; fi
    if grep -q '^CTR_CREATED=1$' "$STATE_FILE" 2>/dev/null; then exit 0; fi
    exit 1
    ;;
  *"volume create "*)
    nonce=""
    prev=""
    for a in "$@"; do
      if [[ "$prev" == "--label" && "$a" == icpe.restore_run_nonce=* ]]; then
        nonce="${a#icpe.restore_run_nonce=}"
      fi
      prev="$a"
    done
    echo "VOL_CREATED=1" >> "$STATE_FILE"
    echo "VOL_NONCE=${nonce}" >> "$STATE_FILE"
    echo "CREATED_VOL:${@: -1}" >> "${MOCK_LOG}"
    echo "${@: -1}"
    ;;
  *"volume rm "*)
    echo "RM_VOL:${@: -1}" >> "${MOCK_LOG}"
    ;;
  *"rm -f "*)
    echo "RM_CONTAINER:${@: -1}" >> "${MOCK_LOG}"
    ;;
  *"ps -a --filter volume="*)
    echo "${MOCK_ATTACHED-}"
    ;;
  *"run -d "*)
    nonce=""
    prev=""
    for a in "$@"; do
      if [[ "$prev" == "--label" && "$a" == icpe.restore_run_nonce=* ]]; then
        nonce="${a#icpe.restore_run_nonce=}"
      fi
      prev="$a"
    done
    echo "CTR_CREATED=1" >> "$STATE_FILE"
    echo "CTR_NONCE=${nonce}" >> "$STATE_FILE"
    echo "RUN_DRILL_PG:$*" >> "${MOCK_LOG}"
    if [[ "${FAIL_PARTIAL_DOCKER_RUN:-0}" == "1" ]]; then
      exit 23
    fi
    echo "mock-container-id"
    ;;
  *"exec "*"pg_isready"*)
    exit 0
    ;;
  *"exec -i "*"pg_restore"*)
    cat >/dev/null
    if [[ "${FAIL_DRILL_RESTORE:-0}" == "1" ]]; then exit 27; fi
    exit 0
    ;;
  *"exec "*"psql"*)
    printf "tenants|1\nusers|1\n"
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


def _create_valid_minio_backup(backup_dir: pathlib.Path) -> None:
    archive = backup_dir / "icpe_minio_20261221T090000Z.tar.gz"
    sha_file = backup_dir / "icpe_minio_20261221T090000Z.tar.gz.sha256"
    subprocess.run(["tar", "-czf", str(archive), "-T", "/dev/null"], check=True)
    digest = subprocess.check_output(["sha256sum", str(archive)], text=True).split()[0]
    sha_file.write_text(f"{digest}  {archive}\n", encoding="utf-8")


def _create_valid_pg_backup(backup_dir: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    dump = backup_dir / "icpe_prod_20261221T090000Z.dump"
    sha_file = backup_dir / "icpe_prod_20261221T090000Z.dump.sha256"
    dump.write_bytes(b"MOCK_PG_DUMP")
    digest = subprocess.check_output(["sha256sum", str(dump)], text=True).split()[0]
    sha_file.write_text(f"{digest}  {dump}\n", encoding="utf-8")
    return dump, sha_file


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
        extra_env={
            "VERIFIED_MINIO_VOL": "icpe_plesk_minio_data",
            "MOCK_PROJECT": "icpe-plesk",
            "MOCK_MOUNT": str(src_dir),
        },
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
            "MOCK_PROJECT": "icpe-plesk",
            "MOCK_MOUNT": str(src_dir),
            "FAIL_RECOVER_VERIFY": "1",
        },
    )
    assert proc.returncode != 0
    assert "operator intervention required" in proc.stderr.lower()
    assert list(bdir.iterdir()) == []


def test_minio_restore_creates_fresh_nonce_volume_and_extracts(tmp_path: pathlib.Path) -> None:
    empty_dir = tmp_path / "fresh_mount"
    empty_dir.mkdir()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(mode=0o700)
    _create_valid_minio_backup(backup_dir)
    script = _extract_section_bash(_ROLLBACK_DOC, "## 5. ")
    proc, _, log_text = _run_mocked(
        tmp_path,
        script,
        docker_body=_DEFAULT_DOCKER,
        extra_env={
            "DRILL_ID": "20261221t090000z",
            "MOCK_VOL_EXISTS": "0",
            "MOCK_PROJECT": "",
            "MOCK_DRILL_LABEL": "20261221t090000z",
            "MOCK_DRIVER": "local",
            "MOCK_OPTIONS": "map[]",
            "MOCK_ATTACHED": "",
            "MOCK_MOUNT": str(empty_dir),
        },
    )
    assert proc.returncode == 0, proc.stderr
    assert re.search(r"CREATED_VOL:icpe_minio_restore_20261221t090000z-[0-9a-f]{32}", log_text)
    assert "MINIO_RESTORE_INTO_FRESH_VOLUME_OK" in proc.stdout


@pytest.mark.parametrize(
    ("name", "env_overrides", "expected_err"),
    [
        ("missing_drill_id", {"DRILL_ID": ""}, "Set DRILL_ID"),
        ("existing_volume_reuse", {"MOCK_VOL_EXISTS": "1"}, "already exists; refusing to reuse"),
        ("prod_project_label", {"MOCK_PROJECT": "icpe-plesk"}, "production project icpe-plesk"),
        (
            "missing_drill_label",
            {"MOCK_DRILL_LABEL": ""},
            "missing matching icpe.restore_drill_id=",
        ),
        (
            "race_nonce_mismatch",
            {"MOCK_NONCE_OVERRIDE": "ffffffffffffffffffffffffffffffff"},
            "ownership nonce mismatch",
        ),
        ("invalid_driver", {"MOCK_DRIVER": "nfs"}, "unexpected volume driver"),
        (
            "bind_mount_options",
            {"MOCK_OPTIONS": "map[device:/var/lib/minio o:bind type:none]"},
            "unexpected volume driver options/bind mount",
        ),
        (
            "attached_to_container",
            {"MOCK_ATTACHED": "deadbeef1234"},
            "already attached to container",
        ),
        ("host_minio_mountpoint", {"MOCK_MOUNT": "/var/lib/minio"}, "refusing host MinIO path"),
        (
            "prod_mountpoint",
            {"MOCK_MOUNT": "/var/lib/docker/volumes/icpe-plesk_icpe_plesk_minio_data/_data"},
            "refusing production volume mountpoint",
        ),
    ],
)
def test_minio_restore_rejects_unsafe_race_or_reused_targets(
    tmp_path: pathlib.Path,
    name: str,
    env_overrides: dict[str, str],
    expected_err: str,
) -> None:
    empty_dir = tmp_path / "empty_target"
    empty_dir.mkdir()
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(mode=0o700)
    _create_valid_minio_backup(backup_dir)
    script = _extract_section_bash(_ROLLBACK_DOC, "## 5. ")
    env: dict[str, str] = {
        "DRILL_ID": "20261221t090000z",
        "MOCK_VOL_EXISTS": "0",
        "MOCK_PROJECT": "",
        "MOCK_DRILL_LABEL": "20261221t090000z",
        "MOCK_DRIVER": "local",
        "MOCK_OPTIONS": "map[]",
        "MOCK_ATTACHED": "",
        "MOCK_MOUNT": str(empty_dir),
    }
    env.update(env_overrides)
    if env["DRILL_ID"] == "":
        env.pop("DRILL_ID")

    proc, _, log_text = _run_mocked(tmp_path, script, docker_body=_DEFAULT_DOCKER, extra_env=env)
    assert proc.returncode != 0, f"{name} should have failed"
    assert expected_err in proc.stderr, f"{name}: expected {expected_err!r} in {proc.stderr!r}"
    if name == "existing_volume_reuse":
        assert "CREATED_VOL:" not in log_text
    if name == "race_nonce_mismatch":
        assert "RM_VOL:" not in log_text


def test_pg_restore_drill_runs_isolated_with_nonce_and_cleans_up_owned_resources(
    tmp_path: pathlib.Path,
) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(mode=0o700)
    dump, _ = _create_valid_pg_backup(backup_dir)
    script = _extract_section_bash(_PROD_DOC, "### 3.5 ")
    proc, _, log_text = _run_mocked(
        tmp_path,
        script,
        docker_body=_DEFAULT_DOCKER,
        extra_env={
            "DRILL_ID": "20261221t090000z",
            "PG_BACKUP": str(dump),
            "MOCK_VOL_EXISTS": "0",
            "MOCK_CONTAINER_EXISTS": "0",
            "MOCK_PROJECT": "",
            "MOCK_DRIVER": "local",
            "MOCK_OPTIONS": "map[]",
            "MOCK_MOUNT": "/var/lib/docker/volumes/drill/_data",
            "MOCK_ATTACHED": "",
        },
    )
    assert proc.returncode == 0, proc.stderr
    assert "PG_ISOLATED_DRILL_OK: 20261221t090000z" in proc.stdout
    assert "--network none" in log_text
    assert "docker compose" not in log_text.lower()
    assert "icpe-plesk" not in log_text
    assert re.search(r"CREATED_VOL:icpe_pg_drill_20261221t090000z-[0-9a-f]{32}", log_text)
    assert re.search(r"RM_CONTAINER:icpe_pg_drill_db_20261221t090000z-[0-9a-f]{32}", log_text)
    assert re.search(r"RM_VOL:icpe_pg_drill_20261221t090000z-[0-9a-f]{32}", log_text)


def test_pg_restore_drill_partial_docker_run_failure_cleans_up_owned_container(
    tmp_path: pathlib.Path,
) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(mode=0o700)
    dump, _ = _create_valid_pg_backup(backup_dir)
    script = _extract_section_bash(_PROD_DOC, "### 3.5 ")
    proc, _, log_text = _run_mocked(
        tmp_path,
        script,
        docker_body=_DEFAULT_DOCKER,
        extra_env={
            "DRILL_ID": "20261221t090000z",
            "PG_BACKUP": str(dump),
            "MOCK_MOUNT": "/var/lib/docker/volumes/drill/_data",
            "FAIL_PARTIAL_DOCKER_RUN": "1",
        },
    )
    assert proc.returncode == 23
    assert "RM_CONTAINER:icpe_pg_drill_db_20261221t090000z-" in log_text
    assert "RM_VOL:icpe_pg_drill_20261221t090000z-" in log_text


def test_pg_restore_drill_refuses_to_delete_foreign_nonce_resources(
    tmp_path: pathlib.Path,
) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(mode=0o700)
    dump, _ = _create_valid_pg_backup(backup_dir)
    script = _extract_section_bash(_PROD_DOC, "### 3.5 ")
    proc, _, log_text = _run_mocked(
        tmp_path,
        script,
        docker_body=_DEFAULT_DOCKER,
        extra_env={
            "DRILL_ID": "20261221t090000z",
            "PG_BACKUP": str(dump),
            "MOCK_MOUNT": "/var/lib/docker/volumes/drill/_data",
            "MOCK_NONCE_OVERRIDE": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "MOCK_CONTAINER_NONCE_OVERRIDE": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        },
    )
    assert proc.returncode == 1
    assert "nonce mismatch" in proc.stderr.lower()
    assert "RM_VOL:" not in log_text
    assert "RM_CONTAINER:" not in log_text


@pytest.mark.parametrize(
    ("env_overrides", "expected_rc", "expected_err"),
    [
        ({"MOCK_VOL_EXISTS": "1"}, 1, "already exists"),
        ({"MOCK_CONTAINER_EXISTS": "1"}, 1, "already exists"),
        ({"MOCK_PROJECT": "icpe-plesk"}, 1, "belongs to icpe-plesk"),
        ({"MOCK_DRIVER": "nfs"}, 1, "unexpected drill volume driver"),
        ({"MOCK_OPTIONS": "map[device:/var/lib/postgresql o:bind type:none]"}, 1, "options"),
        ({"MOCK_ATTACHED": "cafebabe9999"}, 1, "already attached"),
        ({"FAIL_DRILL_RESTORE": "1"}, 27, ""),
    ],
)
def test_pg_restore_drill_failures_fail_closed_and_never_touch_prod(
    tmp_path: pathlib.Path,
    env_overrides: dict[str, str],
    expected_rc: int,
    expected_err: str,
) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(mode=0o700)
    dump, _ = _create_valid_pg_backup(backup_dir)
    script = _extract_section_bash(_PROD_DOC, "### 3.5 ")
    env = {
        "DRILL_ID": "20261221t090000z",
        "PG_BACKUP": str(dump),
        "MOCK_VOL_EXISTS": "0",
        "MOCK_CONTAINER_EXISTS": "0",
        "MOCK_PROJECT": "",
        "MOCK_DRIVER": "local",
        "MOCK_OPTIONS": "map[]",
        "MOCK_MOUNT": "/var/lib/docker/volumes/drill/_data",
        "MOCK_ATTACHED": "",
    }
    env.update(env_overrides)
    proc, _, log_text = _run_mocked(tmp_path, script, docker_body=_DEFAULT_DOCKER, extra_env=env)
    assert proc.returncode == expected_rc, proc.stderr
    assert "docker compose" not in log_text.lower()
    if expected_err:
        assert expected_err in proc.stderr


def test_concurrent_restore_drills_blocked_by_flock(tmp_path: pathlib.Path) -> None:
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir(mode=0o700)
    dump, _ = _create_valid_pg_backup(backup_dir)
    lock_file = tmp_path / "drill.lock"
    script = _extract_section_bash(_PROD_DOC, "### 3.5 ")

    # Hold the flock in a background subprocess
    holder = subprocess.Popen(
        ["bash", "-c", f'exec 9>"{lock_file}"; flock -x 9; sleep 3'],
    )
    try:
        time.sleep(0.2)
        proc, _, log_text = _run_mocked(
            tmp_path,
            script,
            docker_body=_DEFAULT_DOCKER,
            extra_env={
                "DRILL_ID": "20261221t090000z",
                "PG_BACKUP": str(dump),
                "LOCK_FILE": str(lock_file),
                "MOCK_MOUNT": "/var/lib/docker/volumes/drill/_data",
            },
        )
        assert proc.returncode == 1
        assert "holds lock" in proc.stderr
        assert "CREATED_VOL:" not in log_text
    finally:
        holder.terminate()
        holder.wait(timeout=5)
