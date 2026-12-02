"""Ed25519 JWT issuance/verification and redacted opaque token/hash helpers."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)
from fastapi import Depends, Request

from icpe.config import Settings, get_settings, normalize_pem


class TokenValidationError(ValueError):
    """Raised when an access token fails cryptographic or claim validation."""


@dataclass(frozen=True, slots=True)
class VerifiedAccessToken:
    """Validated claims extracted from an internal Ed25519 access token."""

    user_id: str
    tenant_id: str
    role: str
    token_version: int
    jti: str
    kid: str
    idp: str
    iat: datetime
    exp: datetime


def sha256_hex(raw_value: str) -> str:
    """Return lowercase SHA-256 hex digest for opaque tokens and identifiers."""
    return hashlib.sha256(raw_value.encode("utf-8")).hexdigest()


def hash_email(email: str) -> str:
    """Return salted-free canonical SHA-256 hex digest of normalized lowercase email."""
    return sha256_hex(email.strip().lower())


def hash_user_agent(user_agent: str | None) -> str | None:
    """Return compact SHA-256 hex digest of a normalized User-Agent header."""
    if not user_agent or not user_agent.strip():
        return None
    return sha256_hex(user_agent.strip())[:64]


def generate_opaque_token(nbytes: int = 32) -> str:
    """Generate a high-entropy URL-safe opaque token (>= 256 bits by default)."""
    return secrets.token_urlsafe(nbytes)


def extract_ip_prefix(client_host: str | None) -> str | None:
    """Normalize a verified ASGI socket/proxy client IP into a /24 (IPv4) or /48 (IPv6) prefix.

    Operates strictly on ASGI `request.client.host` (after Uvicorn `--forwarded-allow-ips`
    boundary processing) and never consumes raw untrusted forwarding headers directly.
    """
    if not client_host:
        return None
    candidate = client_host.strip()
    if not candidate:
        return None
    if "%" in candidate:
        candidate = candidate.split("%", 1)[0]
    try:
        ip_obj = ipaddress.ip_address(candidate)
    except ValueError:
        return None

    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped

    if isinstance(ip_obj, ipaddress.IPv4Address):
        net4 = ipaddress.ip_network(f"{ip_obj}/24", strict=False)
        return str(net4)
    net6 = ipaddress.ip_network(f"{ip_obj}/48", strict=False)
    return str(net6)


_DEV_EPHEMERAL_KEYPAIR: tuple[str, Ed25519PrivateKey, dict[str, Ed25519PublicKey]] | None = None


def _get_or_create_dev_keypair() -> tuple[str, Ed25519PrivateKey, dict[str, Ed25519PublicKey]]:
    global _DEV_EPHEMERAL_KEYPAIR
    if _DEV_EPHEMERAL_KEYPAIR is None:
        priv = Ed25519PrivateKey.generate()
        kid = "dev-ephemeral-k1"
        _DEV_EPHEMERAL_KEYPAIR = (kid, priv, {kid: priv.public_key()})
    return _DEV_EPHEMERAL_KEYPAIR


def generate_ed25519_pem_pair() -> tuple[str, str]:
    """Generate an Ed25519 PKCS#8 private PEM and SubjectPublicKeyInfo public PEM pair."""
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode("utf-8")
    pub_pem = (
        priv.public_key()
        .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        .decode("utf-8")
    )
    return priv_pem, pub_pem


class Ed25519KeyRing:
    """Signs and validates internal V1 JWTs strictly using EdDSA (Ed25519) with `kid` rotation."""

    ALGORITHM = "EdDSA"
    _REQUIRED_CLAIMS = (
        "iss",
        "aud",
        "sub",
        "tenant_id",
        "role",
        "tv",
        "jti",
        "iat",
        "nbf",
        "exp",
        "idp",
    )

    def __init__(
        self,
        *,
        active_kid: str,
        private_key: Ed25519PrivateKey,
        verification_keys: dict[str, Ed25519PublicKey],
        issuer: str,
        audience: str,
        access_ttl_seconds: int = 900,
        leeway_seconds: int = 10,
    ) -> None:
        if not active_kid or active_kid not in verification_keys:
            raise ValueError("active_kid must be non-empty and present in verification_keys.")
        if not (0 <= leeway_seconds <= 15):
            raise ValueError("leeway_seconds must be within 0..15 seconds.")
        expected_pub = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        actual_pub = verification_keys[active_kid].public_bytes(Encoding.Raw, PublicFormat.Raw)
        if expected_pub != actual_pub:
            raise ValueError("private_key does not match the verification key for active_kid.")

        self._active_kid = active_kid
        self._private_key = private_key
        self._verification_keys = dict(verification_keys)
        self._issuer = issuer
        self._audience = audience
        self._access_ttl_seconds = access_ttl_seconds
        self._leeway_seconds = leeway_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> Ed25519KeyRing:
        active_kid = settings.icpe_jwt_active_kid.strip()
        priv_raw = normalize_pem(settings.icpe_jwt_private_key_pem)
        vkeys_raw = settings.icpe_jwt_verification_keys.strip()

        if not priv_raw and not vkeys_raw and settings.icpe_env in ("development", "test"):
            dev_kid, dev_priv, dev_pubs = _get_or_create_dev_keypair()
            return cls(
                active_kid=dev_kid,
                private_key=dev_priv,
                verification_keys=dev_pubs,
                issuer=settings.icpe_jwt_issuer,
                audience=settings.icpe_jwt_audience,
                access_ttl_seconds=settings.icpe_jwt_access_ttl_seconds,
                leeway_seconds=settings.icpe_jwt_leeway_seconds,
            )

        if not active_kid or not priv_raw or not vkeys_raw:
            raise ValueError("Ed25519 signing/verification keys and active_kid must be configured.")

        loaded_priv = load_pem_private_key(priv_raw.encode("utf-8"), password=None)
        if not isinstance(loaded_priv, Ed25519PrivateKey):
            raise ValueError("ICPE_JWT_PRIVATE_KEY_PEM must be an Ed25519 private key.")

        parsed = json.loads(vkeys_raw)
        if not isinstance(parsed, dict) or not parsed:
            raise ValueError("ICPE_JWT_VERIFICATION_KEYS must be a non-empty JSON object.")

        verification_keys: dict[str, Ed25519PublicKey] = {}
        for kid, pem in parsed.items():
            if not isinstance(kid, str) or not kid.strip() or not isinstance(pem, str):
                raise ValueError("Invalid entry in ICPE_JWT_VERIFICATION_KEYS.")
            pub = load_pem_public_key(normalize_pem(pem).encode("utf-8"))
            if not isinstance(pub, Ed25519PublicKey):
                raise ValueError("Verification key must be an Ed25519 public key.")
            verification_keys[kid.strip()] = pub

        return cls(
            active_kid=active_kid,
            private_key=loaded_priv,
            verification_keys=verification_keys,
            issuer=settings.icpe_jwt_issuer,
            audience=settings.icpe_jwt_audience,
            access_ttl_seconds=settings.icpe_jwt_access_ttl_seconds,
            leeway_seconds=settings.icpe_jwt_leeway_seconds,
        )

    @property
    def active_kid(self) -> str:
        return self._active_kid

    def issue_access_token(
        self,
        *,
        user_id: str,
        tenant_id: str,
        role: str,
        token_version: int,
        now: datetime | None = None,
    ) -> tuple[str, int]:
        issued_at = now if now is not None else datetime.now(UTC)
        expires_at = issued_at + timedelta(seconds=self._access_ttl_seconds)
        payload = {
            "iss": self._issuer,
            "aud": self._audience,
            "sub": user_id,
            "tenant_id": tenant_id,
            "role": role,
            "tv": token_version,
            "jti": str(uuid.uuid4()),
            "iat": int(issued_at.timestamp()),
            "nbf": int(issued_at.timestamp()),
            "exp": int(expires_at.timestamp()),
            "idp": "internal",
        }
        encoded = jwt.encode(
            payload,
            self._private_key,
            algorithm=self.ALGORITHM,
            headers={"kid": self._active_kid, "typ": "JWT"},
        )
        return encoded, self._access_ttl_seconds

    def verify_access_token(self, token: str) -> VerifiedAccessToken:
        if not token or not token.strip():
            raise TokenValidationError("Empty access token.")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise TokenValidationError("Malformed JWT header.") from exc

        alg = header.get("alg")
        if alg != self.ALGORITHM:
            raise TokenValidationError("Unsupported or insecure JWT signing algorithm.")

        kid = header.get("kid")
        if not isinstance(kid, str) or not kid.strip():
            raise TokenValidationError("JWT header missing valid key id (kid).")
        pub_key = self._verification_keys.get(kid.strip())
        if pub_key is None:
            raise TokenValidationError("Unknown JWT signing key id (kid).")

        try:
            payload = jwt.decode(
                token,
                key=pub_key,
                algorithms=[self.ALGORITHM],
                issuer=self._issuer,
                audience=self._audience,
                leeway=self._leeway_seconds,
                options={"require": list(self._REQUIRED_CLAIMS)},
            )
        except jwt.PyJWTError as exc:
            raise TokenValidationError("Invalid or expired access token.") from exc

        sub = payload.get("sub")
        tenant_id = payload.get("tenant_id")
        role = payload.get("role")
        tv = payload.get("tv")
        jti = payload.get("jti")
        idp = payload.get("idp")

        if (
            not isinstance(sub, str)
            or not sub.strip()
            or not isinstance(tenant_id, str)
            or not tenant_id.strip()
            or not isinstance(role, str)
            or not role.strip()
            or not isinstance(jti, str)
            or not jti.strip()
            or idp != "internal"
            or isinstance(tv, bool)
            or not isinstance(tv, int)
            or tv < 0
        ):
            raise TokenValidationError("Access token claims failed structural validation.")

        return VerifiedAccessToken(
            user_id=sub.strip(),
            tenant_id=tenant_id.strip(),
            role=role.strip(),
            token_version=tv,
            jti=jti.strip(),
            kid=kid.strip(),
            idp="internal",
            iat=datetime.fromtimestamp(int(payload["iat"]), tz=UTC),
            exp=datetime.fromtimestamp(int(payload["exp"]), tz=UTC),
        )


def get_jwt_keyring(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> Ed25519KeyRing:
    """Return the app-scoped Ed25519 keyring (supports FastAPI dependency overrides)."""
    keyring: Ed25519KeyRing | None = getattr(request.app.state, "jwt_keyring", None)
    if keyring is None:
        keyring = Ed25519KeyRing.from_settings(settings)
        request.app.state.jwt_keyring = keyring
    return keyring
