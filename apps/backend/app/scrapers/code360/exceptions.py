"""Code360 adapter exceptions. Messages must never contain cookie values."""


class Code360Error(Exception):
    """Base class for all Code360 adapter errors."""


class ConfigurationError(Code360Error):
    """The minimal cookie (studio_rt + ninja_auth_token) is missing."""


class AuthenticationError(Code360Error):
    """Code360 rejected the session cookies or the refresh token."""


class RequestError(Code360Error):
    """Network failure, timeout or non-success HTTP status."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RateLimitedError(RequestError):
    """HTTP 429 that persisted after retries."""


class ResponseParsingError(Code360Error):
    """The response was not the expected JSON or did not match the expected shape."""