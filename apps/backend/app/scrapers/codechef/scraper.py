"""CodeChef adapter: coordinates client, parser and normalizer.

Request flow:

    profile page (/users/<handle>)            one request
      -> submission history (/recent/user)    page 0, then the rest in parallel batches

Every submission row is kept (failed attempts included), so the snapshot holds the
full history, not just the newest 20. Pages are paginated newest-first and, on a full
run, fetched in parallel batches of `page_batch_size` while the rows are reassembled
in strict page order. The client serializes request starts and, on a 429, pushes
every caller past the cooldown, so gathered batches stay under Cloudflare's limit.

Incremental crawling: with a stored snapshot present, the walk starts at page 0 and
stops at the first submission already in the snapshot — matched by solution id, or by
(problem, minute, status, language) for rows without one; the newer rows are merged
in. first_submitted_at is fixed forever; only last_submitted_at moves. The first run,
a changed account, or a previously broken/truncated snapshot fetches every page.

Failure semantics: if the profile or the page walk fails on an incremental run, the
adapter RAISES — RefreshService then records the failure and the stored JSON is left
untouched, so the next run retries the same window. On a full run, a page failure
after page 0 is recorded in metadata.failed_sections and the status becomes PARTIAL.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.config import Settings, get_settings
from app.models.common import (
    ActivityCalendar,
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
    Submission,
)
from app.scrapers.codechef import normalizer, parser
from app.scrapers.codechef.client import CodeChefClient
from app.scrapers.codechef.exceptions import (
    CodeChefError,
    ConfigurationError,
    RequestError,
    ResponseParsingError,
    UserNotFoundError,
)
from app.scrapers.codechef.models import CCProfile, CCSubmission
from app.storage.exceptions import SnapshotCorruptedError

_UNSET: Any = object()  # sentinel: load the previous snapshot from storage


def _minute(moment: datetime | None) -> datetime | None:
    """Times in the feed have minute resolution; truncate for stop matching."""
    return moment.replace(second=0, microsecond=0) if moment else None


@dataclass
class CrawlPlan:
    """How the submission walk relates to the stored snapshot."""

    full: bool  # open every page (first run / account change / heal)
    merge_previous: bool  # merge the walk into the stored snapshot
    previous: PlatformData | None
    stop_at_submissions: list[Submission]  # stored rows that end the walk
    warning: str | None = None


@dataclass
class SubmissionsFetch:
    """Result of paginating the submission history."""

    submissions: list[CCSubmission]
    complete: bool  # False => `submissions` is only the newest part of the history
    warnings: list[str] = field(default_factory=list)


class CodeChefScraper:
    platform = "codechef"
    storage_key = "codechef"  # Gist file key

    def __init__(
        self,
        client: CodeChefClient | None = None,
        settings: Settings | None = None,
        *,
        store: Any | None = None,
        max_pages: int | None = None,  # None => fetch until the history ends
        recent_limit: int | None = None,  # None => keep the full history
        page_batch_size: int = 5,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or CodeChefClient(self._settings)
        self._store = store
        self._owns_store = store is None
        self._max_pages = max_pages
        self._recent_limit = recent_limit
        self._page_batch_size = max(1, page_batch_size)

    async def __aenter__(self) -> "CodeChefScraper":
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

        Corrupted snapshots degrade to a full crawl with a logged warning; storage and
        network errors propagate so stored data is never overwritten.
        """
        if self._store is None:
            from app.storage import GistStore

            self._store = GistStore(settings=self._settings)
        try:
            return await self._store.load(self.storage_key)
        except SnapshotCorruptedError as exc:
            logging.getLogger(__name__).warning(
                "Stored CodeChef snapshot is unreadable (%s); doing a full crawl.", exc
            )
            return None

    # ---- planning ----------------------------------------------------------------
    @staticmethod
    def _plan(previous: PlatformData | None, handle: str) -> CrawlPlan:
        """Resume an existing snapshot, or fetch everything.

        A snapshot is only resumed when it belongs to the same handle, is not marked
        incomplete, and its stored ACCEPTED submissions cover every solved problem (a
        solved problem always has at least one accepted submission, so a solved problem
        with no stored accepted submission means the history was truncated — e.g. a
        snapshot taken while the adapter still capped recent submissions).
        """
        if previous is None:
            return CrawlPlan(True, False, None, [])

        if (previous.username or "").casefold() != handle.casefold():
            return CrawlPlan(
                True,
                False,
                previous,
                [],
                f"stored snapshot belongs to {previous.username!r}, not {handle!r}: "
                "fetching every page and ignoring the stored data",
            )

        meta = previous.metadata
        broken = meta.solved_problems_status == CollectionStatus.UNAVAILABLE or any(
            s in ("profile", "submissions") or s.startswith("submissions:")
            for s in meta.failed_sections
        )
        if broken:
            return CrawlPlan(
                True,
                True,
                previous,
                [],
                "previous snapshot was incomplete (failed sections): fetching every page to heal it",
            )

        solved_ids = {p.problem_id for p in previous.solved_problems if p.problem_id}
        covered_ids = {
            s.problem_id
            for s in previous.recent_submissions
            if s.problem_id and s.status == normalizer.ACCEPTED_STATUS
        }
        if not previous.recent_submissions or not solved_ids.issubset(covered_ids):
            return CrawlPlan(
                True,
                True,
                previous,
                [],
                "stored submission history is incomplete (missing solved problems): "
                "fetching every page to heal it",
            )

        stop_at = list(previous.recent_submissions)
        return CrawlPlan(
            False,
            True,
            previous,
            stop_at,
            f"incremental fetch: resuming until the {len(stop_at)} stored submissions",
        )

    # ---- fetchers ---------------------------------------------------------------
    async def fetch_profile(self, handle: str) -> CCProfile:
        html = await self._client.get_profile_html(handle)
        return parser.parse_profile(html, handle)

    async def fetch_submissions(
        self,
        handle: str,
        stop_at: list[Submission] | None = None,
        *,
        fail_fast: bool = False,
    ) -> SubmissionsFetch:
        """Paginate the submission history, newest first.

        Page 0 is always fetched first. Every later page is fetched in parallel
        batches of `page_batch_size`; the rows are then reassembled strictly in page
        order (the gather results already line up with the requested pages).

        `stop_at`: the stored snapshot's submissions. The walk ends at the first row
        that is one of them — by solution id when present, otherwise by
        (problem, minute, status, language), the identity the feed's minute-resolution
        timestamps allow. A NEW attempt landing in the same minute, status and
        language as a stored one is indistinguishable and stops the walk; that is the
        source data's limit, not this walk's.

        `fail_fast`: raise instead of returning a partial history when a page fails.
        Used on incremental runs so the stored snapshot is never half-updated.
        """
        stop_ids = {s.submission_id for s in (stop_at or ()) if s.submission_id}
        stop_keys = {
            (s.problem_id, _minute(s.submitted_at), s.status, s.language)
            for s in (stop_at or ())
            if s.problem_id
        }
        collected: list[CCSubmission] = []
        seen_solution_ids: set[str] = set()
        warnings: list[str] = []
        cut = False  # walk ended before reaching the true end of the history

        def is_stop_target(item: CCSubmission) -> bool:
            if not stop_ids and not stop_keys:
                return False
            if item.solution_id:
                # Id-carrying rows stop on id only: a fresh id not in the snapshot is a
                # genuinely new row even if its (problem, minute, status, language) tuple
                # collides with a stored id-less one.
                return item.solution_id in stop_ids
            status = normalizer.normalize_status(item.result, item.score)
            language = normalizer.normalize_language(item.language)
            return (item.problem_code, _minute(item.submitted_at), status, language) in stop_keys

        def absorb(items: list[CCSubmission]) -> bool:
            """Append rows newest-first; return True on the first stored overlap."""
            for item in items:
                if is_stop_target(item):
                    return True
                if item.solution_id:
                    if item.solution_id in seen_solution_ids:
                        continue
                    seen_solution_ids.add(item.solution_id)
                collected.append(item)
            return False

        # Page 0 first: raises if it fails (nothing to merge yet).
        payload = await self._client.get_recent_submissions(handle, 0)
        first = parser.parse_submissions_payload(payload)

        if absorb(first.submissions) or not first.submissions:
            # Overlapped the stored history on page 0, or the history is empty.
            return SubmissionsFetch(collected, True, [])

        budget = self._max_pages  # None => unbounded
        last_keys = [item.key for item in first.submissions]
        pages_done = 1  # page 0
        next_page = 1
        ended = False

        while True:
            if budget is not None and pages_done >= budget:
                cut = True
                warnings.append(f"Stopped after {pages_done} pages (page budget).")
                break

            batch = list(range(next_page, next_page + self._page_batch_size))
            if budget is not None:
                room = budget - pages_done
                batch = batch[:room]
            if not batch:
                cut = True
                break

            results = await asyncio.gather(
                *(self._client.get_recent_submissions(handle, p) for p in batch),
                return_exceptions=True,
            )

            stop_batch = False
            for page, result in zip(batch, results, strict=True):
                if isinstance(result, BaseException):
                    if isinstance(result, asyncio.CancelledError):
                        raise result
                    if fail_fast:
                        if isinstance(result, CodeChefError):
                            raise result
                        raise RequestError(f"Fetching submissions page {page} failed: {result}") from result
                    if not isinstance(result, CodeChefError):
                        # An unexpected error on a full run: propagate it instead of
                        # recording a partial snapshot the way a 429 would be.
                        raise RequestError(f"Fetching submissions page {page} failed: {result}") from result
                    warnings.append(f"Fetching submissions page {page} failed: {result}")
                    cut = True
                    stop_batch = True
                    break
                try:
                    page_result = parser.parse_submissions_payload(result)
                except ResponseParsingError as exc:
                    if fail_fast:
                        raise
                    warnings.append(f"Parsing submissions page {page} failed: {exc}")
                    cut = True
                    stop_batch = True
                    break

                pages_done += 1
                keys = [item.key for item in page_result.submissions]
                if not page_result.submissions or keys == last_keys:
                    ended = True  # past the end: empty, or the last page served again
                    stop_batch = True
                    break
                last_keys = keys
                if absorb(page_result.submissions):
                    ended = True  # overlapped the stored history
                    stop_batch = True
                    break

            if stop_batch:
                break
            next_page += len(batch)

        complete = ended and not cut
        if not complete:
            warnings.append(
                f"Submission history is INCOMPLETE ({len(collected)} newest submissions, "
                f"{pages_done} pages)."
            )
        return SubmissionsFetch(collected, complete, list(dict.fromkeys(warnings)))

    # ---- orchestration ----------------------------------------------------------
    async def fetch_all(
        self,
        username: str | None = None,
        *,
        previous: Any = _UNSET,
    ) -> PlatformData:
        """`previous`: inject a stored snapshot directly (tests); the _UNSET sentinel
        loads it from the storage layer (Gist JSON)."""
        username = username or self._settings.codechef_username
        if not username:
            raise ConfigurationError("No CodeChef username given and CODECHEF_USERNAME is not set.")

        # Public pages: no credentials involved.
        meta = FetchMetadata(auth_status=AuthStatus.NOT_REQUIRED)

        def note_failure(section: str, exc: CodeChefError) -> None:
            meta.failed_sections.append(section)
            meta.warnings.append(f"{section} unavailable: {exc}")

        if previous is _UNSET:
            previous = await self._previous_snapshot()

        profile: CCProfile | None = None
        try:
            profile = await self.fetch_profile(username)
        except UserNotFoundError:
            raise
        except CodeChefError as exc:
            if previous is not None:
                raise RequestError(
                    f"CodeChef profile unavailable ({exc}); the stored CodeChef data was not modified."
                ) from exc
            note_failure("profile", exc)
        canonical = profile.handle if profile else username

        plan = self._plan(previous, canonical)
        if plan.warning:
            meta.warnings.append(plan.warning)

        fetched: SubmissionsFetch | None = None
        try:
            fetched = await self.fetch_submissions(
                canonical,
                stop_at=plan.stop_at_submissions,
                fail_fast=plan.merge_previous,
            )
        except CodeChefError as exc:
            if plan.merge_previous:
                raise RequestError(
                    f"Fetching CodeChef submissions failed ({exc}); "
                    "the stored CodeChef data was not modified."
                ) from exc
            note_failure("submissions", exc)

        if plan.merge_previous and fetched is not None and not fetched.complete:
            # fail_fast above already raised on page failures; what reaches here is a
            # capped (page-budget) walk: merging a gapped window into the stored data
            # would corrupt it.
            raise RequestError(
                "The incremental CodeChef fetch did not reach the end of the stored "
                "history; the stored CodeChef data was not modified."
            )

        if fetched is not None and not fetched.complete and "submissions" not in meta.failed_sections:
            meta.failed_sections.append("submissions")

        submissions = fetched.submissions if fetched is not None else None
        fresh = self._normalize(profile, submissions, canonical, bool(fetched and fetched.complete), meta)

        if plan.merge_previous and plan.previous is not None:
            since_str = plan.previous.fetched_at.date().isoformat()
            merged = normalizer.merge_platform_data(plan.previous, fresh, since=since_str)
        else:
            merged = fresh

        if fetched:
            merged.metadata.warnings.extend(fetched.warnings)
            if fetched.complete:
                merged.metadata.solved_problems_status = CollectionStatus.COMPLETE
            elif merged.solved_problems:
                merged.metadata.solved_problems_status = CollectionStatus.PARTIAL
        return merged

    def _normalize(
        self,
        profile: CCProfile | None,
        submissions: list[CCSubmission] | None,
        handle: str,
        submissions_complete: bool,
        meta: FetchMetadata,
    ) -> PlatformData:
        """Build the fresh PlatformData (before any incremental merge)."""
        solved = normalizer.normalize_solved_problems(submissions) if submissions is not None else []
        recent = (
            normalizer.normalize_submissions(submissions, self._recent_limit)
            if submissions is not None
            else []
        )
        meta.solved_problems_expected = profile.total_problems_solved if profile else None

        contest = normalizer.normalize_contest(profile)
        if profile is not None or submissions is not None:
            statistics = normalizer.normalize_statistics(
                submissions, submissions_complete, contest
            )
        else:
            statistics = PlatformStatistics(contest=contest)
        activity: ActivityCalendar | None = (
            normalizer.normalize_calendar(profile.heatmap) if profile else None
        )

        return PlatformData(
            platform=self.platform,
            username=handle,
            profile_url=normalizer.build_profile_url(handle),
            fetched_at=datetime.now(timezone.utc),
            statistics=statistics,
            solved_problems=solved,
            recent_submissions=recent,
            activity=activity,
            metadata=meta,
        )
