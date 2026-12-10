"""LeetCode adapter: coordinates client, queries, response models and normalizer.

Incremental crawling: with a stored snapshot present, the solved-problems walk stops once
it reaches a problem whose lastSubmittedAt is not newer than the newest stored problem's
lastSubmittedAt. Only newer problems are fetched and merged.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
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
    RecentAcceptedResponse,
    RecentSubmission,
    RecentSubmissionsResponse,
    SolvedProblemsPage,
    SolvedProblemsResponse,
    SolvedQuestion,
    UserCalendar,
    UserStatusResponse,
)
from app.storage.exceptions import SnapshotCorruptedError

M = TypeVar("M", bound=BaseModel)

PROGRESS_REFERER = "https://leetcode.com/progress/"

logger = logging.getLogger(__name__)


@dataclass
class SolvedProblemsFetch:
    """Result of paginating the solved-problem list."""

    questions: list[SolvedQuestion]
    total_reported: int | None
    complete: bool  # False => `questions` is only part of the history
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
        max_pages: int = 100,
        store: Any | None = None,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or LeetCodeClient(self._settings)
        self._page_size = page_size
        self._page_delay = page_delay
        self._max_pages = max_pages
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
        # no failed solved_problems section) is safe to resume from.
        broken = meta.solved_problems_status != CollectionStatus.COMPLETE or any(
            s in ("profile", "solved_problems") for s in meta.failed_sections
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

    async def fetch_statistics(self, username: str) -> PlatformStatistics:
        return normalizer.normalize_statistics(await self.fetch_profile(username))

    async def fetch_recent_submissions(
        self, username: str, limit: int = 20
    ) -> list[RecentSubmission]:
        response = await self._query(
            queries.RECENT_SUBMISSIONS_QUERY,
            RecentSubmissionsResponse,
            {"username": username, "limit": limit},
            what="recent submissions",
        )
        return response.recent_submission_list

    async def fetch_recent_accepted(self, username: str, limit: int = 20) -> list[RecentSubmission]:
        response = await self._query(
            queries.RECENT_ACCEPTED_QUERY,
            RecentAcceptedResponse,
            {"username": username, "limit": limit},
            what="recent accepted submissions",
        )
        return response.recent_ac_submission_list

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

    async def fetch_solved_problems(
        self, username: str, marker: datetime | None = None, *, fail_fast: bool = False
    ) -> SolvedProblemsFetch:
        """Paginate the solved-problem list.

        `marker`: the newest stored problem's lastSubmittedAt. The walk stops once
        it reaches a problem whose lastSubmittedAt is strictly older than the marker
        (so multiple problems sharing the marker's timestamp are all fetched).
        Without a marker the walk runs to the end of the history.

        `fail_fast`: on an incremental run, raise when a later page fails or the
        walk is capped (`max_pages` set), so a gapped window is never merged into
        the stored snapshot.

        Raises if nothing could be fetched (auth/config/first-page errors). If a
        later page fails, returns what was retrieved with complete=False.
        """
        await self._verify_session_owner(username)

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
                page = await self._fetch_solved_page(skip)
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

        # Independent public queries run concurrently.
        recent_r, calendar_r, contest_r = await asyncio.gather(
            self.fetch_recent_submissions(username),
            self.fetch_calendar(username),
            self.fetch_contest(username),
            return_exceptions=True,
        )
        for result in (recent_r, calendar_r, contest_r):
            if isinstance(result, BaseException) and not isinstance(result, LeetCodeError):
                raise result

        submissions = []
        if isinstance(recent_r, LeetCodeError):
            if plan.merge_previous:
                raise recent_r
            note_failure("recent_submissions", recent_r)
        else:
            submissions = normalizer.normalize_submissions(recent_r)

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

        # Authenticated solved-problem history (sequential pagination).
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
            if not plan.full and self._short_of_total(merged):
                # The stored history is truncated below the marker, and the delta we just
                # merged can never fill a gap there. A PARTIAL result cannot replace a stored
                # COMPLETE snapshot (the store refuses to regress it), so returning partial
                # would be rejected forever and freeze the snapshot. Re-walk the WHOLE history
                # now and re-merge, so this refresh heals in place and still stores a complete
                # snapshot. The stored first_submitted_at values survive the re-merge.
                #
                # Drop the short delta walk's warnings first: the full re-walk below is the one
                # whose data we store, so its warnings are the ones that belong to the result.
                meta.warnings = list(pre_solved_warnings)
                solved = await collect_solved(None, strict=True)
                fresh = fresh.model_copy(update={"solved_problems": solved, "metadata": meta})
                merged = normalizer.merge_platform_data(plan.previous, fresh, since=since_str)
            return merged

        return fresh