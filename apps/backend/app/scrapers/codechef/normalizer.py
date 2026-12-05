"""Converts CodeChef-specific models into the common models. No I/O."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone

from app.models.common import (
    ActivityCalendar,
    ContestStatistics,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.codechef import queries
from app.scrapers.codechef.models import CCHeatmapDay, CCProfile, CCSubmission

# CodeChef displays language codes; only codes actually seen are mapped (extend as needed).
_LANGUAGE_NAMES = {"PYTH 3": "Python 3"}

_STATUS_NAMES = {
    "wrong answer": "Wrong Answer",
    "time limit exceeded": "Time Limit Exceeded",
    "compilation error": "Compilation Error",
    "memory limit exceeded": "Memory Limit Exceeded",
}

ACCEPTED_STATUS = "Accepted"
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


# ---- helpers -------------------------------------------------------------------
def build_profile_url(handle: str) -> str:
    return queries.profile_url(handle)


def normalize_status(result: str, score: int | None) -> str:
    """CodeChef's lower-case result title -> the display names the other adapters use.

    Only a full-score "accepted" counts as Accepted: one observed submission was
    labelled "accepted" with 40 points, which is partial credit, not a solve.
    """
    key = result.strip().lower()
    if key == "accepted":
        return ACCEPTED_STATUS if score in (None, 100) else "Partially Accepted"
    if key.startswith("runtime error"):  # "runtime error(OTHER)", "(SIGSEGV)", ...
        return "Runtime Error"
    return _STATUS_NAMES.get(key) or (key.title() if key else "Unknown")


def normalize_language(language: str | None) -> str | None:
    return _LANGUAGE_NAMES.get(language, language) if language else None


def _utc(moment: datetime | None) -> datetime | None:
    return moment.astimezone(timezone.utc) if moment else None


def is_accepted(submission: CCSubmission | Submission) -> bool:
    if isinstance(submission, Submission):
        return submission.status == ACCEPTED_STATUS
    return normalize_status(submission.result, submission.score) == ACCEPTED_STATUS


def _get_problem_id(submission: CCSubmission | Submission) -> str:
    if isinstance(submission, Submission):
        return submission.problem_id or ""
    return submission.problem_code


def _accepted_by_problem(
    submissions: Iterable[CCSubmission | Submission],
) -> dict[str, list[CCSubmission | Submission]]:
    grouped: dict[str, list[CCSubmission | Submission]] = defaultdict(list)
    for submission in submissions:
        if is_accepted(submission):
            pid = _get_problem_id(submission)
            if pid:
                grouped[pid].append(submission)
    return grouped


# ---- solved problems -----------------------------------------------------------
def normalize_solved_problems(
    submissions: Iterable[CCSubmission | Submission],
) -> list[SolvedProblem]:
    """One entry per problem with a full-score submission, latest solve first.

    Calculates first_submitted_at (earliest accepted submission) and last_submitted_at
    (latest accepted submission) for every problem.
    """
    solved: list[SolvedProblem] = []
    for code, accepted in _accepted_by_problem(submissions).items():
        times = [s.submitted_at for s in accepted if s.submitted_at]
        title = code
        for item in accepted:
            if isinstance(item, Submission) and item.problem_title:
                title = item.problem_title
                break
        solved.append(
            SolvedProblem(
                problem_id=code,
                title=title,
                problem_url=queries.problem_url(code),
                first_submitted_at=_utc(min(times)) if times else None,
                last_submitted_at=_utc(max(times)) if times else None,
            )
        )
    solved.sort(key=lambda p: p.last_submitted_at or _EPOCH, reverse=True)
    return solved


# ---- submissions ---------------------------------------------------------------
def normalize_submissions(
    submissions: Iterable[CCSubmission], limit: int | None = None
) -> list[Submission]:
    """Newest first. Failed attempts are kept.

    Most practice submissions have no solution id, so a stable synthetic id
    "<CODE>@<unix time>" is used; identical ones get a "#2", "#3" ... suffix.
    """
    ordered = sorted(submissions, key=lambda s: s.submitted_at or _EPOCH, reverse=True)
    if limit is not None:
        ordered = ordered[:limit]

    seen: dict[str, int] = {}
    result: list[Submission] = []
    for item in ordered:
        if item.solution_id:
            submission_id = item.solution_id
        else:
            stamp = int(item.submitted_at.timestamp()) if item.submitted_at else "unknown"
            base = f"{item.problem_code}@{stamp}"
            seen[base] = seen.get(base, 0) + 1
            submission_id = base if seen[base] == 1 else f"{base}#{seen[base]}"
        result.append(
            Submission(
                submission_id=submission_id,
                problem_id=item.problem_code,
                problem_title=item.problem_code,
                problem_url=queries.problem_url(item.problem_code),
                submitted_at=_utc(item.submitted_at),
                status=normalize_status(item.result, item.score),
                language=normalize_language(item.language),
            )
        )
    return result


# ---- merge (incremental crawls) ------------------------------------------------
def merge_submissions(
    previous: list[Submission], fresh: list[Submission]
) -> tuple[list[Submission], int]:
    """Union by submission_id, newest first. Returns (merged, added count).

    A fresh row that carries an already-stored id is always the walk's stop target
    (the walk stops at the first stored overlap), so a colliding row never reaches
    here — fresh rows only ever add.
    """
    merged = {s.submission_id: s for s in previous}
    added = len({s.submission_id for s in fresh} - set(merged))
    for s in fresh:
        merged[s.submission_id] = s
    out = sorted(merged.values(), key=lambda s: s.submitted_at or _EPOCH, reverse=True)
    return out, added


def merge_solved_problems(
    previous: list[SolvedProblem], fresh: list[SolvedProblem]
) -> tuple[list[SolvedProblem], list[str]]:
    """Merge fresh solved problems into previous solved problems.

    first_submitted_at is fixed forever: min(prev, fresh).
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
    and statistics/solved problems are recomputed over the merged set.
    """
    merged_submissions, added = merge_submissions(
        previous.recent_submissions, fresh.recent_submissions
    )
    recomputed_solved = normalize_solved_problems(merged_submissions)
    merged_solved, merge_warnings = merge_solved_problems(
        previous.solved_problems, recomputed_solved
    )

    fresh_stats = fresh.statistics or PlatformStatistics()
    total_solved = len(merged_solved)
    # The profile can be missing on an incremental run; keep the previous contest
    # and calendar rather than blanking them.
    contest = fresh_stats.contest or (previous.statistics.contest if previous.statistics else None)
    activity = fresh.activity if fresh.activity is not None else previous.activity

    accepted_count = sum(1 for s in merged_submissions if s.status == ACCEPTED_STATUS)
    language_problems: dict[str, set[str]] = defaultdict(set)
    for s in merged_submissions:
        if s.status == ACCEPTED_STATUS and s.language and s.problem_id:
            language_problems[s.language].add(s.problem_id)

    statistics = PlatformStatistics(
        total_solved=total_solved,
        total_submissions=len(merged_submissions),
        accepted_submissions=accepted_count,
        language_stats={lang: len(codes) for lang, codes in language_problems.items()},
        contest=contest,
    )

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
            "activity": activity,
            "metadata": meta,
        }
    )


# ---- statistics ----------------------------------------------------------------
def normalize_contest(profile: CCProfile | None) -> ContestStatistics | None:
    """None when the profile was unavailable. An unrated user gets rating=None.

    Only the main CodeChef rating is used; the separate DSA rating is ignored.
    """
    if profile is None:
        return None
    history = profile.rating_history
    if not history:
        return ContestStatistics(contests_attended=profile.contests_participated or 0)

    ratings = [entry.rating for entry in history]
    best = max([*ratings, *([profile.highest_rating] if profile.highest_rating else [])])
    return ContestStatistics(
        rating=profile.rating if profile.rating is not None else ratings[-1],
        max_rating=best,
        rank_title=f"{profile.stars}★" if profile.stars else None,
        contests_attended=(
            profile.contests_participated
            if profile.contests_participated is not None
            else len(history)
        ),
    )


def normalize_statistics(
    submissions: list[CCSubmission] | list[Submission] | None,
    submissions_complete: bool,
    contest: ContestStatistics | None = None,
) -> PlatformStatistics:
    """Statistics from the walked submission history only.

    The profile's "Total Problems Solved" is deliberately ignored: it counts
    learning-path exercises that never appear in the submission history. On a partial
    walk only total_solved is filled (== len(solved_problems); the list is built from
    the same walked rows); the other counts would masquerade as account totals.
    """
    if submissions is None:
        return PlatformStatistics(contest=contest)

    accepted_problems: set[str] = set()
    for s in submissions:
        if is_accepted(s):
            pid = _get_problem_id(s)
            if pid:
                accepted_problems.add(pid)

    if not submissions_complete:
        return PlatformStatistics(total_solved=len(accepted_problems), contest=contest)

    accepted_count = sum(1 for s in submissions if is_accepted(s))
    language_problems: dict[str, set[str]] = defaultdict(set)
    for s in submissions:
        if is_accepted(s):
            pid = _get_problem_id(s)
            lang = s.language if isinstance(s, Submission) else normalize_language(s.language)
            if pid and lang:
                language_problems[lang].add(pid)

    return PlatformStatistics(
        total_solved=len(accepted_problems),
        total_submissions=len(submissions),
        accepted_submissions=accepted_count,
        language_stats={lang: len(codes) for lang, codes in language_problems.items()},
        contest=contest,
    )


# ---- activity ------------------------------------------------------------------
def _current_streak(active_days: set[date], today: date) -> int:
    """Consecutive active days ending today, or ending yesterday if today has no
    activity yet (so the streak isn't zeroed before the user has had a chance)."""
    day = today if today in active_days else today - timedelta(days=1)
    streak = 0
    while day in active_days:
        streak += 1
        day -= timedelta(days=1)
    return streak


def normalize_calendar(
    heatmap: Iterable[CCHeatmapDay], today: date | None = None
) -> ActivityCalendar:
    """Daily submission counts from the profile heatmap.

    Days are IST calendar days and the heatmap only reaches back to about the start of
    the previous year, so totals describe that window, not the account's lifetime.
    """
    daily: dict[date, int] = {}
    for item in heatmap:
        daily[item.day] = daily.get(item.day, 0) + item.value
    active_days = {day for day, count in daily.items() if count > 0}
    today = today or datetime.now(queries.SITE_TIMEZONE).date()
    return ActivityCalendar(
        active_years=sorted({day.year for day in active_days}),
        current_streak=_current_streak(active_days, today),
        total_active_days=len(active_days),
        daily_counts=dict(sorted(daily.items())),
    )