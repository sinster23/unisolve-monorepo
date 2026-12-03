"""API route tests with fake storage/refresh dependencies (no network)."""

from datetime import datetime, timezone

import httpx
import pytest

from app.api.deps import get_refresh_service, get_store
from app.config import Settings, get_settings
from app.main import app
from app.services import RefreshResult, RefreshStatus
from app.storage import StoredSnapshot
from tests.storage.helpers import data

GIST_URL = "https://gist.github.com/g1"


class FakeStore:
    gist_id = "g1"

    async def gist_url(self) -> str | None:
        return GIST_URL


class FakeService:
    supported_platforms = ("codeforces",)

    def __init__(self, result: RefreshResult) -> None:
        self._result = result

    async def refresh(self, platform: str) -> RefreshResult:
        return self._result


def stored(platform: str = "codeforces") -> StoredSnapshot:
    return StoredSnapshot(
        **data(platform).model_dump(), updated_at=datetime(2026, 12, 2, tzinfo=timezone.utc)
    )


@pytest.fixture
def api():
    overrides = app.dependency_overrides

    def configure(result: RefreshResult | None = None, settings: Settings | None = None):
        overrides[get_store] = FakeStore
        overrides[get_refresh_service] = lambda: FakeService(
            result or RefreshResult("codeforces", RefreshStatus.FRESH, None, "no snapshot")
        )
        overrides[get_settings] = lambda: settings or Settings(_env_file=None)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    yield configure
    overrides.clear()


async def test_profile_returns_public_gist_url(api):
    async with api() as client:
        response = await client.get("/api/profile")
    assert response.status_code == 200
    assert response.json() == {
        "gist_id": "g1",
        "gist_url": GIST_URL,
        "configured_platforms": [],
    }


async def test_profile_lists_platforms_with_env_setup(api):
    async with api(settings=Settings(_env_file=None, codeforces_username="cf")) as client:
        response = await client.get("/api/profile")
    assert response.status_code == 200
    assert response.json()["configured_platforms"] == ["codeforces"]


async def test_refresh_returns_updated_json_and_file_link(api):
    result = RefreshResult("codeforces", RefreshStatus.REFRESHED, stored(), "scraped")
    async with api(result, Settings(_env_file=None, codeforces_username="cf")) as client:
        response = await client.post("/api/refresh/codeforces")
    body = response.json()
    assert response.status_code == 200
    assert body["updated"] is True and body["status"] == "refreshed"
    assert body["file_url"] == f"{GIST_URL}#file-codeforces-json"
    assert body["snapshot"]["platform"] == "codeforces"


async def test_fresh_refresh_returns_stored_json(api):
    result = RefreshResult("codeforces", RefreshStatus.FRESH, stored(), "fresh")
    async with api(result, Settings(_env_file=None, codeforces_username="cf")) as client:
        response = await client.post("/api/refresh/codeforces")
    body = response.json()
    assert response.status_code == 200
    assert body["updated"] is False and body["snapshot"]["platform"] == "codeforces"


async def test_unconfigured_platform_is_rejected(api):
    async with api() as client:
        response = await client.post("/api/refresh/codeforces")
    assert response.status_code == 409


async def test_unknown_platform_is_404(api):
    async with api(settings=Settings(_env_file=None, leetcode_username="lc")) as client:
        response = await client.post("/api/refresh/leetcode")
    assert response.status_code == 404
