"""Credential encryption & redaction utilities.

Integration secrets (WordPress Application Passwords, GSC Service Account JSON,
API tokens) are encrypted at rest using Fernet and never returned in API responses
or logged in plaintext.
"""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class CredentialVault:
    """Encrypts and decrypts JSON credential payloads for site integrations."""

    def __init__(
        self,
        key: str = "",
        fallback_seed: str = "",
        *,
        allow_ephemeral: bool = True,
    ) -> None:
        raw_key = key.strip()
        if raw_key:
            try:
                self._fernet = Fernet(raw_key.encode("utf-8"))
            except (ValueError, TypeError) as exc:
                raise ValueError(
                    "Invalid credential encryption key; expected 32 url-safe base64 bytes."
                ) from exc
            self._ephemeral = False
        elif not allow_ephemeral:
            raise ValueError(
                "ICPE_CREDENTIAL_ENCRYPTION_KEY must be set when ephemeral keys are disallowed."
            )
        else:
            # Deterministic dev-only derivation when no Fernet key is set.
            # Production deployments MUST set ICPE_CREDENTIAL_ENCRYPTION_KEY explicitly.
            digest = hashlib.sha256(
                (fallback_seed or "icpe-dev-ephemeral-key").encode("utf-8")
            ).digest()
            derived = base64.urlsafe_b64encode(digest)
            self._fernet = Fernet(derived)
            self._ephemeral = True

    @property
    def is_ephemeral(self) -> bool:
        return self._ephemeral

    def encrypt_dict(self, payload: dict[str, Any]) -> str:
        serialized = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        return self._fernet.encrypt(serialized).decode("utf-8")

    def decrypt_dict(self, ciphertext: str) -> dict[str, Any]:
        if not ciphertext:
            return {}
        try:
            plaintext = self._fernet.decrypt(ciphertext.encode("utf-8"))
        except InvalidToken as exc:
            raise ValueError("Unable to decrypt integration credentials") from exc
        data = json.loads(plaintext.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Decrypted credential payload must be a JSON object")
        return data

    @staticmethod
    def redact_summary(payload: dict[str, Any]) -> dict[str, Any]:
        """Return safe non-secret summary fields (e.g. username, client_email) with masks."""
        safe: dict[str, Any] = {}
        for k, v in payload.items():
            lowered = k.lower()
            if any(s in lowered for s in ("password", "secret", "token", "private_key", "key")):
                safe[k] = "***configured***" if v else ""
            else:
                safe[k] = v
        return safe


def build_credential_vault(
    *,
    key: str,
    icpe_env: str,
) -> CredentialVault:
    """Build the runtime CredentialVault matching API and worker configuration."""
    allow_ephemeral = icpe_env != "production"
    return CredentialVault(
        key=key,
        fallback_seed="icpe-dev-ephemeral-vault" if allow_ephemeral else "",
        allow_ephemeral=allow_ephemeral,
    )
