"""HTTP/GraphQL transport for LeetCode. Contains no business logic."""

import asyncio
import json
import uuid
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.scrapers.leetcode.exceptions import (
    APIError,
    AuthenticationError,
    ConfigurationError,
    RateLimitedError,
    RequestError,
    ResponseParsingError,
)

GRAPHQL_URL = "https://leetcode.com/graphql"

_BASE_HEADERS = {
    "Referer": "https://leetcode.com/",
    "Origin": "https://leetcode.com",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
    ),
}

# Substrings of GraphQL error messages that indicate a rejected session.
_AUTH_HINTS = ("sign in", "log in", "login", "not signed", "unauthor", "authenticat", "permission")

_APP_VERSION = "1.3.3"
_SIGN_IN_MUTATION = (
    "mutation SignInWithPhone($data: AuthOAuth2SignInInput!, $client: OAuthInput!) { "
    "authOauth2SignIn(data: $data, client: $client) "
    "{ ok token error requiresTwoStepVerification loginSessionToken deviceBindingToken } }"
)


class LeetCodeClient:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(self.settings.request_timeout),
            headers=_BASE_HEADERS,
            transport=transport,
        )
        self._login_lock = asyncio.Lock()
        self._oauth_headers: dict[str, str] | None = None

    async def __aenter__(self) -> "LeetCodeClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    def _login_credentials(self) -> tuple[str, str] | None:
        user = (self.settings.leetcode_username or "").strip()
        pwd = (
            self.settings.leetcode_password.get_secret_value().strip()
            if self.settings.leetcode_password is not None
            else ""
        )
        return (user, pwd) if user and pwd else None

    def _cookie_headers(self) -> dict[str, str] | None:
        session = (
            self.settings.leetcode_session.get_secret_value().strip()
            if self.settings.leetcode_session is not None
            else ""
        )
        csrf = (
            self.settings.leetcode_csrf_token.get_secret_value().strip()
            if self.settings.leetcode_csrf_token is not None
            else ""
        )
        if session and csrf:
            return {"Cookie": f"LEETCODE_SESSION={session}; csrftoken={csrf}", "x-csrftoken": csrf}
        return None

    async def _auth_headers(self) -> dict[str, str]:
        if creds := self._login_credentials():
            if self._oauth_headers is None:
                async with self._login_lock:
                    if self._oauth_headers is None:
                        self._oauth_headers = await self._login(*creds)
            return dict(self._oauth_headers)
        if cookies := self._cookie_headers():
            return cookies
        raise ConfigurationError(
            "This request needs LeetCode credentials. Set LEETCODE_USERNAME and "
            "LEETCODE_PASSWORD, or LEETCODE_SESSION and LEETCODE_CSRF_TOKEN, in the root .env file."
        )

    async def _post(
        self,
        payload: dict[str, Any],
        headers: dict[str, str],
        *,
        authenticated: bool,
    ) -> dict[str, Any]:
        try:
            response = await self._http.post(GRAPHQL_URL, json=payload, headers=headers)
        except httpx.TimeoutException as exc:
            raise RequestError("LeetCode request timed out.") from exc
        except httpx.HTTPError as exc:
            raise RequestError(f"LeetCode request failed ({type(exc).__name__}).") from exc

        status = response.status_code
        if status in (401, 403) and authenticated:
            raise AuthenticationError(
                f"LeetCode rejected the session (HTTP {status}); it may be invalid, "
                "expired or blocked. Check LEETCODE_USERNAME/LEETCODE_PASSWORD or "
                "refresh LEETCODE_SESSION and LEETCODE_CSRF_TOKEN."
            )
        if status == 429:
            raise RateLimitedError("LeetCode rate limit reached (HTTP 429).", status_code=status)
        if status >= 400:
            raise RequestError(f"LeetCode returned HTTP {status}.", status_code=status)

        try:
            body = response.json()
        except ValueError as exc:
            raise ResponseParsingError("LeetCode response was not valid JSON.") from exc
        if not isinstance(body, dict):
            raise ResponseParsingError("LeetCode response was not a JSON object.")

        errors = body.get("errors")
        if errors:
            messages = [
                str(err.get("message", "")) if isinstance(err, dict) else str(err)
                for err in (errors if isinstance(errors, list) else [errors])
            ]
            if authenticated and any(h in m.lower() for m in messages for h in _AUTH_HINTS):
                raise AuthenticationError(
                    "LeetCode reported an authentication problem: " + "; ".join(messages)[:200]
                )
            raise APIError("LeetCode GraphQL error: " + "; ".join(messages)[:300], messages)

        data = body.get("data")
        if not isinstance(data, dict):
            raise APIError("LeetCode returned no data.")
        return data

    async def _login(self, username: str, password: str) -> dict[str, str]:
        # Stable UUID per account avoids looking like a new device on serverless cold starts.
        uu_user_id = str(uuid.uuid5(uuid.NAMESPACE_DNS, username.lower()))
        headers = {
            "Origin": GRAPHQL_URL,
            "Referer": GRAPHQL_URL,
            "platform": "Android",
            "version": _APP_VERSION,
            "uuUserId": uu_user_id,
            "Cookie": "LC_DISABLE_CSRF=1",
        }
        payload = {
            "operationName": "SignInWithPhone",
            "query": _SIGN_IN_MUTATION,
            "variables": {
                "data": {"usernameOrEmail": username, "password": password},
                "client": {
                    "clientId": self.settings.leetcode_client_id.strip(),
                    "clientSecret": self.settings.leetcode_client_secret.get_secret_value().strip(),
                },
            },
        }
        try:
            data = await self._post(payload, headers, authenticated=True)
        finally:
            self._http.cookies.clear()  # login sets cookies on the client; keep public calls stateless

        result = data.get("authOauth2SignIn")
        if not isinstance(result, dict):
            raise AuthenticationError("LeetCode login returned an unexpected response.")
        if result.get("requiresTwoStepVerification"):
            raise AuthenticationError(
                "LeetCode requested two-step verification; use LEETCODE_SESSION and LEETCODE_CSRF_TOKEN."
            )
        if not result.get("ok") or not result.get("token"):
            msg = result.get("error") or "invalid credentials"
            raise AuthenticationError(f"LeetCode rejected login: {msg}")

        raw_token = result["token"]
        try:
            token_obj = json.loads(raw_token) if isinstance(raw_token, str) else raw_token
        except ValueError as exc:
            raise ResponseParsingError("LeetCode login token was not valid JSON.") from exc
        if not isinstance(token_obj, dict) or not token_obj.get("access_token"):
            raise ResponseParsingError("LeetCode login response did not contain an access_token.")

        token_type = str(token_obj.get("token_type") or "Bearer")
        # Sent per request only when authenticated=True, so public calls never carry auth headers.
        return {
            "Authorization": f"{token_type} {token_obj['access_token']}",
            "Cookie": "LC_DISABLE_CSRF=1",
        }

    async def execute(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
        authenticated: bool = False,
        referer: str | None = None,
    ) -> dict[str, Any]:
        """Run a GraphQL query and return its `data` object."""
        headers: dict[str, str] = {}
        if referer:
            headers["Referer"] = referer
        if authenticated:
            headers.update(await self._auth_headers())
        return await self._post(
            {"query": query, "variables": variables or {}},
            headers,
            authenticated=authenticated,
        )