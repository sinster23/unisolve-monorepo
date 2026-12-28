"""Converts AtCoder-specific models into the common models. No I/O.

Also owns the incremental merge: once a problem is solved its `first_submitted_at`
is fixed forever; only `last_submitted_at` may change later. Submissions are
unioned by their submission id (AtCoder's numerically increasing id) and sorted
newest-first in the snapshot.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, unquote, urlparse

from app.models.common import (
    ActivityCalendar,
    ContestStatistics,
    Difficulty,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
    Submission,
)
from app.scrapers.atcoder.models import (
    ATContest,
    ATProblem,
    ATProblemModel,
    ATRank,
    ATSubmission,
)

ATCODER_BASE_URL = "https://atcoder.jp"

ACCEPTED_RESULT = "AC"
ACCEPTED_STATUS = "Accepted"  # the normalized status string stored in snapshots
UNKNOWN_STATUS = "Unknown"  # still being judged; refreshed on the next run
PENDING_STATUSES = frozenset({UNKNOWN_STATUS, "Judging"})
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)

# problem-models difficulty -> common Difficulty. AtCoder has no easy/medium/hard
# labels, so these thresholds are an interpretation (like Codeforces' rating
# buckets); a problem with no difficulty stays UNKNOWN.
EASY_MAX_DIFFICULTY = 800
MEDIUM_MAX_DIFFICULTY = 1600

# Results whose display name is not simply the raw code.
_RESULT_NAMES = {
    "AC": ACCEPTED_STATUS,
    "WA": "Wrong Answer",
    "TLE": "Time Limit Exceeded",
    "MLE": "Memory Limit Exceeded",
    "RE": "Runtime Error",
    "CE": "Compilation Error",
    "QLE": "Query Limit Exceeded",
    "OLE": "Output Limit Exceeded",
    "IE": "Internal Error",
    "WJ": "Judging",
}


# ---- helpers -------------------------------------------------------------------
def unix_to_datetime(value: int | str | None) -> datetime | None:
    """Unix seconds -> timezone-aware UTC datetime; None if missing/invalid."""
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def build_profile_url(handle: str) -> str:
    return f"{ATCODER_BASE_URL}/users/{quote(handle, safe='')}"


def build_problem_url(contest_id: str | None, problem_id: str | None) -> str | None:
    if not contest_id or not problem_id:
        return None
    return (
        f"{ATCODER_BASE_URL}/contests/{quote(contest_id, safe='')}"
        f"/tasks/{quote(problem_id, safe='')}"
    )


def normalize_difficulty(difficulty: object) -> Difficulty:
    """Bucket by kenkoooo's estimated difficulty; none stays UNKNOWN."""
    if isinstance(difficulty, bool) or not isinstance(difficulty, (int, float)):
        return Difficulty.UNKNOWN
    if difficulty <= EASY_MAX_DIFFICULTY:
        return Difficulty.EASY
    if difficulty <= MEDIUM_MAX_DIFFICULTY:
        return Difficulty.MEDIUM
    return Difficulty.HARD


def normalize_result(result: str | None) -> str:
    if not result or not result.strip():
        return UNKNOWN_STATUS  # still being judged
    raw = result.strip().upper()
    return _RESULT_NAMES.get(raw, raw)


def problem_title(problem_id: str, problems: Mapping[str, ATProblem] | None) -> str:
    """The problem's display name, falling back to its id when metadata is missing."""
    problem = (problems or {}).get(problem_id)
    if problem is not None:
        name = problem.name or problem.title
        if name:
            return name
    return problem_id


def problem_difficulty(
    problem_id: str, models: Mapping[str, ATProblemModel] | None
) -> Difficulty:
    model = (models or {}).get(problem_id)
    return normalize_difficulty(model.difficulty if model is not None else None)


def problem_contest(
    problem_id: str,
    problems: Mapping[str, ATProblem] | None,
    fallback: str | None = None,
) -> str | None:
    problem = (problems or {}).get(problem_id)
    if problem is not None and problem.contest_id:
        return problem.contest_id
    return fallback


def _normalize_problem_url(url: object) -> str | None:
    if url is None:
        return None
    raw = str(url).strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme and parsed.netloc:
        path = unquote(parsed.path).rstrip("/")
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{path}"
    return unquote(raw).rstrip("/")


def parse_topic_tags(raw_tags: str | None) -> list[str]:
    """Split comma-separated topic tags, preserving order and uniqueness."""
    if not raw_tags:
        return []
    seen: set[str] = set()
    topics: list[str] = []
    for part in raw_tags.split(","):
        tag = part.strip()
        if tag and tag not in seen:
            seen.add(tag)
            topics.append(tag)
    return topics


def extract_problem_topics(
    items: Iterable[Mapping[str, object]],
    problem_url: object,
) -> list[str]:
    """Return parsed `Tags` for the item whose `Problem_Link` matches `problem_url`."""
    target = _normalize_problem_url(problem_url)
    if not target:
        return []
    for item in items:
        if _normalize_problem_url(item.get("Problem_Link")) == target:
            raw_tags = item.get("Tags")
            return parse_topic_tags(raw_tags if isinstance(raw_tags, str) else None)
    return []


# ---- solved problems -----------------------------------------------------------
def normalize_solved_problems(
    submissions: Iterable[ATSubmission],
    problems: Mapping[str, ATProblem] | None = None,
    problem_models: Mapping[str, ATProblemModel] | None = None,
) -> list[SolvedProblem]:
    """One entry per problem with at least one AC submission, latest solve first.

    first/last_submitted_at are the oldest and newest AC submissions of the problem.
    """
    accepted: dict[str, list[ATSubmission]] = defaultdict(list)
    for submission in submissions:
        if submission.result == ACCEPTED_RESULT:
            accepted[submission.problem_id].append(submission)

    solved: list[SolvedProblem] = []
    for problem_id, rows in accepted.items():
        times = [r.epoch_second for r in rows]
        contest_id = problem_contest(problem_id, problems, fallback=rows[0].contest_id)
        solved.append(
            SolvedProblem(
                problem_id=problem_id,
                title=problem_title(problem_id, problems),
                problem_url=build_problem_url(contest_id, problem_id),
                difficulty=problem_difficulty(problem_id, problem_models),
                first_submitted_at=unix_to_datetime(min(times)),
                last_submitted_at=unix_to_datetime(max(times)),
                topics=[],
            )
        )
    solved.sort(
        key=lambda p: p.last_submitted_at or p.first_submitted_at or _EPOCH, reverse=True
    )
    return solved


# ---- submissions ---------------------------------------------------------------
def normalize_submissions(
    submissions: Iterable[ATSubmission],
    problems: Mapping[str, ATProblem] | None = None,
) -> list[Submission]:
    """Newest first. Failed attempts are kept."""
    rows = sorted(submissions, key=lambda s: (s.epoch_second, s.id), reverse=True)
    return [
        Submission(
            submission_id=str(sub.id),
            problem_id=sub.problem_id,
            problem_title=problem_title(sub.problem_id, problems),
            problem_url=build_problem_url(sub.contest_id, sub.problem_id),
            submitted_at=unix_to_datetime(sub.epoch_second),
            status=normalize_result(sub.result),
            language=sub.language or None,
        )
        for sub in rows
    ]


# ---- statistics ----------------------------------------------------------------
def _contest_statistics(
    ac_rank: ATRank | None, contests_attended: int | None
) -> ContestStatistics | None:
    # kenkoooo's rank is 0-indexed (the #1 user has rank 0); display is 1-based.
    rank_title = f"#{ac_rank.rank + 1}" if ac_rank is not None else None
    if rank_title is None and contests_attended is None:
        return None
    return ContestStatistics(rank_title=rank_title, contests_attended=contests_attended)


def _contest_windows(contests: Iterable[ATContest]) -> dict[str, tuple[int, int]]:
    windows: dict[str, tuple[int, int]] = {}
    for contest in contests:
        # Permanent practice/tutorial pseudo-contests (APG4b, abs, typical90, ...)
        # start at epoch 0 and last 100 years; they are not attended contests.
        if contest.start_epoch_second <= 0:
            continue
        windows[contest.id] = (
            contest.start_epoch_second,
            contest.start_epoch_second + contest.duration_second,
        )
    return windows


def normalize_contest(
    ac_rank: ATRank | None,
    contests: Iterable[ATContest] | None,
    submissions: Iterable[ATSubmission] | None,
) -> ContestStatistics | None:
    """AtCoder's rank from ac_rank plus contests with a live submission in-window.

    Rating fields are left None: the endpoints used here do not provide a rating.
    """
    if ac_rank is None and contests is None:
        return None
    contests_attended: int | None = None
    if contests is not None and submissions is not None:
        windows = _contest_windows(contests)
        attended: set[str] = set()
        for submission in submissions:
            window = windows.get(submission.contest_id)
            if window is not None and window[0] <= submission.epoch_second <= window[1]:
                attended.add(submission.contest_id)
        contests_attended = len(attended)
    return _contest_statistics(ac_rank, contests_attended)


def _submission_contest_id(
    submission: Submission, problems: Mapping[str, ATProblem] | None
) -> str | None:
    if submission.problem_url is not None:
        parts = urlparse(str(submission.problem_url)).path.split("/")
        if len(parts) >= 3 and parts[1] == "contests":
            return unquote(parts[2])
    if submission.problem_id:
        problem = (problems or {}).get(submission.problem_id)
        if problem is not None and problem.contest_id:
            return problem.contest_id
    return None


def contests_attended_from_normalized(
    contests: Iterable[ATContest],
    submissions: Iterable[Submission],
    problems: Mapping[str, ATProblem] | None = None,
) -> int:
    """Count attended contests over normalized submissions.

    Each normalized submission only carries its problem id/url, so the contest
    id comes from the problem metadata (or the problem URL as a fallback).
    """
    windows = _contest_windows(contests)
    attended: set[str] = set()
    for submission in submissions:
        if submission.submitted_at is None:
            continue
        contest_id = _submission_contest_id(submission, problems)
        if contest_id is None:
            continue
        window = windows.get(contest_id)
        if window is None:
            continue
        epoch_second = int(submission.submitted_at.timestamp())
        if window[0] <= epoch_second <= window[1]:
            attended.add(contest_id)
    return len(attended)


def normalize_statistics(
    submissions: Iterable[ATSubmission] | None,
    solved: list[SolvedProblem],
    ac_rank: ATRank | None = None,
    contest: ContestStatistics | None = None,
) -> PlatformStatistics:
    """Counts derived from the submission walk, solved list and ac_rank.

    `submissions=None` means the walk failed: per-language/accepted counts stay
    None (never 0). An empty list is a real answer: the user has no submissions.
    """
    if submissions is None:
        return PlatformStatistics(
            total_solved=ac_rank.count if ac_rank is not None else None,
            contest=contest,
        )

    rows = list(submissions)
    accepted = [s for s in rows if s.result == ACCEPTED_RESULT]
    by_difficulty: dict[Difficulty, int] = defaultdict(int)
    topic_stats: dict[str, int] = defaultdict(int)
    language_problems: dict[str, set[str]] = defaultdict(set)

    for problem in solved:
        by_difficulty[problem.difficulty] += 1
        for tag in problem.topics:
            topic_stats[tag] += 1
    for submission in accepted:
        if submission.language:
            language_problems[submission.language].add(submission.problem_id)

    return PlatformStatistics(
        total_solved=ac_rank.count if ac_rank is not None else len(solved),
        easy_solved=by_difficulty[Difficulty.EASY],
        medium_solved=by_difficulty[Difficulty.MEDIUM],
        hard_solved=by_difficulty[Difficulty.HARD],
        total_submissions=len(rows),
        accepted_submissions=len(accepted),
        language_stats={lang: len(keys) for lang, keys in language_problems.items()},
        topic_stats=dict(topic_stats),
        contest=contest,
    )


# ---- activity ------------------------------------------------------------------
def _current_streak(active_days: set[date], today: date) -> int:
    """Consecutive active UTC days ending today, or yesterday if today has no
    activity yet (so the streak isn't zeroed before the user has had a chance)."""
    day = today if today in active_days else today - timedelta(days=1)
    streak = 0
    while day in active_days:
        streak += 1
        day -= timedelta(days=1)
    return streak


def normalize_calendar(
    submissions: Iterable[ATSubmission],
    today: date | None = None,
) -> ActivityCalendar:
    """Submissions (any verdict) per UTC day over the whole history."""
    daily: dict[date, int] = {}
    for submission in submissions:
        moment = unix_to_datetime(submission.epoch_second)
        if moment is not None:
            day = moment.date()
            daily[day] = daily.get(day, 0) + 1
    today = today or datetime.now(timezone.utc).date()
    return ActivityCalendar(
        active_years=sorted({day.year for day in daily}),
        current_streak=_current_streak(set(daily), today),
        total_active_days=len(daily),
        daily_counts=dict(sorted(daily.items())),
    )


def activity_from_submissions(
    submissions: Iterable[Submission],
    today: date | None = None,
) -> ActivityCalendar:
    daily: dict[date, int] = {}
    for submission in submissions:
        if submission.submitted_at is not None:
            day = submission.submitted_at.astimezone(timezone.utc).date()
            daily[day] = daily.get(day, 0) + 1
    today = today or datetime.now(timezone.utc).date()
    return ActivityCalendar(
        active_years=sorted({day.year for day in daily}),
        current_streak=_current_streak(set(daily), today),
        total_active_days=len(daily),
        daily_counts=dict(sorted(daily.items())),
    )


# ---- merge (incremental crawls) ------------------------------------------------
def merge_submissions(
    previous: list[Submission], fresh: list[Submission]
) -> tuple[list[Submission], int]:
    """Union by submission_id (AtCoder ids are unique), newest first."""
    def key(submission: Submission) -> tuple[datetime, int, str]:
        return (
            submission.submitted_at or _EPOCH,
            int(submission.submission_id) if submission.submission_id.isdigit() else 0,
            submission.submission_id,
        )

    merged = {s.submission_id: s for s in previous}
    added = len({s.submission_id for s in fresh} - set(merged))
    for submission in fresh:
        merged[submission.submission_id] = submission
    out = sorted(merged.values(), key=key, reverse=True)
    return out, added


def solved_key(problem: SolvedProblem) -> str:
    """Stable merge key for a solved problem, falling back to its title."""
    return problem.problem_id or f"title:{problem.title.strip().casefold()}"


def merge_solved_problems(
    previous: list[SolvedProblem], fresh: list[SolvedProblem]
) -> tuple[list[SolvedProblem], list[str]]:
    """Merge the fresh window into the stored solved list.

    first_submitted_at is fixed forever: min(prev, fresh). last_submitted_at can
    only move forward: max(prev, fresh). A fresh title equal to the problem id is
    a metadata miss, so the stored title wins.
    """
    warnings: list[str] = []
    by_key = {solved_key(p): p for p in previous}
    merged = dict(by_key)

    for problem in fresh:
        key = solved_key(problem)
        old = by_key.get(key)
        if old is None:
            merged[key] = problem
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
                    f"{key}: first_submitted_at healed to the earlier accepted time "
                    f"{first.isoformat()}"
                )
        title = problem.title
        if problem.problem_id and title == problem.problem_id and old.title != old.problem_id:
            title = old.title
        merged[key] = problem.model_copy(
            update={
                "first_submitted_at": first,
                "last_submitted_at": max(
                    (t for t in (old.last_submitted_at, problem.last_submitted_at) if t),
                    default=None,
                ),
                "title": title or old.title,
                "difficulty": (
                    problem.difficulty
                    if problem.difficulty != Difficulty.UNKNOWN
                    else old.difficulty
                ),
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
    previous: PlatformData,
    fresh: PlatformData,
    *,
    since: str,
    contests: Iterable[ATContest] | None = None,
    problems: Mapping[str, ATProblem] | None = None,
) -> PlatformData:
    """Merge an incremental walk into the stored snapshot.

    `fresh` holds the overlap window (the marker rows plus new submissions), so
    lists are merged and the derived counts/activity are recomputed over the
    merged set. Contest statistics and AtCoder's own AC count come from the fresh
    walk (re-fetched each run); contests attended are recounted over the merged
    submission history so incremental runs do not forget older contests.
    """
    merged_submissions, added = merge_submissions(
        previous.recent_submissions, fresh.recent_submissions
    )
    merged_solved, merge_warnings = merge_solved_problems(
        previous.solved_problems, fresh.solved_problems
    )

    accepted = [s for s in merged_submissions if s.status == ACCEPTED_STATUS]
    by_difficulty: dict[Difficulty, int] = defaultdict(int)
    topic_stats: dict[str, int] = defaultdict(int)
    language_problems: dict[str, set[str]] = defaultdict(set)
    for problem in merged_solved:
        by_difficulty[problem.difficulty] += 1
        for tag in problem.topics:
            topic_stats[tag] += 1
    for sub in accepted:
        if sub.language:
            language_problems[sub.language].add(
                sub.problem_id or f"title:{sub.problem_title.casefold()}"
            )

    contest = (
        (fresh.statistics.contest if fresh.statistics else None)
        or (previous.statistics.contest if previous.statistics else None)
    )
    if contest is not None and contests is not None:
        contest = contest.model_copy(
            update={
                "contests_attended": contests_attended_from_normalized(
                    contests, merged_submissions, problems
                )
            }
        )
    statistics = PlatformStatistics(
        total_solved=(
            fresh.statistics.total_solved
            if fresh.statistics.total_solved is not None
            else len(merged_solved)
        ),
        easy_solved=by_difficulty[Difficulty.EASY],
        medium_solved=by_difficulty[Difficulty.MEDIUM],
        hard_solved=by_difficulty[Difficulty.HARD],
        total_submissions=len(merged_submissions),
        accepted_submissions=len(accepted),
        language_stats={lang: len(keys) for lang, keys in language_problems.items()},
        topic_stats=dict(topic_stats),
        contest=contest,
    )

    activity = (
        activity_from_submissions(merged_submissions)
        if merged_submissions
        else (previous.activity or fresh.activity)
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
