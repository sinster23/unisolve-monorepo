"""GFG fetch_all orchestration tests: fake client, injected snapshots, no network.

Covers the contract that matters for the stored Gist JSON:
  * first run -> every solved problem opened once, nothing merged
  * later run -> only the window problems opened, result merged into the snapshot
  * a problem failing on an incremental run -> RequestError raised (RefreshService
    keeps the stored JSON), with a message that says the stored data was not modified
  * a problem failing on a full run -> recorded as a partial snapshot, not raised
  * the previous snapshot is loaded from the "gfg" Gist key (not "geeksforgeeks")

Run from apps/backend:   pytest tests/gfg/test_gfg_fetch_all.py
"""

import re
from datetime import datetime, timezone

import pytest

from app.models.common import AuthStatus, CollectionStatus, PlatformData
from app.scrapers.gfg import queries
from app.scrapers.gfg.exceptions import AuthenticationError, RequestError
from app.scrapers.gfg.scraper import GFGScraper
from tests.gfg.test_gfg_incremental import platform_data, solved_problem, submission

UTC = timezone.utc
HANDLE = "tester"


class FakeConfig:
    has_credentials = True
    username = HANDLE
    tz = UTC


class FakeClient:
    """Canned GFG endpoint answers; records every problem slug it was asked for."""

    def __init__(
        self,
        listing: dict[str, dict],
        details: dict[str, dict],
        *,
        count: int | None = None,
        fail_slugs: set[str] | None = None,
        fail_login: Exception | None = None,
    ):
        self.config = FakeConfig()
        self.settings = None
        self._listing = listing
        self._details = details
        self._count = count if count is not None else len(listing)
        self.fail_slugs = fail_slugs or set()
        self.fail_login = fail_login
        self.requested_slugs: list[str] = []
        self.logged_in = False

    async def login(self) -> None:
        if self.fail_login is not None:
            raise self.fail_login
        self.logged_in = True

    async def close(self) -> None:
        pass

    async def get_text(self, url: str, what: str) -> str:
        return "<html></html>"  # no total_problems_solved; the listing count is the fallback

    async def post_json(self, url: str, payload: dict, what: str) -> dict:
        assert url == queries.SOLVED_LIST_URL
        return {
            "count": self._count,
            "result": {
                "medium": {
                    str(i): {"slug": slug, **entry}
                    for i, (slug, entry) in enumerate(self._listing.items())
                }
            },
        }

    async def get_json(self, url: str, what: str):
        if url == queries.USER_INFO_URL:
            return {"handle": HANDLE}
        match = re.search(r"/problems/([^/]+)/submissions/user/", url)
        assert match is not None, url
        slug = match.group(1)
        self.requested_slugs.append(slug)
        if slug in self.fail_slugs:
            raise RequestError(f"{slug} request exploded", status_code=500)
        return {"results": self._details[slug]}


class FakeStore:
    def __init__(self, previous: PlatformData | None = None):
        self.previous = previous
        self.loaded: list[str] = []
        self.saved: list[tuple[str, PlatformData]] = []

    async def load(self, platform: str) -> PlatformData | None:
        self.loaded.append(platform)
        return self.previous

    async def save(self, platform: str, data: PlatformData):
        self.saved.append((platform, data))

    async def close(self) -> None:
        pass


def sub_payload(subtime: str, sid: str, *, correct: bool = True) -> dict:
    return {
        "submission_id": sid,
        "subtime": subtime,
        "exec_status": 1 if correct else 0,
        "exec_status_text": "Correct" if correct else "Wrong Answer",
        "lang": "cpp",
        "lang_display_name": "C++",
    }


def problem_payload(slug: str, *subs: dict) -> dict:
    return {
        "slug": slug,
        "problem_name": slug.replace("-", " ").title(),
        "problem_level_text": "Medium",
        "submissions": list(subs),
    }


def scraper_for(client: FakeClient, store: FakeStore) -> GFGScraper:
    return GFGScraper(client=client, settings=None, store=store)


async def test_first_run_opens_every_problem_and_loads_the_gfg_key():
    listing = {
        "p1": {"pname": "P1", "user_subtime": "2026-12-03 10:00:00"},
        "p2": {"pname": "P2", "user_subtime": "2026-12-04 10:00:00"},
    }
    details = {
        "p1": problem_payload("p1", sub_payload("2026-12-03 10:00:00", "s1")),
        "p2": problem_payload("p2", sub_payload("2026-12-04 10:00:00", "s2")),
    }
    client = FakeClient(listing, details)
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all()

    assert client.logged_in
    assert client.requested_slugs == ["p1", "p2"]
    assert store.loaded == ["gfg"]  # not "geeksforgeeks"
    assert {p.problem_id for p in data.solved_problems} == {"p1", "p2"}
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.solved_problems_expected == 2
    assert data.statistics.total_solved == 2


async def test_incremental_run_opens_only_window_problems_and_merges():
    snapshot_time = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    previous = platform_data(
        username=HANDLE,
        fetched_at=snapshot_time,
        solved=[
            solved_problem("old", datetime(2026, 11, 1, tzinfo=UTC)),
            solved_problem("touch", datetime(2026, 12, 1, tzinfo=UTC)),
        ],
        submissions=[
            submission("old", datetime(2026, 11, 1, tzinfo=UTC), sid="s_old"),
            submission("touch", datetime(2026, 12, 1, tzinfo=UTC), sid="s_touch_old"),
        ],
    )
    listing = {
        "old": {"pname": "Old", "user_subtime": "2026-12-01 10:00:00"},  # before -> skipped
        "touch": {"pname": "Touch", "user_subtime": "2026-12-02 10:00:00"},  # snapshot day -> opened
        "new": {"pname": "New", "user_subtime": "2026-12-03 10:00:00"},  # after -> opened
    }
    details = {
        "touch": problem_payload(
            "touch",
            sub_payload("2026-12-01 10:00:00", "s_touch_old"),
            sub_payload("2026-12-02 10:00:00", "s_touch_new"),
        ),
        "new": problem_payload("new", sub_payload("2026-12-03 10:00:00", "s_new")),
    }
    client = FakeClient(listing, details)
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all()

    assert client.requested_slugs == ["touch", "new"]
    assert {p.problem_id for p in data.solved_problems} == {"old", "touch", "new"}
    assert {s.submission_id for s in data.recent_submissions} == {
        "s_old", "s_touch_old", "s_touch_new", "s_new",
    }
    assert data.statistics.total_solved == 3
    assert data.fetched_at > snapshot_time
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert any(
        "incremental fetch: 2 new submissions since 2026-12-02" in w
        for w in data.metadata.warnings
    )
    # The old problem was never re-opened, so its fresh row is the stored one.
    old = next(p for p in data.solved_problems if p.problem_id == "old")
    assert old.first_submitted_at == datetime(2026, 11, 1, tzinfo=UTC)
    assert store.saved == []


async def test_incremental_problem_failure_raises_and_leaves_the_snapshot_alone():
    snapshot_time = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    previous = platform_data(
        username=HANDLE,
        fetched_at=snapshot_time,
        solved=[solved_problem("touch", datetime(2026, 12, 1, tzinfo=UTC))],
        submissions=[submission("touch", datetime(2026, 12, 1, tzinfo=UTC), sid="s_touch_old")],
    )
    before = previous.model_copy(deep=True)
    listing = {"touch": {"pname": "Touch", "user_subtime": "2026-12-02 10:00:00"}}
    client = FakeClient(listing, {}, fail_slugs={"touch"})
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        with pytest.raises(RequestError) as info:
            await scraper.fetch_all()

    assert "stored GFG data was not modified" in str(info.value)
    assert client.requested_slugs == ["touch"]  # retried the window, then aborted
    assert previous == before  # the injected snapshot was not mutated
    assert store.saved == []  # nothing written


async def test_full_run_partial_problem_failure_is_recorded_not_raised():
    listing = {
        "p1": {"pname": "P1", "user_subtime": "2026-12-03 10:00:00"},
        "p2": {"pname": "P2", "user_subtime": "2026-12-04 10:00:00"},
    }
    details = {"p1": problem_payload("p1", sub_payload("2026-12-03 10:00:00", "s1"))}
    client = FakeClient(listing, details, fail_slugs={"p2"})
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert [p.problem_id for p in data.solved_problems] == ["p1"]
    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert "submissions:p2" in data.metadata.failed_sections


async def test_explicit_slugs_merge_into_a_matching_snapshot():
    snapshot_time = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    previous = platform_data(
        username=HANDLE,
        fetched_at=snapshot_time,
        solved=[solved_problem("old", datetime(2026, 11, 1, tzinfo=UTC))],
        submissions=[submission("old", datetime(2026, 11, 1, tzinfo=UTC), sid="s_old")],
    )
    details = {"new": problem_payload("new", sub_payload("2026-12-03 10:00:00", "s_new"))}
    client = FakeClient({}, details)
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(slugs=["new"], previous=previous)

    assert client.requested_slugs == ["new"]
    assert {p.problem_id for p in data.solved_problems} == {"old", "new"}
    assert {s.submission_id for s in data.recent_submissions} == {"s_old", "s_new"}


async def test_explicit_slugs_do_not_merge_into_another_accounts_snapshot():
    previous = platform_data(
        username="someone-else",
        solved=[solved_problem("old", datetime(2026, 11, 1, tzinfo=UTC))],
        submissions=[submission("old", datetime(2026, 11, 1, tzinfo=UTC), sid="s_old")],
    )
    details = {"new": problem_payload("new", sub_payload("2026-12-03 10:00:00", "s_new"))}
    client = FakeClient({}, details)
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(slugs=["new"], previous=previous)

    assert [p.problem_id for p in data.solved_problems] == ["new"]
    assert {s.submission_id for s in data.recent_submissions} == {"s_new"}
    assert any("stored snapshot belongs to" in w for w in data.metadata.warnings)


async def test_first_run_login_failure_returns_a_failed_snapshot():
    client = FakeClient({}, {}, fail_login=AuthenticationError("bad password"))
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert data.metadata.auth_status is AuthStatus.FAILED
    assert data.solved_problems == []
    assert client.requested_slugs == []


async def test_incremental_login_failure_raises_and_leaves_the_snapshot_alone():
    previous = platform_data(username=HANDLE)
    client = FakeClient({}, {}, fail_login=AuthenticationError("bad password"))
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        with pytest.raises(AuthenticationError):
            await scraper.fetch_all()

    assert store.saved == []