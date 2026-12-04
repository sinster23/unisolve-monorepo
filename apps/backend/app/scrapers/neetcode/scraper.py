"""NeetCode adapter: coordinates client, queries, models and normalizer.

Request flow:

    token exchange (once, lazily)
      -> getUserInfo (validates the token, gives the anon handle)
      -> streak | stats | profile | catalog                (concurrent)
      -> daily activity of every active day in the window  (concurrent, semaphore-capped)

Incremental crawling: with a stored snapshot present, only the active days from the
snapshot's fetch date (inclusive) through today are crawled, and the result is merged
into the snapshot (first_submitted_at is fixed forever; only last_submitted_at moves).
The first run, a changed account, or a previously broken snapshot crawls every active
day once.

Failure semantics: if every day's crawl fails (or auth/config breaks), the adapter
RAISES — RefreshService then records the failure and the stored JSON is left untouched,
so the next run sees the same last-update date and can retry the same window.
"""

import asyncio
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, NoReturn

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
)
from app.scrapers.neetcode import normalizer, queries
from app.scrapers.neetcode.client import NeetCodeClient
from app.scrapers.neetcode.exceptions import (
    AuthenticationError,
    ConfigurationError,
    NeetCodeError,
    RateLimitedError,
    RequestError,
    ResponseParsingError,
)
from app.scrapers.neetcode.models import DailyActivity
from app.storage.exceptions import SnapshotCorruptedError

_UNSET: Any = object()  # sentinel: load the previous snapshot from storage


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class CrawlPlan:
    """Which days to crawl, and how the result relates to the stored snapshot."""

    days: list[str]
    full: bool  # crawl every active day (first run / account change / heal)
    merge_previous: bool  # merge the crawl into the stored snapshot
    previous: PlatformData | None
    warning: str | None = None


class NeetCodeScraper:
    platform = "neetcode"

    def __init__(
        self,
        client: NeetCodeClient | None = None,
        settings: Settings | None = None,
        *,
        store: Any | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or NeetCodeClient(self._settings)
        self._store = store
        self._owns_store = store is None
        self._clock = clock
        self._last_daily_errors: dict[str, NeetCodeError] = {}

    async def __aenter__(self) -> "NeetCodeScraper":
        # Scraper init: resolve the public Firebase web key once, before any API call.
        if self._client.config.has_credentials:
            await self._client.prepare()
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
            return await self._store.load(self.platform)
        except SnapshotCorruptedError as exc:
            logging.getLogger(__name__).warning(
                "Stored NeetCode snapshot is unreadable (%s); doing a full crawl.",
                exc,
            )
            return None

    # ---- planning ----------------------------------------------------------------
    @staticmethod
    def _plan(
        previous: PlatformData | None,
        active_days: list[str],
        handle: str,
    ) -> CrawlPlan:
        """Days to crawl: everything, or just the active days from the snapshot's
        fetch date (inclusive) onward.

        The upper bound is the server's own latest active day, NOT the runner's clock:
        the site's calendar can already contain a day that UTC-local midnight hasn't
        reached (timezones east of UTC), and those days are in the dropdown too.
        The snapshot's own date is INCLUDED: it may hold submissions made after the
        snapshot was taken that day."""
        if previous is None:
            return CrawlPlan(list(active_days), True, False, None)
        if (previous.username or "").casefold() != handle.casefold():
            return CrawlPlan(
                list(active_days),
                True,
                False,
                previous,
                f"stored snapshot belongs to {previous.username!r}, not {handle!r}: "
                "crawling every active day and ignoring the stored data",
            )
        meta = previous.metadata
        broken = meta.solved_problems_status == CollectionStatus.UNAVAILABLE or any(
            s.startswith("daily_activity:") or s in ("daily_activity", "problem_catalog")
            for s in meta.failed_sections
        )
        if broken:
            return CrawlPlan(
                list(active_days),
                True,
                True,
                previous,
                "previous snapshot was incomplete (failed days or nothing retrieved): "
                "crawling every active day to heal it",
            )
        since = previous.fetched_at.date()
        window = [d for d in active_days if date.fromisoformat(d) >= since]
        covered = len(window)
        warning = (
            f"incremental fetch: crawling {covered} of {len(active_days)} active days "
            f"since the snapshot of {since.isoformat()}"
            if covered < len(active_days)
            else None
        )
        return CrawlPlan(window, False, True, previous, warning)

    # ---- fetchers ----------------------------------------------------------------
    @staticmethod
    async def _try_section(coro):
        """Run one part and return `(result, None)` or `(None, exc)` on NeetCodeError."""
        try:
            return await coro, None
        except NeetCodeError as exc:
            return None, exc

    async def fetch_daily(self, days: list[str]) -> tuple[dict[str, DailyActivity], dict[str, str]]:
        self._last_daily_errors = {}
        return await queries.fetch_all_daily_activity(
            self._client, days, errors_out=self._last_daily_errors
        )

    def _raise_daily_failure(self, plan: CrawlPlan, failures: dict[str, str]) -> NoReturn:
        """Raise an informative NeetCodeError when daily-activity requests fail."""
        for exc in self._last_daily_errors.values():
            if isinstance(exc, AuthenticationError):
                raise exc
        day, sample = next(iter(sorted(failures.items())))
        first_exc = self._last_daily_errors.get(day)
        status_code = getattr(first_exc, "status_code", None)
        if len(failures) == len(plan.days):
            msg = (
                f"All {len(plan.days)} daily-activity requests failed; the stored "
                f"NeetCode data was not modified. Last error: {sample}"
            )
        else:
            msg = (
                f"{len(failures)} of {len(plan.days)} daily-activity requests failed "
                f"({day}: {sample}); the stored NeetCode data was not modified."
            )
        if any(isinstance(exc, RateLimitedError) for exc in self._last_daily_errors.values()):
            raise RateLimitedError(msg, status_code=429)
        raise RequestError(msg, status_code=status_code)

    # ---- orchestration -----------------------------------------------------------
    async def fetch_all(
        self, username: str | None = None, *, previous: Any = _UNSET
    ) -> PlatformData:
        """Fetch and normalize everything.

        `previous`: inject a stored snapshot directly (tests); the _UNSET sentinel
        loads it from the storage layer (Gist JSON), which is the production path.
        """
        cfg = self._client.config
        meta = FetchMetadata()

        if not cfg.has_credentials:
            if previous is not _UNSET and previous is not None:
                raise ConfigurationError(
                    "No NeetCode credentials configured; the stored NeetCode data was not modified."
                )
            meta.auth_status = AuthStatus.NOT_CONFIGURED
            meta.warnings.append(
                "No NeetCode credentials configured: solved_problems is empty, not complete."
            )
            return PlatformData(
                platform=self.platform,
                username=username or self._settings.neetcode_username or "unknown",
                fetched_at=self._clock(),
                statistics=PlatformStatistics(),
                metadata=meta,
            )

        if previous is _UNSET:
            previous = await self._previous_snapshot()

        # 1) identify the user (also validates the token).
        try:
            info = await queries.fetch_user_info(self._client)
        except AuthenticationError as exc:
            if previous is not None:
                raise
            meta.auth_status = AuthStatus.FAILED
            meta.warnings.append(f"solved_problems unavailable: {exc}")
            return PlatformData(
                platform=self.platform,
                username=username or self._settings.neetcode_username or "unknown",
                fetched_at=self._clock(),
                statistics=PlatformStatistics(),
                metadata=meta,
            )
        handle = info.anon_username or "unknown"
        meta.auth_status = AuthStatus.AUTHENTICATED

        if username and username.casefold() != handle.casefold():
            meta.warnings.append(
                f"given username {username!r} differs from the account's handle {handle!r}; "
                "NeetCode only returns the credential owner's data"
            )

        # 2) streak/profile/catalog concurrently; failures are fatal on incremental runs.
        (streak, streak_err), (profile, profile_err), (catalog, catalog_err) = await asyncio.gather(
            self._try_section(queries.fetch_streak_data(self._client)),
            self._try_section(queries.fetch_profile_by_handle(self._client, handle)),
            self._try_section(queries.fetch_catalog(self._client)),
        )
        self._last_streak = streak  # observability hook for the live check
        self._last_profile = profile

        if streak is None:
            assert streak_err is not None
            raise streak_err

        active_days = sorted(
            day
            for day, row in streak.activity_by_date.items()
            if row.count > 0 and queries.valid_day(day)
        )
        plan = self._plan(previous, active_days, handle)
        if plan.warning:
            meta.warnings.append(plan.warning)

        if plan.merge_previous:
            # During an incremental update, any error aborts without modifying stored JSON.
            if profile_err is not None:
                raise profile_err
            if catalog_err is not None:
                raise catalog_err
            stats: dict = {}
        else:
            if profile_err is not None:
                meta.failed_sections.append("profile")
                meta.warnings.append(f"profile unavailable: {profile_err}")
            if catalog_err is not None:
                meta.failed_sections.append("problem_catalog")
                meta.warnings.append(f"problem_catalog unavailable: {catalog_err}")
            stats = {}
            if profile is None:
                stats_res, stats_err = await self._try_section(
                    queries.fetch_user_stats(self._client)
                )
                if stats_err is not None:
                    meta.warnings.append(f"user_stats unavailable: {stats_err}")
                else:
                    stats = stats_res or {}
        catalog = catalog or {}

        # 3) crawl the day window.
        daily, failures = await self.fetch_daily(plan.days)
        if failures and (plan.merge_previous or len(failures) == len(plan.days)):
            self._raise_daily_failure(plan, failures)

        for day, message in sorted(failures.items()):
            meta.failed_sections.append(f"daily_activity:{day}")
            meta.warnings.append(f"{day}: {message}")

        # 4) normalize + merge.
        solved, submissions, warnings = normalizer.normalize_problems(daily, catalog)
        if plan.merge_previous:
            truncated_warning = next(
                (w for w in warnings if self._TRUNCATION_RE.match(w)), None
            )
            if truncated_warning is not None:
                raise ResponseParsingError(
                    f"NeetCode daily-activity response was truncated ({truncated_warning}); "
                    "the stored NeetCode data was not modified."
                )

        meta.warnings.extend(warnings)
        activity = normalizer.normalize_activity(streak, meta.warnings, now=self._clock())
        statistics = normalizer.normalize_statistics(solved, submissions, profile=profile)
        expected = normalizer.expected_from_profile(profile) if profile else None
        if expected is None:
            neetCode150 = (stats.get("problems") or {}).get("NeetCode150", {}).get("completed")
            if isinstance(neetCode150, int):
                expected = neetCode150
                meta.warnings.append(
                    "expected count taken from the NeetCode150 practice set (profile unavailable)"
                )
        meta.solved_problems_expected = expected

        fresh = PlatformData(
            platform=self.platform,
            username=handle,
            profile_url=normalizer.build_profile_url(handle),
            fetched_at=self._clock(),
            statistics=statistics,
            solved_problems=solved,
            recent_submissions=submissions,
            activity=activity,
            metadata=meta,
        )

        if plan.merge_previous and plan.previous is not None:
            since = plan.previous.fetched_at.date().isoformat()
            merged = normalizer.merge_platform_data(
                plan.previous, fresh, since=since, profile=profile
            )
        else:
            merged = fresh

        self._finalize_status(merged, plan, expected)
        return merged

    # ---- status ------------------------------------------------------------------
    _TRUNCATION_RE = re.compile(
        r"^\d{4}-\d{2}-\d{2}: API reported \d+ submissions but returned \d+$"
    )

    @classmethod
    def _finalize_status(cls, data: PlatformData, plan: CrawlPlan, expected: int | None) -> None:
        """Set solved_problems_status on the FINAL (merged) data, then re-check the
        expected count against the merged solved list."""
        meta = data.metadata
        failed_days = sum(1 for s in meta.failed_sections if s.startswith("daily_activity:"))
        truncated = any(cls._TRUNCATION_RE.match(w) for w in meta.warnings)
        if failed_days or truncated:
            meta.solved_problems_status = CollectionStatus.PARTIAL
        elif expected is not None and len(data.solved_problems) < expected:
            meta.solved_problems_status = CollectionStatus.PARTIAL
            meta.warnings.append(
                f"expected {expected} solved problems but only {len(data.solved_problems)} "
                "have submission history; NeetCode reset submission data after March 22, 2026"
            )
        else:
            # Covers both a successful crawl and an empty one: a brand-new empty
            # account, or a snapshot already newer than every active day.
            meta.solved_problems_status = CollectionStatus.COMPLETE
            if expected is not None and len(data.solved_problems) > expected:
                meta.warnings.append(
                    f"collected {len(data.solved_problems)} solved problems but the profile "
                    f"reports {expected}"
                )
