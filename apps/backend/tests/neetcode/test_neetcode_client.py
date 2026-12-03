"""NeetCode client tests: token exchange, 401 retry, 429 retry, public endpoints.

httpx.MockTransport only, no network, no real credentials.
Run from apps/backend:   pytest tests/neetcode
"""

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.scrapers.neetcode.client import NeetCodeClient
from app.scrapers.neetcode.exceptions import (
    AuthenticationError,
    ConfigurationError,
    RateLimitedError,
    RequestError,
)

KEY = "test-firebase-key"


def settings(refresh: str | None = "refresh-token", id_token: str | None = None) -> Settings:
    return Settings(
        github_token=SecretStr("t"),
        neetcode_refresh_token=SecretStr(refresh) if refresh else None,
        neetcode_id_token=SecretStr(id_token) if id_token else None,
    )


def token_response() -> dict:
    return {
        "id_token": "id-token-1",
        "access_token": "id-token-1",
        "refresh_token": "rotated-refresh-token",
        "expires_in": "3600",
        "token_type": "Bearer",
    }


def api_ok(data) -> httpx.Response:
    return httpx.Response(200, json={"data": data})


def api_401() -> httpx.Response:
    return httpx.Response(
        401, json={"error": {"message": "Please sign in first.", "status": "UNAUTHENTICATED"}}
    )


async def test_exchanges_the_refresh_token_once_and_caches_the_id_token():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if "securetoken" in str(request.url):
            assert request.url.params["key"] == KEY
            body = request.read().decode()
            assert "grant_type=refresh_token" in body and "refresh-token" in body
            return httpx.Response(200, json=token_response())
        assert request.headers["authorization"] == "Bearer id-token-1"
        return api_ok({"anonUsername": "u"})

    async with NeetCodeClient(settings(), transport=httpx.MockTransport(handler), firebase_key=KEY) as client:
        await client.call("getUserInfo")
        await client.call("getUserStreakData")  # cached token: no second exchange

    assert client.exchanges == 1
    api_calls = [r for r in requests if "securetoken" not in str(r.url)]
    assert len(api_calls) == 2
    assert b"getUserInfo" in api_calls[0].read()
    assert b"getUserStreakData" in api_calls[1].read()


async def test_401_refreshes_once_and_retries_the_call():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "securetoken" in str(request.url):
            return httpx.Response(200, json=token_response())
        calls.append(request.headers.get("authorization", ""))
        if len(calls) == 1:
            return api_401()  # expired ID token
        return api_ok({})

    async with NeetCodeClient(settings(), transport=httpx.MockTransport(handler), firebase_key=KEY) as client:
        await client.call("getUserInfo")

    assert len(calls) == 2
    assert calls[0] == "Bearer id-token-1"
    assert calls[1] == "Bearer id-token-1"  # new token exchanged after the 401
    assert client.exchanges == 2  # initial exchange + the 401-triggered re-exchange


async def test_authentication_error_when_refresh_is_rejected():
    def handler(request: httpx.Request) -> httpx.Response:
        if "securetoken" in str(request.url):
            return httpx.Response(400, json={"error": {"message": "INVALID_REFRESH_TOKEN"}})
        return api_401()

    async with NeetCodeClient(settings(), transport=httpx.MockTransport(handler), firebase_key=KEY) as client:
        with pytest.raises(AuthenticationError):
            await client.call("getUserInfo")


async def test_no_credentials_is_a_configuration_error_without_requests():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be sent")

    async with NeetCodeClient(settings(None), transport=httpx.MockTransport(handler), firebase_key=KEY) as client:
        with pytest.raises(ConfigurationError):
            await client.call("getUserInfo")


async def test_429_is_raised_after_retries():
    attempts: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "securetoken" in str(request.url):
            return httpx.Response(200, json=token_response())
        attempts.append(1)
        return httpx.Response(429, json={"error": {"message": "slow down"}}, headers={"retry-after": "0"})

    async with NeetCodeClient(settings(), transport=httpx.MockTransport(handler), firebase_key=KEY) as client:
        with pytest.raises(RateLimitedError):
            await client.call("getUserInfo")

    assert len(attempts) == 3  # MAX_TRIES


async def test_400_unknown_function_carries_the_server_message():
    def handler(request: httpx.Request) -> httpx.Response:
        if "securetoken" in str(request.url):
            return httpx.Response(200, json=token_response())
        return httpx.Response(400, json={"error": {"message": "Invalid functionId: nope"}})

    async with NeetCodeClient(settings(), transport=httpx.MockTransport(handler), firebase_key=KEY) as client:
        with pytest.raises(RequestError) as info:
            await client.call("nope")
    assert "Invalid functionId: nope" in str(info.value)


async def test_problem_catalog_sends_no_auth_header():
    def handler(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        assert request.url.host == "neetcode.io"
        assert "getProblemListFunctionHttp" in str(request.url)
        return api_ok({"count-number-of-islands": {"difficulty": "Medium", "topics": ["Array"]}})

    async with NeetCodeClient(settings(), transport=httpx.MockTransport(handler)) as client:
        catalog = await client.get_problem_catalog()

    assert catalog["count-number-of-islands"]["difficulty"] == "Medium"


async def test_client_without_credentials_reports_not_configured():
    async with NeetCodeClient(settings(None), transport=httpx.MockTransport(lambda r: httpx.Response(200))) as client:
        assert client.config.has_credentials is False
    async with NeetCodeClient(settings("rt"), transport=httpx.MockTransport(lambda r: httpx.Response(200))) as client:
        assert client.config.has_credentials is True
