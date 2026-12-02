"""Gist discovery, creation and reuse (no GITHUB_GIST_ID). No network is used."""

import asyncio
import json
import logging
from datetime import datetime, timezone

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.storage import GistCreationError, GistDiscoveryError
from app.tools.github_gist import GitHubGistClient, ResponseParsingError
from tests.storage.helpers import MARKER, data

OLD = datetime(2020, 1, 1, tzinfo=timezone.utc)
OLDER = datetime(2019, 1, 1, tzinfo=timezone.utc)


async def test_reuses_existing_marker_gist(fake, make_store):
    fake.add_store_gist("found")
    store = make_store()
    await store.initialize()
    assert not fake.posts() and not fake.patches()
    await store.save("leetcode", data())
    assert "leetcode.json" in fake.gists["found"]["files"]


async def test_creates_public_gist_when_none_and_is_idempotent(fake, make_store):
    store = make_store()
    manifest = await store.initialize()
    assert manifest.platforms == {}
    body = json.loads(fake.posts()[0].read())
    assert body["public"] is True and body["description"] == MARKER
    assert set(body["files"]) == {"manifest.json"}
    await store.initialize()
    assert len(fake.posts()) == 1
    await make_store().initialize()  # simulated restart: fresh process, no cache
    assert len(fake.posts()) == 1 and not fake.patches()


async def test_concurrent_initialize_creates_once(fake, make_store):
    store = make_store()
    await asyncio.gather(*(store.initialize() for _ in range(8)))
    assert len(fake.posts()) == 1


async def test_resolution_is_cached(fake, make_store):
    fake.add_store_gist("found")
    store = make_store()
    await store.load("leetcode")
    await store.load_all()
    await store.save("leetcode", data())
    assert len(fake.lists()) == 1


async def test_custom_name_isolates_deployments(fake, make_store):
    a, b = make_store(name="app-a"), make_store(name="app-b")
    await a.initialize()
    await b.initialize()
    assert len(fake.posts()) == 2
    await a.save("leetcode", data())
    assert await b.load("leetcode") is None
    fake.add_store_gist("default-marker")  # default-marker Gist is ignored by a named store
    await make_store(name="app-a").initialize()
    assert len(fake.posts()) == 2


async def test_non_matching_gists_are_ignored(fake, make_store):
    fake.add_gist("other", description="my notes", files={"manifest.json": "{}"})
    await make_store().initialize()
    assert len(fake.posts()) == 1


# ---- manifest validation -----------------------------------------------------
@pytest.mark.parametrize(
    "manifest",
    ["{not json", '{"schema_version": 2, "platforms": {}}', "{}", '{"schema_version": 1, "platforms": 5}'],
)
async def test_invalid_manifest_blocks_creation(fake, make_store, manifest):
    fake.add_store_gist("bad", manifest=manifest)
    with pytest.raises(GistDiscoveryError):
        await make_store().initialize()
    assert not fake.posts()


async def test_marker_gist_without_manifest_blocks_creation(fake, make_store):
    fake.add_gist("odd", description=MARKER, files={"notes.txt": "x"})
    with pytest.raises(GistDiscoveryError):
        await make_store().initialize()
    assert not fake.posts()


async def test_valid_gist_wins_over_newer_invalid_one(fake, make_store):
    fake.add_store_gist("good", created_at=OLD)
    fake.add_store_gist("bad", manifest="{nope")
    store = make_store()
    await store.save("leetcode", data())
    assert "leetcode.json" in fake.gists["good"]["files"] and not fake.posts()


# ---- duplicates: oldest valid wins, nothing deleted or touched ----------------
async def test_duplicates_use_oldest_and_leave_others_untouched(fake, make_store, caplog):
    fake.add_store_gist("older", created_at=OLDER)
    fake.add_store_gist("newer", created_at=OLD)
    before = dict(fake.gists["newer"]["files"])
    store = make_store()
    with caplog.at_level(logging.WARNING):
        await store.save("leetcode", data())
    assert "2 Gists" in caplog.text
    assert "leetcode.json" in fake.gists["older"]["files"]
    assert fake.gists["newer"]["files"] == before
    assert not fake.deletes() and not fake.posts()


# ---- never create when discovery is uncertain ---------------------------------
async def test_listing_failure_never_creates(fake, make_store):
    fake.fail_list = 500
    store = make_store()
    with pytest.raises(GistDiscoveryError):
        await store.initialize()
    with pytest.raises(GistDiscoveryError):
        await store.save("leetcode", data())
    with pytest.raises(GistDiscoveryError):
        await store.load("leetcode")  # can't tell "none" from "unknown": raise, don't pretend empty
    assert not fake.posts()


async def test_finds_gist_on_later_page(fake, make_store):
    fake.add_store_gist("target", created_at=OLD)
    for i in range(4):
        fake.add_gist(f"other{i}", description="x")
    store = make_store(discovery_page_size=2)
    await store.initialize()
    assert not fake.posts() and len(fake.lists()) == 3


async def test_incomplete_pagination_never_creates(fake, make_store):
    for i in range(5):
        fake.add_gist(f"other{i}", description="x")
    store = make_store(discovery_page_size=2, discovery_max_pages=2)
    with pytest.raises(GistDiscoveryError):
        await store.initialize()
    assert not fake.posts()


# ---- explicit GITHUB_GIST_ID -------------------------------------------------
async def test_explicit_id_skips_discovery_and_wins(fake, make_store):
    fake.add_store_gist("marker-gist")
    fake.add_gist("pinned", files={})
    await make_store(gist_id="pinned").initialize()
    assert not fake.lists() and not fake.posts()
    assert "manifest.json" in fake.gists["pinned"]["files"]


# ---- reads never create or modify --------------------------------------------
async def test_reads_never_create_or_modify(fake, make_store):
    store = make_store()
    assert await store.load("leetcode") is None
    assert await store.load_all() == {}
    assert (await store.load_manifest()).platforms == {}
    assert not fake.posts() and not fake.patches() and not fake.deletes() and not fake.gists


async def test_reads_use_existing_gist_without_writing(fake, make_store):
    await make_store().save("leetcode", data())
    reader = make_store()
    assert (await reader.load("leetcode")) is not None
    assert set(await reader.load_all()) == {"leetcode"}
    assert len(fake.posts()) == 1 and len(fake.patches()) == 1


# ---- writes create --------------------------------------------------------------
async def test_save_and_record_failure_create_the_gist(fake, make_store):
    await make_store().save("leetcode", data())
    assert len(fake.posts()) == 1
    other = make_store(name="other-deployment")
    await other.record_failure("gfg", "down")
    assert len(fake.posts()) == 2


async def test_creation_failure_raises_and_is_retryable(fake, make_store):
    fake.fail_create = 500
    store = make_store()
    with pytest.raises(GistCreationError):
        await store.save("leetcode", data())
    assert not fake.gists  # nothing temporary / in-memory
    fake.fail_create = None
    assert (await store.save("leetcode", data())).accepted
    assert len(fake.posts()) == 2  # one failed attempt, one success


async def test_adopts_older_gist_that_appears_during_creation(fake, make_store, caplog):
    fake.on_create = lambda fk, new_id: fk.add_store_gist("older", created_at=OLDER)
    store = make_store()
    with caplog.at_level(logging.WARNING):
        await store.save("leetcode", data())
    assert "leetcode.json" in fake.gists["older"]["files"]
    assert "leetcode.json" not in fake.gists["new1"]["files"]
    assert not fake.deletes()
    assert "older" in caplog.text


# ---- client: list_gists ------------------------------------------------------
async def test_list_gists_parses_and_rejects_non_arrays(fake):
    fake.add_store_gist("a", created_at=OLD)
    settings = Settings(github_token=SecretStr("t"))
    async with GitHubGistClient(settings, transport=httpx.MockTransport(fake)) as client:
        gists = await client.list_gists(1, 10)
    assert gists[0].id == "a" and gists[0].created_at == OLD and gists[0].description == MARKER

    async def not_a_list(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": "nope"})

    async with GitHubGistClient(settings, transport=httpx.MockTransport(not_a_list)) as client:
        with pytest.raises(ResponseParsingError):
            await client.list_gists()