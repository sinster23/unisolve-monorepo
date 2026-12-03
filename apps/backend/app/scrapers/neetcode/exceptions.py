"""NeetCode adapter exceptions. Messages must never contain token values."""


class NeetCodeError(Exception):
    """Base class for all NeetCode adapter errors."""


class ConfigurationError(NeetCodeError):
    """Required configuration (credentials) is missing."""


class AuthenticationError(NeetCodeError):
    """NeetCode rejected the configured token, or it cannot be refreshed."""


class RequestError(NeetCodeError):
    """Network failure, timeout or non-success HTTP status."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RateLimitedError(RequestError):
    """HTTP 429 that persisted after retries."""


class ResponseParsingError(NeetCodeError):
    """The response was not the expected JSON or did not match the expected shape."""
