"""HTTP transport for CodeChef. Contains no business logic.

CodeChef sits behind Cloudflare, which answers bursts of requests with HTTP 429 or a
"Just a moment..." challenge page (seen after ~10 requests about 1.4 s apart, and
mid-crawl at 3 s spacing). So every request goes through a throttle and rate-limited
replies are retried a bounded number of times with backoff. The defaults (3 s between
request starts, up to 10 retries with 15 s * 2^n backoff -- 5 s to 2 h) ride out long
Cloudflare cooldowns: a partial crawl is fatal now that the Gist only accepts complete
snapshots. Concurrent calls on one client are fine (the scraper gathers page batches):
request starts are serialized `min_interval` apart, and a 429 pushes every caller past
the cooldown.
"""

import asyncio
import json
import re
import time
from typing import Any
from urllib.parse import unquote

import httpx

from app.config import Settings, get_settings
from app.scrapers.codechef import queries
from app.scrapers.codechef.exceptions import (
    RateLimitedError,
    RequestError,
    ResponseParsingError,
    UserNotFoundError,
)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# Statuses meaning "slow down / blocked". 403 is included because Cloudflare
# challenges are sometimes served as 403.
_RATE_LIMIT_STATUSES = (403, 429, 503)

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_CHALLENGE_TITLES = ("just a moment", "attention required", "access denied")


def is_challenge_page(text: str) -> bool:
    """True for a Cloudflare interstitial. Judged by <title> only: a normal CodeChef page
    mentions "captcha" in its scripts, so keyword matching on the body would misfire."""
    match = _TITLE_RE.search(text[:8000])
    return bool(match) and match.group(1).strip().lower().startswith(_CHALLENGE_TITLES)


class CodeChefClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        min_interval: float = 3.0,
        max_retries: int = 10,
        retry_delay: float = 15.0,
    ) -> None:
        self.settings = settings or get_settings()
        self._http = httpx.AsyncClient(
            base_url=queries.BASE_URL + "/",
            timeout=httpx.Timeout(self.settings.request_timeout),
            headers=_HEADERS,
            transport=transport,
            follow_redirects=True,
        )
        self._min_interval = min_interval
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._lock = asyncio.Lock()
        self._next_allowed = 0.0

    async def __aenter__(self) -> "CodeChefClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    # ---- plumbing --------------------------------------------------------------
    async def _throttle(self) -> None:
        """Space request starts at least `min_interval` seconds apart."""
        async with self._lock:
            wait = self._next_allowed - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._next_allowed = time.monotonic() + self._min_interval

    async def _retrying(self, call):  # type: ignore[no-untyped-def]
        """Retry only rate-limited replies; every other error is raised at once.

        A 429 means the cooldown applies to the client, not just this request, so the
        throttle's next-allowed time is pushed forward before sleeping: concurrently
        gathered calls then wait it out in `_throttle` instead of firing during the
        cooldown (which keeps Cloudflare rate-limitered).
        """
        for attempt in range(self._max_retries + 1):
            try:
                return await call()
            except RateLimitedError:
                if attempt == self._max_retries:
                    raise
                delay = self._retry_delay * (2**attempt)
                async with self._lock:
                    self._next_allowed = max(self._next_allowed, time.monotonic() + delay)
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        await self._throttle()
        try:
            response = await self._http.get(path.lstrip("/"), params=params)
        except httpx.TimeoutException as exc:
            raise RequestError("CodeChef request timed out.") from exc
        except httpx.HTTPError as exc:
            raise RequestError(f"CodeChef request failed ({type(exc).__name__}).") from exc

        status = response.status_code
        if status in _RATE_LIMIT_STATUSES or is_challenge_page(response.text):
            raise RateLimitedError(
                f"CodeChef rate limit or bot challenge (HTTP {status}).", status_code=status
            )
        return response

    # ---- public calls ----------------------------------------------------------
    async def get_profile_html(self, handle: str) -> str:
        """HTML of /users/<handle>. UserNotFoundError for an unknown handle: CodeChef
        answers HTTP 200 but redirects to the home page, so judge by the final URL."""

        async def call() -> str:
            response = await self._get(queries.profile_path(handle))
            if response.status_code == 404:
                raise UserNotFoundError(f"CodeChef user '{handle}' was not found.")
            if response.status_code >= 400:
                raise RequestError(
                    f"CodeChef returned HTTP {response.status_code}.", response.status_code
                )
            final_path = unquote(response.url.path).rstrip("/").lower()
            if final_path != f"/users/{handle}".lower():
                raise UserNotFoundError(f"CodeChef user '{handle}' was not found.")
            return response.text

        return await self._retrying(call)

    async def get_recent_submissions(self, handle: str, page: int) -> Any:
        """Decoded JSON of /recent/user for one page (0-based, newest first)."""

        async def call() -> Any:
            response = await self._get(
                queries.RECENT_SUBMISSIONS_PATH, queries.recent_submissions_params(handle, page)
            )
            if response.status_code >= 400:
                raise RequestError(
                    f"CodeChef returned HTTP {response.status_code}.", response.status_code
                )
            try:
                return json.loads(response.text)
            except ValueError as exc:
                raise ResponseParsingError("CodeChef submissions response was not JSON.") from exc

        return await self._retrying(call)