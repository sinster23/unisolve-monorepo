"""CSES incremental-crawl tests: task planning, merge semantics, submission dedupe.

Pure functions only, no network, no storage.
Run from apps/backend:   pytest tests/cses/test_cses_incremental.py
"""

from datetime import datetime, timezone

from app.models.common import (
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.cses.normalizer import (
    merge_platform_data,
    merge_solved_problems,
    merge_submissions,
)
from app.scrapers.cses.scraper import CSESScraper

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
        platform="cses",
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
    )


def submission(pid: str, when: datetime, *, sid: str = "sub1") -> Submission:
    return Submission(
        submission_id=sid,
        problem_id=pid,
        problem_title=pid,
        submitted_at=when,
        status="Accepted",
        language="C++",
    )


def tasks(*ids: str) -> list[dict]:
    return [{"id": i, "name": i} for i in ids]


def test_first_run_walks_every_solved_task_and_never_merges():
    plan = CSESScraper._plan(None, tasks("1068", "1083"), "u")
    assert plan.full and not plan.merge_previous and plan.previous is None
    assert plan.stop_at_by_task == {}


def test_different_username_forces_a_full_crawl_without_merge():
    previous = platform_data(username="someone-else")
    plan = CSESScraper._plan(previous, tasks("1068", "1083"), "u")
    assert plan.full and not plan.merge_previous
    assert plan.stop_at_by_task == {}
    assert plan.warning is not None


def test_failed_previous_snapshot_forces_a_full_healing_crawl():
    previous = platform_data(
        solved=[solved_problem("1068", datetime(2026, 11, 1, tzinfo=UTC))],
        status=CollectionStatus.PARTIAL,
        failed=["submissions:1068"],
    )
    plan = CSESScraper._plan(previous, tasks("1068", "1083"), "u")
    assert plan.full and plan.merge_previous and plan.previous is previous
    assert plan.stop_at_by_task == {}
    assert plan.warning is not None


def test_unavailable_previous_snapshot_forces_a_full_healing_crawl():
    previous = platform_data(status=CollectionStatus.UNAVAILABLE)
    plan = CSESScraper._plan(previous, tasks("1068"), "u")
    assert plan.full and plan.merge_previous


def test_incremental_resumes_only_known_tasks_with_stored_submissions():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    previous = platform_data(
        solved=[solved_problem("1068", first)],
        submissions=[submission("1068", first, sid="cses-1068-100")],
    )
    # 1083 is in the snapshot's solved list but has no stored submissions -> full walk.
    plan = CSESScraper._plan(previous, tasks("1068", "1083", "1090"), "u")
    assert not plan.full and plan.merge_previous
    assert plan.stop_at_by_task == {"1068": {"cses-1068-100"}}
    assert plan.warning is not None


def test_incremental_known_task_without_stored_submissions_is_walked_in_full():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    previous = platform_data(solved=[solved_problem("1068", first)], submissions=[])
    plan = CSESScraper._plan(previous, tasks("1068"), "u")
    assert not plan.full and plan.merge_previous
    assert plan.stop_at_by_task == {}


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


def test_merge_solved_problems_never_moves_last_submitted_at_backwards():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    last = datetime(2026, 12, 10, tzinfo=UTC)
    previous = [solved_problem("p1", first, last)]
    fresh = [solved_problem("p1", first, datetime(2026, 12, 5, tzinfo=UTC))]
    merged, warnings = merge_solved_problems(previous, fresh)
    assert not warnings
    assert merged[0].last_submitted_at == last


def test_merge_solved_problems_keeps_previous_only_problems():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    previous = [solved_problem("old", first)]
    fresh = [solved_problem("new", datetime(2026, 12, 3, tzinfo=UTC))]
    merged, _ = merge_solved_problems(previous, fresh)
    assert {p.problem_id for p in merged} == {"old", "new"}


def test_merge_platform_data_keeps_previous_and_adds_new():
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
    )
    merged = merge_platform_data(previous, fresh, since="2026-12-02")
    assert {p.problem_id for p in merged.solved_problems} == {"old", "new"}
    assert {s.submission_id for s in merged.recent_submissions} == {"s1", "s2"}
    assert merged.statistics.total_solved == 2
    assert merged.fetched_at == fresh.fetched_at
    assert any("1 new submissions since 2026-12-02" in w for w in merged.metadata.warnings)
