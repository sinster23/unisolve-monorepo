"""AtCoder incremental-crawl tests: planning, marker walk, merge semantics.

Run from apps/backend:   pytest tests/atcoder/test_atcoder_incremental.py
"""

from datetime import datetime, timezone

import pytest

from app.models.common import (
    CollectionStatus,
    ContestStatistics,
    Difficulty,
    PlatformStatistics,
)
from app.scrapers.atcoder.exceptions import RequestError
from app.scrapers.atcoder.normalizer import (
    merge_solved_problems,
    merge_submissions,
)
from app.scrapers.atcoder.scraper import AtCoderScraper
from tests.atcoder.helpers import (
    FakeAtCoderClient,
    FakeStore,
    at_submission,
    make_settings,
    stored_platform_data,
    stored_problem,
    stored_submission,
)

UTC = timezone.utc


def scraper_for(client: FakeAtCoderClient, store: FakeStore, **kwargs) -> AtCoderScraper:
    return AtCoderScraper(
        client=client, settings=make_settings(), store=store, **kwargs
    )


# ---- planning --------------------------------------------------------------------
def test_plan_first_run_walks_the_full_history():
    plan = AtCoderScraper._plan(None, "tester")
    assert plan.full and not plan.merge_previous and plan.previous is None


def test_plan_changed_account_walks_full_and_ignores_stored():
    previous = stored_platform_data(username="someone-else")
    plan = AtCoderScraper._plan(previous, "tester")
    assert plan.full and not plan.merge_previous
    assert plan.warning is not None


def test_plan_failed_previous_snapshot_heals_with_a_full_walk():
    for failed in (["profile"], ["submissions"], ["problems"], ["problem_models"]):
        previous = stored_platform_data(failed=failed)
        plan = AtCoderScraper._plan(previous, "tester")
        assert plan.full and plan.merge_previous
        assert "heal" in plan.warning


def test_plan_partial_snapshot_without_failed_sections_heals():
    previous = stored_platform_data(
        rows=[stored_submission(2000, 1000)],
        status=CollectionStatus.PARTIAL,
    )
    plan = AtCoderScraper._plan(previous, "tester")
    assert plan.full and plan.merge_previous
    assert "heal" in plan.warning


def test_plan_empty_history_heals_with_a_full_walk():
    plan = AtCoderScraper._plan(stored_platform_data(rows=[]), "tester")
    assert plan.full and plan.merge_previous
    assert "heal" in plan.warning


def test_plan_healthy_snapshot_walks_incrementally():
    rows = [stored_submission(2000 - i, 1_000_000 - i) for i in range(100)]
    plan = AtCoderScraper._plan(stored_platform_data(rows=rows), "tester")
    assert not plan.full and plan.merge_previous
    assert "resuming" in plan.warning


def test_marker_is_the_second_newest_stored_submission():
    rows = [
        stored_submission(2000, 1_000_000),
        stored_submission(1999, 999_999),
        stored_submission(1998, 999_998),
    ]
    previous = stored_platform_data(rows=rows)
    assert AtCoderScraper._marker(previous) == datetime.fromtimestamp(999_999, tz=UTC)


def test_marker_uses_the_only_submission_when_one_is_stored():
    previous = stored_platform_data(rows=[stored_submission(2000, 1_000_000)])
    assert AtCoderScraper._marker(previous) == datetime.fromtimestamp(1_000_000, tz=UTC)


def test_marker_is_none_for_an_empty_history():
    assert AtCoderScraper._marker(stored_platform_data(rows=[])) is None


def test_marker_moves_back_to_an_older_pending_submission():
    previous = stored_platform_data(
        rows=[
            stored_submission(2002, 1_000_200),
            stored_submission(2001, 1_000_100),
            stored_submission(2000, 1_000_000, status="Judging"),
            stored_submission(1999, 999_900),
        ]
    )
    assert AtCoderScraper._marker(previous) == datetime.fromtimestamp(1_000_000, tz=UTC)


# ---- incremental runs -------------------------------------------------------------
async def test_incremental_run_fetches_from_marker_and_merges_new_rows():
    previous = stored_platform_data(
        rows=[
            stored_submission(2000, 1000, problem_id="abc100_a"),
            stored_submission(1999, 900, problem_id="abc100_a"),
        ],
        solved=[stored_problem(900, 1000, pid="abc100_a")],
    )
    store = FakeStore(previous)
    rows = [
        at_submission(1999, 900, problem_id="abc100_a"),
        at_submission(2000, 1000, problem_id="abc100_a"),
        at_submission(2001, 1100, problem_id="abc100_b"),
        at_submission(2002, 1200, problem_id="abc100_b"),
    ]
    client = FakeAtCoderClient(
        rows,
        ac_rank={"count": 2, "rank": 41},
        streak_rank={"count": 5, "rank": 7},
    )
    scraper = scraper_for(client, store)

    data = await scraper.fetch_all()
    await scraper.close()

    assert store.loaded == ["atcoder"]
    # marker = second-newest stored timestamp (900), inclusive overlap
    assert client.submission_requests == [900]
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.failed_sections == []
    assert any(
        "incremental fetch: 2 new submissions since 2026-12-01"
        in w
        for w in data.metadata.warnings
    )

    assert [s.submission_id for s in data.recent_submissions] == [
        "2002",
        "2001",
        "2000",
        "1999",
    ]
    solved = {p.problem_id: p for p in data.solved_problems}
    assert set(solved) == {"abc100_a", "abc100_b"}
    assert solved["abc100_a"].first_submitted_at == datetime.fromtimestamp(900, tz=UTC)
    assert solved["abc100_b"].first_submitted_at == datetime.fromtimestamp(1100, tz=UTC)
    assert solved["abc100_b"].difficulty is Difficulty.MEDIUM

    assert data.statistics.total_solved == 2  # fresh ac_rank count
    assert data.statistics.total_submissions == 4
    assert data.statistics.accepted_submissions == 4
    assert data.statistics.easy_solved == 1
    assert data.statistics.medium_solved == 1
    assert data.statistics.language_stats == {"Python (CPython 3.11)": 2}
    assert data.statistics.contest is not None
    assert data.statistics.contest.contests_attended == 1
    assert data.statistics.contest.rank_title == "#42"

    assert data.activity is not None
    # streak_rank.count is the longest JST first-AC streak, not current streak.
    assert data.activity.current_streak == 0
    assert data.activity.total_active_days == 1


async def test_incremental_run_preserves_old_contests_attended():
    contests = [
        {
            "id": "abc099",
            "start_epoch_second": 100,
            "duration_second": 100,
            "title": "ABC 99",
            "rate_change": "All",
        },
        {
            "id": "abc100",
            "start_epoch_second": 900,
            "duration_second": 1000,
            "title": "ABC 100",
            "rate_change": "All",
        },
    ]
    problems = [
        {
            "id": "abc099_x",
            "contest_id": "abc099",
            "problem_index": "A",
            "name": "A. Old",
            "title": "A. Old",
        },
        {
            "id": "abc100_a",
            "contest_id": "abc100",
            "problem_index": "A",
            "name": "A. Test",
            "title": "A. Test",
        },
    ]
    previous = stored_platform_data(
        rows=[
            stored_submission(2000, 1500, problem_id="abc100_a"),
            stored_submission(1999, 1000, problem_id="abc100_a"),
            stored_submission(1998, 150, problem_id="abc099_x"),
        ],
        solved=[stored_problem(150, 150, pid="abc099_x")],
        statistics=PlatformStatistics(
            total_solved=3,
            contest=ContestStatistics(rank_title="#42", contests_attended=2),
        ),
    )
    store = FakeStore(previous)
    rows = [
        at_submission(1999, 1000, problem_id="abc100_a"),
        at_submission(2000, 1500, problem_id="abc100_a"),
        at_submission(2001, 2000, problem_id="abc100_a"),
    ]
    client = FakeAtCoderClient(rows, contests=contests, problems=problems)
    scraper = scraper_for(client, store)

    data = await scraper.fetch_all()
    await scraper.close()

    # marker = second-newest stored timestamp (1000), so the fresh window sees
    # only contest abc100; the merge must still count abc099 from stored rows.
    assert client.submission_requests == [1000]
    assert data.statistics.contest is not None
    assert data.statistics.contest.contests_attended == 2
    assert data.statistics.contest.rank_title == "#42"


async def test_changed_account_ignores_the_stored_snapshot():
    previous = stored_platform_data(
        username="someone-else",
        rows=[stored_submission(2000, 1000)],
        solved=[stored_problem(1000, 1000)],
    )
    store = FakeStore(previous)
    client = FakeAtCoderClient([at_submission(1, 1000)])
    scraper = scraper_for(client, store)

    data = await scraper.fetch_all()
    await scraper.close()

    assert client.submission_requests == [0]  # full walk, not the stored marker
    assert data.username == "tester"
    assert [s.submission_id for s in data.recent_submissions] == ["1"]
    assert any("stored snapshot belongs to 'someone-else'" in w for w in data.metadata.warnings)


async def test_partial_previous_heals_with_a_full_walk_and_merges():
    previous = stored_platform_data(
        rows=[stored_submission(2000, 1000, problem_id="abc100_a")],
        solved=[stored_problem(1000, 1000, pid="abc100_a")],
        status=CollectionStatus.PARTIAL,
    )
    store = FakeStore(previous)
    rows = [
        at_submission(2000, 1000, problem_id="abc100_a"),
        at_submission(2001, 1100, problem_id="abc100_b"),
    ]
    client = FakeAtCoderClient(rows)
    scraper = scraper_for(client, store)

    data = await scraper.fetch_all()
    await scraper.close()

    assert client.submission_requests == [0]  # healed full walk
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert {p.problem_id for p in data.solved_problems} == {
        "abc100_a",
        "abc100_b",
    }


# ---- incremental failure semantics ------------------------------------------------
async def test_incremental_first_page_failure_raises_and_leaves_snapshot_intact():
    previous = stored_platform_data(
        rows=[
            stored_submission(2000, 1000),
            stored_submission(1999, 900),
        ],
        solved=[stored_problem(900, 1000)],
    )
    before = previous.model_dump()
    store = FakeStore(previous)
    client = FakeAtCoderClient(rows=[], fail_submissions_call=1)
    scraper = scraper_for(client, store)

    with pytest.raises(RequestError):
        await scraper.fetch_all()
    await scraper.close()

    assert previous.model_dump() == before


async def test_incremental_later_page_failure_raises_fail_fast():
    previous = stored_platform_data(
        rows=[
            stored_submission(2000, 1000),
            stored_submission(1999, 900),
        ]
    )
    store = FakeStore(previous)
    # 501 rows above the marker -> first page is full (500), second call fails.
    rows = [at_submission(3000 + i, 2000 + i) for i in range(501)]
    client = FakeAtCoderClient(rows, fail_submissions_call=2)
    scraper = scraper_for(client, store)

    with pytest.raises(RequestError) as exc_info:
        await scraper.fetch_all()
    await scraper.close()

    assert "stored AtCoder data was not modified" in str(exc_info.value)
    assert len(client.submission_requests) == 2


async def test_incremental_capped_walk_raises_instead_of_merging_a_gap():
    previous = stored_platform_data(
        rows=[
            stored_submission(2000, 1000),
            stored_submission(1999, 900),
        ]
    )
    store = FakeStore(previous)
    rows = [at_submission(3000 + i, 2000 + i) for i in range(501)]
    client = FakeAtCoderClient(rows)
    scraper = scraper_for(client, store, max_pages=1)

    with pytest.raises(RequestError) as exc_info:
        await scraper.fetch_all()
    await scraper.close()

    assert "did not reach the end of the history" in str(exc_info.value)


async def test_incremental_profile_failure_raises_before_submissions():
    previous = stored_platform_data(
        rows=[stored_submission(2000, 1000), stored_submission(1999, 900)]
    )
    store = FakeStore(previous)
    client = FakeAtCoderClient(fail_ac_rank=True)
    scraper = scraper_for(client, store)

    with pytest.raises(RequestError):
        await scraper.fetch_all()
    await scraper.close()

    assert client.submission_requests == []


async def test_incremental_resource_failure_raises():
    previous = stored_platform_data(
        rows=[stored_submission(2000, 1000), stored_submission(1999, 900)]
    )
    store = FakeStore(previous)
    rows = [
        at_submission(2000, 1000),
        at_submission(1999, 900),
        at_submission(2001, 1100, problem_id="abc100_b"),
    ]
    client = FakeAtCoderClient(rows, fail_problems=True)
    scraper = scraper_for(client, store)

    with pytest.raises(RequestError):
        await scraper.fetch_all()
    await scraper.close()


# ---- merge helpers ----------------------------------------------------------------
def test_merge_submissions_unions_by_id_newest_first():
    previous = [
        stored_submission(2000, 1_000_000),
        stored_submission(1999, 999_999),
    ]
    fresh = [
        stored_submission(2005, 1_000_005),
        stored_submission(2004, 1_000_004),
        stored_submission(2000, 1_000_000),
    ]
    merged, added = merge_submissions(previous, fresh)
    assert added == 2
    assert [s.submission_id for s in merged] == ["2005", "2004", "2000", "1999"]


def test_merge_solved_problems_heals_first_and_moves_last_forward():
    previous = [
        stored_problem(1_000_000, 1_500_000, pid="abc100_a", title="A. Test")
    ]
    fresh = [
        stored_problem(
            500_000,
            2_000_000,
            pid="abc100_a",
            title="abc100_a",  # metadata miss: id fallback must not replace title
        ),
        stored_problem(
            1_100_000,
            1_200_000,
            pid="abc100_b",
            title="B. Test",
            difficulty=Difficulty.MEDIUM,
        ),
    ]
    merged, warnings = merge_solved_problems(previous, fresh)
    by_pid = {p.problem_id: p for p in merged}
    assert set(by_pid) == {"abc100_a", "abc100_b"}
    assert by_pid["abc100_a"].first_submitted_at == datetime.fromtimestamp(
        500_000, tz=UTC
    )
    assert by_pid["abc100_a"].last_submitted_at == datetime.fromtimestamp(
        2_000_000, tz=UTC
    )
    assert by_pid["abc100_a"].title == "A. Test"
    assert any("healed" in w for w in warnings)


async def test_incremental_fills_empty_and_new_topics_and_skips_already_tagged():
    previous = stored_platform_data(
        rows=[
            stored_submission(2000, 1000, problem_id="abc100_b"),
            stored_submission(1999, 900, problem_id="abc100_a"),
        ],
        solved=[
            stored_problem(1000, 1000, pid="abc100_b", topics=["math"]),
            stored_problem(900, 900, pid="abc100_a", topics=[]),
        ],
    )
    store = FakeStore(previous)
    rows = [
        # Overlap / re-submitted AC for abc100_a (present beforehand, empty topics -> fill)
        at_submission(1999, 900, problem_id="abc100_a"),
        # Overlap AC for abc100_b (present beforehand, topics present -> skip lookup)
        at_submission(2000, 1000, problem_id="abc100_b"),
        # Brand new AC for abc100_c (not present beforehand -> add entry & fill)
        at_submission(2001, 1100, problem_id="abc100_c"),
        # Non-AC for abc100_d (must not add entry or fetch topics)
        at_submission(2002, 1200, problem_id="abc100_d", result="WA"),
    ]
    problems = [
        {"id": "abc100_a", "contest_id": "abc100", "name": "A. Test"},
        {"id": "abc100_b", "contest_id": "abc100", "name": "B. Test"},
        {"id": "abc100_c", "contest_id": "abc100", "name": "C. Test"},
        {"id": "abc100_d", "contest_id": "abc100", "name": "D. Test"},
    ]
    tagged_problems = [
        {
            "Problem_Link": "https://atcoder.jp/contests/abc100/tasks/abc100_a",
            "Tags": "implementation, greedy",
        },
        {
            "Problem_Link": "https://atcoder.jp/contests/abc100/tasks/abc100_b",
            "Tags": "should_not_be_fetched",
        },
        {
            "Problem_Link": "https://atcoder.jp/contests/abc100/tasks/abc100_c",
            "Tags": "dp, graph",
        },
    ]
    client = FakeAtCoderClient(
        rows,
        problems=problems,
        tagged_problems=tagged_problems,
        ac_rank={"count": 3, "rank": 41},
    )
    scraper = scraper_for(client, store)

    data = await scraper.fetch_all()
    await scraper.close()

    assert sorted(client.topic_requests) == [("abc100_a", 200), ("abc100_c", 200)]
    solved = {p.problem_id: p for p in data.solved_problems}
    assert set(solved) == {"abc100_a", "abc100_b", "abc100_c"}
    assert solved["abc100_a"].topics == ["implementation", "greedy"]
    assert solved["abc100_b"].topics == ["math"]
    assert solved["abc100_c"].topics == ["dp", "graph"]
    assert data.metadata.failed_sections == []
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
