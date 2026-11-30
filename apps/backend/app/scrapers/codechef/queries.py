"""Every CodeChef URL the adapter uses, in one place.

CodeChef has no supported public API. The adapter reads two public things:
  * the profile page  /users/<handle>  (HTML with JSON embedded in <script> tags)
  * the recent-submissions endpoint  /recent/user  (JSON wrapping an HTML table)
Both are undocumented and can change; keep URL knowledge here only.
"""

from datetime import timedelta, timezone
from urllib.parse import quote

BASE_URL = "https://www.codechef.com"

RECENT_SUBMISSIONS_PATH = "/recent/user"

# CodeChef shows times in IST (verified: contest-window check, 77/77 submissions).
SITE_TIMEZONE = timezone(timedelta(hours=5, minutes=30))


def profile_path(handle: str) -> str:
    return f"/users/{quote(handle, safe='')}"


def profile_url(handle: str) -> str:
    return BASE_URL + profile_path(handle)


def recent_submissions_params(handle: str, page: int) -> dict[str, str | int]:
    return {"page": page, "user_handle": handle}


def problem_url(code: str) -> str:
    return f"{BASE_URL}/problems/{quote(code, safe='')}"