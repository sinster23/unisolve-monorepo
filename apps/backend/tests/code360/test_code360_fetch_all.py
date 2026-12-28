"""Code360 adapter tests: fake client, no network.

Covers the contract that matters for the stored Gist JSON:
  * auth_details identifies the account; the profile URL comes from the uuid
  * view_solved_problems is paginated and every row becomes one solved problem
  * every solved problem's submission/list is read; failed attempts are kept
  * a link:null row still gets a usable problem URL
  * a failing problem becomes PARTIAL (snapshot protection keeps the old JSON)
  * login mints studio_at from studio_rt and needs both cookies
  * robustness edges: duplicate pages, mid-crawl 401, null topics/name,
    malformed submission payloads, relative links, ms-vs-second timestamps,
    studio_at on a redirect / duplicate header, and _send retry semantics

Run from apps/backend:   pytest tests/code360
"""

from datetime import date, datetime, timezone
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.models.common import (
    CollectionStatus,
    Difficulty,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.code360 import normalizer, queries
from app.scrapers.code360.client import Code360Client, Code360Config
from app.scrapers.code360.exceptions import (
    AuthenticationError,
    ConfigurationError,
    RequestError,
)
from app.scrapers.code360.models import RawSubmission, SolvedEntry
from app.scrapers.code360.queries import ProblemBundle
from app.scrapers.code360.scraper import Code360Scraper
from app.storage import SnapshotCorruptedError

UTC = timezone.utc
UUID = "uuid-1"


class FakeConfig:
    has_credentials = True
    concurrency = 4


def solved_page(rows: list[dict], total_pages: int, page: int, total: int) -> dict:
    return {
        "problem_submissions": rows,
        "total_entries": total,
        "total_pages": total_pages,
        "current_page": page,
    }


def solved_row(offering_id: int, name: str | None, solved_at: str, link: str | None = None) -> dict:
    return {
        "offering_id": offering_id,
        "problem_name": name,
        "solved_at": solved_at,
        "link": link,
        "submission_type": "CodeSubmission",
    }


def detail_payload(problem_id: int, offering_id: int, *, difficulty="MEDIUM", topics=None) -> dict:
    return {
        "offerable": {
            "type": "CODE",
            "problem": {
                "id": problem_id,
                "name": f"Problem {problem_id}",
                "difficulty": difficulty,
                "practice_topics": topics,  # may be null: the API does this
                "offering_id": offering_id,
            },
        },
        "offering": {"id": offering_id, "name": f"Problem {problem_id}", "slug": f"slug-{offering_id}"},
    }


def submission_payload(
    sid: int, offering_id: int, problem_id: int, epoch: int, *, score: float, language="C++"
) -> dict:
    return {
        "id": sid,
        "offering_id": offering_id,
        "problem_id": problem_id,
        "created_date": epoch,
        "percentage_score": score,
        "percentage_score_without_penalty": score,
        "is_best": False,
        "submission": {
            "type": "code_submission",
            "code_submission": {"language": language, "language_token": "cpp"},
        },
    }


class FakeClient:
    """Canned Code360 answers; records every submission/list pair it was asked for."""

    def __init__(
        self,
        pages: dict[int, dict],
        details: dict[int, dict],
        submissions: dict[int, list[dict]],
        *,
        fail_detail: set[int] | None = None,
        fail_submissions: set[int] | None = None,
        auth_fail_submissions: set[int] | None = None,
        raw_submissions: dict[int, object] | None = None,
        fail_login: Exception | None = None,
    ):
        self.config = FakeConfig()
        self.settings = None
        self._pages = pages
        self._details = details
        self._submissions = submissions
        self.fail_detail = fail_detail or set()
        self.fail_submissions = fail_submissions or set()
        self.auth_fail_submissions = auth_fail_submissions or set()
        self.raw_submissions = raw_submissions or {}
        self.fail_login = fail_login
        self.requested_pages: list[int] = []
        self.requested_submission_pairs: list[tuple[int, int]] = []

    async def login(self) -> None:
        if self.fail_login is not None:
            raise self.fail_login

    async def close(self) -> None:
        pass

    async def get_json(self, url: str, what: str):
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query))
        assert query["naukri_request"] == "true"
        if parts.path.endswith("/auth_details"):
            return {"status": 200, "data": {"uuid": UUID, "name": "Tester", "screen_name": None}}
        if parts.path.endswith("/view_solved_problems"):
            page = int(query["page"])
            self.requested_pages.append(page)
            return {"status": 200, "data": self._pages[page]}
        if parts.path.endswith("/problem_detail"):
            offering_id = int(query["slug"].lstrip("_"))
            if offering_id in self.fail_detail:
                raise RequestError("detail exploded", status_code=500)
            return {"status": 200, "data": self._details[offering_id]}
        if parts.path.endswith("/submission/list"):
            offering_id, problem_id = int(query["offering_id"]), int(query["problem_id"])
            self.requested_submission_pairs.append((offering_id, problem_id))
            if offering_id in self.auth_fail_submissions:
                raise AuthenticationError("session expired mid-crawl")
            if offering_id in self.fail_submissions:
                raise RequestError("submissions exploded", status_code=500)
            if offering_id in self.raw_submissions:
                return {"status": 200, "data": self.raw_submissions[offering_id]}
            return {"status": 200, "data": {"submissions": self._submissions.get(offering_id, [])}}
        raise AssertionError(f"unexpected URL {url}")


class FakeStore:
    def __init__(self, previous: PlatformData | None = None, *, corrupted: bool = False):
        self.previous = previous
        self.corrupted = corrupted
        self.loaded: list[str] = []

    async def load(self, platform: str) -> PlatformData | None:
        self.loaded.append(platform)
        if self.corrupted:
            raise SnapshotCorruptedError("corrupt")
        return self.previous

    async def close(self) -> None:
        pass


def scraper_for(client: FakeClient, store: FakeStore | None = None) -> Code360Scraper:
    return Code360Scraper(client=client, settings=None, store=store or FakeStore())


async def test_fetch_all_maps_pages_problems_and_full_submission_history():
    # 2024-08-10 17:37:46 UTC and 17:44:26 UTC
    t_first, t_retry = 1723311466, 1723311866
    t_bst = int(datetime(2024, 6, 25, 7, 43, 57, 868000, tzinfo=UTC).timestamp())
    t_mst = int(datetime(2026, 7, 18, 14, 42, 45, 410000, tzinfo=UTC).timestamp())
    t_wrong = 1796414617
    pages = {
        1: solved_page(
            [solved_row(992772, "Merge k sorted lists", "2024-08-10T17:37:46.191Z")],
            total_pages=2,
            page=1,
            total=3,
        ),
        2: solved_page(
            [
                solved_row(631769, "Minimum Spanning Tree", "2026-07-18T14:42:45.410Z"),
                solved_row(920474, "Merge Two BSTs", "2024-06-25T07:43:57.868Z"),
            ],
            total_pages=2,
            page=2,
            total=3,
        ),
    }
    details = {
        992772: detail_payload(9464, 992772, difficulty="HARD", topics=["Linked List"]),
        631769: detail_payload(7307, 631769, difficulty="MEDIUM", topics=["Graph"]),
        920474: detail_payload(8885, 920474, difficulty="MEDIUM"),
    }
    submissions = {
        992772: [
            submission_payload(295739563, 992772, 9464, t_retry, score=100),
            submission_payload(186939798, 992772, 9464, t_first, score=100),
        ],
        631769: [submission_payload(1, 631769, 7307, t_mst, score=100)],
        920474: [
            submission_payload(295739576, 920474, 8885, t_wrong, score=0),
            submission_payload(180343382, 920474, 8885, t_bst, score=100),
        ],
    }
    client = FakeClient(pages, details, submissions)

    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all()

    assert client.requested_pages == [1, 2]
    assert set(client.requested_submission_pairs) == {(992772, 9464), (631769, 7307), (920474, 8885)}

    assert data.username == "Tester"
    assert str(data.profile_url) == f"https://www.naukri.com/code360/profile/{UUID}"
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.solved_problems_expected == 3
    assert data.statistics.total_solved == 3
    assert data.statistics.hard_solved == 1 and data.statistics.medium_solved == 2
    assert data.statistics.total_submissions == 5

    solved = {p.problem_id: p for p in data.solved_problems}
    assert solved["992772"].first_submitted_at == datetime(2024, 8, 10, 17, 37, 46, 191000, tzinfo=UTC)
    assert solved["992772"].last_submitted_at == datetime(2024, 8, 10, 17, 44, 26, tzinfo=UTC)
    assert solved["992772"].difficulty is Difficulty.HARD
    assert solved["992772"].topics == ["Linked List"]
    # The wrong re-solve does not move the successful-submission time forward.
    assert solved["920474"].last_submitted_at == datetime(2024, 6, 25, 7, 43, 57, 868000, tzinfo=UTC)

    statuses = {(s.submission_id, s.status) for s in data.recent_submissions}
    assert ("295739563", "Correct") in statuses and ("295739576", "Wrong Answer") in statuses

    # 2024-08-10 17:37 UTC is 2024-08-10 23:07 IST; submissions bucket by IST day.
    assert data.activity.daily_counts[datetime(2024, 8, 10).date()] == 2
    assert data.activity.daily_counts[datetime(2026, 7, 18).date()] == 1


async def test_link_null_uses_a_reachable_problem_url():
    pages = {1: solved_page([solved_row(631769, "Minimum Spanning Tree", "2026-07-18T14:42:45Z")], 1, 1, 1)}
    details = {631769: detail_payload(7307, 631769)}
    client = FakeClient(pages, details, {631769: []})

    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all()

    assert str(data.solved_problems[0].problem_url) == "https://www.naukri.com/code360/problems/slug-631769"


async def test_problem_failure_is_partial_but_the_solved_row_survives():
    pages = {
        1: solved_page(
            [
                solved_row(1, "First", "2026-07-18T14:42:45Z"),
                solved_row(2, "Second", "2026-07-18T14:42:45Z"),
            ],
            1,
            1,
            2,
        )
    }
    details = {1: detail_payload(10, 1), 2: detail_payload(20, 2)}
    submissions = {1: [submission_payload(1, 1, 10, 1723311466, score=100)]}
    client = FakeClient(pages, details, submissions, fail_submissions={2})

    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all()

    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert "problem:2" in data.metadata.failed_sections
    assert {p.problem_id for p in data.solved_problems} == {"1", "2"}
    assert any("submissions exploded" in w for w in data.metadata.warnings)


async def test_detail_failure_skips_its_submissions_and_stays_partial():
    pages = {1: solved_page([solved_row(7, "Seven", "2026-07-18T14:42:45Z")], 1, 1, 1)}
    client = FakeClient(pages, {}, {}, fail_detail={7})

    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all()

    assert client.requested_submission_pairs == []
    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert "problem:7" in data.metadata.failed_sections
    assert str(data.solved_problems[0].problem_url) == "https://www.naukri.com/code360/problems/_7"


async def test_login_failure_propagates():
    client = FakeClient({}, {}, {}, fail_login=AuthenticationError("bad cookie"))
    async with scraper_for(client) as scraper:
        with pytest.raises(AuthenticationError):
            await scraper.fetch_all()


def test_config_needs_both_cookies():
    cfg = Code360Config.from_settings(Settings(github_token=SecretStr("t"), _env_file=None))
    assert cfg.has_credentials is False


async def test_login_mints_studio_at_from_studio_rt():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"loggedin": True},
            headers={"set-cookie": "studio_at=fresh-access; Path=/; HttpOnly"},
        )

    settings = Settings(
        github_token=SecretStr("t"),
        code360_studio_rt=SecretStr("refresh-value"),
        code360_ninja_token=SecretStr("ninja-value"),
        _env_file=None,
    )
    client = Code360Client(settings, transport=httpx.MockTransport(handler))
    await client.login()
    await client.close()

    refresh = seen[0]
    assert refresh.url.path.endswith("/central-login-services/v0/credentials/login-status")
    assert refresh.headers["cookie"] == "studio_rt=refresh-value"
    assert refresh.headers["appId"] == "1001" and refresh.headers["SystemId"] == "coding_studio"
    assert client._cookie_header() == "studio_at=fresh-access; ninja_auth_token=ninja-value"


async def test_login_rejects_a_dead_refresh_token():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"loggedin": False})

    settings = Settings(
        github_token=SecretStr("t"),
        code360_studio_rt=SecretStr("x"),
        code360_ninja_token=SecretStr("y"),
        _env_file=None,
    )
    client = Code360Client(settings, transport=httpx.MockTransport(handler))
    with pytest.raises(AuthenticationError):
        await client.login()
    await client.close()


async def test_login_requires_ninja_auth_token():
    settings = Settings(
        github_token=SecretStr("t"), code360_studio_rt=SecretStr("x"), _env_file=None
    )
    client = Code360Client(settings)
    with pytest.raises(ConfigurationError):
        await client.login()
    await client.close()


# ---- robustness fixes (edge cases the API can actually produce) -----------------


async def test_duplicate_offering_rows_are_deduped():
    dup = solved_row(5, "Five", "2026-07-18T14:42:45Z")
    pages = {1: solved_page([dup, dict(dup)], 1, 1, 2)}
    client = FakeClient(pages, {5: detail_payload(50, 5)}, {5: [submission_payload(1, 5, 50, 1723311466, score=100)]})

    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all()

    assert len(data.solved_problems) == 1
    assert client.requested_submission_pairs == [(5, 50)]
    assert data.statistics.total_solved == 1


async def test_mid_crawl_auth_failure_aborts_the_run():
    pages = {1: solved_page([solved_row(9, "Nine", "2026-07-18T14:42:45Z")], 1, 1, 1)}
    client = FakeClient(pages, {9: detail_payload(90, 9)}, {}, auth_fail_submissions={9})

    async with scraper_for(client) as scraper:
        with pytest.raises(AuthenticationError):
            await scraper.fetch_all()


async def test_null_topics_and_missing_name_are_tolerated():
    pages = {1: solved_page([solved_row(11, None, "2026-07-18T14:42:45Z")], 1, 1, 1)}
    client = FakeClient(pages, {11: detail_payload(110, 11, topics=None)}, {11: []})

    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all()

    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.solved_problems[0].topics == []
    assert data.solved_problems[0].title == "Problem 110"


async def test_malformed_submission_list_is_partial_not_silently_empty():
    pages = {1: solved_page([solved_row(13, "Thirteen", "2026-07-18T14:42:45Z")], 1, 1, 1)}
    client = FakeClient(pages, {13: detail_payload(130, 13)}, {}, raw_submissions={13: None})

    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all()

    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert "problem:13" in data.metadata.failed_sections


def test_last_submitted_never_before_first_on_a_single_solve():
    # solved_at carries milliseconds; the only submission is that same second, truncated.
    entry = SolvedEntry(offering_id=1, problem_name="One", solved_at="2024-08-10T17:37:46.191Z")
    sub = RawSubmission.model_validate(submission_payload(1, 1, 10, 1723311466, score=100))
    solved, _, _, _ = normalizer.normalize([entry], {1: ProblemBundle(1, submissions=[sub])})

    problem = solved[0]
    assert problem.first_submitted_at == datetime(2024, 8, 10, 17, 37, 46, 191000, tzinfo=UTC)
    assert problem.last_submitted_at == problem.first_submitted_at


def test_build_problem_url_normalizes_links():
    def entry(link: str | None) -> SolvedEntry:
        return SolvedEntry(offering_id=42, problem_name="X", link=link)

    assert normalizer.build_problem_url(entry(None), None) == "https://www.naukri.com/code360/problems/_42"
    assert normalizer.build_problem_url(entry("   "), None) == "https://www.naukri.com/code360/problems/_42"
    assert (
        normalizer.build_problem_url(entry("/code360/problems/foo_42"), None)
        == "https://www.naukri.com/code360/problems/foo_42"
    )
    full = "https://www.naukri.com/code360/problems/foo_42?tab=submissions"
    assert normalizer.build_problem_url(entry(full), None) == full


def test_parse_iso_treats_a_naive_timestamp_as_utc():
    assert normalizer.parse_iso("2024-08-10T17:37:46") == datetime(2024, 8, 10, 17, 37, 46, tzinfo=UTC)


def test_activity_buckets_the_ist_day_across_midnight():
    # 2024-12-31 19:00 UTC == 2025-01-01 00:30 IST.
    sub = Submission(
        submission_id="1",
        problem_id="1",
        problem_title="X",
        submitted_at=datetime(2024, 12, 31, 19, 0, tzinfo=UTC),
        status="Correct",
    )
    calendar = normalizer.normalize_activity([sub], now=datetime(2024, 12, 31, 20, 0, tzinfo=UTC))
    assert calendar.daily_counts == {date(2025, 1, 1): 1}


async def test_login_reads_studio_at_set_on_a_redirect():
    def handler(request: httpx.Request) -> httpx.Response:
        if "login-status" in str(request.url):
            return httpx.Response(
                302,
                headers={"location": "https://www.naukri.com/done",
                         "set-cookie": "studio_at=redirect-token; Path=/"},
            )
        return httpx.Response(200, json={"loggedin": True})

    client = _client_with(handler)
    await client.login()
    await client.close()
    assert client._cookie_header() == "studio_at=redirect-token; ninja_auth_token=ninja-value"


async def test_login_survives_duplicate_studio_at_headers():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"loggedin": True},
            headers=[("set-cookie", "studio_at=old; Path=/"), ("set-cookie", "studio_at=new; Path=/")],
        )

    client = _client_with(handler)
    await client.login()
    await client.close()
    header = client._cookie_header()
    assert header.startswith("studio_at=") and header.endswith("ninja_auth_token=ninja-value")


async def test_send_returns_a_non_retryable_status_immediately():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404)

    client = _client_with(handler)
    resp = await client._send("GET", "https://www.naukri.com/x")
    await client.close()
    assert resp.status_code == 404 and len(calls) == 1


async def test_send_retries_a_transient_status_up_to_max_tries(monkeypatch):
    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("app.scrapers.code360.client.asyncio.sleep", no_sleep)
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503)

    client = _client_with(handler)
    resp = await client._send("GET", "https://www.naukri.com/x")
    await client.close()
    assert resp.status_code == 503 and len(calls) == 3


def _client_with(handler) -> Code360Client:
    settings = Settings(
        github_token=SecretStr("t"),
        code360_studio_rt=SecretStr("refresh-value"),
        code360_ninja_token=SecretStr("ninja-value"),
        _env_file=None,
    )
    return Code360Client(settings, transport=httpx.MockTransport(handler))


async def test_subsequent_refresh_reports_collection_notes_from_previous_snapshot():
    pages = {
        1: solved_page(
            [
                solved_row(1, "One", "2026-07-18T14:42:45Z"),
                solved_row(2, "Two", "2026-07-19T14:42:45Z"),
            ],
            1,
            1,
            2,
        )
    }
    details = {1: detail_payload(10, 1), 2: detail_payload(20, 2)}
    submissions = {
        1: [submission_payload(101, 1, 10, 1723311466, score=100)],
        2: [submission_payload(102, 2, 20, 1723397866, score=100)],
    }
    previous = PlatformData(
        platform="code360",
        username="Tester",
        fetched_at=datetime(2026, 7, 18, 20, 0, tzinfo=UTC),  # 2026-07-19 01:30 IST
        statistics=PlatformStatistics(),
        solved_problems=[SolvedProblem(problem_id="1", title="One")],
        recent_submissions=[Submission(submission_id="101", problem_id="1", problem_title="One", status="Correct")],
        metadata=FetchMetadata(solved_problems_status=CollectionStatus.COMPLETE),
    )
    store = FakeStore(previous)

    async with scraper_for(FakeClient(pages, details, submissions), store=store) as scraper:
        data = await scraper.fetch_all()

    assert store.loaded == ["code360"]
    assert data.metadata.is_complete is True
    assert data.metadata.warnings == ["full refresh: 1 newly solved problems since 2026-07-19 (1 new submissions)"]


async def test_previous_snapshot_warnings_for_other_user_incomplete_and_corrupted():
    pages = {1: solved_page([solved_row(1, "One", "2026-07-18T14:42:45Z")], 1, 1, 1)}
    details = {1: detail_payload(10, 1)}
    submissions = {1: [submission_payload(101, 1, 10, 1723311466, score=100)]}

    other_user = PlatformData(
        platform="code360",
        username="OtherUser",
        fetched_at=datetime(2026, 7, 18, 10, 0, tzinfo=UTC),
        statistics=PlatformStatistics(),
    )
    async with scraper_for(FakeClient(pages, details, submissions), store=FakeStore(other_user)) as scraper:
        data = await scraper.fetch_all()
    assert any("stored snapshot belongs to 'OtherUser', not 'Tester'" in w for w in data.metadata.warnings)

    incomplete = PlatformData(
        platform="code360",
        username="Tester",
        fetched_at=datetime(2026, 7, 18, 10, 0, tzinfo=UTC),
        statistics=PlatformStatistics(),
        metadata=FetchMetadata(solved_problems_status=CollectionStatus.PARTIAL),
    )
    async with scraper_for(FakeClient(pages, details, submissions), store=FakeStore(incomplete)) as scraper:
        data = await scraper.fetch_all()
    assert any("previous snapshot was incomplete" in w for w in data.metadata.warnings)

    async with scraper_for(FakeClient(pages, details, submissions), store=FakeStore(corrupted=True)) as scraper:
        data = await scraper.fetch_all()
    assert data.metadata.is_complete is True
    assert data.metadata.warnings == []


async def test_page_budget_truncation_marks_partial_and_warns(monkeypatch):
    monkeypatch.setattr(queries, "MAX_PAGES", 1)
    pages = {1: solved_page([solved_row(1, "One", "2026-07-18T14:42:45Z")], total_pages=3, page=1, total=1)}
    details = {1: detail_payload(10, 1)}
    submissions = {1: [submission_payload(101, 1, 10, 1723311466, score=100)]}

    async with scraper_for(FakeClient(pages, details, submissions)) as scraper:
        data = await scraper.fetch_all()

    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert "solved_problem_list" in data.metadata.failed_sections
    assert "Stopped after 1 pages (page budget)." in data.metadata.warnings