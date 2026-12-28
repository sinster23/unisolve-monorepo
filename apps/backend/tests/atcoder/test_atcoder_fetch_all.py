"""AtCoder adapter full-run tests: normalization, pagination, failure metadata.

Run from apps/backend:   pytest tests/atcoder
"""

from datetime import date

import pytest

from app.models.common import AuthStatus, CollectionStatus, Difficulty
from app.scrapers.atcoder import queries
from app.scrapers.atcoder.exceptions import (
    ConfigurationError,
    UserNotFoundError,
)
from app.scrapers.atcoder.normalizer import normalize_difficulty
from app.scrapers.atcoder.scraper import AtCoderScraper
from tests.atcoder.helpers import (
    FakeAtCoderClient,
    FakeStore,
    at_submission,
    make_settings,
)


def scraper_for(client: FakeAtCoderClient, **kwargs) -> AtCoderScraper:
    return AtCoderScraper(client=client, settings=make_settings(), store=FakeStore(), **kwargs)


async def test_full_run_normalizes_profile_submissions_and_resources():
    rows = [
        at_submission(1, 1000),
        at_submission(2, 1100, result="WA"),
        at_submission(3, 1200, problem_id="abc100_b", language="C++"),
        at_submission(4, 1300, problem_id="abc100_b"),
    ]
    client = FakeAtCoderClient(rows)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert data.platform == "atcoder"
    assert data.username == "tester"
    assert str(data.profile_url) == "https://atcoder.jp/users/tester"
    assert data.metadata.auth_status is AuthStatus.NOT_REQUIRED
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.failed_sections == []
    assert data.metadata.is_complete is True

    stats = data.statistics
    assert stats.total_solved == 2  # ac_rank.count
    assert stats.easy_solved == 1
    assert stats.medium_solved == 1
    assert stats.hard_solved == 0
    assert stats.total_submissions == 4
    assert stats.accepted_submissions == 3
    assert stats.language_stats == {"Python (CPython 3.11)": 2, "C++": 1}
    assert stats.topic_stats == {}
    assert stats.contest is not None
    assert stats.contest.rank_title == "#42"
    assert stats.contest.contests_attended == 1
    assert stats.contest.rating is None

    solved = {p.problem_id: p for p in data.solved_problems}
    assert list(solved) == ["abc100_b", "abc100_a"]  # latest solve first
    assert solved["abc100_b"].title == "B. Test"
    assert solved["abc100_b"].difficulty is Difficulty.MEDIUM
    assert str(solved["abc100_b"].problem_url) == (
        "https://atcoder.jp/contests/abc100/tasks/abc100_b"
    )
    assert solved["abc100_a"].difficulty is Difficulty.EASY
    assert solved["abc100_b"].first_submitted_at.timestamp() == 1200
    assert solved["abc100_b"].last_submitted_at.timestamp() == 1300

    subs = data.recent_submissions
    assert [s.submission_id for s in subs] == ["4", "3", "2", "1"]
    assert [s.status for s in subs] == [
        "Accepted",
        "Accepted",
        "Wrong Answer",
        "Accepted",
    ]
    assert subs[0].problem_title == "B. Test"
    assert str(subs[0].problem_url) == "https://atcoder.jp/contests/abc100/tasks/abc100_b"

    assert data.activity is not None
    assert data.activity.daily_counts == {date(1970, 1, 1): 4}
    # streak_rank.count is AtCoder's all-time longest JST first-AC streak, not
    # the current streak, so current_streak is computed from submission days.
    assert data.activity.current_streak == 0
    assert data.activity.active_years == [1970]
    assert data.activity.total_active_days == 1

    assert client.submission_requests == [0]
    assert client.calls == [
        queries.USER_AC_RANK,
        queries.USER_STREAK_RANK,
        queries.USER_SUBMISSIONS,
        queries.RESOURCE_PROBLEMS,
        queries.RESOURCE_PROBLEM_MODELS,
        queries.RESOURCE_CONTESTS,
    ]


async def test_missing_username_is_configuration_error():
    client = FakeAtCoderClient()
    scraper = AtCoderScraper(
        client=client, settings=make_settings(None), store=FakeStore()
    )
    with pytest.raises(ConfigurationError):
        await scraper.fetch_all()
    await scraper.close()
    assert client.calls == []


async def test_nonexistent_user_raises_user_not_found():
    client = FakeAtCoderClient(not_found=True)
    scraper = scraper_for(client)
    with pytest.raises(UserNotFoundError):
        await scraper.fetch_all()
    await scraper.close()
    assert client.submission_requests == []


async def test_404_request_error_on_rank_is_mapped_to_user_not_found():
    client = FakeAtCoderClient(fail_ac_rank_404=True, user_exists=False)
    scraper = scraper_for(client)
    with pytest.raises(UserNotFoundError):
        await scraper.fetch_all()
    await scraper.close()
    assert client.profile_checks == ["tester"]


async def test_zero_ac_existing_user_is_not_rejected():
    # Rank endpoints 404 for real users with no accepted submissions; the
    # profile page check confirms the account exists and the crawl continues.
    client = FakeAtCoderClient(
        rows=[],
        fail_ac_rank_404=True,
        fail_streak_rank_404=True,
        user_exists=True,
    )
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert client.profile_checks == ["tester"]
    assert client.submission_requests == [0]
    assert data.metadata.failed_sections == []
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.statistics.total_solved == 0
    assert data.statistics.contest is not None
    assert data.statistics.contest.rank_title is None


async def test_streak_rank_404_after_rank_success_degrades_gracefully():
    rows = [at_submission(1, 1000)]
    client = FakeAtCoderClient(rows, fail_streak_rank_404=True)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert data.metadata.failed_sections == []
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.statistics.contest is not None
    assert data.statistics.contest.rank_title == "#42"


async def test_problems_failure_is_partial_with_fallback_titles():
    rows = [at_submission(1, 1000), at_submission(2, 1200, problem_id="abc100_b")]
    client = FakeAtCoderClient(rows, fail_problems=True)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert "problems" in data.metadata.failed_sections
    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert data.metadata.is_complete is False
    assert any("problems unavailable: boom" in w for w in data.metadata.warnings)
    assert {p.problem_id: p.title for p in data.solved_problems} == {
        "abc100_a": "abc100_a",
        "abc100_b": "abc100_b",
    }
    # difficulty still comes from problem-models
    assert {p.difficulty for p in data.solved_problems} == {
        Difficulty.EASY,
        Difficulty.MEDIUM,
    }


async def test_submissions_failure_is_unavailable_but_keeps_rank_stats():
    client = FakeAtCoderClient(fail_submissions_call=1)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert data.metadata.failed_sections == ["submissions"]
    assert data.metadata.solved_problems_status is CollectionStatus.UNAVAILABLE
    assert data.metadata.is_complete is False
    assert data.solved_problems == []
    assert data.recent_submissions == []
    assert data.activity is None
    assert data.statistics.total_solved == 2  # ac_rank.count
    assert data.statistics.total_submissions is None
    assert data.statistics.accepted_submissions is None
    assert data.statistics.easy_solved is None
    assert data.statistics.contest is not None
    assert data.statistics.contest.rank_title == "#42"
    assert data.statistics.contest.contests_attended is None


async def test_contests_failure_degrades_contest_attendance_only():
    rows = [at_submission(1, 1000)]
    client = FakeAtCoderClient(rows, fail_contests=True)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert "contests" in data.metadata.failed_sections
    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert data.statistics.contest is not None
    assert data.statistics.contest.rank_title == "#42"
    assert data.statistics.contest.contests_attended is None
    assert data.solved_problems  # submissions still decoded


async def test_streak_rank_failure_marks_profile_partial():
    rows = [at_submission(1, 1000)]
    client = FakeAtCoderClient(rows, fail_streak_rank=True)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert "profile" in data.metadata.failed_sections
    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert data.statistics.total_solved == 2  # ac_rank still succeeded
    assert data.activity is not None
    assert data.activity.current_streak == 0  # computed from days; 1970 is not today's streak


async def test_pagination_keeps_the_page_boundary_second_inclusive():
    # 500 rows end page 1 at second T; row 501 shares T. Starting page 2 at T
    # (not T+1) and deduping by id must retrieve all 502 rows.
    rows = [at_submission(i, 10_000 + i) for i in range(1, 501)]
    boundary = 10_000 + 499  # timestamp of row 500
    rows.append(at_submission(501, boundary))
    rows.append(at_submission(502, boundary + 1))
    client = FakeAtCoderClient(rows)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert client.submission_requests == [0, boundary]
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert len(data.recent_submissions) == 502
    assert data.statistics.total_submissions == 502


async def test_max_pages_caps_the_walk_and_marks_it_partial():
    rows = [at_submission(i, 10_000 + i) for i in range(1, 601)]
    client = FakeAtCoderClient(rows)
    scraper = scraper_for(client, max_pages=1)

    fetched = await scraper.fetch_submissions("tester")
    await scraper.close()

    assert len(fetched.submissions) == 500
    assert fetched.complete is False
    assert any("page budget" in w for w in fetched.warnings)
    assert any("INCOMPLETE" in w for w in fetched.warnings)


async def test_later_page_failure_is_partial_on_a_full_run():
    rows = [at_submission(i, 10_000 + i) for i in range(1, 601)]
    client = FakeAtCoderClient(rows, fail_submissions_call=2)
    scraper = scraper_for(client)

    fetched = await scraper.fetch_submissions("tester")
    await scraper.close()

    assert len(fetched.submissions) == 500
    assert fetched.complete is False
    assert any("INCOMPLETE" in w for w in fetched.warnings)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (-100, Difficulty.EASY),
        (None, Difficulty.UNKNOWN),
        (800, Difficulty.EASY),
        (801, Difficulty.MEDIUM),
        (1600, Difficulty.MEDIUM),
        (1601, Difficulty.HARD),
        (4000, Difficulty.HARD),
        (True, Difficulty.UNKNOWN),
    ],
)
def test_difficulty_buckets(value, expected):
    assert normalize_difficulty(value) is expected


async def test_rank_zero_is_displayed_as_one():
    client = FakeAtCoderClient(
        rows=[at_submission(1, 1000)],
        ac_rank={"count": 1, "rank": 0},
    )
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert data.statistics.contest is not None
    assert data.statistics.contest.rank_title == "#1"


async def test_permanent_practice_contests_are_not_counted_as_attended():
    contests = [
        {
            "id": "abc100",
            "start_epoch_second": 900,
            "duration_second": 1000,
            "title": "ABC 100",
            "rate_change": "All",
        },
        {
            "id": "practice",
            "start_epoch_second": 0,
            "duration_second": 3153600000,
            "title": "practice contest",
            "rate_change": "-",
        },
    ]
    rows = [
        at_submission(1, 1000, contest_id="abc100"),
        at_submission(2, 2000, contest_id="practice"),
    ]
    client = FakeAtCoderClient(rows, contests=contests)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert data.statistics.contest is not None
    assert data.statistics.contest.contests_attended == 1


async def test_full_run_fills_topics_by_matching_url_with_limit_200():
    contests = [
        {
            "id": "dp",
            "start_epoch_second": 0,
            "duration_second": 1000,
            "title": "EDPC",
            "rate_change": "-",
        },
        {
            "id": "tessoku-book",
            "start_epoch_second": 0,
            "duration_second": 1000,
            "title": "Tessoku",
            "rate_change": "-",
        },
    ]
    problems = [
        {
            "id": "dp_a",
            "contest_id": "tessoku-book",
            "problem_index": "A",
            "name": "A. Tessoku",
            "title": "A. Tessoku",
        }
    ]
    tagged_problems = [
        {
            "Problem_Link": "https://atcoder.jp/contests/dp/tasks/dp_a",
            "Tags": "dp, optimization",
        },
        {
            "Problem_Link": "https://atcoder.jp/contests/tessoku-book/tasks/dp_a",
            "Tags": "implementation, dp, linear dp",
        },
    ]
    rows = [
        at_submission(1, 1000, problem_id="dp_a", contest_id="tessoku-book"),
        at_submission(2, 1100, problem_id="abc100_a", contest_id="abc100", result="WA"),
    ]
    client = FakeAtCoderClient(
        rows,
        contests=contests,
        problems=problems,
        tagged_problems=tagged_problems,
    )
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    # Only the accepted submission triggers a topic lookup, with limit=200.
    assert client.topic_requests == [("dp_a", 200)]
    assert len(data.solved_problems) == 1
    assert data.solved_problems[0].topics == ["implementation", "dp", "linear dp"]
    assert data.metadata.failed_sections == []
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE


async def test_topic_lookup_failure_leaves_topics_empty_and_metadata_untouched():
    rows = [at_submission(1, 1000, problem_id="abc100_a")]
    client = FakeAtCoderClient(rows, fail_topics=True)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    assert client.topic_requests == [("abc100_a", 200)]
    assert data.solved_problems[0].topics == []
    assert data.metadata.failed_sections == []
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.is_complete is True


async def test_topic_api_unexpected_error_and_outage_short_circuit_without_failing(
    monkeypatch,
):
    rows = [
        at_submission(i + 1, 1000 + i, problem_id=f"abc100_{chr(97 + i)}")
        for i in range(10)
    ]
    client = FakeAtCoderClient(rows)

    async def broken_fetch(search: str, *, limit: int = 200):
        client.topic_requests.append((search, limit))
        raise TimeoutError("topics api down")

    monkeypatch.setattr(client, "fetch_topics_search", broken_fetch)
    scraper = scraper_for(client)

    data = await scraper.fetch_all()
    await scraper.close()

    # Stops after the first failed batch (8 requests) instead of hammering all 10.
    assert len(client.topic_requests) == 8
    assert len(data.solved_problems) == 10
    assert all(p.topics == [] for p in data.solved_problems)
    assert data.metadata.failed_sections == []
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.is_complete is True
