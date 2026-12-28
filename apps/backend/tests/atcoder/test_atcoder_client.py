"""AtCoder client tests: fake HTTP session, no network."""

import asyncio

import httpx
import pytest
from curl_cffi import requests as curl_requests

from app.config import Settings
from app.scrapers.atcoder import queries
from app.scrapers.atcoder.client import AtCoderClient
from app.scrapers.atcoder.exceptions import (
    APIError,
    RateLimitedError,
    RequestError,
    ResponseParsingError,
    UserNotFoundError,
)


class FakeResponse:
    def __init__(self, status_code: int = 200, *, data=None):
        self.status_code = status_code
        self._data = data

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    async def get(self, url: str, **kwargs):
        self.calls.append({"url": url, **kwargs})
        response = self.responses.pop(0) if self.responses else FakeResponse(200, data=[])
        if isinstance(response, BaseException):
            raise response
        return response

    async def close(self):
        pass


def make_client(session: FakeSession, *, max_retries: int = 0) -> AtCoderClient:
    settings = Settings(_env_file=None)
    client = AtCoderClient(
        settings=settings,
        min_interval=0.0,
        max_retries=max_retries,
        retry_delay=0.0,
    )
    client._http = session
    return client


async def test_requests_use_random_impersonation_gzip_header_and_base_url(monkeypatch):
    picks = iter(["chrome", "safari260_ios", "firefox155"])
    monkeypatch.setattr(
        "app.scrapers.atcoder.client.random.choice", lambda seq: next(picks)
    )
    session = FakeSession(
        [
            FakeResponse(200, data={"count": 1, "rank": 2}),
            FakeResponse(200, data={"count": 1, "rank": 2}),
            FakeResponse(200, data={"count": 1, "rank": 2}),
        ]
    )
    client = make_client(session)

    for _ in range(3):
        await client.execute(queries.USER_AC_RANK, {"user": "tourist"})

    assert [c["impersonate"] for c in session.calls] == [
        "chrome",
        "safari260_ios",
        "firefox155",
    ]
    assert len({c["impersonate"] for c in session.calls}) > 1
    for call in session.calls:
        assert call["url"] == queries.BASE_URL + queries.USER_AC_RANK
        assert call["params"] == {"user": "tourist"}
        assert call["headers"]["Accept-Encoding"] == "gzip"


async def test_404_not_found_raises_user_not_found():
    session = FakeSession([FakeResponse(404, data={"error": "not found"})])
    client = make_client(session)

    with pytest.raises(UserNotFoundError):
        await client.execute(queries.USER_AC_RANK, {"user": "nobody"})


async def test_other_404_is_request_error_with_status():
    session = FakeSession([FakeResponse(404, data={"error": "route missing"})])
    client = make_client(session)

    with pytest.raises(RequestError) as exc_info:
        await client.execute(queries.RESOURCE_PROBLEMS)
    assert exc_info.value.status_code == 404


async def test_200_error_payload_raises_api_error():
    session = FakeSession([FakeResponse(200, data={"error": "something bad"})])
    client = make_client(session)

    with pytest.raises(APIError) as exc_info:
        await client.execute(queries.USER_AC_RANK, {"user": "tourist"})
    assert exc_info.value.comment == "something bad"


async def test_non_json_response_raises_parsing_error():
    session = FakeSession([FakeResponse(200, data=None)])
    client = make_client(session)

    with pytest.raises(ResponseParsingError):
        await client.execute(queries.USER_AC_RANK, {"user": "tourist"})


async def test_rate_limit_is_retried_with_a_new_impersonation(monkeypatch):
    picks = iter(["chrome", "edge"])
    monkeypatch.setattr(
        "app.scrapers.atcoder.client.random.choice", lambda seq: next(picks)
    )
    session = FakeSession(
        [
            FakeResponse(429),
            FakeResponse(200, data={"count": 5, "rank": 6}),
        ]
    )
    client = make_client(session, max_retries=1)

    result = await client.execute(queries.USER_AC_RANK, {"user": "tourist"})

    assert result == {"count": 5, "rank": 6}
    assert [c["impersonate"] for c in session.calls] == ["chrome", "edge"]


async def test_rate_limit_after_max_retries_raises():
    session = FakeSession([FakeResponse(429), FakeResponse(503)])
    client = make_client(session, max_retries=1)

    with pytest.raises(RateLimitedError):
        await client.execute(queries.USER_AC_RANK, {"user": "tourist"})
    assert len(session.calls) == 2


async def test_transport_error_is_wrapped_as_request_error(monkeypatch):
    picks = iter(["chrome"])
    monkeypatch.setattr(
        "app.scrapers.atcoder.client.random.choice", lambda seq: next(picks)
    )
    session = FakeSession([curl_requests.RequestsError("timed out")])
    client = make_client(session)

    with pytest.raises(RequestError) as exc_info:
        await client.execute(queries.USER_AC_RANK, {"user": "tourist"})
    assert "timed out" in str(exc_info.value)


async def test_user_exists_checks_the_atcoder_profile_page():
    session = FakeSession([FakeResponse(200), FakeResponse(404)])
    client = make_client(session)

    assert await client.user_exists("tourist") is True
    assert await client.user_exists("nobody") is False
    assert session.calls[0]["url"] == "https://atcoder.jp/users/tourist"
    assert session.calls[1]["url"] == "https://atcoder.jp/users/nobody"
    assert session.calls[0]["headers"]["Accept-Encoding"] == "gzip"


async def test_close_closes_session():
    session = FakeSession([])
    client = make_client(session)
    await client.close()
    assert client._http is None


async def test_fetch_topics_search_uses_httpx_in_parallel_with_limit_200():
    seen_requests: list[tuple[str, dict[str, str]]] = []
    in_flight = 0
    peak_in_flight = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, peak_in_flight
        in_flight += 1
        peak_in_flight = max(peak_in_flight, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        seen_requests.append((str(request.url.copy_with(query=None)), dict(request.url.params)))
        search = request.url.params["search"]
        return httpx.Response(
            200,
            json={
                "success": True,
                "message": {
                    "page": 1,
                    "limit": 200,
                    "total": 1,
                    "totalPages": 1,
                    "items": [
                        {
                            "Problem_Link": f"https://atcoder.jp/contests/abc300/tasks/{search}",
                            "Tags": "implementation, math",
                        }
                    ],
                },
            },
        )

    client = AtCoderClient(
        settings=Settings(_env_file=None),
        min_interval=10.0,  # proves topics calls do not block on kenkoooo throttle
        max_retries=0,
        retry_delay=0.0,
        topics_transport=httpx.MockTransport(handler),
    )

    results = await asyncio.gather(
        client.fetch_topics_search("abc300_a"),
        client.fetch_topics_search("abc300_b"),
        client.fetch_topics_search("abc300_c"),
    )
    await client.close()

    assert peak_in_flight == 3
    assert client._topics_http is None
    assert len(results) == 3
    assert seen_requests == [
        (queries.TOPICS_PROBLEMS_URL, {"search": "abc300_a", "limit": "200"}),
        (queries.TOPICS_PROBLEMS_URL, {"search": "abc300_b", "limit": "200"}),
        (queries.TOPICS_PROBLEMS_URL, {"search": "abc300_c", "limit": "200"}),
    ]


async def test_fetch_topics_search_retries_rate_limit_and_errors_on_bad_status():
    responses = iter(
        [
            httpx.Response(429),
            httpx.Response(200, json={"success": True, "message": {"items": []}}),
            httpx.Response(500),
        ]
    )
    client = AtCoderClient(
        settings=Settings(_env_file=None),
        min_interval=0.0,
        max_retries=1,
        retry_delay=0.0,
        topics_transport=httpx.MockTransport(lambda _request: next(responses)),
    )

    assert await client.fetch_topics_search("abc300_a") == []
    with pytest.raises(RequestError):
        await client.fetch_topics_search("abc300_a")
    await client.close()


async def test_fetch_topics_search_wraps_httpx_timeout():
    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    client = AtCoderClient(
        settings=Settings(_env_file=None),
        min_interval=0.0,
        max_retries=0,
        retry_delay=0.0,
        topics_transport=httpx.MockTransport(raise_timeout),
    )

    with pytest.raises(RequestError) as exc_info:
        await client.fetch_topics_search("abc300_a")
    assert "timed out" in str(exc_info.value)
    await client.close()
