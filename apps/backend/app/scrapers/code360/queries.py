"""All Code360 fetch routines. If Code360 changes anything, this is the only file to edit.

Endpoints (all cookie-authenticated, same-origin, and every URL needs `naukri_request=true`):

  * auth_details       - who am I (name + profile uuid)
  * view_solved_problems - the distinct solved-problem ledger, 10 rows per page
  * problem_detail     - problem_id, difficulty and topics for one offering
  * submission/list    - every attempt on one problem (needs offering_id AND problem_id)
"""

import asyncio
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

from pydantic import ValidationError

from app.scrapers.code360.client import Code360Client
from app.scrapers.code360.exceptions import (
    AuthenticationError,
    Code360Error,
    ResponseParsingError,
)
from app.scrapers.code360.models import (
    Identity,
    ProblemDetail,
    RawSubmission,
    SolvedEntry,
    SolvedPage,
)

API = "https://www.naukri.com/code360/api"
AUTH_DETAILS_URL = f"{API}/v2/users/auth_details"
SOLVED_PROBLEMS_URL = f"{API}/v3/public_section/profile/view_solved_problems"
PROBLEM_DETAIL_URL = f"{API}/v3/public_section/problem_detail"
SUBMISSIONS_URL = f"{API}/v3/public_section/submission/list"

MAX_PAGES = 100


def _url(base: str, **params: object) -> str:
    """Append the gateway params Code360 requires on every call."""
    query = {
        **params,
        "request_differentiator": str(int(time.time() * 1000)),
        "app_context": "publicsection",
        "naukri_request": "true",
    }
    return f"{base}?{urlencode(query)}"


def _data(body: object, what: str) -> object:
    if not isinstance(body, dict) or body.get("status") != 200:
        raise ResponseParsingError(f"Unexpected Code360 {what} response.")
    return body.get("data")


async def fetch_identity(client: Code360Client) -> Identity:
    body = await client.get_json(_url(AUTH_DETAILS_URL), "auth details")
    data = _data(body, "auth details")
    try:
        identity = Identity.model_validate(data)
    except (TypeError, ValidationError) as exc:
        raise ResponseParsingError("Unexpected Code360 auth details shape.") from exc
    if not identity.uuid:
        raise AuthenticationError("Code360 auth details returned no profile uuid; cookies invalid.")
    return identity


async def fetch_solved_page(client: Code360Client, page: int) -> SolvedPage:
    body = await client.get_json(
        _url(SOLVED_PROBLEMS_URL, page=str(page)), f"solved problems page {page}"
    )
    try:
        return SolvedPage.model_validate(_data(body, "solved problems"))
    except (TypeError, ValidationError) as exc:
        raise ResponseParsingError("Unexpected Code360 solved problems shape.") from exc


async def fetch_all_solved(client: Code360Client) -> tuple[list[SolvedEntry], int | None, bool]:
    """Every solved problem (deduped by offering), expected total, and whether MAX_PAGES capped it."""
    first = await fetch_solved_page(client, 1)
    entries = list(first.problem_submissions)
    truncated = bool(first.total_pages and first.total_pages > MAX_PAGES)
    total_pages = min(first.total_pages or 1, MAX_PAGES)
    for page in range(2, total_pages + 1):
        entries.extend((await fetch_solved_page(client, page)).problem_submissions)

    # Page drift can repeat a row; one solved problem must stay one entry.
    seen: set[int] = set()
    unique: list[SolvedEntry] = []
    for entry in entries:
        if entry.offering_id not in seen:
            seen.add(entry.offering_id)
            unique.append(entry)
    return unique, first.total_entries, truncated


async def fetch_problem_detail(client: Code360Client, offering_id: int) -> ProblemDetail:
    # `_{offering_id}` resolves any offering without knowing its name-derived slug.
    body = await client.get_json(
        _url(PROBLEM_DETAIL_URL, slug=f"_{offering_id}", list_slug="", challenge_slug="",
             onboarding_required="false"),
        f"problem detail {offering_id}",
    )
    try:
        return ProblemDetail.model_validate(_data(body, "problem detail"))
    except (TypeError, ValidationError) as exc:
        raise ResponseParsingError("Unexpected Code360 problem detail shape.") from exc


async def fetch_submissions(
    client: Code360Client, offering_id: int, problem_id: int
) -> list[RawSubmission]:
    body = await client.get_json(
        _url(SUBMISSIONS_URL, offering_id=str(offering_id), problem_id=str(problem_id)),
        f"submissions of {offering_id}",
    )
    data = _data(body, "submission list")
    if not isinstance(data, dict) or "submissions" not in data:
        raise ResponseParsingError(
            f"Unexpected Code360 submission list shape for {offering_id}."
        )
    try:
        return [RawSubmission.model_validate(item) for item in (data["submissions"] or [])]
    except (TypeError, ValidationError) as exc:
        raise ResponseParsingError(
            f"Unexpected Code360 submission list shape for {offering_id}."
        ) from exc


@dataclass
class ProblemBundle:
    """What one solved problem yielded: its detail, its attempts, and any short error."""

    offering_id: int
    detail: ProblemDetail | None = None
    submissions: list[RawSubmission] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


async def fetch_problem_bundle(client: Code360Client, entry: SolvedEntry) -> ProblemBundle:
    """Open one problem's detail, then its submissions page. One failure never aborts the rest,
    except an auth failure, which means the whole session is dead and must fail the run."""
    bundle = ProblemBundle(entry.offering_id)
    try:
        bundle.detail = await fetch_problem_detail(client, entry.offering_id)
    except AuthenticationError:
        raise
    except Code360Error as exc:
        bundle.errors.append(f"detail: {exc}")
        return bundle

    problem = bundle.detail.offerable.problem if bundle.detail.offerable else None
    if problem is None:
        bundle.errors.append("detail: problem payload missing")
        return bundle

    try:
        bundle.submissions = await fetch_submissions(
            client, entry.offering_id, problem.id
        )
    except AuthenticationError:
        raise
    except Code360Error as exc:
        bundle.errors.append(f"submissions: {exc}")
    return bundle


async def fetch_all_bundles(
    client: Code360Client, entries: list[SolvedEntry]
) -> list[ProblemBundle]:
    return list(await asyncio.gather(*(fetch_problem_bundle(client, e) for e in entries)))