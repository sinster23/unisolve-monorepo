"""CodeChef incremental-crawl tests: planning, merge semantics, statistics.

Pure functions only, no network, no storage.
Run from apps/backend:   pytest tests/codechef/test_codechef_incremental.py
"""

from datetime import date, datetime, timezone

from app.models.common import (
    ActivityCalendar,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.codechef.models import CCSubmission
from app.scrapers.codechef.normalizer import (
    is_accepted,
    merge_platform_data,
    merge_solved_problems,
    merge_submissions,
    normalize_solved_problems,
    normalize_statistics,
    normalize_status,
)
from app.scrapers.codechef.scraper import CodeChefScraper

UTC = timezone.utc


def solved_problem(pid: str, first: datetime | None = None, last: datetime | None = None):
    return SolvedProblem(problem_id=pid, title=pid, first_submitted_at=first, last_submitted_at=last)


def submission(
    pid: str,
    when: datetime,
    *,
    sid: str = "s1",
    status: str = "Accepted",
    language: str | None = "C++",
) -> Submission:
    return Submission(
        submission_id=sid,
        problem_id=pid,
        problem_title=pid,
        submitted_at=when,
        status=status,
        language=language,
    )


def platform_data(
    username: str = "u",
    *,
    fetched_at: datetime | None = None,
    solved: list[SolvedProblem] | None = None,
    submissions: list[Submission] | None = None,
    status: CollectionStatus = CollectionStatus.COMPLETE,
    failed: list[str] | None = None,
    total_solved: int | None = None,
    activity: ActivityCalendar | None = None,
) -> PlatformData:
    return PlatformData(
        platform="codechef",
        username=username,
        fetched_at=fetched_at or datetime(2026, 3, 25, 12, 0, tzinfo=UTC),
        statistics=PlatformStatistics(total_solved=total_solved),
        solved_problems=solved or [],
        recent_submissions=submissions or [],
        activity=activity,
        metadata=FetchMetadata(
            auth_status="authenticated",
            solved_problems_status=status,
            failed_sections=failed or [],
        ),
    )


# ---- planning ------------------------------------------------------------------
def test_first_run_fetches_every_page_and_never_merges():
    plan = CodeChefScraper._plan(None, "u")
    assert plan.full and not plan.merge_previous and plan.previous is None
    assert plan.stop_at_submissions == []


def test_different_username_forces_a_full_crawl_without_merge():
    previous = platform_data(username="someone-else")
    plan = CodeChefScraper._plan(previous, "u")
    assert plan.full and not plan.merge_previous
    assert plan.stop_at_submissions == []
    assert plan.warning is not None


def test_failed_previous_snapshot_forces_a_full_healing_crawl():
    previous = platform_data(
        solved=[solved_problem("P", datetime(2026, 3, 1, tzinfo=UTC))],
        submissions=[submission("P", datetime(2026, 3, 1, tzinfo=UTC), sid="1")],
        status=CollectionStatus.PARTIAL,
        failed=["submissions"],
    )
    plan = CodeChefScraper._plan(previous, "u")
    assert plan.full and plan.merge_previous and plan.previous is previous
    assert plan.stop_at_submissions == []
    assert plan.warning is not None


def test_unavailable_previous_snapshot_forces_a_full_healing_crawl():
    previous = platform_data(status=CollectionStatus.UNAVAILABLE)
    plan = CodeChefScraper._plan(previous, "u")
    assert plan.full and plan.merge_previous


def test_truncated_history_forces_a_full_healing_crawl():
    # Two solved problems, but the stored submissions only cover one of them: the
    # snapshot was truncated (e.g. taken while recent submissions were capped).
    previous = platform_data(
        solved=[solved_problem("P"), solved_problem("Q")],
        submissions=[submission("P", datetime(2026, 3, 1, tzinfo=UTC), sid="1")],
    )
    plan = CodeChefScraper._plan(previous, "u")
    assert plan.full and plan.merge_previous and plan.stop_at_submissions == []
    assert plan.warning is not None


def test_no_stored_submissions_forces_a_full_heal():
    previous = platform_data(solved=[solved_problem("P")], submissions=[])
    plan = CodeChefScraper._plan(previous, "u")
    assert plan.full and plan.merge_previous and plan.stop_at_submissions == []


def test_resume_when_stored_submissions_cover_every_solved_problem():
    t = datetime(2026, 3, 1, tzinfo=UTC)
    previous = platform_data(
        solved=[solved_problem("P", t), solved_problem("Q", t)],
        submissions=[submission("P", t, sid="1"), submission("Q", t, sid="2")],
    )
    plan = CodeChefScraper._plan(previous, "u")
    assert not plan.full and plan.merge_previous
    assert [s.submission_id for s in plan.stop_at_submissions] == ["1", "2"]
    assert plan.warning is not None


# ---- merge ---------------------------------------------------------------------
def test_merge_submissions_dedupes_by_id_and_keeps_newest_first():
    t1 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 3, 3, 10, 0, tzinfo=UTC)
    old = [submission("p1", t1, sid="s1")]
    new = [submission("p1", t1, sid="s1"), submission("p2", t2, sid="s2")]
    merged, added = merge_submissions(old, new)
    assert added == 1 and len(merged) == 2
    assert [s.submission_id for s in merged] == ["s2", "s1"]


def test_merge_solved_problems_preserves_first_and_advances_last():
    first = datetime(2026, 3, 1, tzinfo=UTC)
    last = datetime(2026, 3, 2, tzinfo=UTC)
    new_last = datetime(2026, 3, 20, tzinfo=UTC)
    merged, warnings = merge_solved_problems(
        [solved_problem("p1", first, last)], [solved_problem("p1", new_last, new_last)]
    )
    assert len(merged) == 1 and not warnings
    assert merged[0].first_submitted_at == first
    assert merged[0].last_submitted_at == new_last


def test_merge_solved_problems_heals_first_submitted_at_earlier():
    first = datetime(2026, 3, 5, tzinfo=UTC)
    earlier = datetime(2026, 3, 1, tzinfo=UTC)
    merged, warnings = merge_solved_problems(
        [solved_problem("p1", first)], [solved_problem("p1", earlier, earlier)]
    )
    assert merged[0].first_submitted_at == earlier
    assert any("healed" in w for w in warnings)


def test_merge_solved_problems_never_moves_last_submitted_at_backwards():
    first = datetime(2026, 3, 1, tzinfo=UTC)
    last = datetime(2026, 3, 20, tzinfo=UTC)
    merged, _ = merge_solved_problems(
        [solved_problem("p1", first, last)],
        [solved_problem("p1", first, datetime(2026, 3, 5, tzinfo=UTC))],
    )
    assert merged[0].last_submitted_at == last


def test_merge_solved_problems_keeps_previous_only_problems():
    first = datetime(2026, 3, 1, tzinfo=UTC)
    merged, _ = merge_solved_problems(
        [solved_problem("old", first)],
        [solved_problem("new", datetime(2026, 3, 3, tzinfo=UTC))],
    )
    assert {p.problem_id for p in merged} == {"old", "new"}


def test_merge_platform_data_keeps_previous_and_adds_new():
    first = datetime(2026, 3, 1, tzinfo=UTC)
    previous = platform_data(
        fetched_at=datetime(2026, 3, 2, 12, 0, tzinfo=UTC),
        solved=[solved_problem("old", first)],
        submissions=[submission("old", first, sid="s1")],
    )
    fresh_day = datetime(2026, 3, 20, tzinfo=UTC)
    fresh = platform_data(
        fetched_at=datetime(2026, 3, 20, 12, 0, tzinfo=UTC),
        solved=[solved_problem("new", fresh_day)],
        submissions=[submission("new", fresh_day, sid="s2")],
        total_solved=2,
    )
    merged = merge_platform_data(previous, fresh, since="2026-03-02")
    assert {p.problem_id for p in merged.solved_problems} == {"old", "new"}
    assert {s.submission_id for s in merged.recent_submissions} == {"s1", "s2"}
    assert merged.statistics.total_solved == 2
    assert merged.statistics.total_submissions == 2
    assert merged.statistics.accepted_submissions == 2
    assert merged.fetched_at == fresh.fetched_at
    assert any("1 new submissions since 2026-03-02" in w for w in merged.metadata.warnings)


def test_merge_platform_data_keeps_activity_when_profile_missing():
    cal = ActivityCalendar(
        active_years=[2026], current_streak=3, total_active_days=5, daily_counts={date(2026, 3, 1): 2}
    )
    previous = platform_data(
        solved=[solved_problem("old")],
        submissions=[submission("old", datetime(2026, 3, 1, tzinfo=UTC), sid="s1")],
        activity=cal,
    )
    fresh = platform_data(
        submissions=[submission("new", datetime(2026, 3, 9, tzinfo=UTC), sid="s2")],
    )
    merged = merge_platform_data(previous, fresh, since="2026-03-01")
    assert merged.activity is not None
    assert merged.activity.total_active_days == 5


# ---- normalization -------------------------------------------------------------
def test_partial_credit_is_not_a_solve():
    assert normalize_status("accepted", 40) == "Partially Accepted"
    assert not is_accepted(CCSubmission(problem_code="P", result="accepted", score=40))
    assert is_accepted(CCSubmission(problem_code="P", result="accepted", score=100))
    assert is_accepted(CCSubmission(problem_code="P", result="accepted", score=None))


def test_normalize_solved_problems_uses_full_history_for_first_and_last():
    t1 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 3, 5, 10, 0, tzinfo=UTC)
    t3 = datetime(2026, 3, 9, 10, 0, tzinfo=UTC)
    subs = [
        submission("P", t3, sid="s3"),
        submission("P", t2, sid="s2", status="Wrong Answer"),  # failure ignored for dates
        submission("P", t1, sid="s1"),
        submission("Q", t1, sid="s4", status="Wrong Answer"),  # never solved
    ]
    by_id = {p.problem_id: p for p in normalize_solved_problems(subs)}
    assert set(by_id) == {"P"}
    assert by_id["P"].first_submitted_at == t1
    assert by_id["P"].last_submitted_at == t3


def test_normalize_statistics_fills_totals_from_full_history():
    t = datetime(2026, 3, 1, tzinfo=UTC)
    subs = [
        submission("P", t, sid="s1", language="Python 3"),
        submission("Q", t, sid="s2", status="Wrong Answer", language="C++"),
    ]
    stats = normalize_statistics(subs, submissions_complete=True)
    assert stats.total_solved == 1
    assert stats.total_submissions == 2
    assert stats.accepted_submissions == 1
    assert stats.language_stats == {"Python 3": 1}


def test_normalize_statistics_without_submissions_has_no_counts():
    stats = normalize_statistics(None, submissions_complete=False)
    assert stats.total_submissions is None
    assert stats.accepted_submissions is None
    assert stats.total_solved is None


def test_normalize_statistics_partial_history_keeps_total_solved_consistent():
    # A partial walk fills only total_solved (== the solved list it derives from);
    # the other counts would masquerade as account totals, so they stay None.
    t = datetime(2026, 3, 1, tzinfo=UTC)
    subs = [submission("P", t, sid="s1")]
    stats = normalize_statistics(subs, submissions_complete=False)
    assert stats.total_solved == 1
    assert stats.total_submissions is None
    assert stats.accepted_submissions is None
