"""Shared fixtures for AtCoder adapter tests (no network)."""

from datetime import datetime, timezone

from app.config import Settings
from app.models.common import (
    ActivityCalendar,
    AuthStatus,
    CollectionStatus,
    Difficulty,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.atcoder import queries
from app.scrapers.atcoder.exceptions import RequestError, UserNotFoundError

UTC = timezone.utc


def make_settings(username: str | None = "tester") -> Settings:
    return Settings(_env_file=None, atcoder_username=username)


def at_submission(
    sub_id: int,
    ts: int,
    *,
    problem_id: str = "abc100_a",
    contest_id: str = "abc100",
    result: str = "AC",
    language: str = "Python (CPython 3.11)",
) -> dict:
    return {
        "id": sub_id,
        "epoch_second": ts,
        "problem_id": problem_id,
        "contest_id": contest_id,
        "user_id": "tester",
        "language": language,
        "point": 100.0,
        "length": 42,
        "result": result,
        "execution_time": 10,
    }


DEFAULT_AC_RANK = {"count": 2, "rank": 41}  # 0-indexed: displayed as #42
DEFAULT_STREAK_RANK = {"count": 3, "rank": 7}
DEFAULT_PROBLEMS = [
    {
        "id": "abc100_a",
        "contest_id": "abc100",
        "problem_index": "A",
        "name": "A. Test",
        "title": "A. Test",
    },
    {
        "id": "abc100_b",
        "contest_id": "abc100",
        "problem_index": "B",
        "name": "B. Test",
        "title": "B. Test",
    },
]
DEFAULT_MODELS = {
    "abc100_a": {"difficulty": 500.0, "is_experimental": False},
    "abc100_b": {"difficulty": 1200.0, "is_experimental": False},
}
DEFAULT_CONTESTS = [
    {
        "id": "abc100",
        "start_epoch_second": 900,
        "duration_second": 1000,
        "title": "ABC 100",
        "rate_change": "All",
    }
]


class FakeAtCoderClient:
    """Replays the AtCoder Problems API endpoints from canned data."""

    def __init__(
        self,
        rows: list[dict] | None = None,
        *,
        ac_rank: dict | None = None,
        streak_rank: dict | None = None,
        problems: list[dict] | None = None,
        models: dict | None = None,
        contests: list[dict] | None = None,
        tagged_problems: list[dict] | None = None,
        fail_ac_rank: bool = False,
        fail_ac_rank_404: bool = False,
        fail_streak_rank: bool = False,
        fail_streak_rank_404: bool = False,
        fail_problems: bool = False,
        fail_problem_models: bool = False,
        fail_contests: bool = False,
        fail_topics: bool = False,
        fail_submissions_call: int | None = None,
        not_found: bool = False,
        user_exists: bool | None = None,
    ) -> None:
        self.all_rows = sorted(rows or [], key=lambda r: (r["epoch_second"], r["id"]))
        self.ac_rank = ac_rank if ac_rank is not None else DEFAULT_AC_RANK
        self.streak_rank = (
            streak_rank if streak_rank is not None else DEFAULT_STREAK_RANK
        )
        self.problems = problems if problems is not None else DEFAULT_PROBLEMS
        self.models = models if models is not None else DEFAULT_MODELS
        self.contests = contests if contests is not None else DEFAULT_CONTESTS
        self.tagged_problems = list(tagged_problems or [])
        self.fail_ac_rank = fail_ac_rank
        self.fail_ac_rank_404 = fail_ac_rank_404
        self.fail_streak_rank = fail_streak_rank
        self.fail_streak_rank_404 = fail_streak_rank_404
        self.fail_problems = fail_problems
        self.fail_problem_models = fail_problem_models
        self.fail_contests = fail_contests
        self.fail_topics = fail_topics
        self.fail_submissions_call = fail_submissions_call
        self.not_found = not_found
        self.user_exists_result = not not_found if user_exists is None else user_exists
        self.profile_checks: list[str] = []
        self.submission_requests: list[int] = []
        self.topic_requests: list[tuple[str, int]] = []
        self.calls: list[str] = []
        self._status_call = 0

    async def execute(self, path: str, params: dict | None = None):
        self.calls.append(path)
        if path == queries.USER_AC_RANK:
            if self.not_found:
                raise UserNotFoundError("AtCoder user was not found.")
            if self.fail_ac_rank_404:
                raise RequestError("not found", status_code=404)
            if self.fail_ac_rank:
                raise RequestError("boom")
            return self.ac_rank
        if path == queries.USER_STREAK_RANK:
            if self.not_found:
                raise UserNotFoundError("AtCoder user was not found.")
            if self.fail_streak_rank_404:
                raise RequestError("not found", status_code=404)
            if self.fail_streak_rank:
                raise RequestError("boom")
            return self.streak_rank
        if path == queries.USER_SUBMISSIONS:
            from_second = int(params["from_second"])
            self.submission_requests.append(from_second)
            self._status_call += 1
            if (
                self.fail_submissions_call is not None
                and self._status_call >= self.fail_submissions_call
            ):
                raise RequestError("boom")
            rows = [r for r in self.all_rows if r["epoch_second"] >= from_second]
            return rows[:500]
        if path == queries.RESOURCE_PROBLEMS:
            if self.fail_problems:
                raise RequestError("boom")
            return self.problems
        if path == queries.RESOURCE_PROBLEM_MODELS:
            if self.fail_problem_models:
                raise RequestError("boom")
            return self.models
        if path == queries.RESOURCE_CONTESTS:
            if self.fail_contests:
                raise RequestError("boom")
            return self.contests
        raise AssertionError(f"unexpected path {path}")

    async def user_exists(self, handle: str) -> bool:
        self.profile_checks.append(handle)
        return self.user_exists_result

    async def fetch_topics_search(
        self, search: str, *, limit: int = queries.TOPICS_SEARCH_LIMIT
    ) -> list[dict]:
        self.topic_requests.append((search, limit))
        if self.fail_topics:
            raise RequestError("topics boom")
        needle = search.lower()
        matches = [
            item
            for item in self.tagged_problems
            if needle in (item.get("Problem_Link") or "").split("/")[-1].lower()
        ]
        return matches[:limit]

    async def close(self) -> None:
        pass


class FakeStore:
    def __init__(self, previous: PlatformData | None = None) -> None:
        self.previous = previous
        self.loaded: list[str] = []

    async def load(self, platform: str) -> PlatformData | None:
        self.loaded.append(platform)
        return self.previous

    async def close(self) -> None:
        pass


def stored_submission(
    sub_id: int,
    ts: int,
    *,
    problem_id: str = "abc100_a",
    status: str = "Accepted",
) -> Submission:
    return Submission(
        submission_id=str(sub_id),
        problem_id=problem_id,
        problem_title="A. Test",
        submitted_at=datetime.fromtimestamp(ts, tz=UTC),
        status=status,
        language="Python (CPython 3.11)",
    )


def stored_problem(
    ts_first: int,
    ts_last: int,
    *,
    pid: str = "abc100_a",
    title: str = "A. Test",
    difficulty: Difficulty = Difficulty.EASY,
    topics: list[str] | None = None,
) -> SolvedProblem:
    return SolvedProblem(
        problem_id=pid,
        title=title,
        difficulty=difficulty,
        first_submitted_at=datetime.fromtimestamp(ts_first, tz=UTC),
        last_submitted_at=datetime.fromtimestamp(ts_last, tz=UTC),
        topics=list(topics or []),
    )


def stored_platform_data(
    *,
    username: str = "tester",
    rows: list[Submission] | None = None,
    solved: list[SolvedProblem] | None = None,
    status: CollectionStatus = CollectionStatus.COMPLETE,
    failed: list[str] | None = None,
    fetched_at: datetime | None = None,
    activity: ActivityCalendar | None = None,
    statistics: PlatformStatistics | None = None,
) -> PlatformData:
    return PlatformData(
        platform="atcoder",
        username=username,
        profile_url=f"https://atcoder.jp/users/{username}",
        fetched_at=fetched_at or datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        statistics=statistics or PlatformStatistics(),
        solved_problems=solved or [],
        recent_submissions=rows or [],
        activity=activity,
        metadata=FetchMetadata(
            auth_status=AuthStatus.NOT_REQUIRED,
            solved_problems_status=status,
            failed_sections=failed or [],
        ),
    )
