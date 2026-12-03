"""HTTP transport for NeetCode (httpx only). No business logic.

* One shared `httpx.AsyncClient` with a connection pool sized to the concurrency limit.
* An `asyncio.Semaphore` caps in-flight requests so hundreds of per-day calls can be
  launched with `asyncio.gather` without hammering neetcode.io.
* Transient failures (transport errors, 429, 5xx) are retried with short backoff.
* Auth: NeetCode has no login cookie; its API authenticates with a Firebase ID token
  (`Authorization: Bearer <id_token>`). The backend stores a long-lived Firebase
  refresh token (NEETCODE_REFRESH_TOKEN) that is exchanged for an ID token at
  Google's public token endpoint, and re-exchanged lazily on HTTP 401.

Messages must never contain the refresh token or ID token values.
"""

import asyncio
import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.scrapers.neetcode.exceptions import (
    AuthenticationError,
    ConfigurationError,
    RateLimitedError,
    RequestError,
    ResponseParsingError,
)

API_URL = "https://neetcode.io/api/callableFunctionHttp"
PROBLEM_LIST_URL = "https://neetcode.io/api/getProblemListFunctionHttp"
TOKEN_URL = "https://securetoken.googleapis.com/v1/token"
SITE_URL = "https://neetcode.io/"

# Public Firebase web API key, shipped in neetcode.io's own client bundle. It is not a
# secret: it only identifies the Firebase project when exchanging a refresh token.
# Resolved once per process at scraper init (scraper.__aenter__ -> client.prepare()).
FIREBASE_API_KEY = ""
_firebase_key_cache: str | None = None
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)
BASE_HEADERS = {
    "user-agent": UA,
    "accept": "application/json, text/plain, */*",
    "origin": "https://neetcode.io",
    "referer": "https://neetcode.io/",
}

RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_TRIES = 3

_BUNDLE_SCRIPT = re.compile(r'src="(?:\.?/)?(main\.[0-9a-f]+\.js)"')
_API_KEY = re.compile(r'apiKey:"(AIza[^"]+)"')


# ---- configuration -------------------------------------------------------------
def _clean(value: Any) -> str | None:
    """Unwrap a SecretStr, strip whitespace, and treat empty as not set."""
    if value is None:
        return None
    if hasattr(value, "get_secret_value"):
        value = value.get_secret_value()
    return str(value).strip() or None


@dataclass(frozen=True)
class NeetCodeConfig:
    id_token: str | None  # optional: expires after ~1 hour
    refresh_token: str | None  # long-lived, the recommended credential
    concurrency: int
    timeout: float

    @property
    def has_credentials(self) -> bool:
        """Either token is present. Says nothing about validity."""
        return bool(self.id_token or self.refresh_token)

    @classmethod
    def from_settings(cls, settings: Settings) -> "NeetCodeConfig":
        return cls(
            id_token=_clean(settings.neetcode_id_token),
            refresh_token=_clean(settings.neetcode_refresh_token),
            concurrency=max(1, settings.neetcode_concurrency),
            timeout=settings.request_timeout,
        )


async def _firebase_key(http: httpx.AsyncClient) -> str:
    """The Firebase web key: the built-in constant, else scraped from the site bundle.
    Resolved once per process and cached in `_firebase_key_cache`."""
    global _firebase_key_cache
    if _firebase_key_cache:
        return _firebase_key_cache
    if FIREBASE_API_KEY:
        _firebase_key_cache = FIREBASE_API_KEY
        return _firebase_key_cache
    try:
        home = await http.get(SITE_URL)
        match = _BUNDLE_SCRIPT.search(home.text)
        if match:
            bundle = await http.get(f"https://neetcode.io/{match.group(1)}")
            key = _API_KEY.search(bundle.text)
            if key:
                _firebase_key_cache = key.group(1)
                return _firebase_key_cache
    except httpx.HTTPError:
        pass
    raise ConfigurationError(
        "Could not fetch the Firebase web key from neetcode.io's JavaScript bundle; "
        "the refresh-token exchange cannot run without it."
    )


# ---- client --------------------------------------------------------------------
class NeetCodeClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        firebase_key: str | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.config = NeetCodeConfig.from_settings(self.settings)
        n = self.config.concurrency
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(self.config.timeout),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=n, max_keepalive_connections=n),
            transport=transport,
        )
        self._firebase_key = firebase_key  # test hook; resolved lazily when None
        self._sem = asyncio.Semaphore(n)
        self._id_token: str | None = self.config.id_token
        self._refresh_token: str | None = self.config.refresh_token
        self._exchanges = 0

    async def __aenter__(self) -> "NeetCodeClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    @property
    def exchanges(self) -> int:
        """How many refresh-token exchanges happened (observability/tests)."""
        return self._exchanges

    # ---- init --------------------------------------------------------------------
    async def prepare(self) -> None:
        """Resolve everything that needs the network before the first API call:
        currently the public Firebase web key. Idempotent; called at scraper init."""
        if self._firebase_key is None:
            self._firebase_key = await _firebase_key(self._http)

    # ---- auth -------------------------------------------------------------------
    async def ensure_token(self) -> None:
        """Have a (possibly cached) ID token, exchanging the refresh token once if not."""
        if self._id_token:
            return
        await self._exchange()

    async def _exchange(self) -> None:
        """POST securetoken.googleapis.com/v1/token: refresh token -> ID token."""
        if not self._refresh_token:
            raise ConfigurationError(
                "No NeetCode credential configured. Set NEETCODE_REFRESH_TOKEN (the "
                "long-lived Firebase refresh token)."
            )
        if self._firebase_key is None:
            await self.prepare()  # safety net if ensure_token runs before __aenter__
        try:
            resp = await self._send(
                "POST",
                TOKEN_URL,
                params={"key": self._firebase_key},
                data={"grant_type": "refresh_token", "refresh_token": self._refresh_token},
                authenticated=False,
                headers={"accept": "*/*"},
            )
        except RequestError as exc:
            raise AuthenticationError(f"Firebase token exchange failed: {exc}") from exc
        body = self._json_body(resp, "Firebase token exchange")
        token = body.get("id_token") or body.get("access_token")
        if resp.status_code != 200 or not token:
            raise AuthenticationError(
                "NeetCode rejected the refresh token (Firebase exchange failed). "
                "Copy a fresh token from the browser's IndexedDB into NEETCODE_REFRESH_TOKEN."
            )
        # Firebase rotates the refresh token on every exchange. The backend is stateless,
        # so the rotated value is kept in memory for the rest of this run only; the .env
        # value keeps working (old tokens stay valid within the token family).
        self._id_token = token
        if body.get("refresh_token"):
            self._refresh_token = body["refresh_token"]
        self._exchanges += 1

    # ---- requests ---------------------------------------------------------------
    async def _send(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict | None = None,
        json: Any = None,
        data: Any = None,
        authenticated: bool = True,
    ) -> httpx.Response:
        """One request with bounded concurrency and retry on transient failures."""
        hdrs = dict(BASE_HEADERS)
        if headers:
            hdrs.update(headers)
        if authenticated and self._id_token:
            hdrs["authorization"] = f"Bearer {self._id_token}"

        last_exc: Exception | None = None
        for attempt in range(1, MAX_TRIES + 1):
            delay = 0.5 * attempt
            try:
                async with self._sem:
                    resp = await self._http.request(
                        method, url, headers=hdrs, params=params, json=json, data=data
                    )
            except httpx.TimeoutException as exc:
                last_exc = RequestError("NeetCode request timed out.")
                last_exc.__cause__ = exc
            except httpx.TransportError as exc:
                last_exc = RequestError(f"NeetCode request failed ({type(exc).__name__}).")
                last_exc.__cause__ = exc
            else:
                if resp.status_code not in RETRY_STATUSES or attempt == MAX_TRIES:
                    return resp
                retry_after = resp.headers.get("retry-after", "")
                if retry_after.isdigit():
                    delay = min(float(retry_after), 5.0)
                last_exc = None
            if attempt < MAX_TRIES:
                await asyncio.sleep(delay)
        assert last_exc is not None
        raise last_exc

    @staticmethod
    def _json_body(resp: httpx.Response, what: str) -> dict:
        try:
            body = resp.json()
        except ValueError as exc:
            raise ResponseParsingError(f"NeetCode {what} did not return JSON.") from exc
        return body if isinstance(body, dict) else {}

    @staticmethod
    def _error_message(resp: httpx.Response, body: dict) -> str:
        error = body.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("status") or resp.status_code)
        if isinstance(error, str):
            return error
        return f"HTTP {resp.status_code}"

    async def call(self, function_id: str, **params: Any) -> Any:
        """POST callableFunctionHttp and return its `data` object.

        401 means the ID token expired: refresh once and retry. Transient failures
        (429/5xx) are retried by _send.
        """
        await self.ensure_token()
        payload = {"data": {"functionId": function_id, **params}}

        resp = await self._send("POST", API_URL, json=payload)
        body = self._json_body(resp, f"{function_id} call")
        if resp.status_code == 401:
            self._id_token = None
            await self._exchange()
            resp = await self._send("POST", API_URL, json=payload)
            body = self._json_body(resp, f"{function_id} call")
        if resp.status_code == 429:
            raise RateLimitedError(
                f"NeetCode rate limit reached for {function_id} (HTTP 429).", status_code=429
            )
        if resp.status_code != 200:
            raise RequestError(
                f"NeetCode {function_id} failed: {self._error_message(resp, body)}.",
                status_code=resp.status_code,
            )
        return body.get("data")

    async def get_problem_catalog(self) -> dict[str, dict]:
        """Public problem list: {problemId: {difficulty, free, tag, topics}}. No auth."""
        resp = await self._send(
            "POST", PROBLEM_LIST_URL, json={"data": {"filter": "all"}}, authenticated=False
        )
        body = self._json_body(resp, "problem catalog")
        if resp.status_code != 200:
            raise RequestError(
                f"NeetCode problem catalog failed: {self._error_message(resp, body)}.",
                status_code=resp.status_code,
            )
        data = body.get("data")
        return data if isinstance(data, dict) else {}
