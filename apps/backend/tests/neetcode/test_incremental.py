"""NeetCode incremental-crawl tests: day-window planning, merge semantics, statuses.

Pure functions only, no network, no storage.
Run from apps/backend:   pytest tests/neetcode
"""

from datetime import date, datetime, timedelta, timezone

from app.models.common import (
    CollectionStatus,
    Difficulty,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.neetcode.models import ActivityDayCount, DailyActivity, RawSubmission, StreakData
from app.scrapers.neetcode.normalizer import (
    merge_platform_data,
    merge_solved_problems,
    merge_submissions,
    normalize_activity,
    normalize_problems,
    normalize_statistics,
    submission_id_for,
)
from app.scrapers.neetcode.scraper import NeetCodeScraper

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
        platform="neetcode",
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
        topics=["Array"],
    )


def submission(pid: str, when: datetime, *, index: int = 0, status: str = "Accepted") -> Submission:
    stamp = when.isoformat().replace("+00:00", "Z")
    return Submission(
        submission_id=submission_id_for(pid, index, stamp),
        problem_id=pid,
        problem_title=pid,
        submitted_at=when,
        status=status,
        language="Java",
    )


def streak_with(days: dict[str, int]) -> StreakData:
    return StreakData(
        current_streak=1,
        activity_by_date={d: ActivityDayCount(count=c) for d, c in days.items()},
    )


# ---- day window planning -------------------------------------------------------
def active_days(*days: str) -> list[str]:
    return sorted(days)


def test_first_run_crawls_every_active_day_and_never_merges():
    plan = NeetCodeScraper._plan(
        None, active_days("2026-11-01", "2026-12-03", "2026-12-04"), "u")
    assert plan.full and not plan.merge_previous and plan.previous is None
    assert plan.days == ["2026-11-01", "2026-12-03", "2026-12-04"]


def test_incremental_window_covers_snapshot_date_through_the_latest_active_day():
    previous = platform_data(fetched_at=datetime(2026, 12, 2, 12, 0, tzinfo=UTC))
    plan = NeetCodeScraper._plan(
        previous,
        active_days("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"),
        "u",
    )
    # 2026-12-02 (snapshot day, inclusive), 12-03, 12-04; 12-01 is before the snapshot.
    assert plan.days == ["2026-12-02", "2026-12-03", "2026-12-04"]
    assert not plan.full and plan.merge_previous
    assert "incremental fetch: crawling 3 of 4 active days" in (plan.warning or "")


def test_inactive_days_between_snapshot_and_today_are_skipped():
    previous = platform_data(fetched_at=datetime(2026, 11, 20, tzinfo=UTC))
    plan = NeetCodeScraper._plan(
        previous, active_days("2026-11-20", "2026-12-04"), "u")
    assert plan.days == ["2026-11-20", "2026-12-04"]  # only days that exist in the dropdown


def test_no_activity_since_snapshot_crawls_only_the_snapshot_day():
    previous = platform_data(fetched_at=datetime(2026, 12, 4, 8, 0, tzinfo=UTC))
    plan = NeetCodeScraper._plan(previous, active_days("2026-12-04"), "u")
    assert plan.days == ["2026-12-04"] and not plan.full and plan.merge_previous


def test_different_username_forces_a_full_crawl_without_merge():
    previous = platform_data(username="someone-else")
    plan = NeetCodeScraper._plan(previous, active_days("2026-12-04"), "u")
    assert plan.full and not plan.merge_previous
    assert "someone-else" in (plan.warning or "")


def test_previous_failed_days_force_a_full_healing_crawl():
    previous = platform_data(failed=["daily_activity:2026-10-01"])
    plan = NeetCodeScraper._plan(
        previous, active_days("2026-10-01", "2026-12-04"), "u")
    assert plan.full and plan.merge_previous and "heal" in (plan.warning or "")


def test_unavailable_previous_snapshot_forces_a_full_crawl():
    previous = platform_data(status=CollectionStatus.UNAVAILABLE)
    plan = NeetCodeScraper._plan(previous, active_days("2026-12-04"), "u")
    assert plan.full and plan.merge_previous


def test_previous_problem_catalog_failure_forces_a_full_healing_crawl():
    previous = platform_data(failed=["problem_catalog"])
    plan = NeetCodeScraper._plan(previous, active_days("2026-12-04"), "u")
    assert plan.full and plan.merge_previous and "heal" in (plan.warning or "")


# ---- submission overlap dedupe ---------------------------------------------------
def test_merge_submissions_dedupes_by_stable_id_and_keeps_newest_first():
    t1 = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    old = [submission("p1", t1)]
    new = [
        submission("p1", t1),  # overlap: same problem/day/index/timestamp
        submission("p2", t2),
    ]
    merged, added = merge_submissions(old, new)
    assert added == 1 and len(merged) == 2
    assert [s.problem_id for s in merged] == ["p2", "p1"]  # newest first


def test_submission_ids_are_stable_for_the_same_row():
    stamp = "2026-12-03T18:56:43.342Z"
    a = submission_id_for("count-number-of-islands", 0, stamp)
    b = submission_id_for("count-number-of-islands", 0, stamp)
    assert a == b and a.startswith("neetcode-count-number-of-islands-0-")


# ---- solved-problem merge semantics ---------------------------------------------
def test_first_submitted_at_is_fixed_forever_only_last_moves():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    last = datetime(2026, 11, 2, tzinfo=UTC)
    prev = [solved_problem("p1", first, last)]
    new_first = datetime(2026, 12, 3, tzinfo=UTC)
    fresh = [solved_problem("p1", new_first, new_first)]
    merged, warnings = merge_solved_problems(prev, fresh)
    assert len(merged) == 1 and not warnings
    assert merged[0].first_submitted_at == first  # never moves
    assert merged[0].last_submitted_at == new_first  # moved forward


def test_merge_accepts_new_problems_and_keeps_old_ones():
    old_day = datetime(2026, 11, 1, tzinfo=UTC)
    new_day = datetime(2026, 12, 4, tzinfo=UTC)
    prev = [solved_problem("old", old_day)]
    fresh = [solved_problem("new", new_day)]
    merged, _ = merge_solved_problems(prev, fresh)
    assert {p.problem_id for p in merged} == {"old", "new"}


def test_merge_heals_a_wrong_stored_first_submitted_at():
    wrong = datetime(2026, 12, 2, tzinfo=UTC)
    actual = datetime(2026, 11, 1, tzinfo=UTC)
    prev = [solved_problem("p1", wrong)]
    fresh = [solved_problem("p1", actual)]
    merged, warnings = merge_solved_problems(prev, fresh)
    assert merged[0].first_submitted_at == actual  # min() heals the earlier truth
    assert warnings and "healed" in warnings[0]


# ---- day payload -> models -------------------------------------------------------
def test_normalize_problems_derives_solved_from_accepted_rows_only():
    t = datetime(2026, 12, 3, 18, 56, 43, 342000, tzinfo=UTC)
    day = DailyActivity(
        date="2026-12-03",
        total_submissions=2,
        accepted_count=1,
        submissions=[
            RawSubmission(
                problemId="count-number-of-islands",
                problemName="Count Number of Islands",
                difficulty="Medium",
                language="Java",
                timestamp=t.isoformat().replace("+00:00", "Z"),
                v2SubmissionIndex=0,
                status="Wrong Answer",
            ),
            RawSubmission(
                problemId="count-number-of-islands",
                problemName="Count Number of Islands",
                difficulty="Medium",
                language="Java",
                timestamp=t.isoformat().replace("+00:00", "Z"),
                v2SubmissionIndex=1,
                status="Accepted",
            ),
        ],
    )
    solved, submissions, warnings = normalize_problems({"2026-12-03": day}, {})
    assert len(solved) == 1
    assert solved[0].first_submitted_at == solved[0].last_submitted_at == t
    assert len(submissions) == 2
    assert sum(s.status == "Accepted" for s in submissions) == 1
    assert not warnings


def test_normalize_problems_flags_truncation():
    day = DailyActivity(
        date="2026-12-03",
        total_submissions=5,  # server says 5, returned 0 rows
        submissions=[],
    )
    _, _, warnings = normalize_problems({"2026-12-03": day}, {})
    assert warnings and "reported 5" in warnings[0]


# ---- statistics -------------------------------------------------------------------
def test_statistics_from_lists():
    t = datetime(2026, 12, 3, tzinfo=UTC)
    solved = [
        solved_problem("a", t),
        SolvedProblem(problem_id="b", title="b", difficulty=Difficulty.EASY),
        SolvedProblem(problem_id="c", title="c", difficulty=Difficulty.HARD, topics=["DP"]),
    ]
    subs = [submission("a", t), submission("b", t, status="Wrong Answer")]
    stats = normalize_statistics(solved, subs)
    assert stats.total_solved == 3 and stats.easy_solved == 1
    assert stats.medium_solved == 1 and stats.hard_solved == 1
    assert stats.total_submissions == 2 and stats.accepted_submissions == 1
    assert stats.language_stats == {"Java": 2}
    assert stats.topic_stats == {"Array": 1, "DP": 1}


def test_profile_buckets_override_derived_totals():
    from app.scrapers.neetcode.models import DifficultyBucket, ProfileByHandle

    t = datetime(2026, 12, 3, tzinfo=UTC)
    profile = ProfileByHandle(
        ncAllDifficultyStats={
            "easy": DifficultyBucket(completed=0, total=242),
            "medium": DifficultyBucket(completed=1, total=705),
            "hard": DifficultyBucket(completed=0, total=187),
        }
    )
    stats = normalize_statistics([solved_problem("a", t)], [submission("a", t)], profile=profile)
    assert stats.total_solved == 1 and stats.medium_solved == 1
    assert stats.total_submissions == 1  # still counted from the merged lists


# ---- activity ---------------------------------------------------------------------
def test_normalize_activity_uses_the_server_streak_and_complete_map():
    streak = streak_with({"2026-12-02": 3, "2026-12-04": 1, "2025-01-01": 2})
    activity = normalize_activity(streak)
    assert activity.total_active_days == 3
    assert activity.active_years == [2025, 2026]
    assert activity.current_streak == 1  # server value, not recomputed
    assert activity.daily_counts[date(2026, 12, 2)] == 3


def test_normalize_activity_falls_back_to_computed_streak():
    streak = streak_with({"2026-12-03": 1, "2026-12-04": 2})
    streak.current_streak = None
    activity = normalize_activity(streak, now=datetime(2026, 12, 4, tzinfo=UTC))
    assert activity.current_streak == 2


# ---- end-to-end merge of a PlatformData -------------------------------------------
def test_merge_platform_data_recomputes_totals_and_keeps_history():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    previous = platform_data(
        fetched_at=datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        solved=[solved_problem("old", first)],
        submissions=[submission("old", first)],
    )
    window_day = datetime(2026, 12, 4, tzinfo=UTC)
    fresh = platform_data(
        fetched_at=datetime(2026, 12, 4, 12, 0, tzinfo=UTC),
        solved=[solved_problem("old", first, window_day), solved_problem("new", window_day)],
        submissions=[submission("new", window_day)],
        status=CollectionStatus.PARTIAL,
    )
    merged = merge_platform_data(previous, fresh, since="2026-12-02")
    assert {p.problem_id for p in merged.solved_problems} == {"old", "new"}
    assert len(merged.recent_submissions) == 2  # the old row + the one new window row
    assert merged.statistics.total_submissions == 2
    assert merged.statistics.total_solved == 2
    assert merged.fetched_at == fresh.fetched_at
    assert any("1 new submissions since 2026-12-02" in w for w in merged.metadata.warnings)
    old = next(p for p in merged.solved_problems if p.problem_id == "old")
    assert old.first_submitted_at == first and old.last_submitted_at == window_day


def test_normalize_problems_sorts_newest_first_and_keeps_missing_timestamps():
    day1 = DailyActivity(
        date="2026-12-01",
        total_submissions=1,
        submissions=[
            RawSubmission(
                problemId="alpha-problem",
                problemName=None,
                difficulty="Easy",
                language="python",
                timestamp="2026-12-01T10:00:00Z",
                v2SubmissionIndex=0,
                status="Accepted",
            )
        ],
    )
    day2 = DailyActivity(
        date="2026-12-02",
        total_submissions=2,
        submissions=[
            RawSubmission(
                problemId="zeta-problem",
                problemName="Zeta Problem",
                difficulty="Medium",
                language="python",
                timestamp="2026-12-02T10:00:00Z",
                v2SubmissionIndex=0,
                status="Accepted",
            ),
            RawSubmission(
                problemId="no-time-problem",
                problemName=None,
                difficulty="Hard",
                language="python",
                timestamp=None,
                v2SubmissionIndex=1,
                status="Accepted",
            ),
        ],
    )
    solved, _, warnings = normalize_problems({"2026-12-01": day1, "2026-12-02": day2}, {})
    assert [p.problem_id for p in solved] == ["zeta-problem", "alpha-problem", "no-time-problem"]
    assert solved[1].title == "Alpha Problem"
    assert solved[2].first_submitted_at is None and solved[2].last_submitted_at is None
    assert any("no-time-problem" in w for w in warnings)


def test_merge_platform_data_ignores_window_only_counts_when_profile_missing():
    first = datetime(2026, 11, 1, tzinfo=UTC)
    window_day = datetime(2026, 12, 4, tzinfo=UTC)
    previous = platform_data(
        fetched_at=datetime(2026, 12, 2, 12, 0, tzinfo=UTC),
        solved=[solved_problem("old", first)],
        submissions=[submission("old", first)],
    )
    fresh = PlatformData(
        platform="neetcode",
        username="u",
        fetched_at=datetime(2026, 12, 4, 12, 0, tzinfo=UTC),
        statistics=PlatformStatistics(total_solved=1, easy_solved=0, medium_solved=1, hard_solved=0),
        solved_problems=[solved_problem("new", window_day)],
        recent_submissions=[submission("new", window_day)],
        metadata=FetchMetadata(auth_status="authenticated", solved_problems_status=CollectionStatus.COMPLETE),
    )
    merged = merge_platform_data(previous, fresh, since="2026-12-02", profile=None)
    assert merged.statistics.total_solved == 2
    assert merged.statistics.medium_solved == 2
