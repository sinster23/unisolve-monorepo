"""LeetCode incremental-crawl tests: planning, marker walk, merge semantics, orchestration.

Run from apps/backend:   pytest tests/leetcode/test_leetcode_incremental.py

LeetCode differs from the other adapters in one key way: the recent-submissions feed is
unpaginated (at most 20 rows), so lifetime totals (total_submissions, accepted_submissions,
language_stats, topic_stats) can ONLY come from the profile query. These tests pin that
contract down: an incremental merge must keep the profile's lifetime totals, not recompute
them from the 20-row feed.
"""

import json
from datetime import datetime, timezone

import httpx
from pydantic import SecretStr

from app.config import Settings
from app.scrapers.leetcode.client import LeetCodeClient
from app.models.common import (
    ActivityCalendar,
    AuthStatus,
    CollectionStatus,
    ContestStatistics,
    Difficulty,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.leetcode.exceptions import (
    AuthenticationError,
    ConfigurationError,
    LeetCodeError,
    RequestError,
    ResponseParsingError,
    SessionOwnerMismatchError,
)
from app.scrapers.leetcode.models import SolvedQuestion
from app.scrapers.leetcode.normalizer import (
    _solved_key,
    merge_platform_data,
    merge_solved_problems,
    merge_submissions,
    normalize_solved_problems,
)
from app.scrapers.leetcode.scraper import LeetCodeScraper
from app.storage.exceptions import SnapshotCorruptedError

UTC = timezone.utc


# ---- fixtures ------------------------------------------------------------------
def settings_for_leetcode(
    *, credentials: bool = True, username: str | None = "tester"
) -> Settings:
    kwargs: dict = {"_env_file": None}
    if username is not None:
        kwargs["leetcode_username"] = username
    if credentials:
        kwargs["leetcode_session"] = "session-cookie"
        kwargs["leetcode_csrf_token"] = "csrf-token"
    return Settings(**kwargs)


def iso(dt: datetime) -> str:
    return dt.isoformat()


def lc_question(
    frontend_id: str,
    title: str,
    slug: str,
    *,
    difficulty: str = "Easy",
    last: datetime | None = None,
    topics: tuple[str, ...] = (),
) -> dict:
    """One raw `userProgressQuestionList.questions[]` entry."""
    return {
        "frontendId": frontend_id,
        "title": title,
        "titleSlug": slug,
        "difficulty": difficulty,
        "lastSubmittedAt": iso(last) if last is not None else None,
        "topicTags": [{"name": t} for t in topics],
    }


def profile_data(
    *,
    username: str = "tester",
    total_solved: int = 100,
    easy: int = 50,
    medium: int = 30,
    hard: int = 20,
    total_subs: int = 500,
    accepted: int = 200,
    language: dict[str, int] | None = None,
    topics: dict[str, int] | None = None,
) -> dict:
    """A raw `matchedUser` for the profile query. `count` = solved, `submissions` = attempts."""
    language = {"Python": 80} if language is None else language
    topics = {"array": 30} if topics is None else topics
    return {
        "username": username,
        "submitStats": {
            "acSubmissionNum": [
                {"difficulty": "all", "count": total_solved, "submissions": accepted},
                {"difficulty": "easy", "count": easy},
                {"difficulty": "medium", "count": medium},
                {"difficulty": "hard", "count": hard},
            ],
            "totalSubmissionNum": [
                {"difficulty": "all", "submissions": total_subs},
            ],
        },
        "languageProblemCount": [
            {"languageName": name, "problemsSolved": count}
            for name, count in language.items()
        ],
        "tagProblemCounts": {
            "fundamental": [
                {"tagName": name, "problemsSolved": count} for name, count in topics.items()
            ],
            "intermediate": [],
            "advanced": [],
        },
    }


def recent_item(
    sub_id: str,
    title: str,
    slug: str | None = None,
    *,
    ts: int = 0,
    status: str = "Accepted",
    lang: str = "Python",
) -> dict:
    """One raw `recentSubmissionList[]` entry."""
    return {
        "id": sub_id,
        "title": title,
        "titleSlug": slug,
        "timestamp": ts,
        "statusDisplay": status,
        "lang": lang,
    }


def calendar_data(
    *,
    active_years: tuple[int, ...] = (2026,),
    submission_calendar: dict[int, int] | None = None,
) -> dict:
    return {
        "activeYears": list(active_years),
        "streak": 0,
        "totalActiveDays": 0,
        "submissionCalendar": submission_calendar or {},
    }


def contest_data(*, rating: float | None = None, attended: int = 0) -> dict:
    return {
        "userContestRanking": (
            {"rating": rating, "attendedContestsCount": attended} if rating is not None else None
        ),
        "userContestRankingHistory": [],
    }


class FakeLeetCodeClient:
    """Replays LeetCode's GraphQL `data` payloads, dispatching on the query text.

    Solved pages are served sequentially (one per request), mirroring the real client
    where the scraper advances `skip`; `solved_requests` records the `skip` it asked for.
    """

    def __init__(
        self,
        *,
        solved_pages: list[dict] | None = None,
        profile: dict | None = None,
        recent: list[dict] | None = None,
        calendar: dict | None = None,
        contest: dict | None = None,
        session_owner: str = "tester",
        signed_in: bool = True,
        fail_solved_from: int | None = None,
        fail_profile: bool = False,
        fail_recent: bool = False,
        fail_calendar: bool = False,
        fail_contest: bool = False,
    ) -> None:
        self.solved_pages = solved_pages or []
        self.profile = profile if profile is not None else profile_data()
        self.recent = recent or []
        self.calendar = calendar if calendar is not None else calendar_data()
        self.contest = contest if contest is not None else contest_data()
        self.session_owner = session_owner
        self.signed_in = signed_in
        self.profile_requests: list[str | None] = []
        self.fail_solved_from = fail_solved_from
        self.fail_profile = fail_profile
        self.fail_recent = fail_recent
        self.fail_calendar = fail_calendar
        self.fail_contest = fail_contest
        self.solved_requests: list[int] = []

    async def execute(self, query, variables=None, authenticated=False, referer=None):
        if "userProgressQuestionList" in query:
            page_index = len(self.solved_requests)
            skip = 0
            if isinstance(variables, dict) and isinstance(variables.get("filters"), dict):
                skip = variables["filters"].get("skip", 0)
            self.solved_requests.append(skip)
            if self.fail_solved_from is not None and page_index >= self.fail_solved_from:
                raise RequestError("simulated solved-page failure")
            if page_index < len(self.solved_pages):
                return {"userProgressQuestionList": self.solved_pages[page_index]}
            # Past the end: an empty page still carrying the last reported total, so the
            # walk treats it as "no more problems" rather than as a total of zero.
            total = self.solved_pages[-1]["totalNum"] if self.solved_pages else 0
            return {"userProgressQuestionList": {"totalNum": total, "questions": []}}
        if "userStatus" in query:
            return {
                "userStatus": {
                    "isSignedIn": self.signed_in,
                    "username": self.session_owner,
                }
            }
        if "userProfile" in query:
            if self.fail_profile:
                raise RequestError("simulated profile failure")
            self.profile_requests.append(
                variables.get("username") if isinstance(variables, dict) else None
            )
            return {"matchedUser": self.profile}
        if "recentSubmissionList" in query:
            if self.fail_recent:
                raise RequestError("simulated recent-submissions failure")
            return {"recentSubmissionList": self.recent}
        if "userCalendar" in query:
            if self.fail_calendar:
                raise RequestError("simulated calendar failure")
            return {"matchedUser": {"username": self.session_owner, "userCalendar": self.calendar}}
        if "userContestRanking" in query:
            if self.fail_contest:
                raise RequestError("simulated contest failure")
            return self.contest
        raise AssertionError(f"unexpected query: {query[:60]!r}")

    async def close(self) -> None:
        pass


class FakeStore:
    def __init__(self, previous: PlatformData | None = None, *, corrupt: bool = False) -> None:
        self.previous = previous
        self.corrupt = corrupt
        self.loaded: list[str] = []

    async def load(self, platform: str) -> PlatformData | None:
        self.loaded.append(platform)
        if self.corrupt:
            raise SnapshotCorruptedError("simulated corrupted snapshot")
        return self.previous

    async def close(self) -> None:
        pass


def stored_submission(
    sub_id: str, ts: int, *, title: str = "Alpha", status: str = "Accepted"
) -> Submission:
    return Submission(
        submission_id=sub_id,
        problem_id=None,
        problem_title=title,
        submitted_at=datetime.fromtimestamp(ts, tz=UTC),
        status=status,
        language="Python",
    )


def solved_problem(
    pid: str | None,
    title: str,
    slug: str,
    *,
    first: datetime | None,
    last: datetime | None,
    difficulty: Difficulty = Difficulty.EASY,
    topics: list[str] | None = None,
) -> SolvedProblem:
    return SolvedProblem(
        problem_id=pid,
        title=title,
        problem_url=f"https://leetcode.com/problems/{slug}/",
        difficulty=difficulty,
        first_submitted_at=first,
        last_submitted_at=last,
        topics=topics if topics is not None else ["array"],
    )


def stored_platform_data(
    *,
    username: str = "tester",
    solved: list[SolvedProblem] | None = None,
    rows: list[Submission] | None = None,
    statistics: PlatformStatistics | None = None,
    status: CollectionStatus = CollectionStatus.COMPLETE,
    failed: list[str] | None = None,
    fetched_at: datetime | None = None,
    activity: ActivityCalendar | None = None,
) -> PlatformData:
    return PlatformData(
        platform="leetcode",
        username=username,
        fetched_at=fetched_at or datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        statistics=statistics or PlatformStatistics(),
        solved_problems=solved or [],
        recent_submissions=rows or [],
        activity=activity,
        metadata=FetchMetadata(
            auth_status=AuthStatus.AUTHENTICATED,
            solved_problems_status=status,
            failed_sections=failed or [],
        ),
    )


def scraper_for(
    client: FakeLeetCodeClient,
    store: FakeStore | None = None,
    *,
    credentials: bool = True,
    username: str | None = "tester",
    **kwargs,
) -> LeetCodeScraper:
    kwargs.setdefault("page_delay", 0)
    return LeetCodeScraper(
        client=client,
        settings=settings_for_leetcode(credentials=credentials, username=username),
        store=store or FakeStore(),
        **kwargs,
    )


ALPHA_MARKER = datetime(2025, 12, 1, tzinfo=UTC)


def healthy_previous(**overrides) -> PlatformData:
    """A COMPLETE stored snapshot with one problem, giving an incremental marker at ALPHA_MARKER."""
    kwargs = {
        "solved": [
            solved_problem("1", "Alpha", "alpha",
                           first=datetime(2025, 1, 1, tzinfo=UTC), last=ALPHA_MARKER)
        ],
    }
    kwargs.update(overrides)
    return stored_platform_data(**kwargs)


# ---- planning --------------------------------------------------------------------
def test_plan_first_run_walks_the_full_history():
    plan = LeetCodeScraper._plan(None, "tester")
    assert plan.full and not plan.merge_previous and plan.previous is None
    assert plan.marker is None


def test_plan_changed_account_walks_full_and_ignores_stored():
    previous = stored_platform_data(username="someone-else")
    plan = LeetCodeScraper._plan(previous, "tester")
    assert plan.full and not plan.merge_previous
    assert plan.marker is None
    assert plan.warning is not None and "someone-else" in plan.warning


def test_plan_failed_section_heals_with_a_full_walk_and_no_marker():
    previous = stored_platform_data(
        solved=[solved_problem("1", "A", "a", first=None, last=datetime(2025, 1, 1, tzinfo=UTC))],
        failed=["profile"],
    )
    plan = LeetCodeScraper._plan(previous, "tester")
    assert plan.full and plan.merge_previous
    assert plan.marker is None, "a heal run must walk the whole history, not resume after a marker"


def test_plan_partial_snapshot_heals_with_a_full_walk_and_no_marker():
    previous = stored_platform_data(
        solved=[solved_problem("1", "A", "a", first=None, last=datetime(2025, 1, 1, tzinfo=UTC))],
        status=CollectionStatus.PARTIAL,
    )
    plan = LeetCodeScraper._plan(previous, "tester")
    assert plan.full and plan.merge_previous
    assert plan.marker is None


def test_plan_empty_history_heals():
    # No stored problems == no marker to resume from, so walk in full and merge.
    previous = stored_platform_data(solved=[])
    plan = LeetCodeScraper._plan(previous, "tester")
    assert plan.full and plan.merge_previous
    assert plan.marker is None
    assert "heal" in plan.warning


def test_plan_healthy_snapshot_walks_incrementally():
    previous = stored_platform_data(
        solved=[solved_problem("1", "A", "a", first=None, last=datetime(2025, 6, 1, tzinfo=UTC))]
    )
    plan = LeetCodeScraper._plan(previous, "tester")
    assert not plan.full and plan.merge_previous
    assert plan.marker == datetime(2025, 6, 1, tzinfo=UTC)
    assert "incremental fetch" in plan.warning


def test_marker_is_the_newest_stored_problem_not_the_first_row():
    # Deliberately unsorted: max() must win, not "the first row that has a timestamp".
    previous = stored_platform_data(
        solved=[
            solved_problem("1", "A", "a", first=None, last=datetime(2025, 3, 1, tzinfo=UTC)),
            solved_problem("2", "B", "b", first=None, last=datetime(2025, 12, 1, tzinfo=UTC)),
            solved_problem("3", "C", "c", first=None, last=datetime(2025, 6, 1, tzinfo=UTC)),
        ]
    )
    assert LeetCodeScraper._marker(previous) == datetime(2025, 12, 1, tzinfo=UTC)


def test_marker_is_none_for_an_empty_history():
    assert LeetCodeScraper._marker(stored_platform_data(solved=[])) is None


def test_marker_ignores_problems_without_a_last_submitted_at():
    # Problem "1" has a NEWER first_submitted_at than problem "2" but no last_submitted_at.
    # If _marker ever fell back to first_submitted_at it would return 2026-06-01; the marker
    # must be built only from last_submitted_at.
    previous = stored_platform_data(
        solved=[
            solved_problem("1", "A", "a", first=datetime(2026, 6, 1, tzinfo=UTC), last=None),
            solved_problem("2", "B", "b", first=None, last=datetime(2025, 12, 1, tzinfo=UTC)),
        ]
    )
    assert LeetCodeScraper._marker(previous) == datetime(2025, 12, 1, tzinfo=UTC)


def test_marker_is_none_when_no_problem_has_a_last_submitted_at():
    previous = stored_platform_data(
        solved=[
            solved_problem("1", "A", "a", first=datetime(2025, 1, 1, tzinfo=UTC), last=None),
            solved_problem("2", "B", "b", first=datetime(2025, 2, 1, tzinfo=UTC), last=None),
        ]
    )
    assert LeetCodeScraper._marker(previous) is None


# ---- marker walk ------------------------------------------------------------------
async def test_walk_stops_at_the_marker():
    marker = datetime(2025, 12, 15, tzinfo=UTC)
    pages = [
        {
            "totalNum": 3,
            "questions": [
                lc_question("3", "Newest", "newest", last=datetime(2026, 3, 1, tzinfo=UTC)),
                lc_question("2", "Border", "border", last=marker),
            ],
        },
        {
            "totalNum": 3,
            "questions": [
                lc_question("1", "Old", "old", last=datetime(2025, 6, 1, tzinfo=UTC)),
            ],
        },
    ]
    client = FakeLeetCodeClient(solved_pages=pages)
    scraper = scraper_for(client)

    fetched = await scraper.fetch_solved_problems("tester", marker)
    await scraper.close()

    assert client.solved_requests == [0, 2]  # page 1, then the marker stops page 2
    assert [q.title_slug for q in fetched.questions] == ["newest", "border"]
    assert fetched.complete and fetched.warnings == []


async def test_walk_drains_a_same_timestamp_across_a_page_boundary():
    # The marker instant itself is NOT older than the marker, so every problem sharing it
    # must be fetched even when the shared instant straddles a page boundary.
    marker = datetime(2025, 12, 15, tzinfo=UTC)
    pages = [
        {
            "totalNum": 4,
            "questions": [
                lc_question("3", "Above", "above", last=datetime(2026, 1, 1, tzinfo=UTC)),
                lc_question("2", "Same", "same", last=marker),
            ],
        },
        {
            "totalNum": 4,
            "questions": [
                lc_question("1", "AlsoSame", "also-same", last=marker),
                lc_question("0", "Older", "older", last=datetime(2025, 1, 1, tzinfo=UTC)),
            ],
        },
    ]
    client = FakeLeetCodeClient(solved_pages=pages)
    scraper = scraper_for(client)

    fetched = await scraper.fetch_solved_problems("tester", marker)
    await scraper.close()

    assert client.solved_requests == [0, 2]
    assert [q.title_slug for q in fetched.questions] == ["above", "same", "also-same"]
    assert fetched.complete


async def test_walk_without_a_marker_runs_to_the_end_of_the_history():
    pages = [
        {
            "totalNum": 3,
            "questions": [
                lc_question("3", "C", "c", last=datetime(2026, 2, 1, tzinfo=UTC)),
                lc_question("2", "B", "b", last=datetime(2026, 1, 1, tzinfo=UTC)),
            ],
        },
        {
            "totalNum": 3,
            "questions": [
                lc_question("1", "A", "a", last=datetime(2025, 1, 1, tzinfo=UTC)),
            ],
        },
    ]
    client = FakeLeetCodeClient(solved_pages=pages)
    scraper = scraper_for(client)

    fetched = await scraper.fetch_solved_problems("tester")
    await scraper.close()

    assert client.solved_requests == [0, 2]  # walks every page to the end of the history
    assert [q.title_slug for q in fetched.questions] == ["c", "b", "a"]
    assert fetched.complete


async def test_walk_stops_on_an_empty_page_before_all_problems_are_fetched():
    # totalNum says 3 but the next page comes back empty: the walk stops COMPLETE=False.
    pages = [
        {
            "totalNum": 3,
            "questions": [
                lc_question("2", "B", "b", last=datetime(2026, 1, 1, tzinfo=UTC)),
            ],
        },
    ]
    client = FakeLeetCodeClient(solved_pages=pages)
    scraper = scraper_for(client)

    fetched = await scraper.fetch_solved_problems("tester")
    await scraper.close()

    assert client.solved_requests == [0, 1]
    assert len(fetched.questions) == 1
    assert not fetched.complete
    assert any("empty page" in w for w in fetched.warnings)


async def test_later_page_failure_is_partial_on_a_full_run():
    pages = [
        {
            "totalNum": 5,
            "questions": [
                lc_question("2", "B", "b", last=datetime(2026, 1, 1, tzinfo=UTC)),
                lc_question("1", "A", "a", last=datetime(2025, 1, 1, tzinfo=UTC)),
            ],
        },
    ]
    client = FakeLeetCodeClient(solved_pages=pages, fail_solved_from=1)
    scraper = scraper_for(client)

    fetched = await scraper.fetch_solved_problems("tester")
    await scraper.close()

    assert len(fetched.questions) == 2
    assert not fetched.complete
    assert any("INCOMPLETE" in w for w in fetched.warnings)


async def test_later_page_failure_raises_on_an_incremental_run():
    marker = datetime(2025, 12, 1, tzinfo=UTC)
    pages = [
        {
            "totalNum": 5,
            "questions": [
                lc_question("2", "B", "b", last=datetime(2026, 1, 1, tzinfo=UTC)),
            ],
        },
    ]
    client = FakeLeetCodeClient(solved_pages=pages, fail_solved_from=1)
    scraper = scraper_for(client)

    try:
        await scraper.fetch_solved_problems("tester", marker, fail_fast=True)
    except RequestError as exc:
        assert "stored LeetCode data was not modified" in str(exc)
    else:
        raise AssertionError("fail_fast walk did not raise")
    finally:
        await scraper.close()


async def test_first_page_failure_raises_even_on_a_full_run():
    client = FakeLeetCodeClient(solved_pages=[], fail_solved_from=0)
    scraper = scraper_for(client)
    try:
        await scraper.fetch_solved_problems("tester")
    except LeetCodeError:
        pass
    else:
        raise AssertionError("first page failure did not raise")
    finally:
        await scraper.close()


async def test_walk_raises_when_the_page_budget_is_exhausted_on_an_incremental_run():
    marker = datetime(2025, 12, 1, tzinfo=UTC)
    pages = [
        {
            "totalNum": 5,
            "questions": [lc_question("2", "B", "b", last=datetime(2026, 1, 1, tzinfo=UTC))],
        },
    ]
    client = FakeLeetCodeClient(solved_pages=pages)
    scraper = scraper_for(client, max_pages=1)

    try:
        await scraper.fetch_solved_problems("tester", marker, fail_fast=True)
    except RequestError as exc:
        assert "page budget" in str(exc)
        assert "stored LeetCode data was not modified" in str(exc)
    else:
        raise AssertionError("page-budget exhaustion did not raise")
    finally:
        await scraper.close()


# ---- merge -----------------------------------------------------------------------
def test_solved_key_matches_normalize_solved_problems():
    # The merge key must be the SAME identity normalize_solved_problems dedups on
    # (title_slug, else frontend_id, else title), so a fresh problem joins its stored copy.
    questions = [
        SolvedQuestion(frontend_id="42", title="Two Sum", title_slug="two-sum", difficulty="Easy"),
        SolvedQuestion(frontend_id="7", title="Reverse Integer", title_slug="reverse-integer"),
    ]
    normalized = normalize_solved_problems(questions)
    assert {_solved_key(p) for p in normalized} == {"two-sum", "reverse-integer"}

    # A problem with neither a URL nor an id falls back to the title.
    title_only = SolvedProblem(problem_id=None, title="Mystery", difficulty=Difficulty.UNKNOWN)
    assert _solved_key(title_only) == "Mystery"


def test_merge_solved_problems_joins_a_null_id_copy_to_an_id_copy():
    # Regression for the key-priority alignment: a stored copy normalized WITHOUT a frontend
    # id, and a fresh copy that HAS one, must join on the shared slug instead of duplicating.
    stored = SolvedProblem(
        problem_id=None,
        title="Two Sum",
        problem_url="https://leetcode.com/problems/two-sum/",
        difficulty=Difficulty.EASY,
        first_submitted_at=datetime(2025, 1, 1, tzinfo=UTC),
        last_submitted_at=datetime(2025, 1, 1, tzinfo=UTC),
    )
    fresh = SolvedProblem(
        problem_id="42",
        title="Two Sum",
        problem_url="https://leetcode.com/problems/two-sum/",
        difficulty=Difficulty.EASY,
        first_submitted_at=datetime(2025, 12, 1, tzinfo=UTC),
        last_submitted_at=datetime(2025, 12, 1, tzinfo=UTC),
    )
    merged, _ = merge_solved_problems([stored], [fresh])

    assert len(merged) == 1
    assert merged[0].problem_id == "42"
    assert merged[0].first_submitted_at == datetime(2025, 1, 1, tzinfo=UTC)
    assert merged[0].last_submitted_at == datetime(2025, 12, 1, tzinfo=UTC)


def test_merge_submissions_unions_by_id_newest_first():
    previous = [
        stored_submission("1", 1_000),
        stored_submission("2", 900, status="Wrong Answer"),
    ]
    fresh = [
        stored_submission("3", 1_100),
        stored_submission("2", 900, status="Accepted"),  # same id re-served: the fresh copy wins
    ]
    merged, added = merge_submissions(previous, fresh)
    by_id = {s.submission_id: s for s in merged}

    assert added == 1
    assert [s.submission_id for s in merged] == ["3", "1", "2"]
    assert by_id["2"].status == "Accepted"  # not the stale "Wrong Answer"


def test_merge_solved_problems_keeps_oldest_first_and_newest_last():
    previous = [
        solved_problem("1", "Alpha", "alpha", first=datetime(2025, 1, 1, tzinfo=UTC),
                       last=datetime(2025, 6, 1, tzinfo=UTC)),
        solved_problem("2", "Beta", "beta", first=datetime(2025, 2, 1, tzinfo=UTC),
                       last=datetime(2025, 2, 1, tzinfo=UTC), difficulty=Difficulty.MEDIUM),
    ]
    # The fresh window proves a resubmission of Alpha: same problem, later last, later first.
    fresh = [
        solved_problem("1", "Alpha", "alpha", first=datetime(2025, 12, 1, tzinfo=UTC),
                       last=datetime(2025, 12, 20, tzinfo=UTC)),
        solved_problem("3", "Gamma", "gamma", first=datetime(2025, 12, 5, tzinfo=UTC),
                       last=datetime(2025, 12, 5, tzinfo=UTC), difficulty=Difficulty.HARD),
    ]
    merged, _ = merge_solved_problems(previous, fresh)
    by_id = {p.problem_id: p for p in merged}

    assert set(by_id) == {"1", "2", "3"}
    assert by_id["1"].first_submitted_at == datetime(2025, 1, 1, tzinfo=UTC)  # healed, not clobbered
    assert by_id["1"].last_submitted_at == datetime(2025, 12, 20, tzinfo=UTC)  # moved forward
    assert by_id["2"].last_submitted_at == datetime(2025, 2, 1, tzinfo=UTC)  # untouched
    # Newest first.
    assert [p.problem_id for p in merged] == ["1", "3", "2"]


def test_merge_solved_problems_heals_an_earlier_first_submission():
    previous = [
        solved_problem("1", "Alpha", "alpha", first=datetime(2025, 6, 1, tzinfo=UTC),
                       last=datetime(2025, 6, 1, tzinfo=UTC))
    ]
    fresh = [
        solved_problem("1", "Alpha", "alpha", first=datetime(2025, 1, 1, tzinfo=UTC),
                       last=datetime(2025, 6, 1, tzinfo=UTC))
    ]
    merged, warnings = merge_solved_problems(previous, fresh)

    assert merged[0].first_submitted_at == datetime(2025, 1, 1, tzinfo=UTC)
    assert any("healed" in w for w in warnings)


def test_merge_solved_problems_keeps_slug_keyed_problems_without_an_id():
    # No frontend id (rare): the problem must still join on its slug instead of duplicating.
    older = SolvedProblem(
        problem_id=None,
        title="Two Sum",
        problem_url="https://leetcode.com/problems/two-sum/",
        difficulty=Difficulty.EASY,
        first_submitted_at=datetime(2025, 1, 1, tzinfo=UTC),
        last_submitted_at=datetime(2025, 1, 1, tzinfo=UTC),
    )
    newer = older.model_copy(update={"last_submitted_at": datetime(2025, 12, 1, tzinfo=UTC)})
    merged, _ = merge_solved_problems([older], [newer])

    assert len(merged) == 1
    assert merged[0].last_submitted_at == datetime(2025, 12, 1, tzinfo=UTC)


def test_merge_platform_data_keeps_profile_lifetime_totals():
    # THE key bug: the merged snapshot must keep the profile's lifetime totals (812
    # submissions, not the 1 row in the recent feed) and must not wipe language_stats
    # (submissions carry no problem_id, so a recount would lose them).
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha", first=None,
                               last=datetime(2025, 12, 1, tzinfo=UTC))],
        statistics=PlatformStatistics(
            total_solved=1,
            total_submissions=800,
            accepted_submissions=300,
            easy_solved=1,
            medium_solved=0,
            hard_solved=0,
            language_stats={"Python": 80},
            topic_stats={"array": 30},
        ),
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    fresh_contest = ContestStatistics(rating=1500, max_rating=1600, contests_attended=3)
    fresh_activity = ActivityCalendar(
        active_years=[2026], current_streak=5, total_active_days=20, daily_counts={}
    )
    fresh = PlatformData(
        platform="leetcode",
        username="tester",
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
        # The profile re-reports the lifetime totals. Its difficulty split (1 easy + 1 medium)
        # deliberately differs from the merged list (2 easy), so the assertions below prove the
        # counts come from the profile rather than a recount of the merged problems.
        statistics=PlatformStatistics(
            total_solved=2,
            total_submissions=812,
            accepted_submissions=305,
            easy_solved=1,
            medium_solved=1,
            hard_solved=0,
            language_stats={"Python": 81},
            topic_stats={"array": 31},
            contest=fresh_contest,
        ),
        solved_problems=[
            solved_problem("2", "Beta", "beta", first=datetime(2026, 3, 1, tzinfo=UTC),
                           last=datetime(2026, 3, 1, tzinfo=UTC), difficulty=Difficulty.EASY),
        ],
        recent_submissions=[
            Submission(
                submission_id="9001",
                problem_id=None,
                problem_title="Beta",
                submitted_at=datetime(2026, 3, 1, tzinfo=UTC),
                status="Accepted",
                language="Python",
            )
        ],
        activity=fresh_activity,
        metadata=FetchMetadata(
            auth_status=AuthStatus.AUTHENTICATED,
            solved_problems_status=CollectionStatus.COMPLETE,
        ),
    )

    merged = merge_platform_data(previous, fresh, since="2026-01-01")

    assert len(merged.solved_problems) == 2
    assert merged.statistics.total_solved == 2 == len(merged.solved_problems)
    assert merged.metadata.solved_problems_status is CollectionStatus.COMPLETE  # no gap flagged
    assert merged.statistics.total_submissions == 812  # profile total, NOT len(recent) == 1
    assert merged.statistics.accepted_submissions == 305
    assert merged.statistics.language_stats == {"Python": 81}  # not wiped to {}
    assert merged.statistics.topic_stats == {"array": 31}
    assert merged.statistics.easy_solved == 1  # profile, NOT a recount of 2 easy problems
    assert merged.statistics.medium_solved == 1
    assert merged.statistics.hard_solved == 0
    assert merged.statistics.contest == fresh_contest
    assert merged.activity is fresh_activity  # a healthy calendar replaces the stored one
    assert any("incremental fetch:" in w for w in merged.metadata.warnings)


def test_merge_platform_data_takes_total_solved_from_the_profile():
    # "Total Solved" on the progress page is the profile's number, so the merge must use it
    # (falling back to the stored value) rather than counting the merged list. The fixture list
    # is deliberately short (2 problems) while the profile reports 100, which tells the two
    # sources apart: len(merged) would give 2, the stored value 99, the profile 100.
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha", first=None,
                               last=datetime(2025, 12, 1, tzinfo=UTC))],
        statistics=PlatformStatistics(total_solved=99),
    )
    fresh = PlatformData(
        platform="leetcode",
        username="tester",
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
        statistics=PlatformStatistics(total_solved=100),
        solved_problems=[
            solved_problem("2", "Beta", "beta", first=datetime(2026, 3, 1, tzinfo=UTC),
                           last=datetime(2026, 3, 1, tzinfo=UTC), difficulty=Difficulty.MEDIUM),
        ],
        recent_submissions=[],
        metadata=FetchMetadata(auth_status=AuthStatus.AUTHENTICATED),
    )

    merged = merge_platform_data(previous, fresh, since="2026-01-01")

    assert len(merged.solved_problems) == 2  # the fixture list, not the reported total
    assert merged.statistics.total_solved == 100  # the profile's "Total Solved"


def test_merge_platform_data_falls_back_to_previous_when_fresh_is_empty():
    prev_contest = ContestStatistics(rating=1400, contests_attended=2)
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha", first=None,
                               last=datetime(2025, 12, 1, tzinfo=UTC))],
        statistics=PlatformStatistics(
            total_solved=1,
            total_submissions=800,
            accepted_submissions=300,
            easy_solved=1,
            medium_solved=0,
            hard_solved=0,
            language_stats={"Python": 80},
            topic_stats={"array": 30},
            contest=prev_contest,
        ),
    )
    fresh = PlatformData(
        platform="leetcode",
        username="tester",
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
        statistics=PlatformStatistics(),  # profile query failed: everything None/empty
        solved_problems=[],
        recent_submissions=[],
        metadata=FetchMetadata(auth_status=AuthStatus.AUTHENTICATED),
    )

    merged = merge_platform_data(previous, fresh, since="2026-01-01")

    assert merged.statistics.total_solved == 1 == len(merged.solved_problems)
    assert merged.statistics.total_submissions == 800
    assert merged.statistics.accepted_submissions == 300
    assert merged.statistics.language_stats == {"Python": 80}
    assert merged.statistics.topic_stats == {"array": 30}
    assert merged.statistics.easy_solved == 1
    assert merged.statistics.medium_solved == 0
    assert merged.statistics.hard_solved == 0
    assert merged.statistics.contest == prev_contest  # falls back to the stored contest


def test_merge_warns_when_the_merged_history_is_short_of_the_profile_total():
    # The stored list must contain ALL solved problems. A delta walk only fetches problems
    # NEWER than the marker, so it can never close a gap below the marker (e.g. a snapshot
    # marked COMPLETE but actually truncated). merge_platform_data records the shortfall;
    # it does NOT downgrade the status (a PARTIAL snapshot can never replace a stored COMPLETE
    # one), so fetch_all reacts to this warning by re-walking the full history.
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha", first=datetime(2025, 1, 1, tzinfo=UTC),
                               last=ALPHA_MARKER)],
        statistics=PlatformStatistics(total_solved=1),
        status=CollectionStatus.COMPLETE,
    )
    fresh = PlatformData(
        platform="leetcode",
        username="tester",
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
        statistics=PlatformStatistics(total_solved=300),  # the account really has 300 solved
        solved_problems=[
            solved_problem("2", "Beta", "beta", first=datetime(2026, 3, 1, tzinfo=UTC),
                           last=datetime(2026, 3, 1, tzinfo=UTC)),
        ],
        recent_submissions=[],
        metadata=FetchMetadata(
            auth_status=AuthStatus.AUTHENTICATED,
            solved_problems_status=CollectionStatus.COMPLETE,
        ),
    )

    merged = merge_platform_data(previous, fresh, since="2026-01-01")

    assert len(merged.solved_problems) == 2  # only what was stored plus the delta
    assert merged.statistics.total_solved == 300  # the profile's number stays authoritative
    assert merged.metadata.solved_problems_status is CollectionStatus.COMPLETE  # not downgraded
    assert any("reports 300" in w for w in merged.metadata.warnings)


def test_merge_gap_check_uses_the_resolved_total_not_only_the_fresh_profile():
    # When the fresh profile query fails (total None) the resolved total falls back to the
    # stored value; the shortfall must still be detected against that resolved total.
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha", first=None, last=ALPHA_MARKER)],
        statistics=PlatformStatistics(total_solved=300),
    )
    fresh = PlatformData(
        platform="leetcode",
        username="tester",
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
        statistics=PlatformStatistics(),  # profile failed: total_solved is None
        solved_problems=[
            solved_problem("2", "Beta", "beta", first=None, last=datetime(2026, 3, 1, tzinfo=UTC)),
        ],
        recent_submissions=[],
        metadata=FetchMetadata(
            auth_status=AuthStatus.AUTHENTICATED,
            solved_problems_status=CollectionStatus.COMPLETE,
        ),
    )

    merged = merge_platform_data(previous, fresh, since="2026-01-01")

    assert merged.statistics.total_solved == 300  # from the stored snapshot
    assert any("reports 300" in w for w in merged.metadata.warnings)  # gap still detected


def test_merge_platform_data_keeps_previous_activity_when_the_fresh_calendar_was_incomplete():
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha", first=None,
                               last=datetime(2025, 12, 1, tzinfo=UTC))],
        activity=ActivityCalendar(
            active_years=[2025, 2026], current_streak=10, total_active_days=100, daily_counts={}
        ),
    )
    fresh = PlatformData(
        platform="leetcode",
        username="tester",
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
        statistics=PlatformStatistics(total_solved=1),
        solved_problems=[],
        recent_submissions=[],
        # A partial year was fetched: some year's calendar failed.
        activity=ActivityCalendar(
            active_years=[2026], current_streak=2, total_active_days=5, daily_counts={}
        ),
        metadata=FetchMetadata(
            auth_status=AuthStatus.AUTHENTICATED,
            solved_problems_status=CollectionStatus.COMPLETE,
            failed_sections=["calendar_history"],
        ),
    )

    merged = merge_platform_data(previous, fresh, since="2026-01-01")

    assert merged.activity is previous.activity
    # The reused stored calendar is complete, so the failed fresh year is not a real gap:
    # calendar_history must not stay in failed_sections, or is_complete flips false and the
    # store rejects the whole refresh.
    assert "calendar_history" not in merged.metadata.failed_sections
    assert merged.metadata.is_complete


# ---- fetch_all orchestration ------------------------------------------------------
async def test_fetch_all_first_run_stores_the_full_history():
    pages = [
        {
            "totalNum": 2,
            "questions": [
                lc_question("2", "Beta", "beta", last=datetime(2026, 3, 1, tzinfo=UTC)),
                lc_question("1", "Alpha", "alpha", last=datetime(2025, 1, 1, tzinfo=UTC)),
            ],
        }
    ]
    client = FakeLeetCodeClient(solved_pages=pages, profile=profile_data(total_solved=2))
    store = FakeStore()  # no previous snapshot
    scraper = scraper_for(client, store)

    async with scraper:
        data = await scraper.fetch_all()

    assert store.loaded == ["leetcode"]
    assert client.solved_requests == [0]
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.is_complete
    assert {p.problem_id for p in data.solved_problems} == {"1", "2"}
    assert data.username == "tester"


async def test_fetch_all_incremental_walks_one_page_and_merges():
    # previous holds Alpha (the marker) and an older, untouched Omega.
    previous = stored_platform_data(
        solved=[
            solved_problem("1", "Alpha", "alpha",
                           first=datetime(2025, 1, 1, tzinfo=UTC), last=ALPHA_MARKER),
            solved_problem("0", "Omega", "omega",
                           first=datetime(2024, 1, 1, tzinfo=UTC),
                           last=datetime(2024, 6, 1, tzinfo=UTC), difficulty=Difficulty.HARD),
        ],
        rows=[stored_submission("500", 1_000_000, title="Alpha")],
        statistics=PlatformStatistics(total_solved=2, total_submissions=100),
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    # One page: two newer-than-the-marker problems, then a below-marker one that stops the walk.
    pages = [
        {
            "totalNum": 3,
            "questions": [
                lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC)),
                lc_question("1", "Alpha", "alpha", last=datetime(2025, 12, 20, tzinfo=UTC)),
                lc_question("9", "Zulu", "zulu", last=datetime(2025, 6, 1, tzinfo=UTC)),
            ],
        }
    ]
    client = FakeLeetCodeClient(
        solved_pages=pages,
        profile=profile_data(total_solved=3, total_subs=110, accepted=60),
        recent=[recent_item("9001", "Beta", "beta", ts=1_700_000_000)],
    )
    store = FakeStore(previous)
    scraper = scraper_for(client, store)

    async with scraper:
        data = await scraper.fetch_all()

    assert client.solved_requests == [0]  # one page reaches the stored marker
    assert store.loaded == ["leetcode"]
    # Alpha and the new Beta are merged in; Zulu is below the marker; untouched Omega survives.
    assert {p.problem_id for p in data.solved_problems} == {"0", "1", "2"}
    alpha = next(p for p in data.solved_problems if p.problem_id == "1")
    assert alpha.first_submitted_at == datetime(2025, 1, 1, tzinfo=UTC)  # preserved
    assert alpha.last_submitted_at == datetime(2025, 12, 20, tzinfo=UTC)  # advanced
    # The recent feed is unioned, newest first.
    assert [s.submission_id for s in data.recent_submissions] == ["9001", "500"]
    assert data.statistics.total_solved == len(data.solved_problems) == 3
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.is_complete
    assert data.statistics.total_submissions == 110  # profile total survives the merge
    assert any(
        "incremental fetch:" in w and "since 2026-01-01" in w for w in data.metadata.warnings
    )


async def test_fetch_all_heals_a_truncated_complete_snapshot_in_run():
    # The stored snapshot claims COMPLETE but is truncated (1 of the 3 solved problems). A delta
    # walk only fetches problems NEWER than the marker, so it can never fill the gap below the
    # marker, and a PARTIAL result can never replace a stored COMPLETE snapshot (the store refuses
    # to regress it). fetch_all must therefore re-walk the whole history in the SAME refresh and
    # store a complete snapshot.
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha",
                               first=datetime(2025, 1, 1, tzinfo=UTC), last=ALPHA_MARKER)],
        statistics=PlatformStatistics(total_solved=3),  # the account really has 3 solved
        status=CollectionStatus.COMPLETE,
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    # Walk 1 (delta, from the marker): collects Gamma and the Alpha carrying the marker, then
    # stops at Beta (strictly older than the marker) -> merged list is short, triggering the heal.
    # Walk 2 re-walks from skip 0 (marker None) and returns the whole history. The fake client
    # serves pages in request order.
    delta_then_full = {
        "totalNum": 3,
        "questions": [
            lc_question("3", "Gamma", "gamma", last=datetime(2026, 3, 1, tzinfo=UTC)),
            lc_question("1", "Alpha", "alpha", last=ALPHA_MARKER),
            lc_question("2", "Beta", "beta", last=datetime(2025, 6, 1, tzinfo=UTC)),
        ],
    }
    client = FakeLeetCodeClient(
        solved_pages=[delta_then_full, delta_then_full],
        profile=profile_data(total_solved=3),
    )
    store = FakeStore(previous)
    scraper = scraper_for(client, store)

    async with scraper:
        data = await scraper.fetch_all()

    # Two walks, both from skip 0: the delta, then the in-run full heal.
    assert client.solved_requests == [0, 0]
    assert {p.problem_id for p in data.solved_problems} == {"1", "2", "3"}
    alpha = next(p for p in data.solved_problems if p.problem_id == "1")
    assert alpha.first_submitted_at == datetime(2025, 1, 1, tzinfo=UTC)  # survives the re-merge
    assert data.statistics.total_solved == 3 == len(data.solved_problems)
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.is_complete  # -> a COMPLETE snapshot the store will accept
    assert not any("reports 3" in w for w in data.metadata.warnings)  # the gap was closed


async def test_fetch_all_settles_when_the_heal_walk_still_falls_short():
    # LeetCode's two endpoints disagree: the profile reports 5 solved, but the solved-problems
    # list only ever returns 3. The delta walk leaves a gap, so fetch_all re-walks in full; the
    # full walk is itself complete (3 of the list's 3) but still short of the profile's 5.
    # Nothing more can be fetched, so it must NOT loop or reject: it settles on a COMPLETE
    # snapshot carrying a warning that records the discrepancy.
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha",
                               first=datetime(2025, 1, 1, tzinfo=UTC), last=ALPHA_MARKER)],
        statistics=PlatformStatistics(total_solved=3),
        status=CollectionStatus.COMPLETE,
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    page = {
        "totalNum": 3,  # the list claims only 3 while the profile claims 5
        "questions": [
            lc_question("3", "Gamma", "gamma", last=datetime(2026, 3, 1, tzinfo=UTC)),
            lc_question("1", "Alpha", "alpha", last=ALPHA_MARKER),
            lc_question("2", "Beta", "beta", last=datetime(2025, 6, 1, tzinfo=UTC)),
        ],
    }
    client = FakeLeetCodeClient(
        solved_pages=[page, page], profile=profile_data(total_solved=5)
    )
    scraper = scraper_for(client, FakeStore(previous))

    async with scraper:
        data = await scraper.fetch_all()

    # Exactly two walks: the delta, then one full heal. It does not keep re-walking.
    assert client.solved_requests == [0, 0]
    assert len(data.solved_problems) == 3  # everything the API is willing to return
    assert data.statistics.total_solved == 5  # the profile's number stays authoritative
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE  # not rejected
    assert any(
        "holds 3 solved problems" in w and "reports 5" in w for w in data.metadata.warnings
    )


async def test_fetch_all_warns_when_a_complete_full_walk_is_short_of_the_profile_total():
    # First run, no stored snapshot: the walk reaches the end (COMPLETE) but returns fewer
    # problems than the profile reports, i.e. LeetCode counts more solved problems than it lists.
    # Nothing more can be fetched, so the snapshot stays COMPLETE but the shortfall is recorded.
    pages = [
        {
            "totalNum": 2,
            "questions": [
                lc_question("2", "Beta", "beta", last=datetime(2026, 3, 1, tzinfo=UTC)),
                lc_question("1", "Alpha", "alpha", last=datetime(2025, 1, 1, tzinfo=UTC)),
            ],
        }
    ]
    client = FakeLeetCodeClient(solved_pages=pages, profile=profile_data(total_solved=5))
    scraper = scraper_for(client, FakeStore())

    async with scraper:
        data = await scraper.fetch_all()

    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert any("returned 2 problems" in w and "reports 5" in w for w in data.metadata.warnings)


async def test_fetch_all_raises_if_the_in_run_heal_walk_fails():
    # Walk 1 (delta) leaves a gap, so fetch_all starts the full heal walk; if that walk fails the
    # refresh must abort (fail_fast), never returning a gapped snapshot.
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha",
                               first=datetime(2025, 1, 1, tzinfo=UTC), last=ALPHA_MARKER)],
        statistics=PlatformStatistics(total_solved=3),
        status=CollectionStatus.COMPLETE,
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    page = {
        "totalNum": 3,
        "questions": [
            lc_question("3", "Gamma", "gamma", last=datetime(2026, 3, 1, tzinfo=UTC)),
            lc_question("1", "Alpha", "alpha", last=ALPHA_MARKER),
            lc_question("2", "Beta", "beta", last=datetime(2025, 6, 1, tzinfo=UTC)),
        ],
    }
    client = FakeLeetCodeClient(
        solved_pages=[page], profile=profile_data(total_solved=3), fail_solved_from=1
    )
    scraper = scraper_for(client, FakeStore(previous))

    try:
        async with scraper:
            await scraper.fetch_all()
    except RequestError:
        pass
    else:
        raise AssertionError("a failed in-run heal walk did not raise")
    assert client.solved_requests == [0, 0]  # delta walk, then the failed heal attempt


async def test_fetch_all_uses_the_canonical_handle_to_plan():
    # The configured handle ("old-alias") differs from the canonical one ("tester") the profile
    # reports. The stored snapshot is keyed by the canonical handle, so planning MUST use the
    # canonical handle: with the raw input, _plan would see an account change and do a full,
    # non-merging crawl (fetching Zulu and dropping the stored Alpha).
    previous = stored_platform_data(
        username="tester",
        solved=[solved_problem("1", "Alpha", "alpha",
                               first=datetime(2025, 1, 1, tzinfo=UTC), last=ALPHA_MARKER)],
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    pages = [
        {
            "totalNum": 2,
            "questions": [
                lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC)),
                lc_question("9", "Zulu", "zulu", last=datetime(2025, 6, 1, tzinfo=UTC)),
            ],
        }
    ]
    client = FakeLeetCodeClient(solved_pages=pages, profile=profile_data(total_solved=2))
    store = FakeStore(previous)
    scraper = LeetCodeScraper(
        client=client,
        settings=Settings(_env_file=None, leetcode_username="old-alias",
                          leetcode_session="s", leetcode_csrf_token="c"),
        store=store,
        page_delay=0,
    )

    async with scraper:
        data = await scraper.fetch_all()

    assert data.username == "tester"  # canonical handle wins
    # Incremental: stored Alpha is merged with Beta; Zulu is below the marker and skipped.
    assert {p.problem_id for p in data.solved_problems} == {"1", "2"}
    assert data.statistics.total_solved == 2
    assert data.metadata.is_complete
    assert any("incremental fetch" in w for w in data.metadata.warnings)


async def test_fetch_all_derives_the_handle_from_the_session_when_no_username_is_set():
    # LEETCODE_USERNAME is optional: with cookies present, the handle is detected from
    # the session itself (the solved-problems query is session-scoped, so this is the
    # only handle the authenticated data could ever belong to).
    pages = [
        {
            "totalNum": 1,
            "questions": [lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC))],
        }
    ]
    client = FakeLeetCodeClient(
        solved_pages=pages,
        profile=profile_data(username="session-user", total_solved=1),
        session_owner="session-user",
    )
    scraper = scraper_for(client, username=None)

    async with scraper:
        data = await scraper.fetch_all()

    assert data.username == "session-user"  # detected from the session
    assert client.profile_requests == ["session-user"]  # the detected handle fed the queries
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.is_complete


async def test_fetch_all_explicit_argument_overrides_the_configured_username():
    # Precedence: the argument wins over both LEETCODE_USERNAME and the session owner.
    pages = [
        {
            "totalNum": 1,
            "questions": [lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC))],
        }
    ]
    client = FakeLeetCodeClient(
        solved_pages=pages,
        profile=profile_data(username="arg-user", total_solved=1),
        session_owner="arg-user",  # matching session, so the walk succeeds
    )
    scraper = scraper_for(client)  # settings still say leetcode_username="tester"

    async with scraper:
        data = await scraper.fetch_all("arg-user")

    assert data.username == "arg-user"
    assert client.profile_requests == ["arg-user"]  # "tester" was never used
    assert data.metadata.is_complete


async def test_fetch_all_raises_when_the_configured_username_differs_from_the_session():
    # A configured handle that disagrees with the session can never see solved data for it:
    # the guard must abort BEFORE any solved page is fetched, even on a first run (where a
    # tolerated failure would otherwise produce a partial snapshot for the wrong account).
    client = FakeLeetCodeClient(session_owner="someone-else")
    scraper = scraper_for(client, FakeStore())  # no previous snapshot -> strict=False

    try:
        async with scraper:
            await scraper.fetch_all()
    except SessionOwnerMismatchError as exc:
        assert "someone-else" in str(exc) and "tester" in str(exc)
    else:
        raise AssertionError("a foreign session did not raise")
    assert client.solved_requests == []  # no solved page was ever fetched


async def test_fetch_all_treats_a_whitespace_username_as_unset():
    # env_ignore_empty clears "LEETCODE_USERNAME=" but not "LEETCODE_USERNAME=   ": a
    # whitespace-only value must fall through to session detection, not reach fetch_profile.
    pages = [
        {
            "totalNum": 1,
            "questions": [lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC))],
        }
    ]
    client = FakeLeetCodeClient(
        solved_pages=pages,
        profile=profile_data(username="session-user", total_solved=1),
        session_owner="session-user",
    )
    scraper = LeetCodeScraper(
        client=client,
        settings=Settings(
            _env_file=None,
            leetcode_username="   ",
            leetcode_session="session-cookie",
            leetcode_csrf_token="csrf-token",
        ),
        store=FakeStore(),
        page_delay=0,
    )

    async with scraper:
        data = await scraper.fetch_all()

    assert data.username == "session-user"
    assert data.metadata.is_complete


async def test_fetch_all_auto_detection_fails_when_the_session_reports_no_username():
    # Signed in but LeetCode returned no username: a broken response (not a misleading
    # "set your credentials" configuration error).
    scraper = scraper_for(FakeLeetCodeClient(session_owner=""), username=None)
    try:
        async with scraper:
            await scraper.fetch_all()
    except ResponseParsingError:
        pass
    else:
        raise AssertionError("an empty session username during detection did not raise")


async def test_fetch_all_without_username_or_credentials_is_a_configuration_error():
    # No handle configured and no cookies to detect one from.
    scraper = scraper_for(FakeLeetCodeClient(), credentials=False, username=None)
    try:
        async with scraper:
            await scraper.fetch_all()
    except ConfigurationError as exc:
        assert "LEETCODE_USERNAME" in str(exc) and "LEETCODE_SESSION" in str(exc)
    else:
        raise AssertionError("missing handle and credentials did not raise")


async def test_fetch_all_auto_detection_fails_when_the_session_is_dead():
    # Cookies are configured but signed out: the handle cannot be detected, and the
    # authentication error (not a configuration error) must surface.
    scraper = scraper_for(FakeLeetCodeClient(signed_in=False), username=None)
    try:
        async with scraper:
            await scraper.fetch_all()
    except AuthenticationError:
        pass
    else:
        raise AssertionError("dead session during handle detection did not raise")


async def test_fetch_all_account_change_does_not_merge_the_old_account():
    # The stored snapshot belongs to a different account: a full crawl must replace it and
    # never merge the old account's problems into the new one.
    previous = stored_platform_data(
        username="old-user",
        solved=[solved_problem("77", "Old Problem", "old-problem",
                               first=datetime(2024, 1, 1, tzinfo=UTC),
                               last=datetime(2024, 6, 1, tzinfo=UTC))],
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    pages = [
        {
            "totalNum": 1,
            "questions": [lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC))],
        }
    ]
    client = FakeLeetCodeClient(solved_pages=pages, profile=profile_data(total_solved=1))
    store = FakeStore(previous)
    scraper = scraper_for(client, store)

    async with scraper:
        data = await scraper.fetch_all()

    assert {p.problem_id for p in data.solved_problems} == {"2"}  # 77 is gone
    assert any("old-user" in w for w in data.metadata.warnings)


async def test_fetch_all_heals_a_partial_snapshot():
    # A PARTIAL stored snapshot is truncated, so it must be healed by a full walk and merged,
    # never resumed from a marker.
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha",
                               first=datetime(2025, 1, 1, tzinfo=UTC), last=ALPHA_MARKER)],
        status=CollectionStatus.PARTIAL,
        fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    pages = [
        {
            "totalNum": 3,
            "questions": [
                lc_question("3", "Gamma", "gamma", last=datetime(2026, 2, 1, tzinfo=UTC)),
                lc_question("2", "Beta", "beta", last=datetime(2026, 1, 1, tzinfo=UTC)),
                lc_question("1", "Alpha", "alpha", last=datetime(2025, 1, 1, tzinfo=UTC)),
            ],
        }
    ]
    client = FakeLeetCodeClient(solved_pages=pages, profile=profile_data(total_solved=3))
    store = FakeStore(previous)
    scraper = scraper_for(client, store)

    async with scraper:
        data = await scraper.fetch_all()

    assert client.solved_requests == [0]  # one page holds the whole (small) history
    assert {p.problem_id for p in data.solved_problems} == {"1", "2", "3"}
    assert any("heal" in w for w in data.metadata.warnings)
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE


async def test_fetch_all_corrupted_snapshot_degrades_to_a_full_crawl():
    pages = [
        {
            "totalNum": 1,
            "questions": [lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC))],
        }
    ]
    client = FakeLeetCodeClient(solved_pages=pages, profile=profile_data(total_solved=1))
    store = FakeStore(corrupt=True)  # load() raises SnapshotCorruptedError
    scraper = scraper_for(client, store)

    async with scraper:
        data = await scraper.fetch_all()

    assert store.loaded == ["leetcode"]
    assert {p.problem_id for p in data.solved_problems} == {"2"}  # full crawl, no merge


async def test_fetch_all_incremental_recent_failure_raises():
    client = FakeLeetCodeClient(fail_recent=True)
    scraper = scraper_for(client, FakeStore(healthy_previous()))

    try:
        async with scraper:
            await scraper.fetch_all()
    except RequestError:
        pass
    else:
        raise AssertionError("incremental recent-submissions failure did not raise")


async def test_fetch_all_incremental_calendar_failure_raises():
    client = FakeLeetCodeClient(fail_calendar=True)
    scraper = scraper_for(client, FakeStore(healthy_previous()))

    try:
        async with scraper:
            await scraper.fetch_all()
    except RequestError:
        pass
    else:
        raise AssertionError("incremental calendar failure did not raise")


async def test_fetch_all_incremental_contest_failure_raises():
    client = FakeLeetCodeClient(fail_contest=True)
    scraper = scraper_for(client, FakeStore(healthy_previous()))

    try:
        async with scraper:
            await scraper.fetch_all()
    except RequestError:
        pass
    else:
        raise AssertionError("incremental contest failure did not raise")


async def test_fetch_all_incremental_auth_failure_raises():
    pages = [
        {
            "totalNum": 1,
            "questions": [lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC))],
        }
    ]
    client = FakeLeetCodeClient(solved_pages=pages, signed_in=False)
    scraper = scraper_for(client, FakeStore(healthy_previous()))

    try:
        async with scraper:
            await scraper.fetch_all()
    except AuthenticationError:
        pass
    else:
        raise AssertionError("incremental auth failure did not raise")


async def test_fetch_all_incremental_incomplete_walk_raises():
    # An empty page before the marker is reached returns COMPLETE=False WITHOUT an exception,
    # so fetch_all must still refuse to merge the gapped window.
    pages = [
        {
            "totalNum": 3,
            "questions": [lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC))],
        }
    ]
    client = FakeLeetCodeClient(solved_pages=pages)
    scraper = scraper_for(client, FakeStore(healthy_previous()))

    try:
        async with scraper:
            await scraper.fetch_all()
    except RequestError as exc:
        assert "did not reach the stored marker" in str(exc)
    else:
        raise AssertionError("incomplete incremental walk did not raise")


async def test_fetch_all_incremental_page_failure_keeps_stored_snapshot():
    marker = datetime(2025, 12, 1, tzinfo=UTC)
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha",
                               first=datetime(2025, 1, 1, tzinfo=UTC), last=marker)],
    )
    pages = [
        {
            "totalNum": 5,
            "questions": [lc_question("2", "Beta", "beta", last=datetime(2026, 3, 2, tzinfo=UTC))],
        }
    ]
    client = FakeLeetCodeClient(solved_pages=pages, fail_solved_from=1)  # page 2 fails
    store = FakeStore(previous)
    scraper = scraper_for(client, store)

    try:
        async with scraper:
            await scraper.fetch_all()
    except RequestError as exc:
        assert "stored LeetCode data was not modified" in str(exc)
    else:
        raise AssertionError("incremental page failure did not raise")


async def test_fetch_all_incremental_profile_failure_raises():
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha",
                               first=datetime(2025, 1, 1, tzinfo=UTC),
                               last=datetime(2025, 12, 1, tzinfo=UTC))],
    )
    client = FakeLeetCodeClient(fail_profile=True)
    store = FakeStore(previous)
    scraper = scraper_for(client, store)

    try:
        async with scraper:
            await scraper.fetch_all()
    except LeetCodeError:
        pass
    else:
        raise AssertionError("incremental profile failure did not raise")


async def test_fetch_all_first_run_profile_failure_raises():
    # The profile query resolves the canonical handle AND seeds the lifetime statistics, so
    # it is a hard dependency: a failure must abort rather than store a stats-less snapshot.
    client = FakeLeetCodeClient(fail_profile=True)
    scraper = scraper_for(client, FakeStore(None))

    try:
        async with scraper:
            await scraper.fetch_all()
    except LeetCodeError:
        pass
    else:
        raise AssertionError("first-run profile failure did not raise")


async def test_fetch_all_incremental_without_credentials_raises():
    previous = stored_platform_data(
        solved=[solved_problem("1", "Alpha", "alpha",
                               first=datetime(2025, 1, 1, tzinfo=UTC),
                               last=datetime(2025, 12, 1, tzinfo=UTC))],
    )
    client = FakeLeetCodeClient()
    scraper = scraper_for(client, FakeStore(previous), credentials=False)

    try:
        async with scraper:
            await scraper.fetch_all()
    except ConfigurationError:
        pass
    else:
        raise AssertionError("incremental run without credentials did not raise")


# ---- LeetCodeClient password login ---------------------------------------------
async def test_client_password_login_wins_caches_token_and_clears_cookies():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append({
            "op": body.get("operationName"),
            "vars": body.get("variables"),
            "headers": dict(request.headers),
        })
        if body.get("operationName") == "SignInWithPhone":
            return httpx.Response(
                200,
                headers={"set-cookie": "LEETCODE_SESSION=leak; Path=/"},
                json={
                    "data": {
                        "authOauth2SignIn": {
                            "ok": True,
                            "token": json.dumps({"access_token": "tok-1", "token_type": "Bearer"}),
                            "error": None,
                            "requiresTwoStepVerification": False,
                        }
                    }
                },
            )
        return httpx.Response(200, json={"data": {"userStatus": {"isSignedIn": True, "username": "u"}}})

    settings = Settings(
        _env_file=None,
        leetcode_username="u@example.com",
        leetcode_password=SecretStr("pw"),
        leetcode_session=SecretStr("old-sess"),
        leetcode_csrf_token=SecretStr("old-csrf"),
        leetcode_client_id="custom-id",
        leetcode_client_secret=SecretStr("custom-secret"),
    )
    async with LeetCodeClient(settings=settings, transport=httpx.MockTransport(handler)) as client:
        await client.execute("query globalData { userStatus { isSignedIn username } }", authenticated=True)
        await client.execute("query globalData { userStatus { isSignedIn username } }", authenticated=True)
        await client.execute("query pub { allQuestionsCount { count } }", authenticated=False)

    assert [s["op"] for s in seen] == ["SignInWithPhone", None, None, None]
    assert seen[0]["vars"]["data"] == {"usernameOrEmail": "u@example.com", "password": "pw"}
    assert seen[0]["vars"]["client"] == {"clientId": "custom-id", "clientSecret": "custom-secret"}
    assert seen[1]["headers"]["authorization"] == "Bearer tok-1"
    assert seen[1]["headers"]["cookie"] == "LC_DISABLE_CSRF=1"
    # Public call must never inherit Set-Cookie cookies from SignInWithPhone.
    assert "cookie" not in seen[3]["headers"]
    assert "authorization" not in seen[3]["headers"]


async def test_client_falls_back_to_cookies_when_password_missing():
    seen_headers: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, json={"data": {"userStatus": {"isSignedIn": True, "username": "u"}}})

    settings = Settings(
        _env_file=None,
        leetcode_username="u",
        leetcode_session=SecretStr("s1"),
        leetcode_csrf_token=SecretStr("c1"),
    )
    async with LeetCodeClient(settings=settings, transport=httpx.MockTransport(handler)) as client:
        await client.execute("query globalData { userStatus { isSignedIn username } }", authenticated=True)

    assert len(seen_headers) == 1
    assert seen_headers[0]["cookie"] == "LEETCODE_SESSION=s1; csrftoken=c1"
    assert seen_headers[0]["x-csrftoken"] == "c1"


async def test_client_password_login_two_factor_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "authOauth2SignIn": {
                        "ok": False,
                        "token": None,
                        "error": None,
                        "requiresTwoStepVerification": True,
                    }
                }
            },
        )

    settings = Settings(_env_file=None, leetcode_username="u", leetcode_password=SecretStr("pw"))
    async with LeetCodeClient(settings=settings, transport=httpx.MockTransport(handler)) as client:
        try:
            await client.execute("query globalData { userStatus { isSignedIn username } }", authenticated=True)
        except AuthenticationError as exc:
            assert "two-step" in str(exc).lower()
        else:
            raise AssertionError("2FA response did not raise AuthenticationError")


async def test_fetch_all_email_in_leetcode_username_resolves_handle():
    client = FakeLeetCodeClient(
        profile=profile_data(username="real-handle", total_solved=0),
        session_owner="real-handle",
    )
    scraper = LeetCodeScraper(
        client=client,
        settings=Settings(
            _env_file=None,
            leetcode_username="user@example.com",
            leetcode_password=SecretStr("pw"),
        ),
        store=FakeStore(),
        page_delay=0,
    )
    async with scraper:
        data = await scraper.fetch_all()
    assert data.username == "real-handle"
