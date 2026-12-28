"""Naukri Code360 adapter: coordinates client, queries, response models and normalizer.

Request flow (everything that can run concurrently does):

    login (mint a 1-hour studio_at from studio_rt)
      -> auth_details                              (identity + profile uuid)
      -> view_solved_problems, 10 rows per page    (the distinct solved-problem ledger)
      -> for every solved problem, concurrently:
             problem_detail  -> problem_id, difficulty, topics
             submission/list -> every attempt on that problem

Every solved problem is opened on every run. Code360's solved list only records the
FIRST accepted solve, so re-solves of an old problem are invisible there; narrowing
the crawl to recently-solved problems would silently miss them. The full attempt
history returned by submission/list is therefore what keeps the Gist JSON current.

A failed problem is recorded in metadata.failed_sections and the snapshot becomes
PARTIAL; RefreshService's snapshot protection then keeps a previously complete
snapshot instead of overwriting it with a thinner one.
"""

import logging
from datetime import datetime, timezone
from typing import Any

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
)
from app.scrapers.code360 import normalizer, queries
from app.scrapers.code360.client import Code360Client
from app.storage import SnapshotCorruptedError

logger = logging.getLogger(__name__)
_UNSET = object()


class Code360Scraper:
    platform = "code360"
    storage_key = "code360"  # Gist file key

    def __init__(
        self,
        client: Code360Client | None = None,
        settings: Settings | None = None,
        *,
        store: Any | None = None,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or Code360Client(self._settings)
        self._store = store
        self._owns_store = store is None

    async def __aenter__(self) -> "Code360Scraper":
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
        """The stored snapshot via the storage layer, or None on the first run."""
        if self._store is None:
            from app.storage import GistStore

            self._store = GistStore(settings=self._settings)
        try:
            return await self._store.load(self.storage_key)
        except SnapshotCorruptedError as exc:
            logger.warning(
                "Stored Code360 snapshot is unreadable (%s); treating as first run.", exc
            )
            return None

    async def fetch_all(
        self, username: str | None = None, *, previous: Any = _UNSET
    ) -> PlatformData:
        """Fetch everything for the account the cookies belong to.

        Raises ConfigurationError when the cookie is missing and AuthenticationError
        when Code360 rejects it; RefreshService records the failure and keeps the
        stored snapshot untouched.
        """
        await self._client.login()

        if previous is _UNSET:
            previous = await self._previous_snapshot()

        identity = await queries.fetch_identity(self._client)
        entries, expected_total, truncated = await queries.fetch_all_solved(self._client)
        bundles = await queries.fetch_all_bundles(self._client, entries)

        solved, submissions, warnings, failed = normalizer.normalize(
            entries, {bundle.offering_id: bundle for bundle in bundles}
        )
        statistics = normalizer.normalize_statistics(solved, submissions)
        activity = normalizer.normalize_activity(submissions)

        handle = identity.screen_name or identity.name or identity.uuid
        meta = FetchMetadata(
            auth_status=AuthStatus.AUTHENTICATED,
            solved_problems_expected=expected_total,
            failed_sections=failed,
            warnings=warnings,
        )
        if truncated:
            meta.failed_sections.append("solved_problem_list")
            meta.warnings.append(f"Stopped after {queries.MAX_PAGES} pages (page budget).")

        if previous is not None:
            if (previous.username or "").casefold() != handle.casefold():
                meta.warnings.append(
                    f"stored snapshot belongs to {previous.username!r}, not {handle!r}: "
                    "ignoring the stored data"
                )
            else:
                if previous.metadata.solved_problems_status != CollectionStatus.COMPLETE:
                    meta.warnings.append(
                        "previous snapshot was incomplete: re-reading every solved problem to heal it"
                    )
                since = previous.fetched_at.astimezone(normalizer.SITE_TZ).date().isoformat()
                prev_solved = {p.problem_id for p in previous.solved_problems}
                prev_subs = {s.submission_id for s in previous.recent_submissions}
                new_solved = sum(1 for p in solved if p.problem_id not in prev_solved)
                new_subs = sum(1 for s in submissions if s.submission_id not in prev_subs)
                meta.warnings.append(
                    f"full refresh: {new_solved} newly solved problems since {since} "
                    f"({new_subs} new submissions)"
                )

        if failed or truncated or (expected_total is not None and len(solved) != expected_total):
            meta.solved_problems_status = CollectionStatus.PARTIAL
            if expected_total is not None and len(solved) != expected_total:
                meta.warnings.append(
                    f"collected {len(solved)} solved problems but Code360 reports {expected_total}"
                )
        else:
            meta.solved_problems_status = CollectionStatus.COMPLETE
        meta.warnings = list(dict.fromkeys(meta.warnings))

        return PlatformData(
            platform=self.platform,
            username=handle,
            profile_url=normalizer.build_profile_url(identity.uuid),
            fetched_at=datetime.now(timezone.utc),
            statistics=statistics,
            solved_problems=solved,
            recent_submissions=submissions,
            activity=activity,
            metadata=meta,
        )