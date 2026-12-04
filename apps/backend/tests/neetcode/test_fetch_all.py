"""NeetCode fetch_all orchestration tests: fake client, injected snapshots, no network.

Covers the contract that matters for the stored Gist JSON:
  * first run -> every active day crawled once, nothing merged
  * later run -> only the window days requested, result merged into the snapshot
  * every day failing -> RequestError raised (RefreshService keeps the stored JSON),
    with a message that says the stored data was not modified
  * no credentials -> not_configured empty PlatformData

Run from apps/backend:   pytest tests/neetcode
"""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.main import app
from app.api.deps import get_refresh_service, get_store
from app.config import get_settings
from app.models.common import AuthStatus, CollectionStatus, FetchMetadata, PlatformData, SolvedProblem
from app.scrapers.neetcode.exceptions import (
    AuthenticationError,
    ConfigurationError,
    RateLimitedError,
    RequestError,
    ResponseParsingError,
)
from app.scrapers.neetcode.models import ActivityDayCount, DailyActivity, RawSubmission, StreakData
from app.scrapers.neetcode.scraper import NeetCodeScraper
from app.services import AdapterSpec, RefreshService, RefreshStatus
from app.storage import GistStore, SnapshotCorruptedError, StorageError
from app.tools.github_gist import GitHubGistClient
from tests.storage.helpers import FakeGitHub

UTC = timezone.utc
HANDLE = "VitalOliphaunt915"


class FakeConfig:
    has_credentials = True


class FakeClient:
    """Canned callableFunctionHttp answers; records every requested day."""

    def __init__(
        self,
        *,
        days: dict[str, DailyActivity],
        fail_days: set[str] | None = None,
        fail_functions: dict[str, Exception] | None = None,
        fail_catalog: Exception | None = None,
    ):
        self.config = FakeConfig()
        self.settings = None
        self.days = days
        self.fail_days = fail_days or set()
        self.fail_functions = fail_functions or {}
        self.fail_catalog = fail_catalog
        self.requested_days: list[str] = []
        self.prepared = False

    async def close(self) -> None:
        pass

    async def prepare(self) -> None:
        self.prepared = True

    async def call(self, function_id: str, **params):
        if function_id in self.fail_functions:
            raise self.fail_functions[function_id]
        if function_id == "getUserInfo":
            return {"anonUsername": HANDLE}
        if function_id == "getUserStreakData":
            return {
                "currentStreak": 1,
                "activityByDate": {
                    day: {"hasActivity": True, "count": payload.total_submissions or 1}
                    for day, payload in self.days.items()
                },
            }
        if function_id == "getUserStats":
            return {"problems": {"NeetCode150": {"completed": 1, "total": 1104}}}
        if function_id == "getProfileByHandle":
            return {
                "anonUsername": HANDLE,
                "ncAllDifficultyStats": {
                    "easy": {"completed": 0, "total": 242},
                    "medium": {"completed": 1, "total": 705},
                    "hard": {"completed": 0, "total": 187},
                },
            }
        if function_id == "getUserDailyActivity":
            day = params["date"]
            self.requested_days.append(day)
            if day in self.fail_days:
                raise RequestError(f"day {day} exploded", status_code=500)
            return self.days[day].model_dump()
        raise AssertionError(f"unexpected functionId {function_id}")

    async def get_problem_catalog(self):
        if self.fail_catalog is not None:
            raise self.fail_catalog
        return {
            "count-number-of-islands": {"difficulty": "Medium", "free": True, "tag": "NeetCode150", "topics": ["Array"]}
        }


def day_payload(day: str, pid: str, *, accepted: bool = True) -> DailyActivity:
    stamp = f"{day}T18:56:43.342Z"
    return DailyActivity(
        date=day,
        total_submissions=1,
        accepted_count=1 if accepted else 0,
        submissions=[
            RawSubmission(
                problemId=pid,
                problemName="Count Number of Islands",
                difficulty="Medium",
                language="Java",
                timestamp=stamp,
                v2SubmissionIndex=0,
                status="Accepted" if accepted else "Wrong Answer",
            )
        ],
    )


def scraper_for(client: FakeClient) -> NeetCodeScraper:
    return NeetCodeScraper(client=client, settings=None, store=object())


def previous_snapshot(*, fetched_at: datetime, complete: bool = True) -> PlatformData:
    first = datetime(2026, 12, 1, tzinfo=UTC)
    return PlatformData(
        platform="neetcode",
        username=HANDLE,
        fetched_at=fetched_at,
        solved_problems=[
            SolvedProblem(
                problem_id="old-problem",
                title="Old Problem",
                first_submitted_at=first,
                last_submitted_at=first,
            )
        ],
        metadata=FetchMetadata(
            auth_status=AuthStatus.AUTHENTICATED,
            solved_problems_status=CollectionStatus.COMPLETE if complete else CollectionStatus.PARTIAL,
            solved_problems_expected=1,
        ),
    )


async def test_first_run_crawls_every_active_day_once():
    client = FakeClient(days={"2026-12-03": day_payload("2026-12-03", "count-number-of-islands")})
    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert client.requested_days == ["2026-12-03"]  # the one active day, crawled once
    assert [p.problem_id for p in data.solved_problems] == ["count-number-of-islands"]
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert data.metadata.solved_problems_expected == 1
    assert data.statistics.total_solved == 1
    assert data.metadata.failed_sections == []
    assert data.activity.total_active_days == 1


async def test_incremental_run_requests_only_window_days_and_merges():
    snapshot_time = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
    client = FakeClient(
        days={
            "2026-12-01": day_payload("2026-12-01", "old-problem"),
            "2026-12-03": day_payload("2026-12-03", "count-number-of-islands"),
            "2026-12-04": day_payload("2026-12-04", "another-problem"),
        }
    )
    previous = previous_snapshot(fetched_at=snapshot_time)
    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all(previous=previous)

    # 12-01 predates the snapshot: never re-crawled. Window = active days on/after
    # the snapshot date (12-02 is inactive, so never requested either).
    assert client.requested_days == ["2026-12-03", "2026-12-04"]
    assert {p.problem_id for p in data.solved_problems} == {
        "old-problem", "count-number-of-islands", "another-problem",
    }
    assert data.metadata.solved_problems_status is CollectionStatus.COMPLETE
    assert any("incremental fetch" in w for w in data.metadata.warnings)
    assert data.fetched_at > snapshot_time


async def test_all_days_failing_raises_and_leaves_the_stored_data_alone():
    client = FakeClient(
        days={"2026-12-03": day_payload("2026-12-03", "count-number-of-islands")},
        fail_days={"2026-12-03"},
    )
    previous = previous_snapshot(fetched_at=datetime(2026, 12, 3, tzinfo=UTC))
    async with scraper_for(client) as scraper:
        with pytest.raises(RequestError) as info:
            await scraper.fetch_all(previous=previous)

    message = str(info.value)
    assert "daily-activity requests failed" in message
    assert "stored NeetCode data was not modified" in message
    assert client.requested_days == ["2026-12-03"]  # retried the window; raised afterwards


async def test_partial_day_failure_is_recorded_not_raised():
    client = FakeClient(
        days={
            "2026-12-03": day_payload("2026-12-03", "count-number-of-islands"),
            "2026-12-04": day_payload("2026-12-04", "another-problem"),
        },
        fail_days={"2026-12-04"},
    )
    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert "daily_activity:2026-12-04" in data.metadata.failed_sections
    assert data.metadata.solved_problems_status is CollectionStatus.PARTIAL
    assert [p.problem_id for p in data.solved_problems] == ["count-number-of-islands"]


async def test_no_credentials_returns_not_configured_without_requests():
    client = FakeClient(days={})
    client.config.has_credentials = False

    class FakeSettings:
        neetcode_username = None

    async with NeetCodeScraper(client=client, settings=FakeSettings(), store=object()) as scraper:
        scraper._settings = FakeSettings()
        data = await scraper.fetch_all(previous=None)

    assert not client.prepared
    assert data.metadata.auth_status is AuthStatus.NOT_CONFIGURED
    assert data.solved_problems == [] and data.recent_submissions == []
    assert client.requested_days == []


async def test_incremental_partial_day_failure_raises():
    client = FakeClient(
        days={
            "2026-12-03": day_payload("2026-12-03", "count-number-of-islands"),
            "2026-12-04": day_payload("2026-12-04", "another-problem"),
        },
        fail_days={"2026-12-04"},
    )
    previous = previous_snapshot(fetched_at=datetime(2026, 12, 3, tzinfo=UTC))
    async with scraper_for(client) as scraper:
        with pytest.raises(RequestError) as info:
            await scraper.fetch_all(previous=previous)

    assert info.value.status_code == 500
    assert "stored NeetCode data was not modified" in str(info.value)


async def test_incremental_429_day_failure_preserves_rate_limited_error():
    client = FakeClient(
        days={"2026-12-03": day_payload("2026-12-03", "count-number-of-islands")}
    )

    async def call_429(function_id: str, **params):
        if function_id == "getUserDailyActivity":
            raise RateLimitedError("rate limited", status_code=429)
        return await FakeClient.call(client, function_id, **params)

    client.call = call_429
    previous = previous_snapshot(fetched_at=datetime(2026, 12, 3, tzinfo=UTC))
    async with scraper_for(client) as scraper:
        with pytest.raises(RateLimitedError) as info:
            await scraper.fetch_all(previous=previous)

    assert info.value.status_code == 429


async def test_incremental_missing_credentials_raises_configuration_error():
    client = FakeClient(days={})
    client.config.has_credentials = False
    previous = previous_snapshot(fetched_at=datetime(2026, 12, 3, tzinfo=UTC))
    async with scraper_for(client) as scraper:
        with pytest.raises(ConfigurationError):
            await scraper.fetch_all(previous=previous)


async def test_incremental_profile_and_catalog_and_auth_failures_raise():
    previous = previous_snapshot(fetched_at=datetime(2026, 12, 3, tzinfo=UTC))

    profile_client = FakeClient(
        days={"2026-12-03": day_payload("2026-12-03", "count-number-of-islands")},
        fail_functions={"getProfileByHandle": RequestError("profile down", status_code=503)},
    )
    async with scraper_for(profile_client) as scraper:
        with pytest.raises(RequestError):
            await scraper.fetch_all(previous=previous)

    catalog_client = FakeClient(
        days={"2026-12-03": day_payload("2026-12-03", "count-number-of-islands")},
        fail_catalog=RequestError("catalog down", status_code=502),
    )
    async with scraper_for(catalog_client) as scraper:
        with pytest.raises(RequestError):
            await scraper.fetch_all(previous=previous)

    auth_client = FakeClient(
        days={},
        fail_functions={"getUserInfo": AuthenticationError("token expired")},
    )
    async with scraper_for(auth_client) as scraper:
        with pytest.raises(AuthenticationError):
            await scraper.fetch_all(previous=previous)


async def test_incremental_truncated_day_raises():
    truncated_day = DailyActivity(date="2026-12-03", total_submissions=5, submissions=[])
    client = FakeClient(days={"2026-12-03": truncated_day})
    previous = previous_snapshot(fetched_at=datetime(2026, 12, 3, tzinfo=UTC))
    async with scraper_for(client) as scraper:
        with pytest.raises(ResponseParsingError) as info:
            await scraper.fetch_all(previous=previous)

    assert "truncated" in str(info.value)


async def test_user_stats_failure_does_not_affect_is_complete_when_profile_succeeds():
    client = FakeClient(
        days={"2026-12-03": day_payload("2026-12-03", "count-number-of-islands")},
        fail_functions={"getUserStats": RequestError("stats down", status_code=500)},
    )
    async with scraper_for(client) as scraper:
        data = await scraper.fetch_all(previous=None)

    assert data.metadata.is_complete is True
    assert data.metadata.failed_sections == []


async def test_previous_snapshot_propagates_storage_errors_and_handles_corruption():
    class CorruptedStore:
        async def load(self, platform: str):
            raise SnapshotCorruptedError("bad json")

    class BrokenStore:
        async def load(self, platform: str):
            raise StorageError("github unavailable")

    client = FakeClient(days={})
    s1 = NeetCodeScraper(client=client, store=CorruptedStore())
    assert await s1._previous_snapshot() is None

    s2 = NeetCodeScraper(client=client, store=BrokenStore())
    with pytest.raises(StorageError):
        await s2._previous_snapshot()


async def test_incremental_error_leaves_neetcode_json_untouched_and_sends_error_to_client():
    fake_gh = FakeGitHub()
    fake_gh.add_store_gist("g1")
    settings = Settings(
        github_token=SecretStr("t"),
        github_gist_id="g1",
        neetcode_refresh_token=SecretStr("rt"),
        _env_file=None,
    )
    now = [datetime(2026, 12, 2, 12, 0, tzinfo=UTC)]

    def make_store() -> GistStore:
        return GistStore(
            GitHubGistClient(settings, transport=httpx.MockTransport(fake_gh)),
            settings,
            clock=lambda: now[0],
        )

    store = make_store()
    ok_client = FakeClient(
        days={"2026-12-02": day_payload("2026-12-02", "count-number-of-islands")}
    )
    failing_client = FakeClient(
        days={
            "2026-12-02": day_payload("2026-12-02", "count-number-of-islands"),
            "2026-12-03": day_payload("2026-12-03", "another-problem"),
        },
        fail_days={"2026-12-03"},
    )
    active_client = [ok_client]
    registry = {
        "neetcode": AdapterSpec(
            "neetcode",
            lambda s: NeetCodeScraper(
                client=active_client[0], settings=s, store=make_store(), clock=lambda: now[0]
            ),
            (type(RequestError("x")).__base__,),
        )
    }
    service = RefreshService(store, settings, registry=registry, clock=lambda: now[0])

    first = await service.refresh("neetcode")
    assert first.status is RefreshStatus.REFRESHED
    original_json = fake_gh.gists["g1"]["files"]["neetcode.json"]

    # Advance past refresh interval and trigger an incremental failure via the HTTP route.
    now[0] += timedelta(hours=25)
    active_client[0] = failing_client
    app.dependency_overrides[get_store] = lambda: store
    app.dependency_overrides[get_refresh_service] = lambda: service
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as api_client:
            resp = await api_client.post("/api/refresh/neetcode")
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 502
    assert "neetcode refresh failed: RequestError (HTTP 500)" in resp.json()["detail"]
    # Stored neetcode.json is completely untouched.
    assert fake_gh.gists["g1"]["files"]["neetcode.json"] == original_json
