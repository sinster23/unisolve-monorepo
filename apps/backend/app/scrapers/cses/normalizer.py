"""Converts CSES-specific models into the common models. No I/O."""

from collections.abc import Iterable
from datetime import datetime, timezone
from urllib.parse import quote, urljoin

from app.models.common import Difficulty, PlatformData, PlatformStatistics, SolvedProblem, Submission
from app.scrapers.cses.models import ProblemsetResponse, Task

CSES_BASE_URL = "https://cses.fi"

_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def build_profile_url(href: str | None) -> str | None:
    """Absolute profile URL from the (usually relative) href of the "account" link."""
    if not href or not href.strip():
        return None
    return urljoin(f"{CSES_BASE_URL}/", href.strip())


def build_problem_url(task_id: str | None) -> str | None:
    if not task_id or not task_id.strip() or task_id.strip() == "?":
        return None
    return f"{CSES_BASE_URL}/problemset/task/{quote(task_id.strip(), safe='')}"


def unix_to_datetime(value: int | str | None) -> datetime | None:
    """Unix seconds -> timezone-aware UTC datetime; None if missing/invalid."""
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


# ---- statistics ----------------------------------------------------------------
def normalize_statistics(stats: ProblemsetResponse) -> PlatformStatistics:
    """Only what CSES shows: the solved count. Everything else stays None (never 0)."""
    return PlatformStatistics(total_solved=len(stats.solved))


# ---- solved problems -----------------------------------------------------------
def normalize_solved_problem(task: Task) -> SolvedProblem:
    # CSES has no difficulty or topic tags. first/last_submitted_at are the times
    # of the oldest and newest Accepted submissions of the task, both taken from
    # the same walk of its submission list (they are equal when solved only once).
    # They stay None if the solve details could not be fetched.
    return SolvedProblem(
        problem_id=task.id,
        title=task.name,
        problem_url=build_problem_url(task.id),
        difficulty=Difficulty.UNKNOWN,
        first_submitted_at=(
            unix_to_datetime(task.oldest_solve.unix_time) if task.oldest_solve else None
        ),
        last_submitted_at=(
            unix_to_datetime(task.newest_solve.unix_time) if task.newest_solve else None
        ),
        topics=[],
    )


def normalize_solved_problems(tasks: Iterable[Task]) -> list[SolvedProblem]:
    """Each problem appears once, in problem-set order."""
    unique: dict[str, Task] = {}
    for task in tasks:
        unique.setdefault(task.id if task.id != "?" else task.name, task)
    return [normalize_solved_problem(t) for t in unique.values()]


# ---- submissions ---------------------------------------------------------------
def normalize_submissions(tasks: Iterable[Task]) -> list[Submission]:
    """Every submission row walked for the solved tasks, newest first.

    Each row already carries a stable synthetic id (`cses-<task>-<unix>[-N]`), so
    incremental merges can deduplicate by id. Failed attempts are kept: the status
    records what the row's result icon was.
    """
    submissions = [
        Submission(
            submission_id=row.submission_id,
            problem_id=t.id,
            problem_title=t.name,
            problem_url=build_problem_url(t.id),
            submitted_at=unix_to_datetime(row.unix_time),
            status=row.status,
            language=row.language or None,
        )
        for t in tasks
        for row in t.submissions
    ]
    submissions.sort(key=lambda s: s.submitted_at or _EPOCH, reverse=True)
    return submissions


# ---- merge (incremental crawls) ------------------------------------------------
def merge_submissions(
    previous: list[Submission], fresh: list[Submission]
) -> tuple[list[Submission], int]:
    """Union by stable submission_id, newest first. Returns (merged, added count)."""
    merged = {s.submission_id: s for s in previous}
    added = len({s.submission_id for s in fresh} - set(merged))
    for s in fresh:
        merged[s.submission_id] = s
    out = sorted(merged.values(), key=lambda s: s.submitted_at or _EPOCH, reverse=True)
    return out, added


def merge_solved_problems(
    previous: list[SolvedProblem], fresh: list[SolvedProblem]
) -> tuple[list[SolvedProblem], list[str]]:
    """Merge the walk into the previous solved list.

    first_submitted_at is fixed forever: the previous value wins, but if the fresh
    crawl proves an earlier accept, min() heals a previously wrong value.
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
                "title": problem.title or old.title,
                "problem_url": problem.problem_url or old.problem_url,
                "topics": problem.topics or old.topics,
            }
        )
    out = sorted(
        merged.values(),
        key=lambda p: p.last_submitted_at or p.first_submitted_at or _EPOCH,
        reverse=True,
    )
    return out, warnings


def merge_platform_data(
    previous: PlatformData, fresh: PlatformData, *, since: str
) -> PlatformData:
    """Merge an incremental walk into the stored snapshot.

    `fresh` holds only the submissions newer than the snapshot, so lists are merged
    and the solved count is recomputed; statistics stay what CSES shows.
    """
    merged_submissions, added = merge_submissions(
        previous.recent_submissions, fresh.recent_submissions
    )
    merged_solved, merge_warnings = merge_solved_problems(
        previous.solved_problems, fresh.solved_problems
    )
    statistics = PlatformStatistics(total_solved=len(merged_solved))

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
            "metadata": meta,
        }
    )