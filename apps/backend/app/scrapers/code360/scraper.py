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

from datetime import datetime, timezone

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
)
from app.scrapers.code360 import normalizer, queries
from app.scrapers.code360.client import Code360Client


class Code360Scraper:
    platform = "code360"

    def __init__(
        self,
        client: Code360Client | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or Code360Client(self._settings)

    async def __aenter__(self) -> "Code360Scraper":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.close()

    async def fetch_all(self, username: str | None = None) -> PlatformData:
        """Fetch everything for the account the cookies belong to.

        Raises ConfigurationError when the cookie is missing and AuthenticationError
        when Code360 rejects it; RefreshService records the failure and keeps the
        stored snapshot untouched.
        """
        await self._client.login()

        identity = await queries.fetch_identity(self._client)
        entries, expected_total = await queries.fetch_all_solved(self._client)
        bundles = await queries.fetch_all_bundles(self._client, entries)

        solved, submissions, warnings, failed = normalizer.normalize(
            entries, {bundle.offering_id: bundle for bundle in bundles}
        )
        statistics = normalizer.normalize_statistics(solved, submissions)
        activity = normalizer.normalize_activity(submissions)

        meta = FetchMetadata(
            auth_status=AuthStatus.AUTHENTICATED,
            solved_problems_expected=expected_total,
            failed_sections=failed,
            warnings=warnings,
        )
        if failed or (expected_total is not None and len(solved) != expected_total):
            meta.solved_problems_status = CollectionStatus.PARTIAL
            if expected_total is not None and len(solved) != expected_total:
                meta.warnings.append(
                    f"collected {len(solved)} solved problems but Code360 reports {expected_total}"
                )
        else:
            meta.solved_problems_status = CollectionStatus.COMPLETE

        return PlatformData(
            platform=self.platform,
            username=identity.screen_name or identity.name or identity.uuid,
            profile_url=normalizer.build_profile_url(identity.uuid),
            fetched_at=datetime.now(timezone.utc),
            statistics=statistics,
            solved_problems=solved,
            recent_submissions=submissions,
            activity=activity,
            metadata=meta,
        )