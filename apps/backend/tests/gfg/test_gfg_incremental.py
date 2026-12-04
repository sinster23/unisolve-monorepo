"""GFG incremental-crawl tests: problem planning, merge semantics, submission dedupe.

Pure functions only, no network, no storage.
Run from apps/backend:   pytest tests/gfg/test_gfg_incremental.py
"""

from datetime import datetime, timedelta, timezone

from app.models.common import (
    CollectionStatus,
    Difficulty,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.gfg.models import ListingEntry
from app.scrapers.gfg.normalizer import (
    merge_platform_data,
    merge_solved_problems,
    merge_submissions,
)
from app.scrapers.gfg.scraper import GFGScraper

UTC = timezone.utc


def platform_data(
    username: str = "u",
    *,
    fetched_at: datetime | None = None,
    solved: list[SolvedProblem] | None = None,
    submissions: list[Submission] | None = None,
    status: CollectionStatus = CollectionStatus.COMPLETE,
    failed: list[str] | None = None,
) -> PlatformData:
    return PlatformData(
        platform="geeksforgeeks",
        username=username,
        fetched_at=fetched_at or datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        statistics=PlatformStatistics(),
        solved_problems=solved or [],
        recent_submissions=submissions or [],
        metadata=FetchMetadata(
            auth_status="authenticated",
            solved_problems_status=status,
            failed_sections=failed or [],
        ),
    )


def solved_problem(pid: str, first: datetime, last: datetime | None = None) -> SolvedProblem:
    return SolvedProblem(
        problem_id=pid,
        title=pid,
        first_submitted_at=first,
        last_submitted_at=last or first,
        difficulty=Difficulty.MEDIUM,
        topics=[],
    )


def submission(pid: str, when: datetime, *, sid: str = "sub1") -> Submission:
    return Submission(
        submission_id=sid,
        problem_id=pid,
        problem_title=pid,
        submitted_at=when,
        status="Correct",
        language="Java",
    )


def test_first_run_opens_every_solved_problem_and_never_merges():
    listing = {
        "p1": ListingEntry(user_subtime="2026-12-01 10:00:00"),
        "p2": ListingEntry(user_subtime="2026-12-03 10:00:00"),
    }
    plan = GFGScraper._plan(None, listing, "u", UTC)
    assert plan.full and not plan.merge_previous and plan.previous is None
    assert set(plan.target_slugs) == {"p1", "p2"}


def test_listing_entry_treats_non_string_subtime_as_missing():
    assert ListingEntry(user_subtime=1733140800).user_subtime is None
    assert ListingEntry(user_subtime="not-a-date").user_subtime == "not-a-date"


def test_incremental_window_uses_the_gfg_timezone_date():
    ist = timezone(timedelta(hours=5, minutes=30))
    # 2026-12-02 20:00 UTC is already 2026-12-03 in IST.
    previous = platform_data(
        fetched_at=datetime(2026, 12, 2, 20, 0, tzinfo=UTC),
        solved=[
            solved_problem("before", datetime(2026, 11, 1, tzinfo=UTC)),
            solved_problem("on-window", datetime(2026, 12, 3, tzinfo=UTC)),
        ],
    )
    listing = {
        "before": ListingEntry(user_subtime="2026-12-02 23:00:00"),  # 12-02 IST -> skipped
        "on-window": ListingEntry(user_subtime="2026-12-03 00:30:00"),  # 12-03 IST -> opened
    }
    plan = GFGScraper._plan(previous, listing, "u", ist)
    assert plan.target_slugs == ["on-window"]


def test_incremental_opens_only_problems_solved_on_or_after_snapshot_date_or_new():
    previous = platform_data(
        fetched_at=datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        solved=[solved_problem("p1", datetime(2026, 11, 1, tzinfo=UTC))],
    )
    listing = {
        "p1": ListingEntry(user_subtime="2026-12-01 10:00:00"),  # before snapshot -> skipped unless new
        "p2": ListingEntry(user_subtime="2026-12-02 14:00:00"),  # on snapshot day -> opened
        "p3": ListingEntry(user_subtime="2026-12-03 09:00:00"),  # after snapshot -> opened
        "p4": ListingEntry(user_subtime=None),                   # missing subtime -> opened to be safe
        "new-prob": ListingEntry(user_subtime="2026-06-01 10:00:00"),  # not in previous -> opened
    }
    plan = GFGScraper._plan(previous, listing, "u", UTC)
    assert not plan.full and plan.merge_previous
    assert set(plan.target_slugs) == {"p2", "p3", "p4", "new-prob"}


def test_merge_submissions_dedupes_by_id_and_keeps_newest_first():
    t1 = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    old = [submission("p1", t1, sid="s1")]
    new = [
        submission("p1", t1, sid="s1"),  # duplicate
        submission("p2", t2, sid="s2"),  # new
    ]
    merged, added = merge_submissions(old, new)
    assert added == 1 and len(merged) == 2
    assert [s.submission_id for s in merged] == ["s2", "s1"]


def test_merge_solved_problems_preserves_first_and_advances_last():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    last = datetime(2026, 11, 2, tzinfo=UTC)
    prev = [solved_problem("p1", first, last)]
    new_last = datetime(2026, 12, 3, tzinfo=UTC)
    fresh = [solved_problem("p1", new_last, new_last)]
    merged, warnings = merge_solved_problems(prev, fresh)
    assert len(merged) == 1 and not warnings
    assert merged[0].first_submitted_at == first
    assert merged[0].last_submitted_at == new_last


def test_merge_platform_data_recomputes_totals():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    previous = platform_data(
        fetched_at=datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        solved=[solved_problem("old", first)],
        submissions=[submission("old", first, sid="s1")],
    )
    window_day = datetime(2026, 12, 4, tzinfo=UTC)
    fresh = platform_data(
        fetched_at=datetime(2026, 12, 4, 12, 0, tzinfo=UTC),
        solved=[solved_problem("new", window_day)],
        submissions=[submission("new", window_day, sid="s2")],
        status=CollectionStatus.COMPLETE,
    )
    merged = merge_platform_data(previous, fresh, since="2026-12-02", tz=UTC)
    assert {p.problem_id for p in merged.solved_problems} == {"old", "new"}
    assert len(merged.recent_submissions) == 2
    assert merged.statistics.total_submissions == 2
    assert merged.statistics.total_solved == 2
    assert merged.fetched_at == fresh.fetched_at
    assert any("1 new submissions since 2026-12-02" in w for w in merged.metadata.warnings)


def test_different_username_forces_a_full_crawl_without_merge():
    previous = platform_data(username="someone-else")
    listing = {
        "p1": ListingEntry(user_subtime="2026-12-01 10:00:00"),
        "p2": ListingEntry(user_subtime="2026-12-03 10:00:00"),
    }
    plan = GFGScraper._plan(previous, listing, "u", UTC)
    assert plan.full and not plan.merge_previous
    assert set(plan.target_slugs) == {"p1", "p2"}
    assert plan.warning is not None


def test_failed_previous_snapshot_forces_a_full_healing_crawl():
    previous = platform_data(
        solved=[solved_problem("p1", datetime(2026, 11, 1, tzinfo=UTC))],
        status=CollectionStatus.PARTIAL,
        failed=["submissions:p1"],
    )
    listing = {
        "p1": ListingEntry(user_subtime="2026-11-01 10:00:00"),
        "p2": ListingEntry(user_subtime="2026-12-03 10:00:00"),
    }
    plan = GFGScraper._plan(previous, listing, "u", UTC)
    assert plan.full and plan.merge_previous and plan.previous is previous
    assert set(plan.target_slugs) == {"p1", "p2"}
    assert plan.warning is not None


def test_unavailable_previous_snapshot_forces_a_full_healing_crawl():
    previous = platform_data(status=CollectionStatus.UNAVAILABLE)
    listing = {"p1": ListingEntry(user_subtime="2026-11-01 10:00:00")}
    plan = GFGScraper._plan(previous, listing, "u", UTC)
    assert plan.full and plan.merge_previous
    assert plan.target_slugs == ["p1"]


def test_merge_solved_problems_never_moves_last_submitted_at_backwards():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    last = datetime(2026, 12, 10, tzinfo=UTC)
    previous = [solved_problem("p1", first, last)]
    fresh = [solved_problem("p1", first, datetime(2026, 12, 5, tzinfo=UTC))]
    merged, warnings = merge_solved_problems(previous, fresh)
    assert not warnings
    assert merged[0].last_submitted_at == last


def test_merge_solved_problems_heals_a_first_submission_that_is_too_late():
    late_first = datetime(2026, 12, 1, tzinfo=UTC)
    earlier = datetime(2026, 11, 15, tzinfo=UTC)
    previous = [solved_problem("p1", late_first)]
    fresh = [solved_problem("p1", earlier, earlier)]
    merged, warnings = merge_solved_problems(previous, fresh)
    assert merged[0].first_submitted_at == earlier
    assert any("first_submitted_at healed" in w for w in warnings)
