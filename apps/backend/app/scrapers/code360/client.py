"""HTTP transport for Naukri Code360 (httpx only, Vercel friendly). No business logic.

Auth model (see the browser's JS bundle):

* `studio_rt` is the long-lived, httpOnly refresh token. Exchanging it at
  central-login-services mints a fresh 1-hour `studio_at` access token.
* `ninja_auth_token` is a 30-day API token the code360 API also requires.
* Both are sent as cookies; every code360 API URL needs `naukri_request=true`.

The two tokens are config (`CODE360_STUDIO_RT`, `CODE360_NINJA_TOKEN`). Messages
never contain their values.
"""

import asyncio
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from app.config import Settings, get_settings
from app.scrapers.code360.exceptions import (
    AuthenticationError,
    ConfigurationError,
    RateLimitedError,
    RequestError,
    ResponseParsingError,
)

NAUKRI_URL = "https://www.naukri.com"
LOGIN_STATUS_URL = f"{NAUKRI_URL}/central-login-services/v0/credentials/login-status"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
BASE_HEADERS = {
    "user-agent": UA,
    "accept-language": "en-US,en;q=0.9",
    "accept": "application/json, text/plain, */*",
    "referer": "https://www.naukri.com/code360/profile/",
}
# The central-login-services gateway identifies the caller by these two headers.
LOGIN_HEADERS = {
    **BASE_HEADERS,
    "appId": "1001",
    "SystemId": "coding_studio",
    "referer": "https://www.naukri.com/",
}

RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_TRIES = 3


def _clean(value):
    """Unwrap a SecretStr, strip whitespace, and treat empty as not set."""
    if value is None:
        return None
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value).strip() or None


@dataclass(frozen=True)
class Code360Config:
    studio_rt: str | None
    ninja_token: str | None
    concurrency: int
    timeout: float

    @property
    def has_credentials(self) -> bool:
        return bool(self.studio_rt and self.ninja_token)

    @classmethod
    def from_settings(cls, settings: Settings) -> "Code360Config":
        return cls(
            studio_rt=_clean(settings.code360_studio_rt),
            ninja_token=_clean(settings.code360_ninja_token),
            concurrency=max(1, settings.code360_concurrency),
            timeout=settings.request_timeout,
        )


class Code360Client:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.config = Code360Config.from_settings(self.settings)
        n = self.config.concurrency
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(self.config.timeout),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=n, max_keepalive_connections=n),
            transport=transport,
        )
        self._sem = asyncio.Semaphore(n)
        self._cookies: dict[str, str] = {}

    async def __aenter__(self) -> "Code360Client":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    # ---- auth -------------------------------------------------------------------
    async def login(self) -> None:
        """Mint a 1-hour `studio_at` from `studio_rt`, then keep ninja_auth_token."""
        cfg = self.config
        missing = [
            name
            for name, value in (("studio_rt", cfg.studio_rt), ("ninja_auth_token", cfg.ninja_token))
            if not value
        ]
        if missing:
            raise ConfigurationError(
                "This request needs Code360 credentials. Set CODE360_STUDIO_RT and "
                f"CODE360_NINJA_TOKEN ({', '.join(missing)} missing)."
            )

        self._cookies = {"studio_rt": cfg.studio_rt}
        try:
            studio_at = await self._mint_access_token()
        finally:
            # httpx keeps the response cookies in the client jar; we set the header ourselves.
            self._http.cookies.clear()
        # Only the freshly minted access token and the long-lived API token are needed.
        self._cookies = {"studio_at": studio_at, "ninja_auth_token": cfg.ninja_token}

    def _find_access_token(self) -> str | None:
        """The newest `studio_at` the login response set, wherever it landed.

        Scanning the client jar (not `resp.cookies`) also covers a Set-Cookie that
        arrived on a redirect, and avoids httpx.CookieConflict on duplicate headers.
        """
        tokens = [c.value for c in self._http.cookies.jar if c.name == "studio_at" and c.value]
        return tokens[-1] if tokens else None

    async def _mint_access_token(self) -> str:
        query = urlencode(
            {
                "request_differentiator": str(int(time.time() * 1000)),
                "app_context": "publicsection",
                "naukri_request": "true",
            }
        )
        resp = await self._send("GET", f"{LOGIN_STATUS_URL}?{query}", headers=LOGIN_HEADERS)
        self._raise_for_status(resp, "login-status")
        try:
            body = resp.json()
        except ValueError as exc:
            raise ResponseParsingError("Code360 login-status did not return JSON.") from exc
        if not isinstance(body, dict) or body.get("loggedin") is not True:
            # studio_rt expired or was rotated out: the only fix is a fresh browser export.
            raise AuthenticationError(
                "Code360 refresh token rejected; re-copy CODE360_STUDIO_RT from the browser."
            )
        token = self._find_access_token()
        if not token:
            raise AuthenticationError("Code360 login-status returned no access token.")
        return token

    # ---- requests ---------------------------------------------------------------
    def _cookie_header(self) -> str:
        return "; ".join(f"{key}={value}" for key, value in self._cookies.items())

    async def _send(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json: object = None,
    ) -> httpx.Response:
        """One request with bounded concurrency and retry on transient failures."""
        hdrs = dict(headers or BASE_HEADERS)
        if self._cookies:
            hdrs["cookie"] = self._cookie_header()

        last_exc: Exception | None = None
        for attempt in range(1, MAX_TRIES + 1):
            delay = 0.5 * attempt
            try:
                async with self._sem:
                    resp = await self._http.request(method, url, headers=hdrs, json=json)
            except httpx.TimeoutException as exc:
                last_exc = RequestError("Code360 request timed out.")
                last_exc.__cause__ = exc
            except httpx.RequestError as exc:
                last_exc = RequestError(f"Code360 request failed ({type(exc).__name__}).")
                last_exc.__cause__ = exc
            else:
                if resp.status_code not in RETRY_STATUSES or attempt == MAX_TRIES:
                    return resp
                retry_after = resp.headers.get("retry-after", "").strip()
                if retry_after.isdigit():
                    delay = min(float(retry_after), 5.0)
            if attempt < MAX_TRIES:
                await asyncio.sleep(delay)
        assert last_exc is not None
        raise last_exc

    @staticmethod
    def _raise_for_status(resp: httpx.Response, what: str) -> None:
        code = resp.status_code
        if code < 400:
            return
        if code == 429:
            raise RateLimitedError(
                f"Code360 rate limit reached (HTTP 429) for {what}.", status_code=code
            )
        if code in (401, 403):
            raise AuthenticationError(
                f"Code360 returned HTTP {code} for {what}; the session cookies are invalid or expired."
            )
        raise RequestError(f"Code360 returned HTTP {code} for {what}.", status_code=code)

    async def get_json(self, url: str, what: str) -> object:
        resp = await self._send("GET", url)
        self._raise_for_status(resp, what)
        try:
            return resp.json()
        except ValueError as exc:
            raise ResponseParsingError(f"Code360 {what} did not return JSON.") from exc