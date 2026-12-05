"""RefreshService tests: fake adapters + fake GitHub, no network.

Run from apps/backend:   pytest tests/services
"""

import asyncio
import logging
from collections import Counter
from datetime import timedelta

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.scrapers.code360 import Code360Scraper
from app.scrapers.code360.exceptions import Code360Error
from app.scrapers.codechef import CodeChefScraper
from app.scrapers.codechef.exceptions import CodeChefError
from app.scrapers.codeforces import CodeforcesScraper
from app.scrapers.codeforces.exceptions import CodeforcesError
from app.scrapers.cses import CSESScraper
from app.scrapers.cses.exceptions import CSESError
from app.scrapers.gfg import GFGScraper
from app.scrapers.gfg.exceptions import GFGError
from app.scrapers.leetcode import LeetCodeScraper
from app.scrapers.leetcode.exceptions import LeetCodeError
from app.scrapers.neetcode import NeetCodeScraper
from app.scrapers.neetcode.exceptions import NeetCodeError
from app.services import (
    AdapterSpec,
    RefreshService,
    RefreshStatus,
    UnsupportedPlatformError,
    build_registry,
)
from tests.storage.helpers import data

PLATFORMS = ("leetcode", "codechef", "codeforces", "cses", "gfg", "neetcode", "code360")
GIST_ID = "g1"


class FakeAdapterError(Exception):
    pass


class FakeScraper:
    def __init__(self, run):
        self._run = run

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return None

    async def fetch_all(self, username=None):
        return await self._run()


class FakeAdapters:
    """Per-platform fake adapters with call counters and overridable behaviour."""

    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()
        self.behaviour = {}

    def registry(self) -> dict[str, AdapterSpec]:
        def spec(key: str) -> AdapterSpec:
            async def run():
                self.calls[key] += 1
                if key in self.behaviour:
                    return await self.behaviour[key]()
                return data(key, n=3)

            return AdapterSpec(key, lambda settings: FakeScraper(run), (FakeAdapterError,))

        return {key: spec(key) for key in PLATFORMS}


@pytest.fixture
def adapters() -> FakeAdapters:
    return FakeAdapters()


@pytest.fixture
def store(fake, make_store):
    fake.add_gist(GIST_ID, files={})
    return make_store(gist_id=GIST_ID)


@pytest.fixture
def make_service(store, adapters, now):
    def _make(**kw) -> RefreshService:
        settings = kw.pop("settings", None) or Settings(github_token=SecretStr("t"))
        return RefreshService(
            store, settings, registry=adapters.registry(), clock=lambda: now[0], **kw
        )

    return _make


@pytest.fixture
def service(make_service) -> RefreshService:
    return make_service()


# ---- freshness -----------------------------------------------------------------
async def test_missing_snapshot_triggers_scrape(service, adapters):
    result = await service.refresh("leetcode")
    assert result.status is RefreshStatus.REFRESHED
    assert adapters.calls["leetcode"] == 1
    assert result.snapshot is not None and len(result.snapshot.solved_problems) == 3


async def test_fresh_snapshot_avoids_scraping(service, adapters, now):
    await service.refresh("leetcode")
    now[0] += timedelta(hours=23, minutes=59)
    result = await service.refresh("leetcode")
    assert result.status is RefreshStatus.FRESH and result.snapshot is not None
    assert adapters.calls["leetcode"] == 1


async def test_stale_snapshot_triggers_scrape(service, adapters, now):
    await service.refresh("leetcode")
    now[0] += timedelta(hours=24, minutes=1)
    result = await service.refresh("leetcode")
    assert result.status is RefreshStatus.REFRESHED
    assert adapters.calls["leetcode"] == 2
    assert result.snapshot.updated_at == now[0]


async def test_interval_comes_from_settings(make_service, adapters, now):
    service = make_service(settings=Settings(github_token=SecretStr("t"), data_refresh_interval_hours=1))
    await service.refresh("cses")
    now[0] += timedelta(minutes=61)
    await service.refresh("cses")
    assert adapters.calls["cses"] == 2


async def test_incomplete_snapshot_is_still_fresh_within_interval(service, adapters, now):
    adapters.behaviour["leetcode"] = lambda: _async(data("leetcode", n=2, complete=False, failed=["x"]))
    first = await service.refresh("leetcode")
    assert first.status is RefreshStatus.REFRESHED and not first.snapshot.metadata.is_complete
    again = await service.refresh("leetcode")
    assert again.status is RefreshStatus.FRESH and adapters.calls["leetcode"] == 1


async def test_permanently_partial_platform_keeps_updating(service, adapters, now):
    adapters.behaviour["leetcode"] = lambda: _async(data("leetcode", n=0, complete=False))
    first = await service.refresh("leetcode")
    now[0] += timedelta(hours=25)
    second = await service.refresh("leetcode")
    assert second.status is RefreshStatus.REFRESHED  # equal-quality partial is accepted
    assert second.snapshot.updated_at > first.snapshot.updated_at
    third = await service.refresh("leetcode")  # and is fresh again afterwards
    assert third.status is RefreshStatus.FRESH and adapters.calls["leetcode"] == 2


async def test_force_bypasses_freshness(service, adapters):
    await service.refresh("leetcode")
    result = await service.refresh("leetcode", force=True)
    assert result.status is RefreshStatus.REFRESHED and adapters.calls["leetcode"] == 2


async def test_forced_refresh_still_respects_snapshot_protection(service, adapters):
    await service.refresh("leetcode")  # complete snapshot with 3 problems
    adapters.behaviour["leetcode"] = lambda: _async(
        data("leetcode", n=1, complete=False, failed=["solved_problems"])
    )
    result = await service.refresh("leetcode", force=True)
    assert result.status is RefreshStatus.REJECTED
    assert len(result.snapshot.solved_problems) == 3 and result.snapshot.metadata.is_complete


async def test_refresh_locked_rechecks_freshness(service, adapters):
    await service.refresh("leetcode")
    result = await service._refresh_locked(service._spec("leetcode"), False)
    assert result.status is RefreshStatus.FRESH and adapters.calls["leetcode"] == 1


# ---- isolation / validation ------------------------------------------------------
async def test_only_requested_platform_is_scraped(service, adapters, fake):
    await service.refresh("codechef")
    assert adapters.calls == Counter({"codechef": 1})
    assert set(fake.gists[GIST_ID]["files"]) == {"manifest.json", "codechef.json"}


@pytest.mark.parametrize("bad", ["hackerrank", "geeksforgeeks", "../x", "", "LeetCode"])
async def test_unsupported_platform_rejected_before_any_io(service, adapters, fake, bad):
    with pytest.raises(UnsupportedPlatformError):
        await service.refresh(bad)
    assert not adapters.calls and not fake.requests


# ---- failures ----------------------------------------------------------------------
async def test_adapter_failure_preserves_stored_data_and_records_it(service, adapters, fake, now):
    first = await service.refresh("leetcode")
    now[0] += timedelta(hours=25)

    async def boom():
        raise FakeAdapterError("token=abc123 super secret detail")

    adapters.behaviour["leetcode"] = boom
    result = await service.refresh("leetcode")
    assert result.status is RefreshStatus.FAILED and result.error == "FakeAdapterError"
    assert result.snapshot.updated_at == first.snapshot.updated_at  # untouched
    entry = (await service._store.load_manifest()).platforms["leetcode"]
    assert entry.status == "failed" and entry.last_error == "FakeAdapterError"
    assert entry.last_successful_at == first.snapshot.updated_at
    assert entry.last_attempted_at == now[0]
    all_text = "".join(fake.gists[GIST_ID]["files"].values())
    assert "abc123" not in all_text  # exception text never reaches the public Gist


async def test_adapter_failure_without_existing_snapshot(service, adapters):
    async def boom():
        raise FakeAdapterError("down")

    adapters.behaviour["gfg"] = boom
    result = await service.refresh("gfg")
    assert result.status is RefreshStatus.FAILED and result.snapshot is None


async def test_failed_platform_does_not_affect_others(service, adapters):
    async def boom():
        raise FakeAdapterError("down")

    adapters.behaviour["gfg"] = boom
    assert (await service.refresh("gfg")).status is RefreshStatus.FAILED
    assert (await service.refresh("cses")).status is RefreshStatus.REFRESHED


async def test_timeout_is_a_failed_refresh(make_service, adapters):
    async def slow():
        await asyncio.sleep(1)

    adapters.behaviour["leetcode"] = slow
    service = make_service(fetch_timeout=0.05)
    result = await service.refresh("leetcode")
    assert result.status is RefreshStatus.FAILED and result.error == "TimeoutError"


async def test_unexpected_exception_propagates_and_is_not_recorded(service, adapters):
    async def bug():
        raise ValueError("programming error")

    adapters.behaviour["leetcode"] = bug
    with pytest.raises(ValueError):
        await service.refresh("leetcode")
    assert "leetcode" not in (await service._store.load_manifest()).platforms


async def test_storage_failure_while_saving_propagates(service, adapters, fake):
    async def gist_goes_down():
        fake.fail_all = 500
        return data("leetcode")

    adapters.behaviour["leetcode"] = gist_goes_down
    with pytest.raises(Exception) as info:
        await service.refresh("leetcode")
    assert type(info.value).__name__ == "RequestError"


async def test_failure_recording_error_is_logged_not_fatal(service, adapters, fake, caplog):
    async def fail_and_break_gist():
        fake.fail_all = 500
        raise FakeAdapterError("x")

    adapters.behaviour["leetcode"] = fail_and_break_gist
    with caplog.at_level(logging.ERROR):
        result = await service.refresh("leetcode")
    assert result.status is RefreshStatus.FAILED
    assert "Could not record the failed refresh" in caplog.text


# ---- concurrency ---------------------------------------------------------------------
async def test_concurrent_refreshes_of_one_platform_share_one_scrape(service, adapters):
    gate = asyncio.Event()

    async def gated():
        await gate.wait()
        return data("leetcode")

    adapters.behaviour["leetcode"] = gated
    tasks = [asyncio.create_task(service.refresh("leetcode")) for _ in range(5)]
    await asyncio.sleep(0.05)  # let all five reach the in-flight run
    gate.set()
    results = await asyncio.gather(*tasks)
    assert adapters.calls["leetcode"] == 1
    assert {r.status for r in results} == {RefreshStatus.REFRESHED}
    assert len({r.snapshot.updated_at for r in results}) == 1


async def test_concurrent_refreshes_of_different_platforms_both_run(service, adapters, fake):
    results = await asyncio.gather(*(service.refresh(p) for p in PLATFORMS))
    assert {r.status for r in results} == {RefreshStatus.REFRESHED}
    assert adapters.calls == Counter({p: 1 for p in PLATFORMS})
    manifest = await service._store.load_manifest()
    assert set(manifest.platforms) == set(PLATFORMS)  # no lost manifest updates in-process


async def test_waiters_share_a_failure(service, adapters):
    gate = asyncio.Event()

    async def gated_fail():
        await gate.wait()
        raise FakeAdapterError("down")

    adapters.behaviour["cses"] = gated_fail
    tasks = [asyncio.create_task(service.refresh("cses")) for _ in range(3)]
    await asyncio.sleep(0.05)
    gate.set()
    results = await asyncio.gather(*tasks)
    assert adapters.calls["cses"] == 1
    assert {r.status for r in results} == {RefreshStatus.FAILED}


# ---- secrets never reach the public Gist -----------------------------------------------
async def test_secrets_are_redacted_from_warnings(make_service, adapters, fake):
    secret = "sess-ABCDEF123456"
    settings = Settings(
        github_token=SecretStr("t"),
        leetcode_session=SecretStr(secret),
        gfg_cookie=SecretStr("a=short; tok=cookievalue-98765"),
    )
    service = make_service(settings=settings)

    async def noisy():
        d = data("leetcode")
        d.metadata.warnings.append(f"request failed: Cookie {secret} rejected; tok=cookievalue-98765")
        return d

    adapters.behaviour["leetcode"] = noisy
    result = await service.refresh("leetcode")
    assert result.status is RefreshStatus.REFRESHED
    all_text = "".join(fake.gists[GIST_ID]["files"].values())
    assert secret not in all_text and "cookievalue-98765" not in all_text
    assert "[redacted]" in all_text


# ---- registry ------------------------------------------------------------------------------
def test_registry_has_the_implemented_adapters():
    registry = build_registry()
    assert set(registry) == set(PLATFORMS) and "hackerrank" not in registry
    expected = {
        "leetcode": LeetCodeError, "codechef": CodeChefError, "codeforces": CodeforcesError,
        "cses": CSESError, "gfg": GFGError, "neetcode": NeetCodeError, "code360": Code360Error,
    }
    for key, base in expected.items():
        assert registry[key].error_types == (base,)


async def test_registry_factories_build_the_right_adapters():
    settings = Settings(github_token=SecretStr("t"))
    classes = {
        "leetcode": LeetCodeScraper, "codechef": CodeChefScraper, "codeforces": CodeforcesScraper,
        "cses": CSESScraper, "gfg": GFGScraper, "neetcode": NeetCodeScraper,
        "code360": Code360Scraper,
    }
    for key, spec in build_registry().items():
        async with spec.factory(settings) as scraper:
            assert isinstance(scraper, classes[key])


async def _async(value):
    return value