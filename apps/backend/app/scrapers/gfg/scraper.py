"""GFG adapter: coordinates client, queries, response models and normalizer.

Request flow (everything that can run concurrently does):

    login (once)
      -> getUserInfo | profile page | solved list      (concurrent when the handle is known)
      -> submissions of the problems that need a refresh (all concurrent, semaphore-capped)

Incremental crawling: with a stored snapshot present, only the solved problems whose
`user_subtime` (last solved date from the solved-list endpoint) falls on or after the
snapshot's fetch date are opened, and the result is merged into the snapshot
(first_submitted_at is fixed forever; only last_submitted_at moves). The first run, a
changed account, or a previously broken snapshot opens every solved problem once.

Failure semantics: if any problem's crawl fails on an incremental run, the adapter
RAISES — RefreshService then records the failure and the stored JSON is left untouched,
so the next run sees the same last-update date and can retry the same window.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
)
from app.scrapers.gfg import normalizer, queries
from app.scrapers.gfg.client import GFGClient
from app.scrapers.gfg.exceptions import (
    AuthenticationError,
    ConfigurationError,
    GFGError,
    RequestError,
)
from app.scrapers.gfg.models import ListingEntry, ProblemSubmissions
from app.storage.exceptions import SnapshotCorruptedError

_UNSET: Any = object()  # sentinel: load the previous snapshot from storage


@dataclass
class CrawlPlan:
    """Which problem slugs to open, and how the result relates to the stored snapshot."""

    target_slugs: list[str]
    full: bool  # open every solved problem (first run / account change / heal)
    merge_previous: bool  # merge the crawl into the stored snapshot
    previous: PlatformData | None
    warning: str | None = None


@dataclass
class GFGFetch:
    """Raw result of one full fetch."""

    handle: str
    expected: int | None
    listing: dict[str, ListingEntry]
    list_ok: bool
    details: dict[str, ProblemSubmissions]
    failed_sections: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class GFGScraper:
    platform = "geeksforgeeks"
    storage_key = "gfg"  # Gist file key; differs from PlatformData.platform

    def __init__(
        self,
        client: GFGClient | None = None,
        settings: Settings | None = None,
        *,
        store: Any | None = None,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or GFGClient(self._settings)
        self._store = store
        self._owns_store = store is None
        self._last_fetch: GFGFetch | None = None  # observability hook for the live check

    async def __aenter__(self) -> "GFGScraper":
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
                "Stored GFG snapshot is unreadable (%s); doing a full crawl.", exc
            )
            return None

    # ---- planning ----------------------------------------------------------------
    @staticmethod
    def _plan(
        previous: PlatformData | None,
        listing: dict[str, ListingEntry],
        handle: str,
        tz: timezone,
    ) -> CrawlPlan:
        """Problems to open: everything, or just the problems whose last solved date
        (`user_subtime` from the solved list) falls on or after the snapshot's fetch
        date, plus any problem the snapshot does not know yet.

        The snapshot's own date is INCLUDED: it may hold submissions made after the
        snapshot was taken that day. A problem with a missing/unparseable subtime is
        always included: the listing's date is only a filter, never a reason to skip.
        """
        all_slugs = list(listing.keys())
        if previous is None:
            return CrawlPlan(all_slugs, True, False, None)
        if (previous.username or "").casefold() != handle.casefold():
            return CrawlPlan(
                all_slugs,
                True,
                False,
                previous,
                f"stored snapshot belongs to {previous.username!r}, not {handle!r}: "
                "opening every solved problem and ignoring the stored data",
            )
        meta = previous.metadata
        broken = meta.solved_problems_status == CollectionStatus.UNAVAILABLE or any(
            s in ("solved_problem_list", "profile") or s.startswith("submissions:")
            for s in meta.failed_sections
        )
        if broken:
            return CrawlPlan(
                all_slugs,
                True,
                True,
                previous,
                "previous snapshot was incomplete (failed problems or nothing retrieved): "
                "opening every solved problem to heal it",
            )

        since = previous.fetched_at.astimezone(tz).date()
        known = {p.problem_id for p in previous.solved_problems if p.problem_id}

        targets: list[str] = []
        for slug, entry in listing.items():
            if slug not in known:
                targets.append(slug)  # new solve
                continue
            when = normalizer.parse_time(entry.user_subtime, tz)
            if when is None or when.astimezone(tz).date() >= since:
                targets.append(slug)  # touched on/after the snapshot day (or unknown)

        covered = len(targets)
        warning = (
            f"incremental fetch: opening {covered} of {len(all_slugs)} solved problems "
            f"since the snapshot of {since.isoformat()}"
            if covered < len(all_slugs)
            else None
        )
        return CrawlPlan(targets, False, True, previous, warning)

    # ---- fetchers ---------------------------------------------------------------
    async def _profile_parts(self, handle: str, slugs: list[str] | None):
        """Profile page + solved list for `handle`, concurrently. Never raises GFGError."""
        client = self._client

        async def expected():
            return await queries.fetch_expected_total(client, handle)

        async def listing():
            return await queries.fetch_solved_listing(client, handle)

        coros = [expected()] + ([listing()] if slugs is None else [])
        results = await asyncio.gather(*coros, return_exceptions=True)
        for r in results:
            if isinstance(r, BaseException) and not isinstance(r, GFGError):
                raise r  # programming error, not a GFG failure
        return results

    async def fetch_profile(
        self, username: str | None = None, slugs: list[str] | None = None
    ) -> GFGFetch:
        """Login, fetch everything, return raw results.

        Raises on auth/config failures or if the user cannot be identified. Failures of
        the optional parts (profile total, solved list, single problems) are recorded in
        `failed_sections` / `warnings` instead.
        """
        client = self._client
        warnings: list[str] = []
        failed: list[str] = []

        await client.login()

        # 1) identify the user. If a handle was given (not an email), start the profile
        #    page and solved list at the same time as getUserInfo.
        hint = username if username and "@" not in username else None
        parts_task = None
        if hint:
            parts_task = asyncio.create_task(self._profile_parts(hint, slugs))
        try:
            info = await queries.fetch_user_info(client)
        except BaseException:
            if parts_task:
                parts_task.cancel()
                await asyncio.gather(parts_task, return_exceptions=True)
            raise
        handle = info["handle"]

        if parts_task and hint.lower() == handle.lower():
            parts = await parts_task
        else:
            if parts_task:
                parts_task.cancel()
                await asyncio.gather(parts_task, return_exceptions=True)
                warnings.append(f"given username {hint!r} differs from logged-in handle {handle!r}")
            parts = await self._profile_parts(handle, slugs)

        # 2) interpret the concurrent results
        expected: int | None = None
        exp = parts[0]
        if isinstance(exp, BaseException):
            warnings.append(f"profile page fetch failed: {exp}")
        else:
            expected = exp
        if expected is None and not isinstance(exp, BaseException):
            warnings.append("could not read total_problems_solved from profile page")

        listing: dict[str, ListingEntry] = {}
        list_ok = False
        if slugs is not None:
            listing = {s.strip(): ListingEntry() for s in slugs if s.strip()}
            list_ok = bool(listing)
        else:
            res = parts[1]
            if isinstance(res, BaseException):
                warnings.append(f"solved list request failed: {res}")
            else:
                listing, count = res
                list_ok = bool(listing)
                if expected is None and count is not None:
                    expected = count  # fallback if the profile page had no count
        if not list_ok:
            failed.append("solved_problem_list")
            warnings.append("solved list unavailable; pass slugs= or check the request in DevTools")

        # 3) every problem's submissions, all at once
        details, failures = await queries.fetch_all_problem_submissions(client, list(listing))
        for slug, msg in failures.items():
            failed.append(f"submissions:{slug}")
            warnings.append(f"{slug}: {msg}")

        return GFGFetch(handle, expected, listing, list_ok, details, failed, warnings)

    # ---- orchestration ----------------------------------------------------------
    async def fetch_all(
        self,
        username: str | None = None,
        *,
        previous: Any = _UNSET,
        slugs: list[str] | None = None,
    ) -> PlatformData:
        """`username`: GFG handle (optional, speeds things up; the real handle always comes
        from getUserInfo). `previous`: inject a stored snapshot directly (tests); the _UNSET
        sentinel loads it from the storage layer (Gist JSON). `slugs`: skip solved-list."""
        cfg = self._client.config
        username = username or cfg.username
        meta = FetchMetadata()
        tz = cfg.tz

        if not cfg.has_credentials:
            if previous is not _UNSET and previous is not None:
                raise ConfigurationError(
                    "No GFG credentials configured; the stored GFG data was not modified."
                )
            if not username:
                raise ConfigurationError("No GFG username given and GFG_USERNAME is not set.")
            meta.auth_status = AuthStatus.NOT_CONFIGURED
            meta.warnings.append(
                "No GFG credentials configured: solved_problems is empty, not complete."
            )
            return PlatformData(
                platform=self.platform,
                username=username,
                fetched_at=datetime.now(timezone.utc),
                statistics=PlatformStatistics(),
                metadata=meta,
            )

        if previous is _UNSET:
            previous = await self._previous_snapshot()

        try:
            await self._client.login()
        except AuthenticationError as exc:
            if previous is not None:
                raise
            meta.auth_status = AuthStatus.FAILED
            meta.warnings.append(f"solved_problems unavailable: {exc}")
            return PlatformData(
                platform=self.platform,
                username=username or "unknown",
                fetched_at=datetime.now(timezone.utc),
                statistics=PlatformStatistics(),
                metadata=meta,
            )

        # 1) identify user and fetch profile page + solved listing concurrently
        hint = username if username and "@" not in username else None
        parts_task = None
        if hint:
            parts_task = asyncio.create_task(self._profile_parts(hint, slugs))
        try:
            info = await queries.fetch_user_info(self._client)
        except AuthenticationError as exc:
            if parts_task:
                parts_task.cancel()
                await asyncio.gather(parts_task, return_exceptions=True)
            if previous is not None:
                raise
            meta.auth_status = AuthStatus.FAILED
            meta.warnings.append(f"solved_problems unavailable: {exc}")
            return PlatformData(
                platform=self.platform,
                username=username or "unknown",
                fetched_at=datetime.now(timezone.utc),
                statistics=PlatformStatistics(),
                metadata=meta,
            )
        except BaseException:
            # Never leave the concurrent profile/listing task running after an
            # unexpected failure (the client may close while it still uses it).
            if parts_task:
                parts_task.cancel()
                await asyncio.gather(parts_task, return_exceptions=True)
            raise

        handle = info["handle"]
        if parts_task and hint and hint.lower() == handle.lower():
            parts = await parts_task
        else:
            if parts_task:
                parts_task.cancel()
                await asyncio.gather(parts_task, return_exceptions=True)
                meta.warnings.append(f"given username {hint!r} differs from logged-in handle {handle!r}")
            parts = await self._profile_parts(handle, slugs)

        # Interpret profile parts
        expected: int | None = None
        exp = parts[0]
        if isinstance(exp, BaseException):
            if previous is not None and not isinstance(exp, GFGError):
                raise exp
            meta.warnings.append(f"profile page fetch failed: {exp}")
        else:
            expected = exp

        listing: dict[str, ListingEntry] = {}
        list_ok = False
        if slugs is not None:
            listing = {s.strip(): ListingEntry() for s in slugs if s.strip()}
            list_ok = bool(listing)
        else:
            res = parts[1]
            if isinstance(res, BaseException):
                if previous is not None:
                    raise res
                meta.warnings.append(f"solved list request failed: {res}")
            else:
                listing, count = res
                list_ok = bool(listing)
                if expected is None and count is not None:
                    expected = count

        if not list_ok:
            if previous is not None:
                raise RequestError("GFG solved list request failed or returned no problems.")
            meta.failed_sections.append("solved_problem_list")
            meta.warnings.append("solved list unavailable; pass slugs= or check the request in DevTools")

        # 2) Plan which slugs to fetch submissions for
        if slugs is not None:
            # Explicit override: crawl exactly these slugs; merge only into a snapshot
            # that belongs to the same account.
            same_user = previous is not None and (previous.username or "").casefold() == handle.casefold()
            warning = None
            if previous is not None and not same_user:
                warning = (
                    f"stored snapshot belongs to {previous.username!r}, not {handle!r}: "
                    "fetching the explicit slugs and ignoring the stored data"
                )
            plan = CrawlPlan(
                list(listing.keys()),
                full=True,
                merge_previous=same_user,
                previous=previous,
                warning=warning,
            )
        else:
            plan = self._plan(previous, listing, handle, tz)

        if plan.warning:
            meta.warnings.append(plan.warning)

        # 3) Fetch problem submissions for plan.target_slugs
        details, failures = await queries.fetch_all_problem_submissions(self._client, plan.target_slugs)

        for slug, msg in failures.items():
            meta.failed_sections.append(f"submissions:{slug}")
            meta.warnings.append(f"{slug}: {msg}")

        self._last_fetch = GFGFetch(
            handle=handle,
            expected=expected,
            listing=listing,
            list_ok=list_ok,
            details=details,
            failed_sections=list(meta.failed_sections),
            warnings=list(meta.warnings),
        )

        if failures and plan.merge_previous:
            # During an incremental update, any problem submission failure aborts without
            # modifying stored JSON, so the next run retries the same window.
            sample_slug, sample_msg = next(iter(failures.items()))
            raise RequestError(
                f"Fetching submissions failed for {len(failures)} problems ({sample_slug}: {sample_msg}); "
                "the stored GFG data was not modified."
            )

        # 4) Normalize & Merge
        meta.auth_status = AuthStatus.AUTHENTICATED
        meta.solved_problems_expected = expected
        profile_url = normalizer.build_profile_url(handle)

        solved, submissions, norm_warnings = normalizer.normalize_problems(
            details, listing, tz
        )
        meta.warnings.extend(norm_warnings)
        statistics = normalizer.normalize_statistics(solved, submissions)
        activity = normalizer.normalize_activity(submissions, tz)

        fresh = PlatformData(
            platform=self.platform,
            username=handle,
            profile_url=profile_url,
            fetched_at=datetime.now(timezone.utc),
            statistics=statistics,
            solved_problems=solved,
            recent_submissions=submissions,
            activity=activity,
            metadata=meta,
        )

        if plan.merge_previous and plan.previous is not None:
            since_str = plan.previous.fetched_at.astimezone(tz).date().isoformat()
            merged = normalizer.merge_platform_data(
                plan.previous, fresh, since=since_str, tz=tz
            )
        else:
            merged = fresh

        # Finalize collection status
        mismatch = expected is not None and len(merged.solved_problems) != expected
        if not list_ok and not merged.solved_problems:
            merged.metadata.solved_problems_status = CollectionStatus.UNAVAILABLE
        elif merged.metadata.failed_sections or mismatch:
            merged.metadata.solved_problems_status = CollectionStatus.PARTIAL
            if mismatch:
                merged.metadata.warnings.append(
                    f"collected {len(merged.solved_problems)} solved problems but profile says {expected}"
                )
        else:
            merged.metadata.solved_problems_status = CollectionStatus.COMPLETE

        return merged
