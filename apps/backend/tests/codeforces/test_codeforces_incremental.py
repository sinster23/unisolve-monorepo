"""Codeforces incremental-crawl tests: planning, marker walk, merge semantics.

Run from apps/backend:   pytest tests/codeforces/test_codeforces_incremental.py
"""

from datetime import datetime, timezone

from app.config import Settings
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
from app.scrapers.codeforces import queries
from app.scrapers.codeforces.exceptions import RequestError
from app.scrapers.codeforces.normalizer import (
    activity_from_submissions,
    merge_platform_data,
    merge_solved_problems,
    merge_submissions,
)
from app.scrapers.codeforces.scraper import CodeforcesScraper

UTC = timezone.utc


# ---- fixtures ------------------------------------------------------------------
def settings_for_cf() -> Settings:
    return Settings(_env_file=None, codeforces_username="tester")


def cf_submission(
    sub_id: int,
    ts: int,
    *,
    contest: int = 1000,
    index: str = "A",
    name: str = "Problem A",
    verdict: str = "OK",
    lang: str = "C++",
    tags: list[str] | None = None,
) -> dict:
    return {
        "id": sub_id,
        "contestId": contest,
        "creationTimeSeconds": ts,
        "problem": {
            "contestId": contest,
            "index": index,
            "name": name,
            "rating": 1000,
            "tags": tags if tags is not None else ["math"],
        },
        "programmingLanguage": lang,
        "verdict": verdict,
    }


class FakeCFClient:
    """Replays user.info / user.rating / user.status from canned data."""

    def __init__(
        self,
        all_rows: list[dict],
        *,
        fail_user_info: bool = False,
        fail_rating: bool = False,
        fail_status_from: int | None = None,
    ) -> None:
        self.all_rows = all_rows  # newest first
        self.fail_user_info = fail_user_info
        self.fail_rating = fail_rating
        self.fail_status_from = fail_status_from  # first `from` value that fails
        self.status_requests: list[int] = []

    async def execute(self, method: str, params: dict | None = None):
        if method == queries.USER_INFO:
            if self.fail_user_info:
                raise RequestError("boom")
            return [
                {"handle": "tester", "rating": 1500, "maxRating": 1600, "rank": "specialist"}
            ]
        if method == queries.USER_RATING:
            if self.fail_rating:
                raise RequestError("boom")
            return []
        if method == queries.USER_STATUS:
            start = int(params["from"])
            count = int(params["count"])
            self.status_requests.append(start)
            if self.fail_status_from is not None and start >= self.fail_status_from:
                raise RequestError("boom")
            return self.all_rows[start - 1 : start - 1 + count]
        raise AssertionError(f"unexpected method {method}")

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


def stored_submission(sub_id: int, ts: int, *, problem_id: str = "1000A") -> Submission:
    return Submission(
        submission_id=str(sub_id),
        problem_id=problem_id,
        problem_title="Problem A",
        submitted_at=datetime.fromtimestamp(ts, tz=UTC),
        status="Accepted",
        language="C++",
    )


def stored_problem(ts_first: int, ts_last: int, *, pid: str = "1000A") -> SolvedProblem:
    return SolvedProblem(
        problem_id=pid,
        title="Problem A",
        difficulty=Difficulty.EASY,
        first_submitted_at=datetime.fromtimestamp(ts_first, tz=UTC),
        last_submitted_at=datetime.fromtimestamp(ts_last, tz=UTC),
        topics=["math"],
    )


def marker_for(ts: int, problem_id: str = "1000A") -> tuple[str, datetime]:
    """The (problem_id, submitted_at) watermark matching cf_submission's defaults."""
    return (problem_id, datetime.fromtimestamp(ts, tz=UTC))


def stored_platform_data(
    *,
    username: str = "tester",
    rows: list[Submission] | None = None,
    solved: list[SolvedProblem] | None = None,
    status: CollectionStatus = CollectionStatus.COMPLETE,
    failed: list[str] | None = None,
    fetched_at: datetime | None = None,
    activity: ActivityCalendar | None = None,
) -> PlatformData:
    return PlatformData(
        platform="codeforces",
        username=username,
        fetched_at=fetched_at or datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        statistics=PlatformStatistics(),
        solved_problems=solved or [],
        recent_submissions=rows or [],
        activity=activity,
        metadata=FetchMetadata(
            auth_status=AuthStatus.NOT_REQUIRED,
            solved_problems_status=status,
            failed_sections=failed or [],
        ),
    )


def scraper_for(
    client: FakeCFClient, store: FakeStore | None = None, **kwargs
) -> CodeforcesScraper:
    return CodeforcesScraper(
        client=client, settings=settings_for_cf(), store=store or FakeStore(), **kwargs
    )


# ---- planning --------------------------------------------------------------------
def test_plan_first_run_walks_the_full_history():
    plan = CodeforcesScraper._plan(None, "tester")
    assert plan.full and not plan.merge_previous and plan.previous is None


def test_plan_changed_account_walks_full_and_ignores_stored():
    previous = stored_platform_data(username="someone-else")
    plan = CodeforcesScraper._plan(previous, "tester")
    assert plan.full and not plan.merge_previous
    assert plan.warning is not None


def test_plan_failed_previous_snapshot_heals_with_a_full_walk():
    previous = stored_platform_data(failed=["submissions"])
    plan = CodeforcesScraper._plan(previous, "tester")
    assert plan.full and plan.merge_previous


def test_plan_empty_history_heals_with_a_full_walk():
    # No stored submissions == no marker to resume from, so walk in full and merge.
    previous = stored_platform_data(rows=[])
    plan = CodeforcesScraper._plan(previous, "tester")
    assert plan.full and plan.merge_previous
    assert "heal" in plan.warning


def test_plan_healthy_snapshot_walks_incrementally():
    rows = [stored_submission(2000 - i, 1_000_000 - i) for i in range(100)]
    previous = stored_platform_data(rows=rows)
    plan = CodeforcesScraper._plan(previous, "tester")
    assert not plan.full and plan.merge_previous
    assert "marker" not in (plan.warning or "")  # incremental, not heal


def test_plan_partial_snapshot_without_failed_sections_heals():
    # ALLOW_PARTIAL_SNAPSHOTS: a capped full walk can store PARTIAL with no failed
    # section. Its history is truncated, so resuming from its marker must not happen.
    rows = [stored_submission(2000 - i, 1_000_000 - i) for i in range(100)]
    previous = stored_platform_data(rows=rows, status=CollectionStatus.PARTIAL)
    plan = CodeforcesScraper._plan(previous, "tester")
    assert plan.full and plan.merge_previous
    assert "heal" in plan.warning


def test_marker_is_the_newest_stored_submission():
    rows = [
        stored_submission(2000, 1_000_000),
        stored_submission(1999, 999_999),
        stored_submission(1998, 999_998),
    ]
    previous = stored_platform_data(rows=rows)
    assert CodeforcesScraper._marker(previous) == marker_for(1_000_000)


def test_marker_is_none_for_an_empty_history():
    assert CodeforcesScraper._marker(stored_platform_data(rows=[])) is None


# ---- marker walk ------------------------------------------------------------------
async def test_walk_stops_at_the_marker():
    # 6 newer rows, then the stored marker row (1996), then older rows nobody asked for.
    rows = [
        cf_submission(2005, 1_000_005),
        cf_submission(2004, 1_000_004),
        cf_submission(2000, 1_000_000),
        cf_submission(1999, 999_999),
        cf_submission(1998, 999_998),
        cf_submission(1997, 999_997),
        cf_submission(1996, 999_996),
        cf_submission(1990, 999_990),
        cf_submission(1980, 999_980),
    ]
    client = FakeCFClient(rows)
    scraper = scraper_for(client, page_size=3)

    fetched = await scraper.fetch_submissions("tester", marker_for(999_996))
    await scraper.close()

    assert client.status_requests == [1, 4, 7]  # three pages, then the marker stops it
    assert [s.id for s in fetched.submissions] == [
        2005, 2004, 2000, 1999, 1998, 1997, 1996,
    ]
    assert fetched.complete
    assert fetched.warnings == []


async def test_walk_tolerates_a_deleted_marker_row():
    # The marker (problem 1000A @ ts 999_996) is absent, but the walk still stops once
    # it goes strictly older than that second, so no old pages are fetched.
    rows = [
        cf_submission(2005, 1_000_005),
        cf_submission(2004, 1_000_004),
        cf_submission(2000, 1_000_000),
        cf_submission(1999, 999_999),
        cf_submission(1998, 999_998),
        cf_submission(1990, 999_990),
        cf_submission(1980, 999_980),
    ]
    client = FakeCFClient(rows)
    scraper = scraper_for(client, page_size=3)

    fetched = await scraper.fetch_submissions("tester", marker_for(999_996))
    await scraper.close()

    assert client.status_requests == [1, 4]  # page 2 dips below the marker second
    assert [s.id for s in fetched.submissions] == [2005, 2004, 2000, 1999, 1998]
    assert fetched.complete


async def test_walk_drains_a_same_second_across_a_page_boundary():
    # The marker row (2001) ends page 1, but another submission in the same second
    # (2000) starts page 2. Stopping at the exact marker row would miss it; the walk
    # keeps draining the whole second and stops on the first strictly older row.
    mar = 1_000_000
    rows = [
        cf_submission(2002, mar),
        cf_submission(2001, mar),
        cf_submission(2000, mar),
        cf_submission(1999, mar - 1),
    ]
    client = FakeCFClient(rows)
    scraper = scraper_for(client, page_size=2)

    fetched = await scraper.fetch_submissions("tester", marker_for(mar))
    await scraper.close()

    assert client.status_requests == [1, 3]  # page 2 drains the shared second
    assert [s.id for s in fetched.submissions] == [2002, 2001, 2000]
    assert fetched.complete


async def test_walk_without_a_marker_runs_to_the_end_of_the_history():
    rows = [cf_submission(2000 - i, 1_000_000 - i) for i in range(5)]
    client = FakeCFClient(rows)
    scraper = scraper_for(client, page_size=3)

    fetched = await scraper.fetch_submissions("tester")
    await scraper.close()

    # start advances by the rows actually returned: 3, then 2, then the empty page.
    assert client.status_requests == [1, 4, 6]
    assert len(fetched.submissions) == 5 and fetched.complete


async def test_walk_is_unbounded_by_default_past_the_old_page_cap():
    # 105 rows at page_size=1 is 105 pages -- more than the old 100-page default.
    # With no budget the walk keeps paging until the empty page.
    rows = [cf_submission(2000 - i, 1_000_000 - i) for i in range(105)]
    client = FakeCFClient(rows)
    scraper = scraper_for(client, page_size=1)

    fetched = await scraper.fetch_submissions("tester")
    await scraper.close()

    assert len(client.status_requests) == 106  # 105 rows + 1 empty page
    assert len(fetched.submissions) == 105 and fetched.complete


async def test_explicit_max_pages_still_caps_the_walk():
    rows = [cf_submission(2000 - i, 1_000_000 - i) for i in range(10)]
    client = FakeCFClient(rows)
    scraper = scraper_for(client, page_size=1, max_pages=3)

    fetched = await scraper.fetch_submissions("tester")
    await scraper.close()

    assert client.status_requests == [1, 2, 3]
    assert len(fetched.submissions) == 3 and not fetched.complete
    assert any("page budget" in w for w in fetched.warnings)


async def test_later_page_failure_is_partial_on_a_full_run():
    rows = [cf_submission(2000 - i, 1_000_000 - i) for i in range(5)]
    client = FakeCFClient(rows, fail_status_from=4)
    scraper = scraper_for(client, page_size=3)

    fetched = await scraper.fetch_submissions("tester")
    await scraper.close()

    assert len(fetched.submissions) == 3
    assert not fetched.complete
    assert any("INCOMPLETE" in w for w in fetched.warnings)


async def test_later_page_failure_raises_on_an_incremental_run():
    # 5 new rows sit above the marker, so the walk must fetch page 2 to reach it --
    # and page 2 is where the failure happens.
    rows = [
        cf_submission(2005, 1_000_005),
        cf_submission(2004, 1_000_004),
        cf_submission(2003, 1_000_003),
        cf_submission(2002, 1_000_002),
        cf_submission(2001, 1_000_001),
        cf_submission(2000, 1_000_000),
        cf_submission(1999, 999_999),
    ]
    client = FakeCFClient(rows, fail_status_from=4)
    scraper = scraper_for(client, page_size=3)

    try:
        await scraper.fetch_submissions("tester", marker_for(1_000_000), fail_fast=True)
    except RequestError as exc:
        assert "stored Codeforces data was not modified" in str(exc)
    else:
        raise AssertionError("fail_fast walk did not raise")
    finally:
        await scraper.close()


async def test_first_page_failure_raises_even_on_a_full_run():
    client = FakeCFClient([], fail_status_from=1)
    scraper = scraper_for(client, page_size=3)
    try:
        await scraper.fetch_submissions("tester")
    except RequestError:
        pass
    else:
        raise AssertionError("first page failure did not raise")
    finally:
        await scraper.close()


# ---- merge -----------------------------------------------------------------------
def test_merge_submissions_unions_by_id_newest_first():
    previous = [
        stored_submission(2000, 1_000_000),
        stored_submission(1999, 999_999),
    ]
    fresh = [
        stored_submission(2005, 1_000_005),
        stored_submission(2004, 1_000_004),
        stored_submission(2000, 1_000_000),  # already-stored row, duplicate
    ]
    merged, added = merge_submissions(previous, fresh)
    assert added == 2
    assert [s.submission_id for s in merged] == ["2005", "2004", "2000", "1999"]


def test_merge_solved_problems_keeps_oldest_first_and_newest_last():
    previous = [
        SolvedProblem(
            problem_id="1000A",
            title="Problem A",
            difficulty=Difficulty.EASY,
            first_submitted_at=datetime(2026, 1, 1, tzinfo=UTC),
            last_submitted_at=datetime(2026, 6, 1, tzinfo=UTC),
            topics=["math"],
        ),
        SolvedProblem(
            problem_id="1000B",
            title="Problem B",
            difficulty=Difficulty.MEDIUM,
            first_submitted_at=datetime(2026, 2, 1, tzinfo=UTC),
            last_submitted_at=datetime(2026, 2, 1, tzinfo=UTC),
            topics=["dp"],
        ),
    ]
    # Fresh row proves an earlier accept (heal) and a later one (move forward).
    fresh = [
        SolvedProblem(
            problem_id="1000A",
            title="Problem A",
            difficulty=Difficulty.EASY,
            first_submitted_at=datetime(2025, 12, 1, tzinfo=UTC),
            last_submitted_at=datetime(2026, 12, 5, tzinfo=UTC),
            topics=["math"],
        )
    ]
    merged, warnings = merge_solved_problems(previous, fresh)
    by_pid = {p.problem_id: p for p in merged}
    assert by_pid["1000A"].first_submitted_at == datetime(2025, 12, 1, tzinfo=UTC)
    assert by_pid["1000A"].last_submitted_at == datetime(2026, 12, 5, tzinfo=UTC)
    assert any("healed" in w for w in warnings)
    assert len(merged) == 2  # 1000B untouched
    # A problem new to the snapshot is added as-is.
    added, _ = merge_solved_problems(
        previous,
        [
            SolvedProblem(
                problem_id="1000C",
                title="Problem C",
                difficulty=Difficulty.HARD,
                first_submitted_at=datetime(2026, 12, 5, tzinfo=UTC),
                last_submitted_at=datetime(2026, 12, 5, tzinfo=UTC),
                topics=["graphs"],
            )
        ],
    )
    assert {p.problem_id for p in added} == {"1000A", "1000B", "1000C"}


def test_merge_solved_problems_keeps_contestless_problems():
    # problem_id is None for contestless problems (e.g. acmsguru). The merge must key
    # them by title instead of silently dropping them.
    contestless = SolvedProblem(
        problem_id=None,
        title="SGU 100",
        difficulty=Difficulty.UNKNOWN,
        first_submitted_at=datetime(2026, 1, 1, tzinfo=UTC),
        last_submitted_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    merged, _ = merge_solved_problems([contestless], [])
    assert len(merged) == 1 and merged[0].problem_id is None

    # A fresh contestless row with the same title joins the stored one (no duplicate).
    newer = contestless.model_copy(
        update={"last_submitted_at": datetime(2026, 12, 5, tzinfo=UTC)}
    )
    merged, _ = merge_solved_problems([contestless], [newer])
    assert len(merged) == 1
    assert merged[0].last_submitted_at == datetime(2026, 12, 5, tzinfo=UTC)


def test_merge_platform_data_counts_contestless_language():
    # A contestless accepted submission (problem_id None) must still contribute to
    # language_stats on an incremental merge, matching the full-run statistics.
    previous = stored_platform_data(rows=[], solved=[])
    fresh = PlatformData(
        platform="codeforces",
        username="tester",
        fetched_at=datetime(2026, 12, 6, 12, tzinfo=UTC),
        recent_submissions=[
            Submission(
                submission_id="1",
                problem_id=None,
                problem_title="SGU 100",
                submitted_at=datetime(2026, 12, 6, 12, tzinfo=UTC),
                status="Accepted",
                language="C++",
            )
        ],
        metadata=FetchMetadata(auth_status=AuthStatus.NOT_REQUIRED),
    )

    merged = merge_platform_data(previous, fresh, since="2026-12-06")

    assert merged.statistics.language_stats == {"C++": 1}


def test_merge_platform_data_recomputes_stats_over_the_merged_set():
    ts_snapshot = 1_000_000
    previous = stored_platform_data(
        rows=[stored_submission(2000, ts_snapshot), stored_submission(1999, ts_snapshot - 1)],
        solved=[
            stored_problem(ts_snapshot - 1, ts_snapshot),
            SolvedProblem(
                problem_id="1000B",
                title="Problem B",
                difficulty=Difficulty.HARD,
                first_submitted_at=datetime.fromtimestamp(999_000, tz=UTC),
                last_submitted_at=datetime.fromtimestamp(999_000, tz=UTC),
                topics=["dp"],
            ),
        ],
    )
    fresh_rows = [cf_submission(2005, ts_snapshot + 5), cf_submission(2000, ts_snapshot)]
    fresh = PlatformData(
        platform="codeforces",
        username="tester",
        fetched_at=datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
        statistics=PlatformStatistics(
            contest=ContestStatistics(rating=1500, max_rating=1600, rank_title="specialist")
        ),
        solved_problems=[
            SolvedProblem(
                problem_id="1000A",
                title="Problem A",
                difficulty=Difficulty.EASY,
                first_submitted_at=datetime.fromtimestamp(ts_snapshot + 5, tz=UTC),
                last_submitted_at=datetime.fromtimestamp(ts_snapshot + 5, tz=UTC),
                topics=["math"],
            )
        ],
        recent_submissions=[
            Submission(
                submission_id=str(row["id"]),
                problem_id="1000A",
                problem_title="Problem A",
                submitted_at=datetime.fromtimestamp(row["creationTimeSeconds"], tz=UTC),
                status="Accepted",
                language="C++",
            )
            for row in fresh_rows
        ],
        metadata=FetchMetadata(auth_status=AuthStatus.NOT_REQUIRED),
    )

    merged = merge_platform_data(previous, fresh, since=previous.fetched_at.date().isoformat())

    assert len(merged.recent_submissions) == 3  # 2 stored + 1 new
    assert [p.problem_id for p in merged.solved_problems] == ["1000A", "1000B"]
    assert merged.statistics.total_solved == 2
    assert merged.statistics.total_submissions == 3
    assert merged.statistics.accepted_submissions == 3
    assert merged.statistics.easy_solved == 1 and merged.statistics.hard_solved == 1
    assert merged.statistics.language_stats == {"C++": 1}  # one distinct problem, 1000A
    assert merged.statistics.topic_stats == {"math": 1, "dp": 1}
    # Contest stats come from the fresh walk (re-fetched each run).
    assert merged.statistics.contest == fresh.statistics.contest
    assert any("incremental fetch: 1 new submissions since" in w for w in merged.metadata.warnings)


def test_activity_from_submissions_counts_by_full_timestamp():
    day = datetime(2026, 12, 6).date()
    subs = [
        stored_submission(2002, int(datetime(2026, 12, 6, 11, 0, tzinfo=UTC).timestamp())),
        stored_submission(2001, int(datetime(2026, 12, 6, 11, 0, tzinfo=UTC).timestamp())),
        stored_submission(2000, int(datetime(2026, 12, 5, 8, 0, tzinfo=UTC).timestamp())),
    ]
    calendar = activity_from_submissions(subs)
    assert calendar.daily_counts == {day: 2, datetime(2026, 12, 5).date(): 1}
    assert calendar.total_active_days == 2


def test_merge_activity_counts_a_day_split_by_the_marker():
    # The snapshot was taken mid-day, then two more submissions landed the same UTC
    # day. Counting from the merged timestamps gives 4, not max(2, 2) = 2.
    day = datetime(2026, 12, 6).date()

    def at(hour: int) -> int:
        return int(datetime(2026, 12, 6, hour, tzinfo=UTC).timestamp())

    previous = stored_platform_data(
        rows=[stored_submission(2000, at(8)), stored_submission(1999, at(9))],
        activity=ActivityCalendar(active_years=[2026], daily_counts={day: 2}),
    )
    fresh = PlatformData(
        platform="codeforces",
        username="tester",
        fetched_at=datetime(2026, 12, 6, 12, tzinfo=UTC),
        recent_submissions=[
            stored_submission(2002, at(11)),
            stored_submission(2001, at(10)),
        ],
        metadata=FetchMetadata(auth_status=AuthStatus.NOT_REQUIRED),
    )

    merged = merge_platform_data(previous, fresh, since="2026-12-06")

    assert merged.activity is not None
    assert merged.activity.daily_counts == {day: 4}
    assert merged.activity.total_active_days == 1


# ---- fetch_all orchestration ------------------------------------------------------
async def test_fetch_all_first_run_stores_the_full_history():
    rows = [cf_submission(2000 - i, 1_000_000 - i) for i in range(7)]
    client = FakeCFClient(rows)
    store = FakeStore()  # no previous snapshot
    scraper = scraper_for(client, store, page_size=3)

    async with scraper:
        data = await scraper.fetch_all()

    assert store.loaded == ["codeforces"]
    # start advances by the rows actually returned: 1 -> 4 -> 7 (1 row) -> 8 (empty).
    assert client.status_requests == [1, 4, 7, 8]
    assert len(data.recent_submissions) == 7  # no limit: the full history
    assert [s.submission_id for s in data.recent_submissions] == [str(r["id"]) for r in rows]
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert len(data.solved_problems) == 1  # one problem, many attempts


async def test_fetch_all_incremental_walks_one_page_and_merges():
    ts_snapshot = 1_000_000
    # 100 stored rows (newest first), ids 2000..1901; 3 new submissions since.
    stored_rows = [cf_submission(2000 - i, ts_snapshot - i) for i in range(100)]
    previous = stored_platform_data(
        rows=[stored_submission(2000 - i, ts_snapshot - i) for i in range(100)],
        solved=[stored_problem(ts_snapshot - 99, ts_snapshot)],
        fetched_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )
    rows = [
        cf_submission(2003, ts_snapshot + 3),
        cf_submission(2002, ts_snapshot + 2),
        cf_submission(2001, ts_snapshot + 1),
    ] + stored_rows
    client = FakeCFClient(rows)
    store = FakeStore(previous)
    scraper = scraper_for(client, store, page_size=100)

    async with scraper:
        data = await scraper.fetch_all()

    # One page reaches the stored marker (2000 @ ts_snapshot); the walk stops there.
    assert client.status_requests == [1]
    assert store.loaded == ["codeforces"]
    assert len(data.recent_submissions) == 103  # 3 new + 100 stored
    assert [s.submission_id for s in data.recent_submissions][:3] == ["2003", "2002", "2001"]
    assert any(
        "incremental fetch: 3 new submissions since 2026-12-01" in w
        for w in data.metadata.warnings
    )
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    # Contest stats are re-fetched even on an incremental run.
    assert data.statistics.contest is not None
    assert data.statistics.contest.rating == 1500


async def test_fetch_all_incremental_page_failure_keeps_stored_snapshot():
    ts_snapshot = 1_000_000
    previous = stored_platform_data(
        rows=[stored_submission(2000 - i, ts_snapshot - i) for i in range(100)],
        solved=[stored_problem(ts_snapshot - 99, ts_snapshot)],
    )
    # 5 new rows above the marker (2000 @ ts_snapshot), so reaching it needs page 2.
    rows = [
        cf_submission(2005, ts_snapshot + 5),
        cf_submission(2004, ts_snapshot + 4),
        cf_submission(2003, ts_snapshot + 3),
        cf_submission(2002, ts_snapshot + 2),
        cf_submission(2001, ts_snapshot + 1),
    ] + [cf_submission(2000 - i, ts_snapshot - i) for i in range(100)]
    client = FakeCFClient(rows, fail_status_from=4)  # page 2 fails
    store = FakeStore(previous)
    scraper = scraper_for(client, store, page_size=3)

    try:
        async with scraper:
            await scraper.fetch_all()
    except RequestError as exc:
        assert "stored Codeforces data was not modified" in str(exc)
    else:
        raise AssertionError("incremental page failure did not raise")


async def test_fetch_all_incremental_rating_failure_raises():
    # A partial contest stat would overwrite stored rating fields in the merge, so an
    # incremental run must fail instead of merging it.
    ts_snapshot = 1_000_000
    previous = stored_platform_data(
        rows=[stored_submission(2000 - i, ts_snapshot - i) for i in range(100)],
        solved=[stored_problem(ts_snapshot - 99, ts_snapshot)],
    )
    rows = [cf_submission(2001, ts_snapshot + 1)] + [
        cf_submission(2000 - i, ts_snapshot - i) for i in range(100)
    ]
    client = FakeCFClient(rows, fail_rating=True)
    store = FakeStore(previous)
    scraper = scraper_for(client, store, page_size=100)

    try:
        async with scraper:
            await scraper.fetch_all()
    except RequestError:
        pass
    else:
        raise AssertionError("incremental rating failure did not raise")


async def test_fetch_all_incremental_profile_failure_raises():
    # A failed profile fetch would advance the stored marker past never-refreshed
    # rating/rank fields, so an incremental run must fail instead of merging it.
    ts_snapshot = 1_000_000
    previous = stored_platform_data(
        rows=[stored_submission(2000 - i, ts_snapshot - i) for i in range(100)],
        solved=[stored_problem(ts_snapshot - 99, ts_snapshot)],
    )
    rows = [cf_submission(2001, ts_snapshot + 1)] + [
        cf_submission(2000 - i, ts_snapshot - i) for i in range(100)
    ]
    client = FakeCFClient(rows, fail_user_info=True)
    store = FakeStore(previous)
    scraper = scraper_for(client, store, page_size=100)

    try:
        async with scraper:
            await scraper.fetch_all()
    except RequestError:
        pass
    else:
        raise AssertionError("incremental profile failure did not raise")


async def test_fetch_all_first_run_profile_failure_is_recorded_not_raised():
    # Without a stored snapshot there is nothing to merge, so a profile blip stays a
    # recorded partial section instead of failing the whole refresh.
    rows = [cf_submission(2001, 1_000_001)]
    client = FakeCFClient(rows, fail_user_info=True)
    scraper = scraper_for(client, FakeStore(None), page_size=100)

    async with scraper:
        data = await scraper.fetch_all()

    assert "profile" in data.metadata.failed_sections
