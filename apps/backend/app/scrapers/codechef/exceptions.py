"""CodeChef adapter exceptions. Public pages need no credentials, so there is no
authentication error here."""


class CodeChefError(Exception):
    """Base class for all CodeChef adapter errors."""


class ConfigurationError(CodeChefError):
    """Required configuration (username) is missing."""


class RequestError(CodeChefError):
    """Network failure, timeout or non-success HTTP status."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RateLimitedError(RequestError):
    """HTTP 429/403/503, or a Cloudflare "Just a moment..." challenge page."""


class ResponseParsingError(CodeChefError):
    """The page or JSON did not have the expected structure (layout may have changed)."""


class UserNotFoundError(CodeChefError):
    """No CodeChef user with the requested handle."""