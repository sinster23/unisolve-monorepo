"""GistStore behaviour on a pinned Gist (GITHUB_GIST_ID set), snapshot protection, truncation.

Gist discovery/creation is covered in test_discovery.py. No network is used.
Run from apps/backend:   pytest tests/storage
"""

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.storage import GistNotFoundError, InvalidPlatformError, SnapshotCorruptedError
from app.storage.snapshot_policy import should_replace
from app.tools.github_gist import ConfigurationError, GitHubGistClient, RequestError
from tests.storage.helpers import data

GIST_ID = "g1"


@pytest.fixture
def store(fake, make_store):
    fake.add_gist(GIST_ID, files={})
    return make_store(gist_id=GIST_ID)


@pytest.fixture
def files(fake, store) -> dict[str, str]:
    return fake.gists[GIST_ID]["files"]


# ---- save / load -------------------------------------------------------------
async def test_save_and_load_roundtrip(store, files):
    result = await store.save("leetcode", data(n=4))
    assert result.accepted and result.entry.status == "success"
    loaded = await store.load("leetcode")
    assert loaded is not None and len(loaded.solved_problems) == 4
    assert loaded.updated_at == datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)
    assert set(files) == {"manifest.json", "leetcode.json"}


async def test_save_is_one_patch_and_keeps_other_platforms(store, fake, files):
    await store.save("leetcode", data("leetcode"))
    before = files["leetcode.json"]
    await store.save("codechef", data("codechef", n=2))
    assert files["leetcode.json"] == before
    patch_files = json.loads(fake.patches()[-1].read())["files"]
    assert set(patch_files) == {"codechef.json", "manifest.json"}  # one PATCH, only what changed
    assert set((await store.load_manifest()).platforms) == {"leetcode", "codechef"}


async def test_load_all_and_missing(store):
    assert await store.load("cses") is None
    assert await store.load_all() == {}
    await store.save("leetcode", data("leetcode"))
    await store.save("cses", data("cses"))
    assert set(await store.load_all()) == {"leetcode", "cses"}


async def test_malformed_json(store, files):
    await store.save("leetcode", data())
    await store.save("cses", data("cses"))
    files["leetcode.json"] = "{not json"
    with pytest.raises(SnapshotCorruptedError):
        await store.load("leetcode")
    assert set(await store.load_all()) == {"cses"}  # bad file skipped
    assert (await store.save("leetcode", data(n=1))).accepted  # unreadable existing treated as missing


async def test_malformed_manifest_does_not_block_saving(store, files):
    files["manifest.json"] = "oops"
    assert (await store.save("leetcode", data())).accepted
    assert "leetcode" in (await store.load_manifest()).platforms


async def test_truncated_file_uses_raw_url(store, fake):
    await store.save("leetcode", data(n=5))
    fake.truncate.add((GIST_ID, "leetcode.json"))
    loaded = await store.load("leetcode")
    assert loaded is not None and len(loaded.solved_problems) == 5
    raw = fake.raw_requests()
    assert raw and "authorization" not in raw[0].headers  # token not forwarded


async def test_raw_host_validation(fake):
    settings = Settings(github_token=SecretStr("t"), github_gist_id=GIST_ID)
    async with GitHubGistClient(settings, transport=httpx.MockTransport(fake)) as client:
        for bad in ("https://evil.example.com/x", "http://gist.githubusercontent.com/x",
                    "https://gist.githubusercontent.com.evil.com/x"):
            with pytest.raises(RequestError):
                await client.fetch_raw(bad)
    assert not fake.requests


async def test_github_api_error_propagates(store, fake):
    fake.fail_all = 500
    with pytest.raises(RequestError):
        await store.load_all()


async def test_invalid_platform_key(store):
    for bad in ("../x", "Manifest", "manifest", "a/b", ""):
        with pytest.raises(InvalidPlatformError):
            await store.load(bad)


# ---- initialize on a pinned Gist ---------------------------------------------
async def test_initialize_adds_manifest_once(store, fake, files):
    manifest = await store.initialize()
    assert manifest.platforms == {} and "manifest.json" in files
    await store.initialize()
    assert len(fake.patches()) == 1


async def test_initialize_never_overwrites_existing_data(store, fake, files):
    await store.save("leetcode", data())
    files.pop("manifest.json")  # manifest missing, platform data present
    leetcode_before = files["leetcode.json"]
    patches_before = len(fake.patches())
    await store.initialize()
    assert files["leetcode.json"] == leetcode_before
    assert "manifest.json" in files and len(fake.patches()) == patches_before + 1
    manifest_before = files["manifest.json"]
    await store.initialize()  # nothing missing -> no write
    assert files["manifest.json"] == manifest_before
    assert len(fake.patches()) == patches_before + 1


async def test_configured_but_missing_gist_errors_and_never_creates(fake, make_store):
    store = make_store(gist_id="does-not-exist")
    with pytest.raises(GistNotFoundError):
        await store.initialize()
    with pytest.raises(GistNotFoundError):
        await store.load("leetcode")
    assert not fake.posts() and not fake.patches() and not fake.lists()


async def test_initialize_requires_token(fake, make_store):
    for gist_id in (None, GIST_ID):
        with pytest.raises(ConfigurationError):
            await make_store(token=None, gist_id=gist_id).initialize()
    assert not fake.requests


# ---- snapshot protection through the store -----------------------------------
async def test_partial_never_replaces_complete(store, now):
    await store.save("leetcode", data(n=278))
    first_time = now[0]
    now[0] += timedelta(hours=1)
    result = await store.save("leetcode", data(n=200, complete=False, failed=["solved_problems"]))
    assert not result.accepted and result.entry.status == "rejected"
    stored = await store.load("leetcode")
    assert len(stored.solved_problems) == 278 and stored.updated_at == first_time
    entry = (await store.load_manifest()).platforms["leetcode"]
    assert entry.last_attempted_at == now[0] and entry.last_successful_at == first_time


async def test_record_failure_keeps_snapshot_and_updated_at(store, now):
    await store.save("leetcode", data())
    saved_at = now[0]
    now[0] += timedelta(hours=2)
    entry = await store.record_failure("leetcode", "boom " * 200)
    assert entry.status == "failed" and len(entry.last_error) == 300
    assert entry.last_successful_at == saved_at and entry.is_complete
    assert (await store.load("leetcode")).updated_at == saved_at


async def test_record_failure_without_prior_snapshot(store):
    entry = await store.record_failure("gfg", "down")
    assert entry.status == "failed" and entry.last_successful_at is None


# ---- policy ------------------------------------------------------------------
def test_policy_table():
    complete, partial = data(), data(complete=False)
    # Default: only complete scrapes are stored.
    assert not should_replace(None, partial)[0]
    assert not should_replace(partial, partial)[0]
    assert should_replace(None, complete)[0]
    assert should_replace(complete, complete)[0]
    assert not should_replace(complete, partial)[0]
    assert should_replace(partial, complete)[0]

    # allow_partial=True: partials may be stored, but never over a complete one.
    assert should_replace(None, partial, allow_partial=True)[0]
    assert should_replace(None, complete, allow_partial=True)[0]
    assert should_replace(complete, complete, allow_partial=True)[0]
    assert not should_replace(complete, partial, allow_partial=True)[0]
    assert should_replace(partial, partial, allow_partial=True)[0]
    assert should_replace(partial, complete, allow_partial=True)[0]


async def test_partial_scrape_never_updates_gist(store, now):
    result = await store.save("leetcode", data(n=0, complete=False))
    assert not result.accepted and result.entry.status == "rejected"
    assert await store.load("leetcode") is None


async def test_allow_partial_env_stores_partials(fake, now, make_store):
    store = make_store(gist_id=GIST_ID, allow_partial_snapshots=True)
    fake.add_gist(GIST_ID, files={})
    # Partial with nothing stored: accepted, manifest says "partial".
    first = await store.save("leetcode", data(n=2, complete=False))
    assert first.accepted and first.entry.status == "partial"
    loaded = await store.load("leetcode")
    assert loaded is not None and len(loaded.solved_problems) == 2
    # Partial after partial: still accepted (advances updated_at).
    now[0] += timedelta(hours=1)
    again = await store.save("leetcode", data(n=3, complete=False))
    assert again.accepted and again.entry.status == "partial"
    assert (await store.load("leetcode")).updated_at == now[0]
    # A complete snapshot is never regressed to partial.
    now[0] += timedelta(hours=1)
    assert (await store.save("codechef", data("codechef", n=5))).accepted
    second = await store.save("codechef", data("codechef", n=1, complete=False))
    assert not second.accepted and second.entry.status == "rejected"
    kept = await store.load("codechef")
    assert kept is not None and len(kept.solved_problems) == 5 and kept.updated_at == now[0]