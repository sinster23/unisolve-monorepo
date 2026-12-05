"""CodeChef fetch_all orchestration tests: fake client, injected snapshots, no network.

Covers the contract that matters for the stored Gist JSON:
  * first run -> every page walked, full submission history stored
  * later run -> the walk stops at the first stored submission; result merged
  * the previous snapshot is loaded from the "codechef" Gist key
  * an incremental failure RAISES (RefreshService keeps the stored JSON)
  * a full-run page failure is recorded as a partial snapshot, not raised

Run from apps/backend:   pytest tests/codechef/test_codechef_fetch_all.py
"""

import json
from datetime import datetime, timezone

import pytest

from app.config import Settings
from app.models.common import CollectionStatus, PlatformData
from app.scrapers.codechef.exceptions import RequestError, UserNotFoundError
from app.scrapers.codechef.queries import SITE_TIMEZONE
from app.scrapers.codechef.scraper import CodeChefScraper
from tests.codechef.test_codechef_incremental import (
    platform_data,
    solved_problem,
    submission,
)

UTC = timezone.utc
HANDLE = "tester"


# ---- fixture builders ----------------------------------------------------------
def ist(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=SITE_TIMEZONE)


def time_text(moment: datetime) -> str:
    hour12 = moment.hour % 12 or 12
    meridiem = "AM" if moment.hour < 12 else "PM"
    return f"{hour12:02d}:{moment.minute:02d} {meridiem} {moment.day:02d}/{moment.month:02d}/{moment.year % 100:02d}"


def synth(pid: str, moment: datetime, occurrence: int = 0) -> str:
    stamp = int(moment.timestamp())
    return f"{pid}@{stamp}" + (f"#{occurrence}" if occurrence else "")


def row(
    moment: datetime,
    code: str,
    *,
    result: str = "accepted",
    score: int | None = 100,
    lang: str = "C++",
    solution_id: str | None = None,
    contest: str | None = None,
) -> str:
    href = f"/{contest}/problems/{code}" if contest else f"/problems/{code}"
    score_title = f"({score})" if score is not None else ""
    sol = (
        f"<td><a href='/viewsolution/{solution_id}'>View</a></td>"
        if solution_id is not None
        else "<td></td>"
    )
    text = time_text(moment)
    return (
        "<tr>"
        f"<td title='{text}'>{text}</td>"
        f"<td title='{code}'><a href='{href}'>{code}</a></td>"
        f"<td title='{score_title}'><span title='{result}'></span></td>"
        f"<td title='{lang}'>{lang}</td>"
        f"{sol}"
        "</tr>"
    )


def page(rows: list[str], max_page: int = 1) -> dict:
    return {
        "max_page": max_page,
        "content": "<table class='dataTable'><tbody>" + "".join(rows) + "</tbody></table>",
    }


EMPTY_PAGE = {"max_page": 0, "content": ""}


def profile_html(handle: str = HANDLE, total_solved: int = 1) -> str:
    ratings = [{"code": "START1", "name": "Starters 1", "rating": "1500", "rank": "10"}]
    heatmap = [{"date": "2026-3-25", "value": 2}]
    return (
        "<html><head>"
        f"<title>{handle} | CodeChef User Profile for {handle} | CodeChef</title>"
        "</head><body>"
        '<div class="rating-number">1500</div>'
        '<div class="rating-star">★★★</div>'
        '<div class="rating-header">(Div 2)</div>'
        f"<p>Total Problems Solved: {total_solved}</p>"
        "<p>Highest Rating 1600</p>"
        "<p>37 Global Rank</p>"
        "<p>12 Country Rank</p>"
        "<p>No. of Contests Participated: 4</p>"
        f"<script>var all_rating = {json.dumps(ratings)};</script>"
        f"<script>var userDailySubmissionsStats = {json.dumps(heatmap)};</script>"
        "</body></html>"
    )


class FakeClient:
    def __init__(self, pages: dict[int, dict], *, profile: str | Exception | None = None, fail_pages=()):
        self.pages = pages
        self.profile = profile if profile is not None else profile_html()
        self.fail_pages = set(fail_pages)
        self.requested_pages: list[int] = []

    async def get_profile_html(self, handle: str) -> str:
        if isinstance(self.profile, Exception):
            raise self.profile
        return self.profile

    async def get_recent_submissions(self, handle: str, page: int) -> dict:
        self.requested_pages.append(page)
        if page in self.fail_pages:
            raise RequestError("page failed", 500)
        return self.pages.get(page, EMPTY_PAGE)

    async def close(self) -> None:
        pass


class FakeStore:
    def __init__(self, previous: PlatformData | None = None) -> None:
        self.previous = previous
        self.loaded: list[str] = []
        self.saved: list[tuple[str, PlatformData]] = []

    async def load(self, platform: str) -> PlatformData | None:
        self.loaded.append(platform)
        return self.previous

    async def save(self, platform: str, data: PlatformData) -> None:
        self.saved.append((platform, data))

    async def close(self) -> None:
        pass


def scraper_for(client: FakeClient, store: FakeStore, **kwargs) -> CodeChefScraper:
    return CodeChefScraper(
        client=client,
        settings=Settings(_env_file=None, codechef_username=HANDLE),
        store=store,
        **kwargs,
    )


# ---- tests ---------------------------------------------------------------------
async def test_first_run_fetches_all_pages_and_stores_full_history():
    t_new = ist(2026, 3, 25, 22, 0)
    t_mid = ist(2026, 3, 20, 22, 0)
    t_old = ist(2026, 3, 1, 22, 0)
    pages = {
        0: page([row(t_new, "P", solution_id="101")], max_page=3),
        1: page([row(t_mid, "P")], max_page=3),
        2: page([row(t_old, "P")], max_page=3),
        3: EMPTY_PAGE,
    }
    client = FakeClient(pages)
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert store.loaded == []  # previous injected directly, no storage read
    assert {p.problem_id for p in data.solved_problems} == {"P"}
    assert data.solved_problems[0].first_submitted_at == t_old.astimezone(UTC)
    assert data.solved_problems[0].last_submitted_at == t_new.astimezone(UTC)
    assert {s.submission_id for s in data.recent_submissions} == {
        "101",
        synth("P", t_mid),
        synth("P", t_old),
    }
    assert data.statistics.total_submissions == 3
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE


async def test_multi_page_rows_are_kept_in_page_order_newest_first():
    t = [ist(2026, 3, day, 22, 0) for day in (25, 20, 15, 10, 5, 1)]
    pages = {
        0: page([row(t[0], "P"), row(t[1], "P")], max_page=2),
        1: page([row(t[2], "P"), row(t[3], "P")], max_page=2),
        2: page([row(t[4], "P"), row(t[5], "P")], max_page=2),
        3: EMPTY_PAGE,
    }
    client = FakeClient(pages)
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    stamps = [s.submitted_at for s in data.recent_submissions]
    assert stamps == sorted(stamps, reverse=True)
    assert {s.submission_id for s in data.recent_submissions} == {synth("P", m) for m in t}


async def test_incremental_stops_at_overlap_and_merges():
    t_new = ist(2026, 3, 25, 22, 0)
    t_mid = ist(2026, 3, 20, 22, 0)
    t_old = ist(2026, 3, 1, 22, 0)
    previous = platform_data(
        username=HANDLE,
        fetched_at=datetime(2026, 3, 21, 12, 0, tzinfo=UTC),
        solved=[solved_problem("P", t_old.astimezone(UTC), t_mid.astimezone(UTC))],
        submissions=[
            submission("P", t_mid.astimezone(UTC), sid=synth("P", t_mid)),
            submission("P", t_old.astimezone(UTC), sid=synth("P", t_old)),
        ],
    )
    pages = {
        0: page([row(t_new, "P", solution_id="201")], max_page=3),
        1: page([row(t_mid, "P")], max_page=3),  # overlap -> stop here
        2: page([row(t_old, "P")], max_page=3),
    }
    client = FakeClient(pages)
    store = FakeStore(previous)

    async with scraper_for(client, store, page_batch_size=1) as scraper:
        data = await scraper.fetch_all()

    assert store.loaded == ["codechef"]
    assert 2 not in client.requested_pages  # page 2 never requested
    assert {s.submission_id for s in data.recent_submissions} == {
        "201",
        synth("P", t_mid),
        synth("P", t_old),
    }
    assert data.solved_problems[0].first_submitted_at == t_old.astimezone(UTC)
    assert data.solved_problems[0].last_submitted_at == t_new.astimezone(UTC)
    assert any("incremental fetch" in w for w in data.metadata.warnings)
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE


async def test_incremental_default_batch_walks_in_batches_and_stops_at_overlap():
    # Default page_batch_size=5: one gather covers pages 1..5; the overlap inside the
    # batch stops the walk, so the next batch (page 6) is never requested.
    t_new = ist(2026, 3, 25, 22, 0)
    t_mid = ist(2026, 3, 20, 22, 0)
    t_old = ist(2026, 3, 1, 22, 0)
    previous = platform_data(
        username=HANDLE,
        fetched_at=datetime(2026, 3, 21, 12, 0, tzinfo=UTC),
        solved=[solved_problem("P", t_old.astimezone(UTC), t_mid.astimezone(UTC))],
        submissions=[
            submission("P", t_mid.astimezone(UTC), sid=synth("P", t_mid)),
            submission("P", t_old.astimezone(UTC), sid=synth("P", t_old)),
        ],
    )
    pages = {
        0: page([row(t_new, "P", solution_id="201")], max_page=3),
        1: page([row(t_mid, "P"), row(t_old, "P")], max_page=3),  # both stored -> stop
    }
    client = FakeClient(pages)
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all()

    assert 1 in client.requested_pages and 6 not in client.requested_pages
    assert {s.submission_id for s in data.recent_submissions} == {
        "201",
        synth("P", t_mid),
        synth("P", t_old),
    }
    assert data.solved_problems[0].first_submitted_at == t_old.astimezone(UTC)
    assert data.solved_problems[0].last_submitted_at == t_new.astimezone(UTC)
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE


async def test_incremental_page_failure_raises_and_leaves_the_snapshot_alone():
    t_old = ist(2026, 3, 1, 22, 0)
    t_new = ist(2026, 3, 25, 22, 0)
    previous = platform_data(
        username=HANDLE,
        solved=[solved_problem("P", t_old.astimezone(UTC))],
        submissions=[submission("P", t_old.astimezone(UTC), sid=synth("P", t_old))],
    )
    before = previous.model_copy(deep=True)
    pages = {0: page([row(t_new, "P", solution_id="301")], max_page=5)}
    client = FakeClient(pages, fail_pages={1})
    store = FakeStore(previous)

    async with scraper_for(client, store, page_batch_size=1) as scraper:
        with pytest.raises(RequestError) as info:
            await scraper.fetch_all()

    assert "the stored CodeChef data was not modified" in str(info.value)
    assert previous == before
    assert store.saved == []


async def test_full_run_page_failure_is_recorded_not_raised():
    t_new = ist(2026, 3, 25, 22, 0)
    pages = {0: page([row(t_new, "P", solution_id="401")], max_page=5)}
    client = FakeClient(pages, fail_pages={1})
    store = FakeStore()

    async with scraper_for(client, store, page_batch_size=1) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert "submissions" in data.metadata.failed_sections
    assert not data.metadata.is_complete


async def test_incremental_profile_failure_raises_and_leaves_the_snapshot_alone():
    previous = platform_data(username=HANDLE)
    client = FakeClient({}, profile=RequestError("profile down", 500))
    store = FakeStore(previous)

    async with scraper_for(client, store) as scraper:
        with pytest.raises(RequestError) as info:
            await scraper.fetch_all()

    assert "the stored CodeChef data was not modified" in str(info.value)
    assert store.saved == []


async def test_first_run_profile_failure_is_recorded_and_submissions_still_returned():
    t_new = ist(2026, 3, 25, 22, 0)
    pages = {0: page([row(t_new, "P", solution_id="501")], max_page=1), 1: EMPTY_PAGE}
    client = FakeClient(pages, profile=RequestError("profile down", 500))
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert "profile" in data.metadata.failed_sections
    assert {s.submission_id for s in data.recent_submissions} == {"501"}


async def test_max_pages_budget_cuts_the_walk_and_warns():
    t_new = ist(2026, 3, 25, 22, 0)
    pages = {0: page([row(t_new, "P", solution_id="601")], max_page=5)}
    client = FakeClient(pages)
    store = FakeStore()

    async with scraper_for(client, store, max_pages=1, page_batch_size=1) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert client.requested_pages == [0]
    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert any("page budget" in w for w in data.metadata.warnings)


async def test_user_not_found_propagates():
    client = FakeClient({}, profile=UserNotFoundError("no such user"))
    store = FakeStore()

    async with scraper_for(client, store) as scraper:
        with pytest.raises(UserNotFoundError):
            await scraper.fetch_all(previous=None)
