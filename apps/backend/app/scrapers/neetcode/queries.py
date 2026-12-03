"""All NeetCode fetch/parse routines.

NeetCode's API is undocumented; these are the endpoints its website calls. If NeetCode
changes anything, this is the only file that should need updating.

Endpoints (verified 2026-12):
  * getUserInfo            - who am I (validates the token, gives the anon handle)
  * getUserStreakData      - COMPLETE activityByDate map + current streak
  * getUserStats           - per-practice-set progress (NeetCode150 cross-check)
  * getProfileByHandle     - public profile: ncAllDifficultyStats (expected count)
  * getUserDailyActivity   - one day's submissions (the only source of timestamps)
  * getProblemListFunctionHttp - public problem catalog (no titles, no auth)

Parallelism: every active day's daily activity is fetched concurrently by
`fetch_all_daily_activity`; the client's semaphore caps in-flight requests. One bad
day never aborts the rest.
"""

import asyncio
import re
from datetime import date as date_cls

from pydantic import ValidationError

from app.scrapers.neetcode.client import NeetCodeClient
from app.scrapers.neetcode.exceptions import AuthenticationError, NeetCodeError, ResponseParsingError
from app.scrapers.neetcode.models import (
    CatalogEntry,
    DailyActivity,
    ProfileByHandle,
    StreakData,
    UserInfo,
)

# The daily-activity date is interpolated into a Firestore document path server-side:
# date="" answers HTTP 500, so only strictly validated YYYY-MM-DD strings are ever sent.
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def valid_day(day: str) -> bool:
    """Strict YYYY-MM-DD (real calendar date); nothing else is ever sent to the API."""
    if not _DATE_RE.match(day):
        return False
    try:
        date_cls.fromisoformat(day)
    except ValueError:
        return False
    return True


# ---- fetchers ------------------------------------------------------------------
async def fetch_user_info(client: NeetCodeClient) -> UserInfo:
    body = await client.call("getUserInfo")
    try:
        info = UserInfo.model_validate(body or {})
    except ValidationError as exc:
        raise ResponseParsingError("Unexpected getUserInfo shape.") from exc
    if not info.anon_username:
        # An authenticated call without a handle is how an invalid/expired token answers.
        raise AuthenticationError(
            "NeetCode getUserInfo returned no anonUsername; the token is invalid or expired."
        )
    return info


async def fetch_streak_data(client: NeetCodeClient) -> StreakData:
    body = await client.call("getUserStreakData")
    try:
        return StreakData.model_validate(body or {})
    except ValidationError as exc:
        raise ResponseParsingError("Unexpected getUserStreakData shape.") from exc


async def fetch_user_stats(client: NeetCodeClient) -> dict:
    body = await client.call("getUserStats")
    return body if isinstance(body, dict) else {}


async def fetch_profile_by_handle(client: NeetCodeClient, handle: str) -> ProfileByHandle:
    body = await client.call("getProfileByHandle", anonUsername=handle)
    try:
        profile = ProfileByHandle.model_validate(body or {})
    except ValidationError as exc:
        raise ResponseParsingError("Unexpected getProfileByHandle shape.") from exc
    if not profile.nc_all_difficulty_stats:
        raise ResponseParsingError("getProfileByHandle returned no ncAllDifficultyStats.")
    return profile


async def fetch_daily_activity(client: NeetCodeClient, day: str) -> DailyActivity:
    """One day's submissions. `day` must be a strict YYYY-MM-DD calendar date."""
    if not valid_day(day):
        # Never sent: the server interpolates the string into a document path.
        raise ResponseParsingError(f"Refusing to request invalid activity date {day!r}.")
    body = await client.call("getUserDailyActivity", date=day)
    try:
        return DailyActivity.model_validate(body or {})
    except ValidationError as exc:
        raise ResponseParsingError(f"Unexpected daily-activity shape for {day}.") from exc


async def fetch_all_daily_activity(
    client: NeetCodeClient,
    days: list[str],
    *,
    errors_out: dict[str, NeetCodeError] | None = None,
) -> tuple[dict[str, DailyActivity], dict[str, str]]:
    """Fetch every day's activity concurrently.

    Returns (activity, failures): `failures` maps day -> short error message. One bad
    day never aborts the rest. When `errors_out` is provided, each day's exception is
    recorded there as well so callers can inspect error types and HTTP status codes.
    """

    async def one(day: str):
        try:
            return day, await fetch_daily_activity(client, day), None
        except NeetCodeError as exc:
            return day, None, exc

    activity: dict[str, DailyActivity] = {}
    failures: dict[str, str] = {}
    for day, result, exc in await asyncio.gather(*(one(d) for d in days)):
        if result is not None:
            activity[day] = result
        else:
            failures[day] = str(exc) or "unknown error"
            if errors_out is not None and exc is not None:
                errors_out[day] = exc
    return activity, failures


async def fetch_catalog(client: NeetCodeClient) -> dict[str, CatalogEntry]:
    """Public problem catalog, one request. Failing here is non-fatal upstream."""
    raw = await client.get_problem_catalog()
    catalog: dict[str, CatalogEntry] = {}
    for problem_id, entry in raw.items():
        try:
            catalog[str(problem_id)] = CatalogEntry.model_validate(entry or {})
        except ValidationError:
            continue  # one malformed entry never breaks the catalog
    return catalog
