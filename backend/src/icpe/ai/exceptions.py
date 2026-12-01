"""Structured exceptions for AI provider routing and execution."""

from __future__ import annotations


class AIProviderError(Exception):
    """Base error for AI provider execution."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "provider_error",
        retryable: bool = False,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.status_code = status_code


class ProviderTimeoutError(AIProviderError):
    def __init__(self, message: str = "Provider request timed out") -> None:
        super().__init__(message, code="timeout", retryable=True, status_code=504)


class ProviderRateLimitError(AIProviderError):
    def __init__(self, message: str = "Provider rate limit exceeded") -> None:
        super().__init__(message, code="rate_limit", retryable=True, status_code=429)


class MalformedProviderOutputError(AIProviderError):
    def __init__(self, message: str = "Provider returned malformed or invalid output") -> None:
        super().__init__(message, code="malformed_output", retryable=False, status_code=502)


class IncompatibleCapabilityError(AIProviderError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="incompatible_capability", retryable=False, status_code=400)


class NoCompatibleProviderError(AIProviderError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="no_compatible_provider", retryable=False, status_code=503)


class BudgetExceededError(AIProviderError):
    def __init__(self, message: str) -> None:
        super().__init__(message, code="budget_exceeded", retryable=False, status_code=429)
