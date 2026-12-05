"""Converts Code360 models into the common models. No I/O."""

from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin

from app.models.common import (
    ActivityCalendar,
    Difficulty,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.code360.models import SolvedEntry
from app.scrapers.code360.queries import ProblemBundle

CODE360_BASE_URL = "https://www.naukri.com/code360"
SITE_TZ = timezone(timedelta(hours=5, minutes=30))  # Code360 dates are IST
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def build_profile_url(uuid: str) -> str:
    return f"{CODE360_BASE_URL}/profile/{uuid}"


def build_problem_url(entry: SolvedEntry, bundle: ProblemBundle | None) -> str:
    slug = f"_{entry.offering_id}"
    if bundle is not None and bundle.detail is not None and bundle.detail.offering is not None:
        slug = bundle.detail.offering.slug or slug
    fallback = f"{CODE360_BASE_URL}/problems/{slug}"
    # `link` may be absent, relative or padded; only an absolute http(s) URL is usable
    # (problem_url is a pydantic HttpUrl and a bad value would abort the whole refresh).
    if entry.link and entry.link.strip():
        absolute = urljoin(f"{CODE360_BASE_URL}/", entry.link.strip())
        if absolute.startswith(("http://", "https://")):
            return absolute
    return fallback


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # A timezone-less string is UTC, not the host's local time.
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def parse_unix(value: int | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def map_difficulty(text: str | None) -> Difficulty:
    value = (text or "").strip().lower()
    if value in ("easy", "basic", "school"):
        return Difficulty.EASY
    if value == "medium":
        return Difficulty.MEDIUM
    if value == "hard":
        return Difficulty.HARD
    return Difficulty.UNKNOWN


def score(sub) -> float | None:
    value = (
        sub.percentage_score_without_penalty
        if sub.percentage_score_without_penalty is not None
        else sub.percentage_score
    )
    return float(value) if value is not None else None


def is_accepted(sub) -> bool:
    # 100 means every test case passed; penalties can lower percentage_score only.
    return (score(sub) or 0) >= 100


def compute_streak(days: set[date], today: date) -> int:
    day = today if today in days else today - timedelta(days=1)
    streak = 0
    while day in days:
        streak += 1
        day -= timedelta(days=1)
    return streak


def normalize(
    entries: list[SolvedEntry], bundles: dict[int, ProblemBundle]
) -> tuple[list[SolvedProblem], list[Submission], list[str], list[str]]:
    """Returns (solved problems, all submissions newest first, warnings, failed sections)."""
    solved: list[SolvedProblem] = []
    submissions: list[Submission] = []
    warnings: list[str] = []
    failed: list[str] = []

    for entry in entries:
        bundle = bundles.get(entry.offering_id)
        if bundle is not None and bundle.errors:
            failed.append(f"problem:{entry.offering_id}")
            warnings.extend(f"{entry.offering_id}: {error}" for error in bundle.errors)

        detail_problem = (
            bundle.detail.offerable.problem
            if bundle is not None and bundle.detail is not None and bundle.detail.offerable
            else None
        )
        title = entry.problem_name or (detail_problem.name if detail_problem else None) or str(entry.offering_id)
        url = build_problem_url(entry, bundle)
        difficulty = map_difficulty(detail_problem.difficulty if detail_problem else None)
        topics = list(detail_problem.practice_topics) if detail_problem else []

        accepted_times: list[datetime] = []
        for raw in bundle.submissions if bundle is not None else []:
            when = parse_unix(raw.created_date)
            accepted = is_accepted(raw)
            if accepted and when is not None:
                accepted_times.append(when)
            code = raw.submission.code_submission if raw.submission else None
            submissions.append(
                Submission(
                    submission_id=str(raw.id),
                    problem_id=str(entry.offering_id),
                    problem_title=title,
                    problem_url=url,
                    submitted_at=when,
                    status="Correct" if accepted else "Wrong Answer",
                    language=(code.language or code.language_token) if code else None,
                )
            )

        solved_at = parse_iso(entry.solved_at)
        first = solved_at or (min(accepted_times) if accepted_times else None)
        # last is the newest accepted solve, but never earlier than first.
        last_candidates = ([first] if first else []) + accepted_times
        last = max(last_candidates) if last_candidates else None
        if bundle is not None and bundle.submissions and not accepted_times:
            warnings.append(f"{entry.offering_id}: listed as solved but no accepted submission found")

        solved.append(
            SolvedProblem(
                problem_id=str(entry.offering_id),
                title=title,
                problem_url=url,
                difficulty=difficulty,
                first_submitted_at=first,
                last_submitted_at=last,
                topics=topics,
            )
        )

    submissions.sort(key=lambda s: s.submitted_at or _EPOCH, reverse=True)
    return solved, submissions, warnings, failed


def normalize_statistics(
    solved: list[SolvedProblem], submissions: list[Submission]
) -> PlatformStatistics:
    languages: dict[str, int] = {}
    for sub in submissions:
        if sub.language:
            languages[sub.language] = languages.get(sub.language, 0) + 1
    return PlatformStatistics(
        total_solved=len(solved),
        easy_solved=sum(p.difficulty == Difficulty.EASY for p in solved),
        medium_solved=sum(p.difficulty == Difficulty.MEDIUM for p in solved),
        hard_solved=sum(p.difficulty == Difficulty.HARD for p in solved),
        total_submissions=len(submissions),
        accepted_submissions=sum(s.status == "Correct" for s in submissions),
        language_stats=languages,
    )


def normalize_activity(
    submissions: list[Submission], now: datetime | None = None
) -> ActivityCalendar:
    """Daily submission counts, bucketed by day in IST (the timezone Code360 displays)."""
    daily: dict[date, int] = {}
    for sub in submissions:
        if sub.submitted_at:
            day = sub.submitted_at.astimezone(SITE_TZ).date()
            daily[day] = daily.get(day, 0) + 1
    today = (now or datetime.now(timezone.utc)).astimezone(SITE_TZ).date()
    return ActivityCalendar(
        active_years=sorted({day.year for day in daily}),
        current_streak=compute_streak(set(daily), today),
        total_active_days=len(daily),
        daily_counts=daily,
    )