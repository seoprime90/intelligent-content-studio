"""Origin/Referer validation and double-submit CSRF cookie utilities."""

from __future__ import annotations

import hmac
from urllib.parse import urlsplit

from fastapi import Request, Response

from icpe.config import Settings

REFRESH_COOKIE_NAME = "icpe_refresh"
CSRF_COOKIE_NAME = "icpe_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"
AUTH_COOKIE_PATH = "/api/v1/auth"
CSRF_COOKIE_PATH = "/"


class CsrfValidationError(PermissionError):
    """Raised when Origin/Referer or double-submit CSRF validation fails (HTTP 403)."""


def normalize_origin(raw_url: str | None) -> str | None:
    """Extract normalized `scheme://host[:port]` origin from an Origin or Referer header."""
    if raw_url is None:
        return None
    candidate = raw_url.strip()
    if not candidate or candidate.lower() == "null":
        return None
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.netloc:
        return None
    hostname = parsed.hostname
    if not hostname:
        return None
    hostname_lower = hostname.lower()
    if ":" in hostname_lower and not hostname_lower.startswith("["):
        hostname_lower = f"[{hostname_lower}]"
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return f"{scheme}://{hostname_lower}"
    return f"{scheme}://{hostname_lower}:{port}"


def _allowed_origin_set(settings: Settings) -> set[str]:
    allowed: set[str] = set()
    for raw in settings.cors_origins_list:
        if raw == "*":
            continue
        norm = normalize_origin(raw)
        if norm is not None:
            allowed.add(norm)
    return allowed


def _is_loopback_origin(origin: str) -> bool:
    parsed = urlsplit(origin)
    return (parsed.hostname or "").lower() in ("localhost", "127.0.0.1")


def _is_allowed_origin(origin: str, settings: Settings) -> bool:
    if origin in _allowed_origin_set(settings):
        return True
    if settings.icpe_env in ("development", "test") and _is_loopback_origin(origin):
        return True
    return settings.icpe_env == "test" and origin in ("http://testserver", "https://testserver")


def validate_origin_or_referer(request: Request, settings: Settings) -> str:
    """Validate mandatory Origin, falling back to Referer origin only when Origin is absent."""
    raw_origin = request.headers.get("origin")
    if raw_origin is not None:
        # Reject explicit empty or "null" Origin headers without falling back to Referer.
        origin = normalize_origin(raw_origin)
        if origin is None or not _is_allowed_origin(origin, settings):
            raise CsrfValidationError("Invalid or disallowed request Origin.")
        return origin

    raw_referer = request.headers.get("referer")
    referer_origin = normalize_origin(raw_referer)
    if referer_origin is None or not _is_allowed_origin(referer_origin, settings):
        raise CsrfValidationError("Missing or disallowed request Origin/Referer.")
    return referer_origin


def validate_double_submit_csrf(request: Request, settings: Settings) -> None:
    """Validate Origin/Referer AND constant-time double-submit `icpe_csrf` vs `X-CSRF-Token`."""
    validate_origin_or_referer(request, settings)

    cookie_csrf = (request.cookies.get(CSRF_COOKIE_NAME) or "").strip()
    header_csrf = (request.headers.get(CSRF_HEADER_NAME) or "").strip()
    if not cookie_csrf or not header_csrf:
        raise CsrfValidationError("Missing CSRF verification token.")
    if not hmac.compare_digest(cookie_csrf.encode("utf-8"), header_csrf.encode("utf-8")):
        raise CsrfValidationError("CSRF token mismatch.")


def is_secure_cookie_env(settings: Settings) -> bool:
    """Return True when cookies must set the Secure flag (`production` or `staging`)."""
    return settings.icpe_env in ("production", "staging")


def set_auth_cookies(
    response: Response,
    *,
    settings: Settings,
    refresh_token: str,
    csrf_token: str,
    max_age_seconds: int | None = None,
) -> None:
    """Attach `icpe_refresh` (`HttpOnly`) and `icpe_csrf` double-submit cookies."""
    secure = is_secure_cookie_env(settings)
    max_age = (
        max_age_seconds if max_age_seconds is not None else settings.icpe_jwt_refresh_ttl_seconds
    )
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        max_age=max_age,
        path=AUTH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        max_age=max_age,
        path=CSRF_COOKIE_PATH,
        httponly=False,
        samesite="lax",
        secure=secure,
    )


def clear_auth_cookies(response: Response, *, settings: Settings) -> None:
    """Expire both `icpe_refresh` and `icpe_csrf` cookies."""
    secure = is_secure_cookie_env(settings)
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        path=AUTH_COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    response.delete_cookie(
        key=CSRF_COOKIE_NAME,
        path=CSRF_COOKIE_PATH,
        httponly=False,
        samesite="lax",
        secure=secure,
    )
