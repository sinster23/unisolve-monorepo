"""Codeforces adapter: coordinates client, queries, response models and normalizer.

Incremental crawling: with a stored snapshot present, the submission walk stops once
it reaches the newest stored submission's (problem_id, submitted_at) marker; only the
newer rows are merged in. The snapshot keeps the FULL submission history in
recent_submissions (no limit), so the merge has the complete lists to work on. The
first run, a changed account, or an incomplete/empty snapshot walks every page.

Failure semantics: if the submission walk or the rating history fails on an
incremental run, the adapter RAISES — RefreshService then records the failure and the
stored JSON is left untouched, so the next run retries the same window.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TypeVar

from pydantic import TypeAdapter, ValidationError

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
)
from app.scrapers.codeforces import normalizer, queries
from app.scrapers.codeforces.client import CodeforcesClient
from app.scrapers.codeforces.exceptions import (
    CodeforcesError,
    ConfigurationError,
    RequestError,
    ResponseParsingError,
    UserNotFoundError,
)
from app.scrapers.codeforces.models import CFRatingChange, CFSubmission, CFUser
from app.storage.exceptions import SnapshotCorruptedError

T = TypeVar("T")

_USERS = TypeAdapter(list[CFUser])
_SUBMISSIONS = TypeAdapter(list[CFSubmission])
_RATING_CHANGES = TypeAdapter(list[CFRatingChange])


@dataclass
class SubmissionsFetch:
    """Result of paginating the submission history."""

    submissions: list[CFSubmission]
    complete: bool  # False => `submissions` is only part of the history
    warnings: list[str] = field(default_factory=list)


@dataclass
class CrawlPlan:
    """How to walk the submission history, and how the result relates to the stored
    snapshot."""

    full: bool  # walk the whole history (first run / account change / heal)
    merge_previous: bool  # merge the walk into the stored snapshot
    previous: PlatformData | None
    warning: str | None = None


class CodeforcesScraper:
    platform = "codeforces"
    storage_key = "codeforces"  # Gist file key

    def __init__(
        self,
        client: CodeforcesClient | None = None,
        settings: Settings | None = None,
        *,
        page_size: int = 2000,
        max_pages: int | None = None,  # None => fetch until the history ends
        recent_limit: int | None = None,  # None => keep the full history
        include_gym: bool = True,
        store: Any | None = None,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or CodeforcesClient(self._settings)
        self._page_size = page_size
        self._max_pages = max_pages
        self._recent_limit = recent_limit
        self._include_gym = include_gym
        self._store = store
        self._owns_store = store is None

    async def __aenter__(self) -> "CodeforcesScraper":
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
            logging.getLogger(__name__).warning(
                "Stored Codeforces snapshot is unreadable (%s); doing a full crawl.", exc
            )
            return None

    # ---- helpers ----------------------------------------------------------------
    @staticmethod
    def _validate(adapter: TypeAdapter[T], result: object, what: str) -> T:
        try:
            return adapter.validate_python(result)
        except ValidationError as exc:
            raise ResponseParsingError(f"Unexpected Codeforces response shape for {what}.") from exc

    # ---- planning ----------------------------------------------------------------
    @staticmethod
    def _marker(previous: PlatformData) -> tuple[str | None, datetime] | None:
        """Incremental watermark: the newest stored submission's (problem_id, time).

        recent_submissions is newest-first, so the first row with a time is the
        boundary: everything newer than it is new, everything older is stored. None
        when the stored history is empty (nothing to resume from).
        """
        for submission in previous.recent_submissions:
            if submission.submitted_at is not None:
                return (submission.problem_id, submission.submitted_at)
        return None

    @staticmethod
    def _plan(previous: PlatformData | None, handle: str) -> CrawlPlan:
        """Walk the whole history, or resume after the stored (problem_id, time) marker.

        Only a COMPLETE, non-failed stored snapshot is safe to resume from: a
        truncated one (a partial/capped walk, or a failed section) is healed with a
        full walk that still merges. An empty stored history has no marker, so it is
        walked in full too.
        """
        if previous is None:
            return CrawlPlan(True, False, None)
        if (previous.username or "").casefold() != handle.casefold():
            return CrawlPlan(
                True,
                False,
                previous,
                f"stored snapshot belongs to {previous.username!r}, not {handle!r}: "
                "fetching every page and ignoring the stored data",
            )
        meta = previous.metadata
        # A PARTIAL snapshot can be stored with no failed section (ALLOW_PARTIAL_SNAPSHOTS:
        # a capped full walk), but its history is truncated, so resuming from its newest
        # marker and stamping COMPLETE would freeze the gap. Only a COMPLETE snapshot (and
        # no failed submission/profile section) is safe to resume from.
        broken = meta.solved_problems_status != CollectionStatus.COMPLETE or any(
            s in ("profile", "submissions") for s in meta.failed_sections
        )
        if broken:
            return CrawlPlan(
                True,
                True,
                previous,
                "previous snapshot was incomplete (failed sections or partial history): "
                "fetching every page to heal it",
            )
        if CodeforcesScraper._marker(previous) is None:
            return CrawlPlan(
                True,
                True,
                previous,
                "stored snapshot has no submission marker (empty history): "
                "fetching every page to heal it",
            )
        return CrawlPlan(
            False,
            True,
            previous,
            "incremental fetch: resuming after the newest stored submission",
        )

    # ---- fetchers ---------------------------------------------------------------
    async def fetch_user(self, handle: str) -> CFUser:
        result = await self._client.execute(queries.USER_INFO, queries.user_info_params(handle))
        users = self._validate(_USERS, result, "user info")
        if not users:
            raise UserNotFoundError(f"Codeforces user '{handle}' was not found.")
        return users[0]

    async def fetch_rating_history(self, handle: str) -> list[CFRatingChange]:
        result = await self._client.execute(queries.USER_RATING, queries.user_rating_params(handle))
        return self._validate(_RATING_CHANGES, result, "rating history")

    async def _fetch_submission_page(self, handle: str, start: int) -> list[CFSubmission]:
        result = await self._client.execute(
            queries.USER_STATUS, queries.user_status_params(handle, start, self._page_size)
        )
        return self._validate(_SUBMISSIONS, result, "submissions")

    async def fetch_submissions(
        self,
        handle: str,
        marker: tuple[str | None, datetime] | None = None,
        *,
        fail_fast: bool = False,
    ) -> SubmissionsFetch:
        """Paginate the submission history (newest first).

        `marker`: the (problem_id, submitted_at) watermark of the newest stored
        submission. The walk stops only once it reaches a row strictly older than
        the marker's second, so it drains the marker's whole second even when that
        second straddles a page boundary; only genuinely newer rows (plus rows
        sharing the marker's second) are fetched. Without a marker the walk runs to
        the end of the history: it counts as complete only when an empty page comes
        back (Codeforces reports no total, and a short page could just mean a server
        cap).

        `fail_fast`: on an incremental run, raise when a later page fails or the
        walk is capped (`max_pages` set), so a gapped window is never merged into
        the stored snapshot.

        The walk is unbounded by default: it keeps paging newest-first for as long
        as Codeforces returns rows, until the history ends (empty page) or the
        marker is reached. Set `max_pages` to cap it.

        Raises if the first page fails.
        """
        marker_dt = marker[1] if marker else None
        collected: list[CFSubmission] = []
        seen: set[int] = set()
        warnings: list[str] = []
        start = 1
        pages = 0
        complete = False

        while True:
            if self._max_pages is not None and pages >= self._max_pages:
                warnings.append(f"Stopped after {pages} pages (page budget).")
                break
            try:
                page = await self._fetch_submission_page(handle, start)
            except CodeforcesError as exc:
                if pages == 0:
                    raise
                if fail_fast:
                    raise RequestError(
                        f"Fetching Codeforces submissions at offset {start} failed ({exc}); "
                        "the stored Codeforces data was not modified."
                    ) from exc
                warnings.append(f"Fetching submissions at offset {start} failed: {exc}")
                break
            pages += 1

            if not page:
                complete = True
                break

            # New submissions arriving mid-pagination shift offsets and repeat items.
            new_items = 0
            reached_marker = False
            for item in page:
                if item.id in seen:
                    continue
                item_dt = normalizer.unix_to_datetime(item.creation_time_seconds)
                if marker_dt is not None and item_dt is not None and item_dt < marker_dt:
                    # Strictly older than the stored boundary: stop, do not keep an
                    # already-stored row. Anything sharing the marker's second is
                    # still drained first, so a same-second row on the next page is
                    # not missed.
                    reached_marker = True
                    break
                seen.add(item.id)
                collected.append(item)
                new_items += 1
            if reached_marker:
                complete = True
                break
            if new_items == 0:
                warnings.append("Codeforces returned a page with no new submissions; stopped.")
                break
            start += len(page)

        if not complete:
            warnings.append(
                f"Submission history is INCOMPLETE ({len(collected)} submissions retrieved)."
            )
        return SubmissionsFetch(collected, complete, list(dict.fromkeys(warnings)))

    # ---- orchestration ----------------------------------------------------------
    async def fetch_all(self, username: str | None = None) -> PlatformData:
        username = username or self._settings.codeforces_username
        if not username:
            raise ConfigurationError(
                "No Codeforces username given and CODEFORCES_USERNAME is not set."
            )

        # Public API: no credentials involved.
        meta = FetchMetadata(auth_status=AuthStatus.NOT_REQUIRED)

        def note_failure(section: str, exc: CodeforcesError) -> None:
            meta.failed_sections.append(section)
            meta.warnings.append(f"{section} unavailable: {exc}")

        # Sequential on purpose: the client throttles to Codeforces' request limit.
        canonical = username
        user: CFUser | None = None
        profile_exc: CodeforcesError | None = None
        try:
            user = await self.fetch_user(username)
        except UserNotFoundError:
            raise
        except CodeforcesError as exc:
            profile_exc = exc
            note_failure("profile", exc)
        else:
            canonical = user.handle

        previous = await self._previous_snapshot()
        plan = self._plan(previous, canonical)
        if plan.warning:
            meta.warnings.append(plan.warning)

        if profile_exc is not None and plan.merge_previous:
            # Same rule as the rating history: merging a snapshot whose profile
            # never refreshed (or a heal that only half-refreshed it) would advance
            # the stored marker past stale rating/rank fields. Fail the refresh and
            # leave the stored JSON untouched.
            raise profile_exc

        marker = (
            self._marker(previous)
            if not plan.full and previous is not None
            else None
        )

        submissions: list[CFSubmission] | None = None
        fetched: SubmissionsFetch | None = None
        try:
            fetched = await self.fetch_submissions(
                canonical, marker, fail_fast=plan.merge_previous
            )
        except CodeforcesError as exc:
            if plan.merge_previous:
                # Incremental runs must never leave a half-updated snapshot.
                raise
            note_failure("submissions", exc)
        else:
            meta.warnings.extend(fetched.warnings)
            if self._include_gym:
                submissions = fetched.submissions
            else:
                submissions, gym_dropped = normalizer.split_gym(fetched.submissions)
                if gym_dropped:
                    meta.warnings.append(f"Ignored {gym_dropped} gym submissions.")
            if fetched.complete:
                meta.solved_problems_status = CollectionStatus.COMPLETE
            elif fetched.submissions:
                meta.solved_problems_status = CollectionStatus.PARTIAL

        if plan.merge_previous and fetched is not None and not fetched.complete:
            # The walk stopped before reaching the stored marker (a page budget, a
            # page failure, or no new rows): merging a gapped window would corrupt
            # the stored data.
            raise RequestError(
                "The incremental Codeforces fetch did not reach the stored marker; "
                "the stored Codeforces data was not modified."
            )

        rating_changes: list[CFRatingChange] | None = None
        try:
            rating_changes = await self.fetch_rating_history(canonical)
        except CodeforcesError as exc:
            if plan.merge_previous:
                # A partial contest stat would overwrite stored rating fields in the
                # merge; fail the refresh and leave the stored JSON untouched.
                raise
            note_failure("contest_rating", exc)

        contest = normalizer.normalize_contest(user, rating_changes)
        statistics = (
            normalizer.normalize_statistics(submissions, contest)
            if submissions is not None
            else PlatformStatistics(contest=contest)
        )

        fresh = PlatformData(
            platform=self.platform,
            username=canonical,
            profile_url=normalizer.build_profile_url(canonical),
            fetched_at=datetime.now(timezone.utc),
            statistics=statistics,
            solved_problems=(
                normalizer.normalize_solved_problems(submissions) if submissions is not None else []
            ),
            recent_submissions=(
                normalizer.normalize_submissions(submissions, self._recent_limit)
                if submissions is not None
                else []
            ),
            activity=normalizer.normalize_calendar(submissions) if submissions is not None else None,
            metadata=meta,
        )

        if plan.merge_previous and plan.previous is not None:
            since_str = plan.previous.fetched_at.date().isoformat()
            return normalizer.merge_platform_data(plan.previous, fresh, since=since_str)
        return fresh