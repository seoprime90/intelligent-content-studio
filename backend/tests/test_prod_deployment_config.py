"""Validation tests for PROD-02 production Compose/config and PROD-03 GHCR workflow."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from cryptography.fernet import Fernet

from icpe.config import Settings
from icpe.security.tokens import generate_ed25519_pem_pair

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend" / "scripts"))
import bootstrap_db  # noqa: E402


def test_prod_compose_isolation_and_security_invariants() -> None:
    data = yaml.safe_load((REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    assert data["name"] == "icpe-prod"

    services = data["services"]
    for svc_name, svc in services.items():
        assert "build" not in svc, f"{svc_name} must use GHCR image, not local build"

    api_cmd = " ".join(services["api"]["command"])
    assert "--forwarded-allow-ips 172.29.0.10" in api_cmd
    assert "FORWARDED_ALLOW_IPS" not in api_cmd

    assert services["proxy"]["networks"]["icpe_prod_net"]["ipv4_address"] == "172.29.0.10"
    assert services["proxy"]["ports"] == ["80:80", "443:443"]

    ipam_cfg = data["networks"]["icpe_prod_net"]["ipam"]["config"][0]
    assert ipam_cfg["subnet"] == "172.29.0.0/24"
    assert ipam_cfg["ip_range"] == "172.29.0.128/25"

    for svc_name in (
        "api",
        "worker-wp-sync",
        "worker-wp-media-sync",
        "worker-media-process",
        "worker-media-retention",
    ):
        env = services[svc_name]["environment"]
        assert env["ICPE_ENV"] == "production"
        assert env["CP07_WORKFLOWS_ENABLED"] == "false"
        assert env["MINIO_USE_SSL"] == "true"


def test_production_settings_validation_passes_with_safe_prod_shape() -> None:
    priv_pem, pub_pem = generate_ed25519_pem_pair()
    fernet_key = Fernet.generate_key().decode("utf-8")
    settings = Settings(
        icpe_env="production",
        icpe_auth_mode="bearer_jwt",
        icpe_cors_origins="https://icpe.pishrotak.ir",
        icpe_jwt_active_kid="prod-k1",
        icpe_jwt_private_key_pem=priv_pem,
        icpe_jwt_verification_keys=json.dumps({"prod-k1": pub_pem}),
        icpe_credential_encryption_key=fernet_key,
        database_url="postgresql+asyncpg://icpe_app_runtime:StrongRuntimePass123!@postgres:5432/icpe_prod",
        icpe_auth_database_url="postgresql+asyncpg://icpe_auth_login:StrongAuthPass123!@postgres:5432/icpe_prod",
        redis_url="rediss://:StrongRedisPass123!@redis:6379/0",
        minio_endpoint="minio:9000",
        minio_access_key="icpe-prod-minio-access",
        minio_secret_key="StrongMinioSecret123!",
        minio_use_ssl=True,
        cp07_workflows_enabled=False,
    )
    assert settings.icpe_env == "production"
    assert settings.cp07_workflows_enabled is False


def test_bootstrap_db_env_var_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ICPE_APP_RUNTIME_PASSWORD", raising=False)
    monkeypatch.setenv("STAGING_APP_RUNTIME_PASSWORD", "fallback-pw")
    assert (
        bootstrap_db._require_env("ICPE_APP_RUNTIME_PASSWORD", "STAGING_APP_RUNTIME_PASSWORD")
        == "fallback-pw"
    )

    monkeypatch.setenv("ICPE_APP_RUNTIME_PASSWORD", "prod-pw")
    assert (
        bootstrap_db._require_env("ICPE_APP_RUNTIME_PASSWORD", "STAGING_APP_RUNTIME_PASSWORD")
        == "prod-pw"
    )


def test_release_images_workflow_security_and_triggers() -> None:
    wf = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/release-images.yml").read_text(encoding="utf-8")
    )
    # PyYAML parses `on:` as boolean True unless quoted.
    triggers = wf.get("on", wf.get(True))
    assert "pull_request" not in triggers
    assert "pull_request_target" not in triggers
    assert wf["permissions"] == {"contents": "read", "packages": "write"}


def test_generate_internal_certs_script_creates_valid_tls_bundle(tmp_path: Path) -> None:
    out_dir = tmp_path / "certs"
    res = subprocess.run(
        [str(REPO_ROOT / "deploy/prod/generate-internal-certs.sh"), str(out_dir)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Generated internal CA" in res.stdout
    for rel in (
        "internal-ca.crt",
        "internal-ca.key",
        "redis/redis.crt",
        "redis/redis.key",
        "redis/internal-ca.crt",
        "minio/public.crt",
        "minio/private.key",
        "minio/CAs/internal-ca.crt",
    ):
        assert (out_dir / rel).exists(), f"Missing {rel}"


def test_backup_and_restore_drill_scripts_syntax_and_safety() -> None:
    for rel in ("deploy/prod/backup.sh", "deploy/prod/restore-drill.sh"):
        path = REPO_ROOT / rel
        assert path.exists(), f"Missing {rel}"
        res = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=True)
        assert res.returncode == 0

    backup_src = (REPO_ROOT / "deploy/prod/backup.sh").read_text(encoding="utf-8")
    assert "pg_restore --list" in backup_src
    assert "chmod 600" in backup_src

    drill_src = (REPO_ROOT / "deploy/prod/restore-drill.sh").read_text(encoding="utf-8")
    assert "trap cleanup EXIT" in drill_src
    assert "alembic_version" in drill_src
