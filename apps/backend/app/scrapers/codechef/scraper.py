"""CodeChef adapter: coordinates client, parser and normalizer."""

from dataclasses import dataclass, field
from datetime import datetime, timezone

from app.config import Settings, get_settings
from app.models.common import (
    ActivityCalendar,
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
)
from app.scrapers.codechef import normalizer, parser
from app.scrapers.codechef.client import CodeChefClient
from app.scrapers.codechef.exceptions import (
    CodeChefError,
    ConfigurationError,
    RateLimitedError,
    RequestError,
    UserNotFoundError,
)
from app.scrapers.codechef.models import CCProfile, CCSubmission


@dataclass
class SubmissionsFetch:
    """Result of paginating the submission history."""

    submissions: list[CCSubmission]
    complete: bool  # False => `submissions` is only the newest part of the history
    warnings: list[str] = field(default_factory=list)


class CodeChefScraper:
    platform = "codechef"

    def __init__(
        self,
        client: CodeChefClient | None = None,
        settings: Settings | None = None,
        *,
        max_pages: int = 10,
        recent_limit: int = 20,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or CodeChefClient(self._settings)
        self._max_pages = max_pages
        self._recent_limit = recent_limit

    async def __aenter__(self) -> "CodeChefScraper":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.close()

    # ---- fetchers ---------------------------------------------------------------
    async def fetch_profile(self, handle: str) -> CCProfile:
        html = await self._client.get_profile_html(handle)
        return parser.parse_profile(html, handle)

    async def fetch_submissions(self, handle: str) -> SubmissionsFetch:
        """Paginate the submission history, newest first (about 12 per page).

        Raises if the first page fails. If a later page fails or the page budget runs
        out, returns what was retrieved with complete=False. The history only counts as
        complete once a page past the end comes back empty (or repeats the last page):
        the reported `max_page` is not trusted for that, since its indexing was never
        verified against the real last page.
        """
        collected: list[CCSubmission] = []
        seen_ids: set[str] = set()
        warnings: list[str] = []
        last_keys: list[tuple] | None = None
        max_page: int | None = None
        fetched = 0
        page = 0
        complete = False

        while True:
            if fetched >= self._max_pages:
                warnings.append(f"Stopped after {fetched} pages (page budget).")
                break
            try:
                payload = await self._client.get_recent_submissions(handle, page)
                result = parser.parse_submissions_payload(payload)
            except CodeChefError as exc:
                if fetched == 0:
                    raise
                past_end = max_page is not None and page >= max_page
                if past_end and isinstance(exc, RequestError) and not isinstance(exc, RateLimitedError):
                    warnings.append(f"Page {page} (past the reported last page) failed: {exc}")
                    complete = True  # the end-of-history probe was refused, not blocked
                else:
                    warnings.append(f"Fetching submissions page {page} failed: {exc}")
                break
            fetched += 1
            max_page = result.max_page if result.max_page is not None else max_page

            keys = [item.key for item in result.submissions]
            if not result.submissions or keys == last_keys:
                complete = True  # past the end: empty, or the last page served again
                break
            last_keys = keys

            for item in result.submissions:
                if item.solution_id:
                    if item.solution_id in seen_ids:
                        continue
                    seen_ids.add(item.solution_id)
                collected.append(item)
            page += 1

        if not complete:
            total = f" of {max_page}" if max_page else ""
            warnings.append(
                f"Submission history is INCOMPLETE ({len(collected)} newest submissions, "
                f"{fetched}{total} pages)."
            )
        return SubmissionsFetch(collected, complete, list(dict.fromkeys(warnings)))

    # ---- orchestration ----------------------------------------------------------
    async def fetch_all(self, username: str | None = None) -> PlatformData:
        username = username or self._settings.codechef_username
        if not username:
            raise ConfigurationError("No CodeChef username given and CODECHEF_USERNAME is not set.")

        # Public pages: no credentials involved.
        meta = FetchMetadata(auth_status=AuthStatus.NOT_REQUIRED)

        def note_failure(section: str, exc: CodeChefError) -> None:
            meta.failed_sections.append(section)
            meta.warnings.append(f"{section} unavailable: {exc}")

        # Sequential on purpose: the client throttles to stay under Cloudflare's limit.
        profile: CCProfile | None = None
        try:
            profile = await self.fetch_profile(username)
        except UserNotFoundError:
            raise
        except CodeChefError as exc:
            note_failure("profile", exc)
        canonical = profile.handle if profile else username

        fetched: SubmissionsFetch | None = None
        try:
            fetched = await self.fetch_submissions(canonical)
        except CodeChefError as exc:
            note_failure("submissions", exc)

        submissions = fetched.submissions if fetched else None
        solved = normalizer.normalize_solved_problems(submissions) if submissions is not None else []
        expected = profile.total_problems_solved if profile else None
        meta.solved_problems_expected = expected

        if fetched:
            meta.warnings.extend(fetched.warnings)
            if fetched.complete and (expected is None or len(solved) == expected):
                meta.solved_problems_status = CollectionStatus.COMPLETE
            elif fetched.submissions:
                meta.solved_problems_status = CollectionStatus.PARTIAL
                if fetched.complete:
                    meta.warnings.append(
                        f"The submission history lists {len(solved)} solved problems but the "
                        f"profile reports {expected}; the solved list is treated as partial."
                    )

        contest = normalizer.normalize_contest(profile)
        if profile is not None or submissions is not None:
            statistics = normalizer.normalize_statistics(
                profile, submissions, bool(fetched and fetched.complete), contest
            )
        else:
            statistics = PlatformStatistics(contest=contest)
        activity: ActivityCalendar | None = (
            normalizer.normalize_calendar(profile.heatmap) if profile else None
        )

        return PlatformData(
            platform=self.platform,
            username=canonical,
            profile_url=normalizer.build_profile_url(canonical),
            fetched_at=datetime.now(timezone.utc),
            statistics=statistics,
            solved_problems=solved,
            recent_submissions=(
                normalizer.normalize_submissions(submissions, self._recent_limit)
                if submissions is not None
                else []
            ),
            activity=activity,
            metadata=meta,
        )