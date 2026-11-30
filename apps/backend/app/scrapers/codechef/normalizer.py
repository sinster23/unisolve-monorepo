"""Converts CodeChef-specific models into the common models. No I/O."""

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone

from app.models.common import (
    ActivityCalendar,
    ContestStatistics,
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


def is_accepted(submission: CCSubmission) -> bool:
    return normalize_status(submission.result, submission.score) == ACCEPTED_STATUS


def _accepted_by_problem(submissions: Iterable[CCSubmission]) -> dict[str, list[CCSubmission]]:
    grouped: dict[str, list[CCSubmission]] = defaultdict(list)
    for submission in submissions:
        if is_accepted(submission):
            grouped[submission.problem_code].append(submission)
    return grouped


# ---- solved problems -----------------------------------------------------------
def normalize_solved_problems(submissions: Iterable[CCSubmission]) -> list[SolvedProblem]:
    """One entry per problem with a full-score submission, latest solve first.

    The submissions list carries only problem codes: title falls back to the code and
    difficulty/topics stay unknown until a per-problem lookup exists.
    """
    solved: list[SolvedProblem] = []
    for code, accepted in _accepted_by_problem(submissions).items():
        times = [s.submitted_at for s in accepted if s.submitted_at]
        solved.append(
            SolvedProblem(
                problem_id=code,
                title=code,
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
    profile: CCProfile | None,
    submissions: list[CCSubmission] | None,
    submissions_complete: bool,
    contest: ContestStatistics | None = None,
) -> PlatformStatistics:
    """`total_solved` comes from the profile (authoritative).

    Submission-derived values (counts, languages) are only filled when the whole
    history was fetched: a partial history would make them look like real totals.
    easy/medium/hard and topics are not available without per-problem lookups.
    """
    total_solved = profile.total_problems_solved if profile else None
    if submissions is None:
        return PlatformStatistics(total_solved=total_solved, contest=contest)

    accepted = _accepted_by_problem(submissions)
    if total_solved is None and submissions_complete:
        total_solved = len(accepted)
    if not submissions_complete:
        return PlatformStatistics(total_solved=total_solved, contest=contest)

    language_problems: dict[str, set[str]] = defaultdict(set)
    for code, subs in accepted.items():
        for sub in subs:
            language = normalize_language(sub.language)
            if language:
                language_problems[language].add(code)

    return PlatformStatistics(
        total_solved=total_solved,
        total_submissions=len(submissions),
        accepted_submissions=sum(1 for s in submissions if is_accepted(s)),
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