"""AtCoder adapter: coordinates client, queries, response models and normalizer.

Data comes from the public kenkoooo AtCoder Problems API:

    /atcoder-api/v3/user/submissions?user=...&from_second=...  oldest first, up to 500
    /atcoder-api/v3/user/ac_rank?user=...                      {"count", "rank"}
    /atcoder-api/v3/user/streak_rank?user=...                  {"count", "rank"}
    /resources/contests.json
    /resources/problems.json
    /resources/problem-models.json

Incremental crawling: submissions come OLDEST first and are paginated forward with
`from_second` until a page has fewer than 500 rows. The snapshot stores submissions
newest-first. On a later run the walk starts at the stored second-newest submission's
timestamp (inclusive) and paginates forward to the end of the history, then merges the
new rows by submission id. The overlap row(s) at the top of the stored history are
re-fetched on purpose, so a same-second boundary is never skipped.

Failure semantics: if the submission walk, profile (ac_rank/streak_rank) or a resource
fetch fails on an incremental run, the adapter RAISES — RefreshService then records the
failure and the stored JSON is left untouched, so the next run retries the same window.
On a first/full run failures are recorded in metadata and the result is partial.
"""

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TypeVar
from urllib.parse import unquote, urlparse

from pydantic import TypeAdapter, ValidationError

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    PlatformStatistics,
    SolvedProblem,
)
from app.scrapers.atcoder import normalizer, queries
from app.scrapers.atcoder.client import AtCoderClient
from app.scrapers.atcoder.exceptions import (
    AtCoderError,
    ConfigurationError,
    RequestError,
    ResponseParsingError,
    UserNotFoundError,
)
from app.scrapers.atcoder.models import (
    ATContest,
    ATProblem,
    ATProblemModel,
    ATRank,
    ATSubmission,
)
from app.storage.exceptions import SnapshotCorruptedError

T = TypeVar("T")

_PAGE_SIZE = 500  # AtCoder Problems API returns up to 500 submissions per call
_TOPICS_CONCURRENCY = 8

_SUBMISSIONS = TypeAdapter(list[ATSubmission])
_RANK = TypeAdapter(ATRank)
_CONTESTS = TypeAdapter(list[ATContest])
_PROBLEMS = TypeAdapter(list[ATProblem])
_PROBLEM_MODELS = TypeAdapter(dict[str, ATProblemModel])


@dataclass
class SubmissionsFetch:
    """Result of walking the submission history."""

    submissions: list[ATSubmission]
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


class AtCoderScraper:
    platform = "atcoder"
    storage_key = "atcoder"  # Gist file key

    def __init__(
        self,
        client: AtCoderClient | None = None,
        settings: Settings | None = None,
        *,
        max_pages: int | None = None,  # None => fetch until the history ends
        store: Any | None = None,
    ) -> None:
        self._settings = settings or (client.settings if client else None) or get_settings()
        self._owns_client = client is None
        self._client = client or AtCoderClient(self._settings)
        self._max_pages = max_pages
        self._store = store
        self._owns_store = store is None

    async def __aenter__(self) -> "AtCoderScraper":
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
                "Stored AtCoder snapshot is unreadable (%s); doing a full crawl.", exc
            )
            return None

    # ---- helpers ----------------------------------------------------------------
    @staticmethod
    def _validate(adapter: TypeAdapter[T], result: object, what: str) -> T:
        try:
            return adapter.validate_python(result)
        except ValidationError as exc:
            raise ResponseParsingError(
                f"Unexpected AtCoder response shape for {what}."
            ) from exc

    # ---- planning ----------------------------------------------------------------
    @staticmethod
    def _marker(previous: PlatformData) -> datetime | None:
        """Incremental watermark: the second-newest stored submission time.

        Using the second entry (or the newest when only one is stored) makes the
        walk re-read an already stored row as an overlap anchor, so nothing on a
        same-second boundary is skipped. An older still-pending submission pulls
        the marker back so its verdict is refreshed once judging finishes. None
        when the stored history is empty.
        """
        times = sorted(
            (s.submitted_at for s in previous.recent_submissions if s.submitted_at),
            reverse=True,
        )
        if not times:
            return None
        marker = times[1] if len(times) > 1 else times[0]
        # Unjudged/pending submissions must be re-fetched until a final verdict
        # arrives, even after newer submissions push them below the overlap row.
        pending = [
            s.submitted_at
            for s in previous.recent_submissions
            if s.submitted_at and s.status in normalizer.PENDING_STATUSES
        ]
        if pending:
            marker = min(marker, min(pending))
        return marker

    @staticmethod
    def _plan(previous: PlatformData | None, handle: str) -> CrawlPlan:
        """Walk the whole history, or resume from the stored marker."""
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
        # A partial snapshot can be stored with no failed section (capped full walk),
        # but its history is truncated, so only a COMPLETE snapshot with no failed
        # section that feeds the merge is safe to resume from.
        broken = meta.solved_problems_status != CollectionStatus.COMPLETE or any(
            s in ("profile", "submissions", "problems", "problem_models")
            for s in meta.failed_sections
        )
        if broken:
            return CrawlPlan(
                True,
                True,
                previous,
                "previous snapshot was incomplete (failed sections or partial history): "
                "fetching every page to heal it",
            )
        if AtCoderScraper._marker(previous) is None:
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
            "incremental fetch: resuming from the stored submission marker",
        )

    # ---- fetchers ---------------------------------------------------------------
    async def _user_request(
        self, path: str, params: dict[str, Any], adapter: TypeAdapter[T], what: str, handle: str
    ) -> T:
        try:
            result = await self._client.execute(path, params)
        except RequestError as exc:
            if exc.status_code == 404:
                raise UserNotFoundError(f"AtCoder user '{handle}' was not found.") from exc
            raise
        return self._validate(adapter, result, what)

    async def fetch_ac_rank(self, handle: str) -> ATRank | None:
        try:
            return await self._user_request(
                queries.USER_AC_RANK,
                queries.user_ac_rank_params(handle),
                _RANK,
                "AC rank",
                handle,
            )
        except UserNotFoundError as exc:
            # kenkoooo returns 404 both for missing users and for real users with
            # no accepted submissions. Check the profile page to tell them apart.
            if await self._client.user_exists(handle):
                return None
            raise UserNotFoundError(
                f"AtCoder user '{handle}' was not found."
            ) from exc

    async def fetch_streak_rank(self, handle: str) -> ATRank | None:
        try:
            return await self._user_request(
                queries.USER_STREAK_RANK,
                queries.user_streak_rank_params(handle),
                _RANK,
                "streak rank",
                handle,
            )
        except UserNotFoundError:
            # Same 404 semantics as ac_rank; a user with no AC submissions has no
            # streak row. Existence was already checked by fetch_ac_rank.
            return None

    async def fetch_problems(self) -> list[ATProblem]:
        result = await self._client.execute(queries.RESOURCE_PROBLEMS)
        return self._validate(_PROBLEMS, result, "problems")

    async def fetch_problem_models(self) -> dict[str, ATProblemModel]:
        result = await self._client.execute(queries.RESOURCE_PROBLEM_MODELS)
        return self._validate(_PROBLEM_MODELS, result, "problem models")

    async def fetch_contests(self) -> list[ATContest]:
        result = await self._client.execute(queries.RESOURCE_CONTESTS)
        return self._validate(_CONTESTS, result, "contests")

    async def _fetch_problem_topics(
        self,
        problem: SolvedProblem,
    ) -> tuple[list[str], bool]:
        """Best-effort topic lookup for one solved problem, matched by problem_url.

        Returns `(topics, ok)` where `ok=False` means the topics API errored or was
        unavailable; callers leave `topics` empty and never fail the scrape.
        """
        fetcher = getattr(self._client, "fetch_topics_search", None)
        if fetcher is None or not problem.problem_url:
            return [], True
        search = problem.problem_id or unquote(
            urlparse(str(problem.problem_url)).path.rstrip("/").split("/")[-1]
        )
        if not search:
            return [], True
        try:
            items = await fetcher(search, limit=queries.TOPICS_SEARCH_LIMIT)
            return normalizer.extract_problem_topics(items, problem.problem_url), True
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "AtCoder topics lookup failed for %s: %s", search, exc
            )
            return [], False

    async def _enrich_solved_topics(
        self,
        solved: list[SolvedProblem],
        previous_solved: Iterable[SolvedProblem],
    ) -> list[SolvedProblem]:
        """Fill topics for newly solved problems or stored ones whose topics are empty."""
        if not solved:
            return solved
        previous_by_key = {normalizer.solved_key(p): p for p in previous_solved}
        enriched = list(solved)
        pending_indices: list[int] = []

        for index, problem in enumerate(solved):
            old = previous_by_key.get(normalizer.solved_key(problem))
            if old is not None and old.topics:
                enriched[index] = problem.model_copy(update={"topics": list(old.topics)})
            else:
                pending_indices.append(index)

        if not pending_indices:
            return enriched

        for start in range(0, len(pending_indices), _TOPICS_CONCURRENCY):
            batch = pending_indices[start : start + _TOPICS_CONCURRENCY]
            results = await asyncio.gather(
                *(self._fetch_problem_topics(solved[i]) for i in batch)
            )
            any_ok = False
            for index, (topics, ok) in zip(batch, results, strict=True):
                if ok:
                    any_ok = True
                enriched[index] = enriched[index].model_copy(
                    update={"topics": topics if ok else []}
                )
            if not any_ok:
                logging.getLogger(__name__).warning(
                    "AtCoder topics API unavailable; skipping remaining %d problem lookups.",
                    len(pending_indices) - (start + len(batch)),
                )
                break
        return enriched

    async def _fetch_submission_page(self, handle: str, from_second: int) -> list[ATSubmission]:
        result = await self._client.execute(
            queries.USER_SUBMISSIONS,
            queries.user_submissions_params(handle, from_second),
        )
        return self._validate(_SUBMISSIONS, result, "submissions")

    async def fetch_submissions(
        self,
        handle: str,
        marker: datetime | None = None,
        *,
        fail_fast: bool = False,
    ) -> SubmissionsFetch:
        """Paginate the submission history forward from `marker` (or 0).

        The API returns up to 500 rows per call, oldest first, with
        `epoch_second >= from_second`. The walk ends when a page has fewer than
        500 rows (or is empty). The last second is kept inclusive on the next call
        and rows are deduplicated by submission id, so multiple submissions in the
        same second at a page boundary are never skipped.

        `fail_fast`: on a run that merges into the stored snapshot, raise when a
        later page fails or the walk is capped (`max_pages` set), so a gapped window
        is never merged into the stored snapshot.

        Raises if the first page fails.
        """
        from_second = int(marker.timestamp()) if marker is not None else 0
        collected: list[ATSubmission] = []
        seen: set[int] = set()
        warnings: list[str] = []
        pages = 0
        complete = False

        while True:
            if self._max_pages is not None and pages >= self._max_pages:
                warnings.append(f"Stopped after {pages} pages (page budget).")
                break
            try:
                page = await self._fetch_submission_page(handle, from_second)
            except AtCoderError as exc:
                if pages == 0:
                    raise
                if fail_fast:
                    raise RequestError(
                        f"Fetching AtCoder submissions from {from_second} failed ({exc}); "
                        "the stored AtCoder data was not modified."
                    ) from exc
                warnings.append(f"Fetching submissions from {from_second} failed: {exc}")
                break
            pages += 1

            if not page:
                complete = True
                break

            new_items = 0
            for item in page:
                if item.id in seen:
                    continue
                seen.add(item.id)
                collected.append(item)
                new_items += 1

            last = page[-1]
            if len(page) < _PAGE_SIZE:
                complete = True
                break
            if new_items == 0:
                # The whole page was one second already fetched; step past it so the
                # walk cannot loop forever.
                warnings.append(
                    "AtCoder returned a full page with no new submissions; "
                    "advancing past that second."
                )
                from_second = last.epoch_second + 1
                continue
            # Keep the last second inclusive: a same-second row may sit on the next
            # page. The duplicate row is removed by the id dedupe above.
            from_second = last.epoch_second

        if not complete:
            warnings.append(
                f"Submission history is INCOMPLETE ({len(collected)} submissions retrieved)."
            )
        return SubmissionsFetch(collected, complete, list(dict.fromkeys(warnings)))

    # ---- orchestration ----------------------------------------------------------
    async def fetch_all(self, username: str | None = None) -> PlatformData:
        username = (username or self._settings.atcoder_username or "").strip()
        if not username:
            raise ConfigurationError(
                "No AtCoder username given and ATCODER_USERNAME is not set."
            )

        # Public API: no credentials involved.
        meta = FetchMetadata(auth_status=AuthStatus.NOT_REQUIRED)

        def note_failure(section: str, exc: AtCoderError) -> None:
            meta.failed_sections.append(section)
            meta.warnings.append(f"{section} unavailable: {exc}")

        canonical = username
        ac_rank: ATRank | None = None
        # streak_rank.count is AtCoder's all-time longest JST first-AC streak, not
        # the current streak, so it is validated but not mapped to current_streak;
        # the activity calendar computes that from submission times.
        _streak_rank: ATRank | None = None
        profile_exc: AtCoderError | None = None
        try:
            ac_rank = await self.fetch_ac_rank(username)
        except UserNotFoundError:
            raise
        except AtCoderError as exc:
            profile_exc = exc
        if profile_exc is None:
            try:
                _streak_rank = await self.fetch_streak_rank(username)
            except UserNotFoundError:
                raise
            except AtCoderError as exc:
                profile_exc = exc
        if profile_exc is not None:
            note_failure("profile", profile_exc)

        previous = await self._previous_snapshot()
        plan = self._plan(previous, canonical)
        if plan.warning:
            meta.warnings.append(plan.warning)

        if profile_exc is not None and plan.merge_previous:
            # Merging without fresh AC/streak stats would advance the stored marker
            # past stale profile fields. Fail and leave the stored JSON untouched.
            raise profile_exc

        marker = (
            self._marker(previous)
            if not plan.full and previous is not None
            else None
        )

        submissions: list[ATSubmission] | None = None
        fetched: SubmissionsFetch | None = None
        try:
            fetched = await self.fetch_submissions(
                canonical, marker, fail_fast=plan.merge_previous
            )
        except AtCoderError as exc:
            if plan.merge_previous:
                # Incremental runs must never leave a half-updated snapshot.
                raise
            note_failure("submissions", exc)
        else:
            meta.warnings.extend(fetched.warnings)
            submissions = fetched.submissions
            if fetched.complete:
                meta.solved_problems_status = CollectionStatus.COMPLETE
            elif fetched.submissions:
                meta.solved_problems_status = CollectionStatus.PARTIAL

        if plan.merge_previous and fetched is not None and not fetched.complete:
            # The walk stopped before the end of history (a page budget or a page
            # failure): merging a gapped window would corrupt the stored data.
            raise RequestError(
                "The incremental AtCoder fetch did not reach the end of the history; "
                "the stored AtCoder data was not modified."
            )

        problems: list[ATProblem] | None = None
        try:
            problems = await self.fetch_problems()
        except AtCoderError as exc:
            if plan.merge_previous:
                raise
            note_failure("problems", exc)

        problem_models: dict[str, ATProblemModel] | None = None
        try:
            problem_models = await self.fetch_problem_models()
        except AtCoderError as exc:
            if plan.merge_previous:
                raise
            note_failure("problem_models", exc)

        contests: list[ATContest] | None = None
        try:
            contests = await self.fetch_contests()
        except AtCoderError as exc:
            if plan.merge_previous:
                raise
            note_failure("contests", exc)

        problems_by_id = {p.id: p for p in problems} if problems is not None else {}
        models_by_id = problem_models or {}

        contest = normalizer.normalize_contest(ac_rank, contests, submissions)
        solved = (
            normalizer.normalize_solved_problems(submissions, problems_by_id, models_by_id)
            if submissions is not None
            else []
        )
        if solved:
            previous_solved = (
                plan.previous.solved_problems
                if plan.merge_previous and plan.previous is not None
                else ()
            )
            solved = await self._enrich_solved_topics(solved, previous_solved)
        statistics = normalizer.normalize_statistics(submissions, solved, ac_rank, contest)
        normalized_submissions = (
            normalizer.normalize_submissions(submissions, problems_by_id)
            if submissions is not None
            else []
        )
        activity = (
            normalizer.normalize_calendar(submissions)
            if submissions is not None
            else None
        )

        fresh = PlatformData(
            platform=self.platform,
            username=canonical,
            profile_url=normalizer.build_profile_url(canonical),
            fetched_at=datetime.now(timezone.utc),
            statistics=statistics,
            solved_problems=solved,
            recent_submissions=normalized_submissions,
            activity=activity,
            metadata=meta,
        )

        if plan.merge_previous and plan.previous is not None:
            since_str = plan.previous.fetched_at.date().isoformat()
            merged = normalizer.merge_platform_data(
                plan.previous,
                fresh,
                since=since_str,
                contests=contests,
                problems=problems_by_id,
            )
        else:
            merged = fresh

        if (
            merged.metadata.failed_sections
            and merged.metadata.solved_problems_status != CollectionStatus.UNAVAILABLE
        ):
            merged.metadata.solved_problems_status = CollectionStatus.PARTIAL

        return merged
