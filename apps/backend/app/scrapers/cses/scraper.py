"""CSES adapter: coordinates client, page routines, response models and normalizer.

Request flow:

    login (once)
      -> problem set page                             (one request)
      -> view page of every solved task               (all in parallel)

The view page lists the task's submissions newest-first, paginated. Every row is
kept as a Submission (failed attempts included), so the snapshot holds the full
history, not just the oldest/newest Accepted solve.

Incremental crawling: with a stored snapshot present, each previously solved task
is walked newest-first only until a submission already in the snapshot is seen;
the newer rows are merged in. first_submitted_at is fixed forever; only
last_submitted_at moves. The first run, a changed account, or a previously broken
snapshot walks every solved task in full.

Failure semantics: if any task's walk fails on an incremental run, the adapter
RAISES — RefreshService then records the failure and the stored JSON is left
untouched, so the next run retries the same window. On a first full run, per-task
failures are recorded in metadata.failed_sections and the status becomes PARTIAL.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx
from pydantic import ValidationError

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
)
from app.scrapers.cses import normalizer, queries
from app.scrapers.cses.client import CSESClient
from app.scrapers.cses.exceptions import (
    AuthenticationError,
    ConfigurationError,
    CSESError,
    RequestError,
    ResponseParsingError,
)
from app.scrapers.cses.models import ProblemsetResponse
from app.storage.exceptions import SnapshotCorruptedError

_UNSET: Any = object()  # sentinel: load the previous snapshot from storage


@dataclass
class CrawlPlan:
    """Which solved tasks to walk, and how the result relates to the stored snapshot."""

    full: bool  # walk every solved task end-to-end (first run / account change / heal)
    merge_previous: bool  # merge the walk into the stored snapshot
    previous: PlatformData | None
    stop_at_by_task: dict[str, set[str]]  # task id -> stored submission ids to stop at
    warning: str | None = None


class CSESScraper:
    platform = "cses"
    storage_key = "cses"  # Gist file key

    def __init__(
        self,
        client: CSESClient | None = None,
        settings: Settings | None = None,
        *,
        store: Any | None = None,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or CSESClient(self._settings)
        self._store = store
        self._owns_store = store is None

    async def __aenter__(self) -> "CSESScraper":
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
                "Stored CSES snapshot is unreadable (%s); doing a full crawl.", exc
            )
            return None

    # ---- planning ----------------------------------------------------------------
    @staticmethod
    def _plan(
        previous: PlatformData | None,
        solved_tasks: list[dict],
        handle: str,
    ) -> CrawlPlan:
        """Which solved tasks to walk, and where each walk should stop.

        Every solved task is opened; a task the snapshot already knows (and has
        stored submissions for) stops at the first submission id it already has.
        New tasks, or a broken/changed snapshot, are walked in full.
        """
        all_ids = [t["id"] for t in solved_tasks]
        if previous is None:
            return CrawlPlan(True, False, None, {})

        if (previous.username or "").casefold() != handle.casefold():
            return CrawlPlan(
                True,
                False,
                previous,
                {},
                f"stored snapshot belongs to {previous.username!r}, not {handle!r}: "
                "walking every solved task and ignoring the stored data",
            )

        meta = previous.metadata
        broken = meta.solved_problems_status == CollectionStatus.UNAVAILABLE or any(
            s in ("problemset", "solve_dates") or s.startswith("submissions:")
            for s in meta.failed_sections
        )
        if broken:
            return CrawlPlan(
                True,
                True,
                previous,
                {},
                "previous snapshot was incomplete (failed tasks or nothing retrieved): "
                "walking every solved task to heal it",
            )

        stored_ids: dict[str, set[str]] = {}
        for sub in previous.recent_submissions:
            if sub.problem_id:
                stored_ids.setdefault(sub.problem_id, set()).add(sub.submission_id)
        known = {p.problem_id for p in previous.solved_problems if p.problem_id}

        stop_at: dict[str, set[str]] = {}
        for tid in all_ids:
            if tid in known and stored_ids.get(tid):
                stop_at[tid] = stored_ids[tid]

        resumed = len(stop_at)
        warning = (
            f"incremental fetch: {resumed} of {len(all_ids)} solved tasks resumed from "
            "stored submissions"
            if resumed
            else "incremental fetch: no stored submissions to resume from; walking every solved task"
        )
        return CrawlPlan(False, True, previous, stop_at, warning)

    # ---- fetchers ---------------------------------------------------------------
    async def fetch_problemset(self, username: str) -> dict:
        """Login, fetch the problem set page once, and parse it.

        Raises if the page itself cannot be fetched. The per-task details are
        fetched separately (see `fetch_all`), so they can plan an incremental walk.
        """
        await self._client.login(username)
        http = self._client.http

        try:
            raw = await queries.fetch_problemset(http)
        except httpx.TimeoutException as exc:
            raise RequestError("CSES request timed out.") from exc
        except httpx.HTTPError as exc:
            raise RequestError(f"CSES request failed ({type(exc).__name__}).") from exc

        if raw["total"] == 0:
            # A rejected session or changed markup both end up here.
            raise ResponseParsingError(
                "No tasks were parsed from the CSES problem set; the session may have "
                "been rejected or the page layout changed."
            )
        return raw

    # ---- orchestration ----------------------------------------------------------
    async def fetch_all(
        self,
        username: str | None = None,
        *,
        previous: Any = _UNSET,
    ) -> PlatformData:
        username = username or self._settings.cses_username
        if not username:
            raise ConfigurationError("No CSES username given and CSES_USERNAME is not set.")

        meta = FetchMetadata()
        statistics = PlatformStatistics()

        if not self._settings.has_cses_credentials:
            meta.auth_status = AuthStatus.NOT_CONFIGURED
            meta.warnings.append(
                "No CSES credentials configured: solved_problems is empty, not complete."
            )
            return PlatformData(
                platform=self.platform,
                username=username,
                fetched_at=datetime.now(timezone.utc),
                statistics=statistics,
                metadata=meta,
            )

        if previous is _UNSET:
            previous = await self._previous_snapshot()

        try:
            raw = await self.fetch_problemset(username)
        except AuthenticationError as exc:
            if previous is not None:
                raise
            meta.auth_status = AuthStatus.FAILED
            meta.warnings.append(f"solved_problems unavailable: {exc}")
            return PlatformData(
                platform=self.platform,
                username=username,
                fetched_at=datetime.now(timezone.utc),
                statistics=statistics,
                metadata=meta,
            )
        except CSESError as exc:
            if previous is not None:
                raise
            meta.failed_sections.append("problemset")
            meta.warnings.append(f"problemset unavailable: {exc}")
            return PlatformData(
                platform=self.platform,
                username=username,
                fetched_at=datetime.now(timezone.utc),
                statistics=statistics,
                metadata=meta,
            )

        plan = self._plan(previous, raw["solved"], username)
        if plan.warning:
            meta.warnings.append(plan.warning)

        # Walk every solved task; stop early when resuming from the stored snapshot.
        failures = await queries.fetch_solved_details(
            self._client.http, raw["solved"], stop_at_by_task=plan.stop_at_by_task
        )

        if failures and plan.merge_previous:
            # During an incremental update, any task failure aborts without modifying
            # stored JSON, so the next run retries the same window.
            sample_id, sample_exc = next(iter(failures.items()))
            raise RequestError(
                f"Fetching submissions failed for {len(failures)} tasks "
                f"({sample_id}: {type(sample_exc).__name__}); "
                "the stored CSES data was not modified."
            )
        for tid in failures:
            meta.failed_sections.append(f"submissions:{tid}")
        if failures:
            meta.warnings.append(
                f"submission details unavailable for {len(failures)} solved tasks"
            )

        try:
            problemset = ProblemsetResponse.model_validate(raw)
        except ValidationError as exc:
            raise ResponseParsingError("Unexpected CSES problem set shape.") from exc

        meta.auth_status = AuthStatus.AUTHENTICATED
        meta.solved_problems_expected = len(problemset.solved)
        profile_url = normalizer.build_profile_url(problemset.profile_href)
        statistics = normalizer.normalize_statistics(problemset)
        solved = normalizer.normalize_solved_problems(problemset.solved)
        submissions = normalizer.normalize_submissions(problemset.solved)

        fresh = PlatformData(
            platform=self.platform,
            username=username,
            profile_url=profile_url,
            fetched_at=datetime.now(timezone.utc),
            statistics=statistics,
            solved_problems=solved,
            recent_submissions=submissions,
            activity=None,
            metadata=meta,
        )

        if plan.merge_previous and plan.previous is not None:
            since_str = plan.previous.fetched_at.date().isoformat()
            merged = normalizer.merge_platform_data(plan.previous, fresh, since=since_str)
        else:
            merged = fresh

        # Finalize collection status. Reaching here means the problem set itself was
        # fetched, so an empty solved list is a valid COMPLETE result, not UNAVAILABLE.
        if merged.metadata.failed_sections:
            merged.metadata.solved_problems_status = CollectionStatus.PARTIAL
        else:
            merged.metadata.solved_problems_status = CollectionStatus.COMPLETE

        return merged
