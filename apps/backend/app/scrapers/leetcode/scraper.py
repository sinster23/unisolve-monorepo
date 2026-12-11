"""LeetCode adapter: coordinates client, queries, response models and normalizer.

Full builds and rebuilds fetch BOTH paginated histories -- the solved-problem list and
the authenticated submission history -- with up to LEETCODE_CONCURRENCY (default 4)
page requests in flight; a transient page failure is retried with a linear backoff
(5 s, 10 s, 15 s, ...). Incremental crawling: with a stored snapshot present, the
solved-problems walk stops once it reaches a problem whose lastSubmittedAt is not newer
than the newest stored problem's lastSubmittedAt, and the submission-history walk stops
once it reaches a submission older than the newest stored submitted_at (after taking the
rows the profile's total-submission count implies are new); those delta walks are
sequential, because each page reveals only where the next one begins. Only newer
problems/submissions are fetched and merged; a stored history that is shorter than the
profile's totals is healed with a full walk in the same refresh. System-side verdicts
(Timeout, Internal Error) are dropped from the submission history entirely: LeetCode's
profile totals exclude them, so dropping them keeps the stored count equal to the
reported total.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import partial
from typing import Any, Awaitable, Callable, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
)
from app.scrapers.leetcode import normalizer, queries
from app.scrapers.leetcode.client import LeetCodeClient
from app.scrapers.leetcode.exceptions import (
    APIError,
    AuthenticationError,
    ConfigurationError,
    LeetCodeError,
    RequestError,
    ResponseParsingError,
    SessionOwnerMismatchError,
    UserNotFoundError,
)
from app.scrapers.leetcode.models import (
    CalendarResponse,
    ContestResponse,
    MatchedUser,
    ProfileResponse,
    RecentSubmission,
    SolvedProblemsPage,
    SolvedProblemsResponse,
    SolvedQuestion,
    SubmissionListPage,
    SubmissionListResponse,
    UserCalendar,
    UserStatusResponse,
)
from app.storage.exceptions import SnapshotCorruptedError

M = TypeVar("M", bound=BaseModel)

PROGRESS_REFERER = "https://leetcode.com/progress/"
SUBMISSIONS_REFERER = "https://leetcode.com/submissions/"

_EPOCH = datetime.min.replace(tzinfo=timezone.utc)

# Transient page-fetch failures (timeouts, transport errors, HTTP 429/5xx) are retried
# with a linear backoff: 5 s, then 10 s, then 15 s. Authentication and GraphQL errors
# fail immediately -- retrying them cannot succeed.
_PAGE_BACKOFF_SECONDS = 5.0
_PAGE_MAX_ATTEMPTS = 4  # the first try plus 3 retries

logger = logging.getLogger(__name__)


@dataclass
class SolvedProblemsFetch:
    """Result of paginating the solved-problem list."""

    questions: list[SolvedQuestion]
    total_reported: int | None
    complete: bool  # False => `questions` is only part of the history
    warnings: list[str] = field(default_factory=list)


@dataclass
class SubmissionsFetch:
    """Result of paginating the submission history."""

    submissions: list[RecentSubmission]
    complete: bool  # False => `submissions` is only part of the history
    warnings: list[str] = field(default_factory=list)


@dataclass
class CrawlPlan:
    """How to walk the solved-problem history, and how the result relates to the stored snapshot."""

    full: bool  # walk the whole history (first run / account change / heal)
    merge_previous: bool  # merge the walk into the stored snapshot
    previous: PlatformData | None
    marker: datetime | None  # newest stored problem's lastSubmittedAt; None => no marker
    warning: str | None = None


class LeetCodeScraper:
    platform = "leetcode"
    storage_key = "leetcode"

    def __init__(
        self,
        client: LeetCodeClient | None = None,
        settings: Settings | None = None,
        *,
        page_size: int = 100,
        page_delay: float = 0.5,
        max_pages: int | None = None,
        concurrency: int | None = None,
        page_backoff: float = _PAGE_BACKOFF_SECONDS,
        store: Any | None = None,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or LeetCodeClient(self._settings)
        self._page_size = page_size
        self._page_delay = page_delay
        # Safety cap for the SEQUENTIAL (incremental) walks only. A full rebuild walks
        # as far as the history goes -- there is no page budget on it.
        self._max_pages = max_pages
        # Full rebuilds fetch pages with at most this many requests in flight
        # (LEETCODE_CONCURRENCY, default 4).
        if concurrency is None:
            concurrency = self._settings.leetcode_concurrency
        self._concurrency = max(1, int(concurrency))
        self._page_semaphore = asyncio.Semaphore(self._concurrency)
        # Transient page failures retry with a linear backoff: 5 s, 10 s, 15 s, ...
        self._page_backoff = page_backoff
        self._sleep = asyncio.sleep  # injection seam for the tests
        self._store = store
        self._owns_store = store is None

    async def __aenter__(self) -> "LeetCodeScraper":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.close()
        if self._owns_store and self._store is not None:
            await self._store.close()

    # ---- storage (the only allowed previous-snapshot source) ---------------------
    async def _previous_snapshot(self) -> PlatformData | None:
        """The stored snapshot via the storage layer, or None on the first run.

        Corrupted snapshots degrade to a full crawl with a logged warning; storage
        and network errors propagate so stored data is never overwritten.
        """
        if self._store is None:
            from app.storage import GistStore

            self._store = GistStore(settings=self._settings)
        try:
            return await self._store.load(self.storage_key)
        except SnapshotCorruptedError as exc:
            logger.warning(
                "Stored LeetCode snapshot is unreadable (%s); doing a full crawl.", exc
            )
            return None

    # ---- planning ----------------------------------------------------------------
    @staticmethod
    def _marker(previous: PlatformData) -> datetime | None:
        """Incremental watermark: the newest stored problem's last_submitted_at.

        Uses max() rather than relying on sort order, so it is correct even if the
        stored snapshot is ever unsorted.
        """
        return max(
            (p.last_submitted_at for p in previous.solved_problems if p.last_submitted_at is not None),
            default=None,
        )

    @staticmethod
    def _submission_marker(previous: PlatformData) -> datetime | None:
        """Incremental watermark: the newest stored submission's submitted_at.

        Uses max() rather than the first row, so it is correct even if the stored
        history is ever unsorted. None when nothing is stored (walk the whole history).
        """
        return max(
            (s.submitted_at for s in previous.recent_submissions if s.submitted_at is not None),
            default=None,
        )

    @staticmethod
    def _plan(previous: PlatformData | None, handle: str) -> CrawlPlan:
        """Walk the whole history, or resume after the stored last_submitted_at marker.

        Only a COMPLETE, non-failed stored snapshot is safe to resume from.
        """
        if previous is None:
            return CrawlPlan(True, False, None, None)

        if (previous.username or "").casefold() != handle.casefold():
            return CrawlPlan(
                True,
                False,
                previous,
                None,
                f"stored snapshot belongs to {previous.username!r}, not {handle!r}: "
                "fetching every page and ignoring the stored data",
            )

        meta = previous.metadata
        # A PARTIAL snapshot can be stored with no failed section (ALLOW_PARTIAL_SNAPSHOTS:
        # a capped full walk), but its history is truncated, so resuming from its newest
        # marker and stamping COMPLETE would freeze the gap. Only a COMPLETE snapshot (and
        # no failed solved-problems/submissions section) is safe to resume from.
        broken = meta.solved_problems_status != CollectionStatus.COMPLETE or any(
            s in ("profile", "solved_problems", "recent_submissions")
            for s in meta.failed_sections
        )
        if broken:
            return CrawlPlan(
                True,
                True,
                previous,
                None,  # full crawl: no marker, so we walk the entire history
                "previous snapshot was incomplete (failed sections or partial history): "
                "fetching every page to heal it",
            )

        marker = LeetCodeScraper._marker(previous)
        if marker is None:
            return CrawlPlan(
                True,
                True,
                previous,
                None,
                "stored snapshot has no problem marker (empty history): "
                "fetching every page to heal it",
            )

        return CrawlPlan(
            False,
            True,
            previous,
            marker,
            f"incremental fetch: resuming after the newest stored problem ({marker.isoformat()})",
        )

    @staticmethod
    def _short_of_total(data: PlatformData) -> bool:
        """True when the solved list holds fewer problems than the profile's "Total Solved".

        total_solved is the authoritative profile count, so a short list means the stored
        history is missing problems (a delta walk can never see below the marker).
        """
        total = data.statistics.total_solved if data.statistics else None
        return total is not None and len(data.solved_problems) < total

    @staticmethod
    def _short_of_submissions(data: PlatformData) -> bool:
        """True when the submission history holds fewer rows than the profile's total.

        total_submissions is the authoritative profile count ("Total Submissions" on the
        profile page), so a short list means the stored history is missing older submissions
        below the marker (a delta walk can never see them).
        """
        total = data.statistics.total_submissions if data.statistics else None
        return total is not None and len(data.recent_submissions) < total

    # ---- helpers ----------------------------------------------------------------
    async def _query(
        self,
        query: str,
        model: type[M],
        variables: dict | None = None,
        *,
        what: str,
        authenticated: bool = False,
        referer: str | None = None,
    ) -> M:
        data = await self._client.execute(query, variables, authenticated, referer)
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            raise ResponseParsingError(f"Unexpected LeetCode response shape for {what}.") from exc

    @staticmethod
    def _raise_if_user_missing(exc: APIError) -> None:
        if any("does not exist" in m.lower() for m in exc.messages):
            raise UserNotFoundError("LeetCode user was not found.") from exc

    # ---- public fetchers --------------------------------------------------------
    async def fetch_profile(self, username: str) -> MatchedUser:
        try:
            response = await self._query(
                queries.PROFILE_QUERY, ProfileResponse, {"username": username}, what="profile"
            )
        except APIError as exc:
            self._raise_if_user_missing(exc)
            raise
        if response.matched_user is None:
            raise UserNotFoundError(f"LeetCode user '{username}' was not found.")
        return response.matched_user

    async def fetch_calendar(self, username: str, year: int | None = None) -> UserCalendar:
        year = year or datetime.now(timezone.utc).year
        try:
            response = await self._query(
                queries.CALENDAR_QUERY,
                CalendarResponse,
                {"username": username, "year": year},
                what="calendar",
            )
        except APIError as exc:
            self._raise_if_user_missing(exc)
            raise
        if response.matched_user is None:
            raise UserNotFoundError(f"LeetCode user '{username}' was not found.")
        if response.matched_user.user_calendar is None:
            raise ResponseParsingError("LeetCode response had no userCalendar.")
        return response.matched_user.user_calendar

    async def fetch_contest(self, username: str) -> ContestResponse:
        """Current contest rating plus per-contest history (public, no login)."""
        try:
            return await self._query(
                queries.CONTEST_QUERY, ContestResponse, {"username": username}, what="contest"
            )
        except APIError as exc:
            self._raise_if_user_missing(exc)
            raise

    # ---- authenticated: solved problems -----------------------------------------
    async def _session_username(self) -> str:
        """The username owning the configured session (from userStatus).

        Raises AuthenticationError when the session is not signed in."""
        response = await self._query(
            queries.USER_STATUS_QUERY,
            UserStatusResponse,
            what="session status",
            authenticated=True,
            referer=PROGRESS_REFERER,
        )
        status = response.user_status
        if status is None or not status.is_signed_in:
            raise AuthenticationError(
                "LeetCode reports the configured session is not signed in. "
                "Check LEETCODE_USERNAME/LEETCODE_PASSWORD or refresh LEETCODE_SESSION and LEETCODE_CSRF_TOKEN."
            )
        name = (status.username or "").strip()
        if not name:
            # Signed in but LeetCode named no owner: a broken response, not a
            # configuration problem.
            raise ResponseParsingError(
                "LeetCode reports the session is signed in but did not provide its username."
            )
        return name

    async def _verify_session_owner(self, username: str) -> None:
        """userProgressQuestionList has no username argument: it returns the data
        of whoever owns the session. Never label it with a different username."""
        owner = await self._session_username()
        if owner.casefold() != username.casefold():
            raise SessionOwnerMismatchError(
                f"The configured session belongs to '{owner}', not '{username}'. "
                "Solved problems can only be fetched for the session owner."
            )

    async def _fetch_solved_page(self, skip: int) -> SolvedProblemsPage:
        response = await self._query(
            queries.SOLVED_PROBLEMS_QUERY,
            SolvedProblemsResponse,
            {"filters": {"questionStatus": "SOLVED", "skip": skip, "limit": self._page_size}},
            what="solved problems",
            authenticated=True,
            referer=PROGRESS_REFERER,
        )
        if response.user_progress_question_list is None:
            raise AuthenticationError(
                "LeetCode returned no solved-problem data; the session is likely invalid or expired."
            )
        return response.user_progress_question_list

    # ---- page fetching: retry with backoff, and the parallel full walk -----------
    async def _fetch_page_with_retry(
        self, offset: int, fetch: Callable[[], Awaitable[M]], what: str
    ) -> M:
        """One page request, retried on transient failures with a linear backoff.

        Timeouts, transport errors and HTTP 429/5xx (all RequestError) are retried
        after 5 s, 10 s, 15 s, ...; authentication and GraphQL errors fail immediately
        because retrying them cannot succeed. The semaphore keeps at most
        `concurrency` requests in flight across every walk.
        """
        attempt = 1
        while True:
            try:
                async with self._page_semaphore:
                    return await fetch()
            except RequestError as exc:
                if attempt >= _PAGE_MAX_ATTEMPTS:
                    raise
                delay = self._page_backoff * attempt
                logger.warning(
                    "LeetCode %s at offset %d failed (%s); retry %d/%d in %g s",
                    what,
                    offset,
                    exc,
                    attempt + 1,
                    _PAGE_MAX_ATTEMPTS,
                    delay,
                )
                await self._sleep(delay)
                attempt += 1

    async def _walk_pages_full(
        self,
        *,
        what: str,
        fetch: Callable[[int], Awaitable[M]],
        stride_of: Callable[[M], int],
        on_page: Callable[[M, int], int | None],
        spec_limit: Callable[[int], int | None] | None = None,
        fail_fast: bool = False,
    ) -> tuple[bool, list[str]]:
        """Fetch a COMPLETE page history with up to `concurrency` pages in flight.

        The offset of the page after `offset` is only revealed when that page
        returns (offset + the rows it brought), so the reveal chain alone would
        keep a single request in flight. To fill the remaining slots the walk also
        requests stride-aligned offsets speculatively, `stride` being the first
        page's row count; a speculative result is trusted only once its offset has
        been revealed by an earlier page, and is buffered (then dropped) otherwise.
        Speculation can therefore waste a request but never corrupt the data, and
        the walk is correct whatever page size the server actually uses. For the
        solved-problem walk `spec_limit` caps the speculated offsets at the page
        count implied by totalNum.

        `on_page(page, offset)` collects the page's rows and returns the next
        offset to reveal, or None to stop revealing (the end of the history, or an
        anomaly, at that offset). No page beyond that offset is processed. Returns
        (failed, warnings): failed=True when a page the reveal chain needed -- at or
        before the discovered end of the history -- exhausted its retries and was
        never fetched successfully, so the caller's result is incomplete; a
        speculative failure the chain jumped over, or one beyond the end, is dropped.
        A failure of the FIRST page always re-raises, and `fail_fast` turns any later
        failure into a RequestError -- mirroring the sequential walks, so a gapped
        window is never merged.
        """
        in_flight: dict[asyncio.Task, int] = {}
        known: set[int] = {0}  # every offset ever spawned, buffered or processed
        revealed: set[int] = {0}
        buffered: dict[int, M] = {}  # speculative results waiting for their reveal
        warnings: list[str] = []
        failures: dict[int, LeetCodeError] = {}
        stride: int | None = None
        spec_next: int | None = None
        stop_offset: int | None = None
        stalled = False  # a page failed: stop speculating until the gap is resolved

        def spawn(offset: int) -> None:
            known.add(offset)
            in_flight[asyncio.create_task(self._page_task(fetch, offset, what))] = offset

        def speculate() -> None:
            nonlocal spec_next
            if stride is None or stalled:
                return
            assert spec_next is not None  # set together with stride
            while len(in_flight) < self._concurrency:
                if stop_offset is not None and spec_next > stop_offset:
                    return
                if spec_limit is not None:
                    limit = spec_limit(stride)
                    if limit is not None and spec_next > limit:
                        return
                if spec_next in known:
                    spec_next += stride
                    continue
                spawn(spec_next)
                spec_next += stride

        def process(offset: int, page: M) -> None:
            nonlocal stop_offset, stride, spec_next
            while True:
                if stride is None:
                    stride = max(1, stride_of(page))
                    spec_next = offset + stride
                next_offset = on_page(page, offset)
                if next_offset is None:
                    if stop_offset is None or offset < stop_offset:
                        stop_offset = offset
                    return
                revealed.add(next_offset)
                if next_offset in buffered:
                    page, offset = buffered.pop(next_offset), next_offset
                    continue
                if next_offset in known:  # already in flight (speculative) or processed
                    return
                spawn(next_offset)
                return

        spawn(0)
        while in_flight:
            done, _ = await asyncio.wait(set(in_flight), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                offset = in_flight.pop(task)
                page, exc = task.result()
                if stop_offset is not None and offset > stop_offset:
                    continue  # a page beyond the end of the history (even a failed one)
                if exc is not None:
                    if offset == 0:
                        await self._cancel_pages(in_flight)
                        raise exc
                    known.discard(offset)  # a later reveal may fetch this offset again
                    stalled = True
                    if fail_fast and offset in revealed:
                        # The reveal chain needed this page: a real gap, never merge it.
                        await self._cancel_pages(in_flight)
                        raise RequestError(
                            f"Fetching LeetCode {what} at offset {offset} failed ({exc}); "
                            "the stored LeetCode data was not modified."
                        ) from exc
                    # A speculative failure may turn out to be past the end of the
                    # history, which is not known yet: defer the verdict to the end of
                    # the walk, and clear it if the offset is later fetched.
                    failures[offset] = exc
                    continue
                failures.pop(offset, None)  # a failed offset that later succeeded
                if offset in revealed:
                    process(offset, page)
                else:
                    buffered[offset] = page  # trusted once its reveal arrives
            speculate()
        # A failure still counts only if the reveal chain needed the page (a
        # speculative offset the chain jumped over is irrelevant) at or before the
        # discovered end of the history, and only if it was never recovered.
        real_failures = {
            offset: exc
            for offset, exc in failures.items()
            if offset in revealed and (stop_offset is None or offset <= stop_offset)
        }
        if real_failures and fail_fast:
            offset = min(real_failures)
            raise RequestError(
                f"Fetching LeetCode {what} at offset {offset} failed "
                f"({real_failures[offset]}); the stored LeetCode data was not modified."
            ) from real_failures[offset]
        failed = bool(real_failures)
        warnings.extend(
            f"Fetching {what} at offset {offset} failed: {exc}"
            for offset, exc in sorted(real_failures.items())
        )
        return failed, warnings

    async def _page_task(
        self, fetch: Callable[[int], Awaitable[M]], offset: int, what: str
    ) -> tuple[M | None, LeetCodeError | None]:
        """Fetch one page for the parallel walk; the error is returned, not raised."""
        try:
            return await self._fetch_page_with_retry(offset, partial(fetch, offset), what), None
        except LeetCodeError as exc:
            return None, exc

    @staticmethod
    async def _cancel_pages(in_flight: dict[asyncio.Task, int]) -> None:
        for task in in_flight:
            task.cancel()
        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)

    async def fetch_solved_problems(
        self, username: str, marker: datetime | None = None, *, fail_fast: bool = False
    ) -> SolvedProblemsFetch:
        """Fetch the solved-problem list.

        Without a marker (first run / heal / account change) the WHOLE list is
        walked with up to `concurrency` page requests in flight, as far as the
        history goes. With a marker (incremental run) the walk is sequential:
        pages are fetched one at a time and it stops once it reaches a problem
        whose lastSubmittedAt is strictly older than the marker (so multiple
        problems sharing the marker's timestamp are all fetched).

        `fail_fast`: on an incremental run, raise when a later page fails or the
        walk is capped (`max_pages` set), so a gapped window is never merged into
        the stored snapshot.

        Raises if nothing could be fetched (auth/config/first-page errors). If a
        later page fails, returns what was retrieved with complete=False.
        """
        await self._verify_session_owner(username)

        if marker is None:
            return await self._fetch_solved_problems_full(fail_fast=fail_fast)

        collected: list[SolvedQuestion] = []
        seen: set[str] = set()
        warnings: list[str] = []
        total: int | None = None
        skip = 0
        pages = 0
        complete = False
        reached_marker = False

        while True:
            if self._max_pages is not None and pages >= self._max_pages:
                warnings.append(f"Stopped after {pages} pages (page budget).")
                if fail_fast:
                    raise RequestError(
                        f"LeetCode solved-problems page budget ({self._max_pages}) exhausted; "
                        "the stored LeetCode data was not modified."
                    )
                break
            try:
                page = await self._fetch_page_with_retry(
                    skip, partial(self._fetch_solved_page, skip), "solved problems"
                )
            except LeetCodeError as exc:
                if pages == 0:
                    raise
                if fail_fast:
                    raise RequestError(
                        f"Fetching LeetCode solved problems at offset {skip} failed ({exc}); "
                        "the stored LeetCode data was not modified."
                    ) from exc
                warnings.append(f"Fetching solved problems at offset {skip} failed: {exc}")
                break
            pages += 1

            if total is not None and page.total_num != total:
                warnings.append(
                    f"totalNum changed during pagination ({total} -> {page.total_num})."
                )
            total = page.total_num

            new_items = 0
            for question in page.questions:
                key = question.title_slug
                if key in seen:
                    continue
                # Incremental stop: questions are ordered by lastSubmittedAt descending.
                # Use strict inequality so problems sharing the marker's timestamp are fetched.
                if marker is not None and question.last_submitted_at is not None:
                    if question.last_submitted_at < marker:
                        reached_marker = True
                        break
                seen.add(key)
                collected.append(question)
                new_items += 1
            if reached_marker:
                complete = True
                break
            if new_items < len(page.questions):
                warnings.append("Duplicate problems were returned across pages and ignored.")

            skip += len(page.questions)

            if len(collected) >= total:
                complete = True
                break
            if not page.questions:
                warnings.append("LeetCode returned an empty page before all problems were fetched.")
                break
            if new_items == 0:
                warnings.append("LeetCode returned a page with no new problems; stopped.")
                break
            if self._page_delay:
                await asyncio.sleep(self._page_delay)

        if not complete:
            warnings.append(
                f"Solved-problem list is INCOMPLETE ({len(collected)} of {total} retrieved)."
            )
        return SolvedProblemsFetch(collected, total, complete, list(dict.fromkeys(warnings)))

    async def _fetch_solved_problems_full(self, *, fail_fast: bool) -> SolvedProblemsFetch:
        """Walk the WHOLE solved-problem list with concurrent page requests.

        There is no page budget: the walk runs as far as the history goes. It ends
        when the collected problems reach totalNum, or when a page comes back empty
        (an anomaly: it stops with an INCOMPLETE warning). The speculated page
        offsets never go beyond the page count implied by totalNum.
        """
        collected: list[SolvedQuestion] = []
        seen: set[str] = set()
        warnings: list[str] = []
        complete = False
        total: int | None = None

        def on_page(page: SolvedProblemsPage, offset: int) -> int | None:
            nonlocal complete, total
            if total is not None and page.total_num != total:
                warnings.append(
                    f"totalNum changed during pagination ({total} -> {page.total_num})."
                )
            total = page.total_num
            new_slugs = {q.title_slug for q in page.questions} - seen
            seen.update(new_slugs)
            collected.extend(page.questions)
            if len(seen) >= total:
                complete = True
                return None
            if not page.questions:
                warnings.append(
                    "LeetCode returned an empty page before all problems were fetched."
                )
                return None
            if not new_slugs:
                # Every row repeated one already collected: the server is repeating
                # itself, so stop rather than walk a chain that can never reach totalNum.
                warnings.append("LeetCode returned a page with no new problems; stopped.")
                return None
            return offset + len(page.questions)

        def spec_limit(stride: int) -> int | None:
            if total is None:
                return None
            pages = (total + stride - 1) // stride
            return (pages - 1) * stride  # the last page's offset; beyond it is past the end

        failed, walk_warnings = await self._walk_pages_full(
            what="solved problems",
            fetch=self._fetch_solved_page,
            stride_of=lambda page: len(page.questions),
            on_page=on_page,
            spec_limit=spec_limit,
            fail_fast=fail_fast,
        )
        warnings.extend(walk_warnings)
        if failed:
            complete = False
        if len(collected) > len(seen):
            warnings.append("Duplicate problems were returned across pages and ignored.")
        if not complete:
            warnings.append(
                f"Solved-problem list is INCOMPLETE ({len(seen)} of {total} retrieved)."
            )
        return SolvedProblemsFetch(collected, total, complete, list(dict.fromkeys(warnings)))

    # ---- authenticated: submission history --------------------------------------
    async def _fetch_submission_page(self, offset: int) -> SubmissionListPage:
        response = await self._query(
            queries.SUBMISSION_LIST_QUERY,
            SubmissionListResponse,
            {"offset": offset, "limit": self._page_size, "questionSlug": ""},
            what="submission history",
            authenticated=True,
            referer=SUBMISSIONS_REFERER,
        )
        if response.submission_list is None:
            raise AuthenticationError(
                "LeetCode returned no submission history; the session is likely invalid or expired."
            )
        return response.submission_list

    async def fetch_submissions(
        self,
        marker: datetime | None = None,
        *,
        want: int | None = None,
        fail_fast: bool = False,
    ) -> SubmissionsFetch:
        """Fetch the SIGNED-IN user's submission history.

        The server returns at most 20 rows per request and ignores a larger `limit`,
        so pages advance by the number of rows returned and the history ends where a
        page reports no `hasNext`.

        Without a marker (first run / heal / account change) the WHOLE history is
        walked with up to `concurrency` page requests in flight, as far as the
        history goes -- there is no page budget. With a marker (incremental run)
        the walk is sequential: pages are fetched one at a time and it stops once
        it reaches a submission strictly older than the marker (so submissions
        sharing the marker's instant are all fetched).

        System-side verdicts (Timeout / Internal Error) are skipped on every walk: they are
        never returned, never stored, and never counted toward `want`.

        `want`: the number of NEWER submissions the profile's total-submission count
        implies (profile total minus the stored count). The delta walk stops after that
        many rows. A non-positive value means the counts already agree, so nothing is
        fetched -- immediately, marker or not. On a full walk a positive `want` is
        ignored: the walk goes as far as the history goes.

        `fail_fast`: on an incremental run, raise when a later page fails or the walk is
        capped, so a gapped window is never merged into the stored snapshot.
        """
        if want is not None and want <= 0:
            # The profile total and the stored count already agree: nothing new to fetch.
            return SubmissionsFetch([], True)

        if marker is None:
            return await self._fetch_submissions_full(fail_fast=fail_fast)

        collected: list[RecentSubmission] = []
        seen: set[str] = set()
        warnings: list[str] = []
        offset = 0
        pages = 0
        complete = False
        reached_end = False

        while True:
            if self._max_pages is not None and pages >= self._max_pages:
                warnings.append(f"Stopped after {pages} pages (page budget).")
                if fail_fast:
                    raise RequestError(
                        f"LeetCode submissions page budget ({self._max_pages}) exhausted; "
                        "the stored LeetCode data was not modified."
                    )
                break
            try:
                page = await self._fetch_page_with_retry(
                    offset, partial(self._fetch_submission_page, offset), "submissions"
                )
            except LeetCodeError as exc:
                if pages == 0:
                    raise
                if fail_fast:
                    raise RequestError(
                        f"Fetching LeetCode submissions at offset {offset} failed ({exc}); "
                        "the stored LeetCode data was not modified."
                    ) from exc
                warnings.append(f"Fetching submissions at offset {offset} failed: {exc}")
                break
            pages += 1

            rows = page.submissions
            if not rows:
                if page.has_next:
                    # An empty page that promises more is a server anomaly: stop rather
                    # than loop, and leave the result marked incomplete.
                    warnings.append(
                        "LeetCode returned an empty submission page at offset "
                        f"{offset} with more pages promised."
                    )
                    break
                reached_end = True
                break

            stopped_at_marker = False
            for row in rows:
                # Incremental stop: rows are newest-first. A row strictly older than the
                # marker means we have reached the stored data; a row sharing the marker's
                # instant is still fetched (deduped by id on merge).
                submitted_at = normalizer.unix_to_datetime(row.timestamp)
                if marker is not None and submitted_at is not None and submitted_at < marker:
                    stopped_at_marker = True
                    break
                # Timeout / Internal Error are system-side failures LeetCode's own totals
                # exclude. Skip them entirely -- never stored, and never counted toward
                # `want`: an ignored row newer than the marker must not consume a delta slot
                # and let a real submission behind it be missed.
                if normalizer.is_ignored_submission(row.status_display):
                    continue
                if row.id in seen:
                    continue
                seen.add(row.id)
                collected.append(row)
                if want is not None and len(collected) >= want:
                    break

            if stopped_at_marker or (want is not None and len(collected) >= want):
                complete = True
                break

            offset += len(rows)
            if not page.has_next:
                reached_end = True
                break
            if self._page_delay:
                await asyncio.sleep(self._page_delay)

        if reached_end:
            complete = True
        if not complete:
            warnings.append(f"Submission history is INCOMPLETE ({len(collected)} retrieved).")
        collected.sort(
            key=lambda r: normalizer.unix_to_datetime(r.timestamp) or _EPOCH, reverse=True
        )
        return SubmissionsFetch(collected, complete, list(dict.fromkeys(warnings)))

    async def _fetch_submissions_full(self, *, fail_fast: bool) -> SubmissionsFetch:
        """Walk the WHOLE submission history with concurrent page requests.

        There is no page budget: the walk runs as far as the history goes, ending
        only when a page reports no `hasNext`. Ignored verdicts (Timeout /
        Internal Error) are dropped here as well.
        """
        collected: list[RecentSubmission] = []
        seen: set[str] = set()
        warnings: list[str] = []
        complete = False

        def on_page(page: SubmissionListPage, offset: int) -> int | None:
            nonlocal complete
            rows = page.submissions
            if not rows:
                if page.has_next:
                    warnings.append(
                        "LeetCode returned an empty submission page at offset "
                        f"{offset} with more pages promised."
                    )
                else:
                    # A page past the end of the history (or an empty history).
                    complete = True
                return None
            fresh_rows = 0
            ignored_rows = 0
            for row in rows:
                if normalizer.is_ignored_submission(row.status_display):
                    ignored_rows += 1
                    continue
                if row.id in seen:
                    continue
                seen.add(row.id)
                collected.append(row)
                fresh_rows += 1
            if fresh_rows == 0 and ignored_rows < len(rows):
                # Every row was a duplicate of one already collected: the server is
                # repeating itself, so stop rather than loop forever.
                warnings.append(
                    f"LeetCode returned a page with no new submissions at offset {offset}; stopped."
                )
                return None
            if not page.has_next:
                complete = True
                return None
            return offset + len(rows)

        failed, walk_warnings = await self._walk_pages_full(
            what="submissions",
            fetch=self._fetch_submission_page,
            stride_of=lambda page: len(page.submissions),
            on_page=on_page,
            fail_fast=fail_fast,
        )
        warnings.extend(walk_warnings)
        if failed:
            complete = False
        if not complete:
            warnings.append(f"Submission history is INCOMPLETE ({len(collected)} retrieved).")
        collected.sort(
            key=lambda r: normalizer.unix_to_datetime(r.timestamp) or _EPOCH, reverse=True
        )
        return SubmissionsFetch(collected, complete, list(dict.fromkeys(warnings)))

    # ---- orchestration ----------------------------------------------------------
    async def fetch_all(self, username: str | None = None) -> PlatformData:
        """Fetch everything for `username`: LEETCODE_USERNAME when set, otherwise
        the owner of the configured session. The solved-problems query is
        session-scoped (it has no username argument), so the session owner is the
        only handle the authenticated data can ever belong to — deriving the handle
        from it means the handle and the session can never disagree."""
        username = (username or self._settings.leetcode_username or "").strip() or None
        if (not username or "@" in username) and self._settings.has_leetcode_credentials:
            username = await self._session_username()
        if not username:
            raise ConfigurationError(
                "No LeetCode username available: set LEETCODE_USERNAME (with optional "
                "LEETCODE_PASSWORD), or configure LEETCODE_SESSION and LEETCODE_CSRF_TOKEN "
                "so the session owner can be detected."
            )

        meta = FetchMetadata()

        def note_failure(section: str, exc: LeetCodeError) -> None:
            meta.failed_sections.append(section)
            meta.warnings.append(f"{section} unavailable: {exc}")

        # Resolve canonical handle first (public profile query).
        profile_r = await self.fetch_profile(username)
        canonical = profile_r.username
        statistics = normalizer.normalize_statistics(profile_r)

        # Load previous snapshot and create crawl plan AFTER canonicalization.
        previous = await self._previous_snapshot()
        plan = self._plan(previous, canonical)
        if plan.warning:
            meta.warnings.append(plan.warning)

        async def collect_solved(
            marker: datetime | None, *, strict: bool
        ) -> list[normalizer.SolvedProblem]:
            """Fetch the solved history (from `marker`, or the whole history) into `meta`.

            Returns the normalized problems (an empty list on a tolerated failure).
            `strict` aborts on any failure; used when merging into a stored snapshot.
            """
            if not self._settings.has_leetcode_credentials:
                meta.auth_status = AuthStatus.NOT_CONFIGURED
                meta.warnings.append(
                    "No LeetCode credentials configured: solved_problems is empty, not complete."
                )
                if strict:
                    raise ConfigurationError(
                        "LeetCode credentials not configured; incremental refresh aborted."
                    )
                return []
            try:
                fetched = await self.fetch_solved_problems(canonical, marker, fail_fast=strict)
            except SessionOwnerMismatchError:
                # The authenticated data can never belong to the requested handle: abort in
                # every mode, even a first run (strict=False), so a partial snapshot is
                # never stored for an account whose solved list we cannot see.
                raise
            except AuthenticationError as exc:
                meta.auth_status = AuthStatus.FAILED
                meta.warnings.append(f"solved_problems unavailable: {exc}")
                if strict:
                    raise
                return []
            except LeetCodeError as exc:
                meta.auth_status = AuthStatus.AUTHENTICATED
                meta.warnings.append(f"solved_problems unavailable: {exc}")
                if strict:
                    raise
                return []
            meta.auth_status = AuthStatus.AUTHENTICATED
            meta.solved_problems_expected = fetched.total_reported
            meta.warnings.extend(fetched.warnings)
            if fetched.complete:
                meta.solved_problems_status = CollectionStatus.COMPLETE
            elif fetched.questions:
                meta.solved_problems_status = CollectionStatus.PARTIAL
            else:
                meta.solved_problems_status = CollectionStatus.UNAVAILABLE
            if strict and not fetched.complete:
                # A windowed/incremental walk that stopped before the marker would merge a
                # gapped window -> abort instead. A full heal walk has no marker at all.
                reason = (
                    "did not reach the stored marker" if marker is not None else "did not complete"
                )
                raise RequestError(
                    f"The LeetCode solved-problems walk {reason}; "
                    "the stored LeetCode data was not modified."
                )
            return normalizer.normalize_solved_problems(fetched.questions)

        async def collect_submissions(
            marker: datetime | None, want: int | None, *, strict: bool
        ) -> list[normalizer.Submission]:
            """Fetch the submission history (from `marker`, or the whole history) into `meta`.

            Returns the normalized submissions (an empty list on a tolerated failure).
            `strict` aborts on any failure; used when merging into a stored snapshot.
            """
            if not self._settings.has_leetcode_credentials:
                meta.warnings.append(
                    "No LeetCode credentials configured: the submission history is empty, not complete."
                )
                meta.failed_sections.append("recent_submissions")
                if strict:
                    raise ConfigurationError(
                        "LeetCode credentials not configured; incremental refresh aborted."
                    )
                return []
            try:
                fetched = await self.fetch_submissions(marker, want=want, fail_fast=strict)
            except LeetCodeError as exc:
                meta.warnings.append(f"submission history unavailable: {exc}")
                meta.failed_sections.append("recent_submissions")
                if strict:
                    raise
                return []
            meta.warnings.extend(fetched.warnings)
            if not fetched.complete:
                meta.failed_sections.append("recent_submissions")
                if strict:
                    raise RequestError(
                        "The LeetCode submission-history walk did not complete; "
                        "the stored LeetCode data was not modified."
                    )
            submissions = normalizer.normalize_submissions(fetched.submissions)
            submissions.sort(key=lambda s: s.submitted_at or _EPOCH, reverse=True)
            return submissions

        # The submissions delta: resume after the newest stored submission, expecting the
        # profile's "Total Submissions" minus what is already stored (the website's number
        # minus the JSON's). A full plan (first run / heal / account change) walks it all.
        sub_marker = (
            None if (plan.full or plan.previous is None) else self._submission_marker(plan.previous)
        )
        sub_want: int | None = None
        if (
            sub_marker is not None
            and plan.previous is not None
            and statistics.total_submissions is not None
        ):
            sub_want = statistics.total_submissions - len(plan.previous.recent_submissions)

        # Independent public queries run concurrently.
        calendar_r, contest_r = await asyncio.gather(
            self.fetch_calendar(username),
            self.fetch_contest(username),
            return_exceptions=True,
        )
        for result in (calendar_r, contest_r):
            if isinstance(result, BaseException) and not isinstance(result, LeetCodeError):
                raise result

        activity = None
        if isinstance(calendar_r, LeetCodeError):
            if plan.merge_previous:
                raise calendar_r
            note_failure("calendar", calendar_r)
        else:
            # One request returns a single year: fetch every other active year too.
            calendars = [calendar_r]
            current_year = datetime.now(timezone.utc).year
            missing_years: list[int] = []
            for year in sorted(set(calendar_r.active_years) - {current_year}):
                if self._page_delay:
                    await asyncio.sleep(self._page_delay)
                try:
                    calendars.append(await self.fetch_calendar(username, year))
                except LeetCodeError as exc:
                    missing_years.append(year)
                    meta.warnings.append(f"calendar for {year} unavailable: {exc}")
            if missing_years:
                meta.failed_sections.append("calendar_history")
            activity = normalizer.normalize_calendar(calendars)

        if isinstance(contest_r, LeetCodeError):
            if plan.merge_previous:
                raise contest_r
            note_failure("contest", contest_r)
        else:
            statistics.contest = normalizer.normalize_contest(contest_r)

        # Authenticated solved-problem history (a full rebuild walks it with concurrent
        # page requests; an incremental run walks only the window after the marker).
        pre_solved_warnings = list(meta.warnings)
        solved = await collect_solved(plan.marker, strict=plan.merge_previous)

        # A COMPLETE full walk should already hold every solved problem; if it holds fewer, the
        # platform reports more problems than it lists, so record it (there is nothing more to
        # fetch). A partial/unavailable walk already has its own failure warning.
        if (
            not plan.merge_previous
            and meta.solved_problems_status == CollectionStatus.COMPLETE
            and statistics.total_solved is not None
            and len(solved) < statistics.total_solved
        ):
            meta.warnings.append(
                f"the solved-history walk returned {len(solved)} problems but the profile "
                f"reports {statistics.total_solved}"
            )

        # Warnings earned up to here (the solved walk's own). Kept when only the
        # submission history is healed below; the delta submission walk's warnings are
        # dropped then, because the full re-walk is the one whose data is stored.
        pre_submission_warnings = list(meta.warnings)

        # Authenticated submission history: the whole history with concurrent page
        # requests on a fresh/heal walk, or the rows newer than the marker on an
        # incremental run.
        submissions = await collect_submissions(sub_marker, sub_want, strict=plan.merge_previous)
        if submissions:
            solved = normalizer.enrich_solved_problems_with_submissions(solved, submissions)

        fresh = PlatformData(
            platform=self.platform,
            username=canonical,
            profile_url=normalizer.build_profile_url(canonical),
            fetched_at=datetime.now(timezone.utc),
            statistics=statistics,
            solved_problems=solved,
            recent_submissions=submissions,
            activity=activity,
            metadata=meta,
        )

        # Incremental merge: combine fresh window with stored snapshot.
        if plan.merge_previous and plan.previous is not None:
            since_str = plan.previous.fetched_at.date().isoformat()
            merged = normalizer.merge_platform_data(plan.previous, fresh, since=since_str)
            heal_solved = not plan.full and self._short_of_total(merged)
            # A windowed submission walk needs a marker: without one the walk above already
            # fetched the whole history, so re-walking cannot find anything more.
            heal_submissions = (
                not plan.full
                and sub_marker is not None
                and self._short_of_submissions(merged)
            )
            if heal_solved or heal_submissions:
                # The stored list is shorter than the profile's authoritative total: the delta
                # walk only fetches rows NEWER than the marker, so it can never close a gap that
                # sits BELOW the marker. A PARTIAL result cannot replace a stored COMPLETE
                # snapshot (the store refuses to regress it), so returning partial would be
                # rejected forever and freeze the snapshot. Re-walk the WHOLE history now and
                # re-merge, so this refresh heals in place and still stores a complete snapshot.
                #
                # Drop the delta walks' warnings first: the full re-walk(s) below are the ones
                # whose data we store, so their warnings are the ones that belong to the result.
                # A walk that is NOT re-run below keeps the warnings it produced.
                meta.warnings = list(
                    pre_solved_warnings if heal_solved else pre_submission_warnings
                )
                updates: dict[str, Any] = {"metadata": meta}
                if heal_solved:
                    solved = await collect_solved(None, strict=True)
                    updates["solved_problems"] = solved
                if heal_submissions:
                    submissions = await collect_submissions(None, None, strict=True)
                    updates["recent_submissions"] = submissions
                if submissions:
                    solved = normalizer.enrich_solved_problems_with_submissions(solved, submissions)
                    updates["solved_problems"] = solved
                fresh = fresh.model_copy(update=updates)
                merged = normalizer.merge_platform_data(plan.previous, fresh, since=since_str)
            return merged

        return fresh