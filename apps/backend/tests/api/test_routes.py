"""API route tests with fake storage/refresh dependencies (no network)."""

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from app.api.deps import get_refresh_service, get_store
from app.config import Settings, get_settings
from app.api.routes import profile as profile_route
from app.main import app
from app.platform_icons import PLATFORM_ICONS
from app.services import RefreshResult, RefreshStatus
from app.storage import StoredSnapshot
from tests.storage.helpers import data

GIST_URL = "https://gist.github.com/g1"
NO_PROFILE_FILE = Path("does-not-exist/profile.json")


class FakeStore:
    gist_id = "g1"
    synced: list = []  # owners the route asked to store in the Gist

    async def gist_url(self) -> str | None:
        return GIST_URL

    async def sync_owner(self, owner) -> bool:
        self.synced.append(owner)
        return True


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
    FakeStore.synced.clear()

    def configure(result: RefreshResult | None = None, settings: Settings | None = None):
        overrides[get_store] = FakeStore
        overrides[get_refresh_service] = lambda: FakeService(
            result or RefreshResult("codeforces", RefreshStatus.FRESH, None, "no snapshot")
        )
        # Default: no profile.json, so the repo's real one never leaks into a test.
        overrides[get_settings] = lambda: settings or Settings(
            _env_file=None, profile_file=NO_PROFILE_FILE
        )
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
        "configured_platforms": {},
        "owner": None,
    }


async def test_profile_lists_platforms_with_env_setup(api):
    async with api(settings=Settings(_env_file=None, codeforces_username="cf")) as client:
        response = await client.get("/api/profile")
    assert response.status_code == 200
    assert response.json()["configured_platforms"] == {
        "codeforces": "https://cdn.simpleicons.org/codeforces"
    }


async def test_profile_returns_empty_string_when_platform_missing_from_icon_store(
    api, monkeypatch
):
    monkeypatch.setattr(profile_route, "PLATFORM_ICONS", {})
    settings = Settings(
        _env_file=None,
        profile_file=NO_PROFILE_FILE,
        code360_studio_rt="rt",
        code360_ninja_token="nt",
    )
    async with api(settings=settings) as client:
        app.dependency_overrides[get_refresh_service] = lambda: type(
            "S", (), {"supported_platforms": ("code360",)}
        )()
        response = await client.get("/api/profile")
    assert response.status_code == 200
    assert response.json()["configured_platforms"] == {"code360": ""}


def test_configured_platform_icons_are_http_urls():
    for url in PLATFORM_ICONS.values():
        assert url.startswith(("https://", "http://"))


def write_profile(tmp_path: Path, content: object) -> Path:
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(content) if not isinstance(content, str) else content, "utf-8")
    return path


async def test_profile_returns_owner_from_profile_json_and_syncs_it_to_gist(api, tmp_path):
    path = write_profile(
        tmp_path,
        {
            "name": "  Ada Lovelace ",
            "headline": "Full Stack Developer",
            "location": "India",
            "organization": "KIIT",
            "joined_year": 2024,
            "links": {"linkedin": "https://linkedin.com/in/ada"},
        },
    )
    async with api(settings=Settings(_env_file=None, profile_file=path)) as client:
        response = await client.get("/api/profile")
    owner = response.json()["owner"]
    assert owner["name"] == "Ada Lovelace"
    assert owner["headline"] == "Full Stack Developer"
    assert owner["location"] == "India"
    assert owner["organization"] == "KIIT"
    assert owner["joined_year"] == 2024
    assert owner["links"]["linkedin"] == "https://linkedin.com/in/ada"
    assert owner["bio"] is None
    assert [o.name for o in FakeStore.synced] == ["Ada Lovelace"]


async def test_profile_env_override_wins_over_profile_json(api, tmp_path):
    path = write_profile(tmp_path, {"name": "From File", "location": "India"})
    settings = Settings(_env_file=None, profile_file=path, profile_name="From Env")
    async with api(settings=settings) as client:
        response = await client.get("/api/profile")
    owner = response.json()["owner"]
    assert owner["name"] == "From Env"
    assert owner["location"] == "India"


async def test_profile_without_any_owner_details_does_not_touch_gist(api):
    async with api() as client:
        response = await client.get("/api/profile")
    assert response.json()["owner"] is None
    assert FakeStore.synced == []


async def test_profile_owner_falls_back_to_github_avatar_and_link(api):
    settings = Settings(_env_file=None, profile_file=NO_PROFILE_FILE, github_username="ada")
    async with api(settings=settings) as client:
        response = await client.get("/api/profile")
    owner = response.json()["owner"]
    assert owner["avatar_url"] == "https://github.com/ada.png"
    assert owner["links"]["github"] == "https://github.com/ada"


async def test_profile_owner_drops_unsafe_links(api, tmp_path):
    path = write_profile(
        tmp_path,
        {
            "name": "Ada",
            "links": {"portfolio": "javascript:alert(1)", "youtube": "not a url"},
        },
    )
    async with api(settings=Settings(_env_file=None, profile_file=path)) as client:
        response = await client.get("/api/profile")
    assert response.status_code == 200
    links = response.json()["owner"]["links"]
    assert links["portfolio"] is None
    assert links["youtube"] is None


async def test_profile_owner_banner_is_null_by_default(api, tmp_path):
    path = write_profile(tmp_path, {"name": "Ada"})
    async with api(settings=Settings(_env_file=None, profile_file=path)) as client:
        response = await client.get("/api/profile")
    assert response.json()["owner"]["banner_url"] is None


async def test_profile_owner_banner_comes_from_profile_json_or_env(api, tmp_path):
    path = write_profile(tmp_path, {"name": "Ada", "banner_url": "https://example.com/a.jpg"})
    async with api(settings=Settings(_env_file=None, profile_file=path)) as client:
        response = await client.get("/api/profile")
    assert response.json()["owner"]["banner_url"] == "https://example.com/a.jpg"

    settings = Settings(
        _env_file=None, profile_file=path, profile_banner_url="https://example.com/b.png"
    )
    async with api(settings=settings) as client:
        response = await client.get("/api/profile")
    assert response.json()["owner"]["banner_url"] == "https://example.com/b.png"


async def test_profile_owner_drops_unsafe_banner(api, tmp_path):
    path = write_profile(tmp_path, {"name": "Ada", "banner_url": "javascript:alert(1)"})
    async with api(settings=Settings(_env_file=None, profile_file=path)) as client:
        response = await client.get("/api/profile")
    assert response.status_code == 200
    assert response.json()["owner"]["banner_url"] is None


async def test_profile_survives_a_broken_profile_json(api, tmp_path):
    path = write_profile(tmp_path, "{ not json")
    async with api(settings=Settings(_env_file=None, profile_file=path)) as client:
        response = await client.get("/api/profile")
    assert response.status_code == 200
    assert response.json()["owner"] is None


async def test_refresh_returns_updated_json_and_file_link(api):
    result = RefreshResult("codeforces", RefreshStatus.REFRESHED, stored(), "scraped")
    async with api(result, Settings(_env_file=None, codeforces_username="cf")) as client:
        response = await client.post("/api/refresh/codeforces")
    body = response.json()
    assert response.status_code == 200
    assert body["updated"] is True and body["status"] == "refreshed"
    assert body["file_url"] == f"{GIST_URL}#file-codeforces-json"
    assert body["snapshot"]["platform"] == "codeforces"  # present when updated


async def test_fresh_refresh_omits_snapshot(api):
    result = RefreshResult("codeforces", RefreshStatus.FRESH, stored(), "fresh")
    async with api(result, Settings(_env_file=None, codeforces_username="cf")) as client:
        response = await client.post("/api/refresh/codeforces")
    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "fresh"
    assert body["updated"] is False and body["snapshot"] is None  # removed when not updated


async def test_rejected_refresh_omits_snapshot(api):
    result = RefreshResult("codeforces", RefreshStatus.REJECTED, stored(), "partial scrape rejected")
    async with api(result, Settings(_env_file=None, codeforces_username="cf")) as client:
        response = await client.post("/api/refresh/codeforces")
    body = response.json()
    assert response.status_code == 200
    assert body["status"] == "rejected"
    assert body["updated"] is False and body["snapshot"] is None


async def test_unconfigured_platform_is_rejected(api):
    async with api() as client:
        response = await client.post("/api/refresh/codeforces")
    assert response.status_code == 409


async def test_unknown_platform_is_404(api):
    async with api(settings=Settings(_env_file=None, leetcode_username="lc")) as client:
        response = await client.post("/api/refresh/leetcode")
    assert response.status_code == 404
