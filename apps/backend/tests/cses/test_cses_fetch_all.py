"""CSES fetch_all orchestration tests: fake HTTP pages, injected snapshots, no network.

Covers the contract that matters for the stored Gist JSON:
  * first run -> every solved task walked across all its pages, full history stored
  * later run -> each known task stops at the first stored submission; result merged
  * a task failing on an incremental run -> RequestError raised (RefreshService keeps
    the stored JSON), with a message that says the stored data was not modified
  * a task failing on a full run -> recorded as a partial snapshot, not raised
  * the previous snapshot is loaded from the "cses" Gist key

Run from apps/backend:   pytest tests/cses/test_cses_fetch_all.py
"""

from datetime import datetime, timezone

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.models.common import AuthStatus, CollectionStatus, PlatformData
from app.scrapers.cses.exceptions import AuthenticationError, RequestError
from app.scrapers.cses.scraper import CSESScraper
from tests.cses.test_cses_incremental import platform_data, solved_problem, submission

UTC = timezone.utc
HANDLE = "tester"

PROBLEMSET_URL = "https://cses.fi/problemset/"


def sid(task_id: str, time_str: str, occurrence: int = 0) -> str:
    """Mirror queries._make_submission_id (same naive->local timestamp conversion)."""
    ts = int(datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S").timestamp())
    return f"cses-{task_id}-{ts}" + (f"-{occurrence}" if occurrence else "")


def cses_dt(time_str: str) -> datetime:
    """The aware datetime queries produces for a page timestamp (local-tz based)."""
    ts = int(datetime.strptime(time_str, "%Y-%m-%d %H:%M:%S").timestamp())
    return datetime.fromtimestamp(ts, tz=UTC)


def problemset_html(*task_specs: tuple[str, str] | str) -> str:
    """task_specs can be task_id (defaults to full) or (task_id, score_class)."""
    items = []
    for spec in task_specs:
        if isinstance(spec, tuple):
            tid, score = spec
        else:
            tid, score = spec, "full"
        items.append(
            f'<li class="task"> <a href="/problemset/task/{tid}">{tid}</a> '
            f'<span class="detail">2024-01-01</span> '
            f'<span class="task-score icon {score}"></span>'
        )
    tasks = "\n".join(items)
    return (
        '<html><body><a class="account" href="/user/1">me</a>'
        f'<ul class="task-list">{tasks}</ul></body></html>'
    )


def view_html(rows: list[tuple[str, str, str]], *, next_page: int | None = None, task_id: str = "") -> str:
    trs = "\n".join(
        f'<tr><td >{t}</td><td >{lang}</td><td class="task-score icon {score}"></td></tr>'
        for t, lang, score in rows
    )
    nxt = (
        f'<a href="/problemset/view/{task_id}/{next_page}/">next</a>'
        if next_page is not None
        else ""
    )
    return (
        "<html><body><table>\n"
        "<tr><th>Time</th><th>Language</th><th>Result</th></tr>\n"
        f"{trs}\n</table>{nxt}</body></html>"
    )


class FakeResponse:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            req = httpx.Request("GET", "https://cses.fi")
            resp = httpx.Response(self.status_code, request=req)
            raise httpx.HTTPStatusError(f"HTTP {self.status_code}", request=req, response=resp)


class FakeHTTP:
    def __init__(self, pages: dict[str, str], fail_urls: set[str] | None = None) -> None:
        self.pages = pages
        self.fail_urls = fail_urls or set()
        self.requested: list[str] = []

    async def get(self, url: str) -> FakeResponse:
        self.requested.append(url)
        if url in self.fail_urls:
            raise httpx.ConnectError("boom")
        return FakeResponse(self.pages[url])


class FakeClient:
    def __init__(self, http: FakeHTTP, *, fail_login: Exception | None = None) -> None:
        self.http = http
        self.fail_login = fail_login
        self.logged_in = False

    async def login(self, username: str) -> None:
        if self.fail_login is not None:
            raise self.fail_login
        self.logged_in = True

    async def close(self) -> None:
        pass


class FakeStore:
    def __init__(self, previous: PlatformData | None = None) -> None:
        self.previous = previous
        self.loaded: list[str] = []
        self.saved: list[tuple[str, PlatformData]] = []

    async def load(self, platform: str) -> PlatformData | None:
        self.loaded.append(platform)
        return self.previous

    async def save(self, platform: str, data: PlatformData) -> None:
        self.saved.append((platform, data))

    async def close(self) -> None:
        pass


def settings_for_cses() -> Settings:
    return Settings(_env_file=None, cses_username=HANDLE, cses_password=SecretStr("pw"))


def scraper_for(client: FakeClient, store: FakeStore) -> CSESScraper:
    return CSESScraper(client=client, settings=settings_for_cses(), store=store)


async def test_first_run_walks_all_pages_and_stores_full_history():
    pages = {
        PROBLEMSET_URL: problemset_html("1068"),
        "https://cses.fi/problemset/view/1068/": view_html(
            [
                ("2026-12-03 10:00:00", "C++", "full"),
                ("2026-12-01 10:00:00", "Python", "zero"),
            ],
            task_id="1068",
            next_page=2,
        ),
        "https://cses.fi/problemset/view/1068/2/": view_html(
            [("2026-11-30 10:00:00", "C++", "full")]
        ),
    }
    http = FakeHTTP(pages)
    client = FakeClient(http)
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert client.logged_in
    assert store.loaded == []  # previous=None injected directly, no storage read
    assert set(http.requested) == set(pages)
    assert [p.problem_id for p in data.solved_problems] == ["1068"]
    assert data.solved_problems[0].first_submitted_at == cses_dt("2026-11-30 10:00:00")
    assert data.solved_problems[0].last_submitted_at == cses_dt("2026-12-03 10:00:00")
    # Full history: 3 rows, failed attempts kept.
    assert {s.submission_id for s in data.recent_submissions} == {
        sid("1068", "2026-12-03 10:00:00"),
        sid("1068", "2026-12-01 10:00:00"),
        sid("1068", "2026-11-30 10:00:00"),
    }
    failed = [s for s in data.recent_submissions if s.status == "Not Accepted"]
    assert len(failed) == 1
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE


async def test_incremental_stops_at_overlap_and_merges():
    old_time = "2026-12-01 10:00:00"
    older_time = "2026-11-30 10:00:00"
    new_time = "2026-12-05 10:00:00"
    old = submission("1068", datetime(2026, 12, 1, 10, 0, tzinfo=UTC), sid=sid("1068", old_time))
    older = submission("1068", datetime(2026, 11, 30, 10, 0, tzinfo=UTC), sid=sid("1068", older_time))
    previous = platform_data(
        username=HANDLE,
        fetched_at=datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        solved=[
            solved_problem(
                "1068",
                datetime(2026, 11, 30, 10, 0, tzinfo=UTC),
                datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
            )
        ],
        submissions=[old, older],
    )
    pages = {
        PROBLEMSET_URL: problemset_html("1068"),
        "https://cses.fi/problemset/view/1068/": view_html(
            [
                (new_time, "C++", "full"),
                (old_time, "Python", "zero"),  # already stored -> stop here
            ],
            task_id="1068",
            next_page=2,
        ),
        "https://cses.fi/problemset/view/1068/2/": view_html([(older_time, "C++", "full")]),
    }
    http = FakeHTTP(pages)
    client = FakeClient(http)
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all()

    assert store.loaded == ["cses"]
    # Page 2 was never requested: the walk stopped at the stored submission.
    assert "https://cses.fi/problemset/view/1068/2/" not in http.requested
    assert {s.submission_id for s in data.recent_submissions} == {
        sid("1068", new_time),
        sid("1068", old_time),
        sid("1068", older_time),
    }
    # first stays fixed, last advances to the new accepted submission.
    assert data.solved_problems[0].first_submitted_at == datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    assert data.solved_problems[0].last_submitted_at == cses_dt(new_time)
    assert any("incremental fetch" in w for w in data.metadata.warnings)
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE


async def test_incremental_task_failure_raises_and_leaves_the_snapshot_alone():
    previous = platform_data(
        username=HANDLE,
        solved=[solved_problem("1068", datetime(2026, 11, 30, 10, 0, tzinfo=UTC))],
        submissions=[submission("1068", datetime(2026, 11, 30, 10, 0, tzinfo=UTC), sid="x")],
    )
    before = previous.model_copy(deep=True)
    pages = {
        PROBLEMSET_URL: problemset_html("1068"),
        "https://cses.fi/problemset/view/1068/": view_html([]),
    }
    http = FakeHTTP(pages, fail_urls={"https://cses.fi/problemset/view/1068/"})
    client = FakeClient(http)
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        with pytest.raises(RequestError) as info:
            await scraper.fetch_all()

    assert "the stored CSES data was not modified" in str(info.value)
    assert previous == before
    assert store.saved == []


async def test_full_run_partial_task_failure_is_recorded_not_raised():
    pages = {
        PROBLEMSET_URL: problemset_html("1068", "1083"),
        "https://cses.fi/problemset/view/1068/": view_html(
            [("2026-12-03 10:00:00", "C++", "full")]
        ),
        "https://cses.fi/problemset/view/1083/": view_html([]),
    }
    http = FakeHTTP(pages, fail_urls={"https://cses.fi/problemset/view/1083/"})
    client = FakeClient(http)
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert {p.problem_id for p in data.solved_problems} == {"1068", "1083"}
    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert "submissions:1083" in data.metadata.failed_sections


async def test_first_run_login_failure_returns_a_failed_snapshot():
    client = FakeClient(FakeHTTP({}), fail_login=AuthenticationError("bad password"))
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert data.metadata.auth_status is AuthStatus.FAILED
    assert data.solved_problems == []


async def test_incremental_login_failure_raises_and_leaves_the_snapshot_alone():
    previous = platform_data(username=HANDLE)
    client = FakeClient(FakeHTTP({}), fail_login=AuthenticationError("bad password"))
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        with pytest.raises(AuthenticationError):
            await scraper.fetch_all()

    assert store.saved == []


async def test_zero_solved_problems_is_complete():
    pages = {
        PROBLEMSET_URL: problemset_html(("1068", "zero")),
    }
    http = FakeHTTP(pages)
    client = FakeClient(http)
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.solved_problems == []
    assert data.statistics.total_solved == 0
    assert data.recent_submissions == []


async def test_non_2xx_http_error_on_task_view_page_propagates_as_failure():
    pages = {
        PROBLEMSET_URL: problemset_html("1068"),
        "https://cses.fi/problemset/view/1068/": FakeResponse("500 Internal Error", status_code=500),
    }

    class HTTPErrorFakeHTTP(FakeHTTP):
        async def get(self, url: str) -> FakeResponse:
            self.requested.append(url)
            resp = self.pages[url]
            if isinstance(resp, FakeResponse):
                resp.raise_for_status()
                return resp
            return FakeResponse(resp)

    http = HTTPErrorFakeHTTP(pages)
    client = FakeClient(http)
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert "submissions:1068" in data.metadata.failed_sections
