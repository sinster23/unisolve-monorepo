"""Converts NeetCode-specific models into the common models. No I/O.

Also owns the incremental merge: once a problem is solved its `first_submitted_at` is
fixed forever; only `last_submitted_at` may change later. Submission identities are
synthetic but stable (`neetcode-{pid}-{index}-{timestamp}`), so overlapping day crawls
dedupe cleanly.
"""

from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

from app.models.common import (
    ActivityCalendar,
    Difficulty,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.neetcode.models import DailyActivity, ProfileByHandle, StreakData

SITE_BASE_URL = "https://neetcode.io"

ACCEPTED = "Accepted"
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


# ---- helpers -------------------------------------------------------------------
def build_profile_url(handle: str) -> str:
    return f"{SITE_BASE_URL}/u/{quote(handle, safe='')}"


def build_problem_url(problem_id: str) -> str:
    return f"{SITE_BASE_URL}/problems/{quote(problem_id.strip(), safe='-_')}"


def map_difficulty(text: str | None) -> Difficulty:
    t = (text or "").strip().lower()
    if t == "easy":
        return Difficulty.EASY
    if t == "medium":
        return Difficulty.MEDIUM
    if t == "hard":
        return Difficulty.HARD
    return Difficulty.UNKNOWN


def parse_iso(value: str | None) -> datetime | None:
    """NeetCode timestamps are ISO 8601 in UTC (e.g. 2026-12-03T18:56:43.342Z)."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def title_from_slug(slug: str) -> str:
    """Catalog has no titles; only used when a solved problem has no submission row."""
    return slug.replace("-", " ").title()


def compute_streak(days: set[date], today: date) -> int:
    d = today if today in days else today - timedelta(days=1)
    n = 0
    while d in days:
        n += 1
        d -= timedelta(days=1)
    return n


def submission_id_for(pid: str, index: int | None, timestamp: str | None) -> str:
    """Stable synthetic ID: NeetCode exposes no submission IDs. Overlap dedupe relies
    on (problem, index, timestamp) being deterministic across runs."""
    return f"neetcode-{pid}-{index if index is not None else 'x'}-{timestamp or ''}"


# ---- problems + submissions ----------------------------------------------------
def normalize_problems(
    daily: Mapping[str, DailyActivity],
    catalog: Mapping[str, object],
) -> tuple[list[SolvedProblem], list[Submission], list[str]]:
    """Build solved problems + all submissions from day payloads.

    "Solved" = at least one Accepted row. Returns (solved, submissions newest first,
    warnings); per-day truncation (`totalSubmissions` > returned rows) becomes a warning.
    """
    solved: list[SolvedProblem] = []
    submissions: list[Submission] = []
    warnings: list[str] = []
    accepted_times: dict[str, list[datetime]] = {}
    accepted_difficulty: dict[str, Difficulty] = {}
    titles: dict[str, str] = {}

    for day in sorted(daily, reverse=True):  # deterministic order: newest day first
        payload = daily[day]
        rows = payload.submissions
        if payload.total_submissions is not None and payload.total_submissions > len(rows):
            warnings.append(
                f"{day}: API reported {payload.total_submissions} submissions but returned {len(rows)}"
            )
        for row in rows:
            pid = row.problem_id or ""
            when = parse_iso(row.timestamp)
            if pid and row.problem_name:
                titles.setdefault(pid, row.problem_name)
            title = row.problem_name or (title_from_slug(pid) if pid else "")
            submissions.append(
                Submission(
                    submission_id=submission_id_for(pid, row.v2_submission_index, row.timestamp),
                    problem_id=pid or None,
                    problem_title=title or pid,
                    problem_url=build_problem_url(pid) if pid else None,
                    submitted_at=when,
                    status=row.status or "Unknown",
                    language=row.language,
                )
            )
            if row.status == ACCEPTED and pid:
                times = accepted_times.setdefault(pid, [])
                if when is not None:
                    times.append(when)
                if pid not in accepted_difficulty:
                    accepted_difficulty[pid] = map_difficulty(row.difficulty)

    for pid in sorted(accepted_times):
        times = accepted_times[pid]
        if not times:
            warnings.append(f"{pid}: accepted submission missing valid timestamp")
        entry = catalog.get(pid)
        diff = map_difficulty(getattr(entry, "difficulty", None))  # catalog first
        if diff is Difficulty.UNKNOWN:
            diff = accepted_difficulty.get(pid, Difficulty.UNKNOWN)
        solved.append(
            SolvedProblem(
                problem_id=pid,
                title=titles.get(pid) or title_from_slug(pid),
                problem_url=build_problem_url(pid),
                difficulty=diff,
                first_submitted_at=min(times) if times else None,
                last_submitted_at=max(times) if times else None,
                topics=list(getattr(entry, "topics", None) or []),
            )
        )

    solved.sort(
        key=lambda p: p.last_submitted_at or p.first_submitted_at or _EPOCH,
        reverse=True,
    )
    submissions.sort(key=lambda s: s.submitted_at or _EPOCH, reverse=True)
    return solved, submissions, warnings


# ---- merge (incremental crawls) ---------------------------------------------------
def merge_submissions(
    previous: list[Submission], fresh: list[Submission]
) -> tuple[list[Submission], int]:
    """Union by stable submission_id, newest first. Returns (merged, added count)."""
    merged = {s.submission_id: s for s in previous}
    added = sum(1 for s in fresh if s.submission_id not in merged)
    for s in fresh:
        merged.setdefault(s.submission_id, s)
    out = sorted(merged.values(), key=lambda s: s.submitted_at or _EPOCH, reverse=True)
    return out, added


def merge_solved_problems(
    previous: list[SolvedProblem], fresh: list[SolvedProblem]
) -> tuple[list[SolvedProblem], list[str]]:
    """Merge the window crawl into the previous solved list.

    first_submitted_at is fixed forever: the previous value wins, but if the fresh crawl
    proves an earlier accept (a previously wrong stored value), min() heals it.
    last_submitted_at can only move forward: max(prev, fresh).
    """
    warnings: list[str] = []
    by_pid = {p.problem_id: p for p in previous if p.problem_id}
    merged = {p.problem_id: p for p in previous if p.problem_id}

    for problem in fresh:
        pid = problem.problem_id or ""
        if not pid:
            continue
        old = by_pid.get(pid)
        if old is None:
            merged[pid] = problem
            continue
        first = old.first_submitted_at
        if problem.first_submitted_at is not None:
            first = (
                min(first, problem.first_submitted_at)
                if first is not None
                else problem.first_submitted_at
            )
            if old.first_submitted_at is not None and first < old.first_submitted_at:
                warnings.append(
                    f"{pid}: first_submitted_at healed to the earlier accepted time {first.isoformat()}"
                )
        merged[pid] = problem.model_copy(
            update={
                "first_submitted_at": first,
                "last_submitted_at": max(
                    (t for t in (old.last_submitted_at, problem.last_submitted_at) if t),
                    default=None,
                ),
                # fresh row carries the newer catalog topics/difficulty/title
                "title": problem.title or old.title,
                "difficulty": problem.difficulty,
                "topics": problem.topics or old.topics,
                "problem_url": problem.problem_url or old.problem_url,
            }
        )
    out = sorted(merged.values(), key=lambda p: p.last_submitted_at or p.first_submitted_at or _EPOCH, reverse=True)
    return out, warnings


def merge_platform_data(
    previous: PlatformData,
    fresh: PlatformData,
    *,
    since: str,
    profile: ProfileByHandle | None = None,
) -> PlatformData:
    """Merge an incremental window crawl into the stored snapshot.

    `fresh` holds only the window days, so lists are merged and totals recomputed;
    everything the API returns complete every run (activity map, profile-derived
    difficulty totals, metadata) comes from `fresh`.
    """
    merged_submissions, added = merge_submissions(
        previous.recent_submissions, fresh.recent_submissions
    )
    merged_solved, merge_warnings = merge_solved_problems(
        previous.solved_problems, fresh.solved_problems
    )
    statistics = normalize_statistics(merged_solved, merged_submissions, profile=profile)

    meta = fresh.metadata.model_copy(deep=True)
    meta.warnings = [
        *(w for w in meta.warnings if not w.startswith("incremental fetch:")),
        f"incremental fetch: {added} new submissions since {since}",
        *merge_warnings,
    ]

    return fresh.model_copy(
        update={
            "statistics": statistics,
            "solved_problems": merged_solved,
            "recent_submissions": merged_submissions,
            "activity": fresh.activity or previous.activity,
            "metadata": meta,
        }
    )


# ---- statistics / activity -----------------------------------------------------
def normalize_statistics(
    solved: list[SolvedProblem],
    submissions: list[Submission],
    *,
    profile: PlatformStatistics | ProfileByHandle | None = None,
) -> PlatformStatistics:
    """Totals come from the merged lists; the profile's difficulty buckets (complete
    server-side counts, incl. pre-reset solves) override the derived ones when known."""
    language_stats: dict[str, int] = {}
    for s in submissions:
        if s.language:
            language_stats[s.language] = language_stats.get(s.language, 0) + 1
    topic_stats: dict[str, int] = {}
    for p in solved:
        for topic in p.topics:
            topic_stats[topic] = topic_stats.get(topic, 0) + 1

    stats = PlatformStatistics(
        total_solved=len(solved),
        easy_solved=sum(p.difficulty is Difficulty.EASY for p in solved),
        medium_solved=sum(p.difficulty is Difficulty.MEDIUM for p in solved),
        hard_solved=sum(p.difficulty is Difficulty.HARD for p in solved),
        total_submissions=len(submissions),
        accepted_submissions=sum(s.status == ACCEPTED for s in submissions),
        language_stats=language_stats,
        topic_stats=topic_stats,
    )
    if isinstance(profile, PlatformStatistics):
        if profile.total_solved is not None:
            stats.total_solved = profile.total_solved
            stats.easy_solved = profile.easy_solved
            stats.medium_solved = profile.medium_solved
            stats.hard_solved = profile.hard_solved
    elif isinstance(profile, ProfileByHandle) and profile.nc_all_difficulty_stats:
        buckets = profile.nc_all_difficulty_stats
        stats.total_solved = sum(b.completed for b in buckets.values())
        stats.easy_solved = buckets.get("easy").completed if buckets.get("easy") else 0
        stats.medium_solved = buckets.get("medium").completed if buckets.get("medium") else 0
        stats.hard_solved = buckets.get("hard").completed if buckets.get("hard") else 0
    return stats


def normalize_activity(
    streak: StreakData,
    warnings: list[str] | None = None,
    now: datetime | None = None,
) -> ActivityCalendar:
    """The streak endpoint returns the COMPLETE activity map (the UI dropdown is
    client-side pagination only), so this is authoritative every run."""
    daily: dict[date, int] = {}
    for day, row in streak.activity_by_date.items():
        if row.count <= 0:
            continue
        try:
            daily[date.fromisoformat(day)] = row.count
        except ValueError:
            if warnings is not None:
                warnings.append(f"unexpected activity date {day!r} ignored")
    today = (now or datetime.now(timezone.utc)).date()
    active = set(daily)
    return ActivityCalendar(
        active_years=sorted({d.year for d in daily}),
        current_streak=(
            streak.current_streak
            if streak.current_streak is not None
            else compute_streak(active, today)
        ),
        total_active_days=len(daily),
        daily_counts=daily,
    )


def expected_from_profile(profile: ProfileByHandle) -> int | None:
    """Solved-problems expected count: the profile's ncAll buckets over the full
    1134-problem practice set."""
    if not profile.nc_all_difficulty_stats:
        return None
    return sum(bucket.completed for bucket in profile.nc_all_difficulty_stats.values())
