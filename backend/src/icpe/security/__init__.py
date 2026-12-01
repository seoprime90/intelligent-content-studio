"""Security package."""

from icpe.security.auth import TenantContext, get_tenant_context
from icpe.security.csrf import (
    AUTH_COOKIE_PATH,
    CSRF_COOKIE_NAME,
    CSRF_COOKIE_PATH,
    CSRF_HEADER_NAME,
    REFRESH_COOKIE_NAME,
    CsrfValidationError,
    clear_auth_cookies,
    set_auth_cookies,
    validate_double_submit_csrf,
    validate_origin_or_referer,
)
from icpe.security.passwords import (
    PASSWORD_CREATE_MIN_LENGTH,
    PASSWORD_MAX_LENGTH,
    PASSWORD_VERIFY_MIN_LENGTH,
    BoundedArgon2idHasher,
    PasswordHasherOverloadedError,
    PasswordPolicyError,
    validate_password_for_creation,
    validate_password_for_verification,
)
from icpe.security.rate_limit import (
    AuthRateLimiter,
    RateLimiterUnavailableError,
    RateLimitExceededError,
)
from icpe.security.secrets import CredentialVault
from icpe.security.tokens import (
    Ed25519KeyRing,
    TokenValidationError,
    VerifiedAccessToken,
    extract_ip_prefix,
    generate_ed25519_pem_pair,
    generate_opaque_token,
    hash_email,
    hash_user_agent,
    sha256_hex,
)

__all__ = [
    "AUTH_COOKIE_PATH",
    "AuthRateLimiter",
    "BoundedArgon2idHasher",
    "CSRF_COOKIE_NAME",
    "CSRF_COOKIE_PATH",
    "CSRF_HEADER_NAME",
    "CredentialVault",
    "CsrfValidationError",
    "Ed25519KeyRing",
    "PASSWORD_CREATE_MIN_LENGTH",
    "PASSWORD_MAX_LENGTH",
    "PASSWORD_VERIFY_MIN_LENGTH",
    "PasswordHasherOverloadedError",
    "PasswordPolicyError",
    "REFRESH_COOKIE_NAME",
    "RateLimitExceededError",
    "RateLimiterUnavailableError",
    "TenantContext",
    "TokenValidationError",
    "VerifiedAccessToken",
    "clear_auth_cookies",
    "extract_ip_prefix",
    "generate_ed25519_pem_pair",
    "generate_opaque_token",
    "get_tenant_context",
    "hash_email",
    "hash_user_agent",
    "set_auth_cookies",
    "sha256_hex",
    "validate_double_submit_csrf",
    "validate_origin_or_referer",
    "validate_password_for_creation",
    "validate_password_for_verification",
]
