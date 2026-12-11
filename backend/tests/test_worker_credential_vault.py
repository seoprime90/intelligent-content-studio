"""Regression tests for CredentialVault wiring in WordPress sync/media workers."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from icpe.config import get_settings
from icpe.db.models import SiteIntegration
from icpe.security.secrets import build_credential_vault
from icpe.workers.wp_media_sync_worker import WordPressMediaSyncWorker
from icpe.workers.wp_sync_worker import WordPressSyncWorker


def test_wp_workers_use_configured_credential_encryption_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fernet_key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setenv("ICPE_ENV", "staging")
    monkeypatch.setenv("ICPE_CREDENTIAL_ENCRYPTION_KEY", fernet_key)
    get_settings.cache_clear()
    try:
        api_vault = build_credential_vault(key=fernet_key, icpe_env="staging")
        ciphertext = api_vault.encrypt_dict(
            {"username": "wp-user", "app_password": "secret-app-password"}
        )
        integration = SiteIntegration(
            tenant_id="tenant-1",
            site_id="site-1",
            provider="wordpress",
            status="connected",
            encrypted_credentials=ciphertext,
        )

        wp_worker = WordPressSyncWorker()
        media_worker = WordPressMediaSyncWorker(storage=object())  # type: ignore[arg-type]

        assert wp_worker._site_repo.decrypt_credentials(integration) == {
            "username": "wp-user",
            "app_password": "secret-app-password",
        }
        assert media_worker._site_repo.decrypt_credentials(integration) == {
            "username": "wp-user",
            "app_password": "secret-app-password",
        }
    finally:
        get_settings.cache_clear()


def test_build_credential_vault_rejects_missing_key_in_production() -> None:
    with pytest.raises(ValueError, match="ICPE_CREDENTIAL_ENCRYPTION_KEY"):
        build_credential_vault(key="", icpe_env="production")
