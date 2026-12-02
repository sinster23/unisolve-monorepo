"""Shared test helpers: an in-memory fake of the GitHub Gist API and a PlatformData builder."""

import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

import httpx

from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    SolvedProblem,
)
from app.storage.models import Manifest

MARKER = "developer-profile-aggregator:snapshots"
VALID_MANIFEST = Manifest().model_dump_json()
RAW_HOST = "gist.githubusercontent.com"


class FakeGitHub:
    """GET/POST /gists, GET/PATCH/DELETE /gists/{id}, and raw file downloads."""

    def __init__(self) -> None:
        self.gists: dict[str, dict] = {}
        self.truncate: set[tuple[str, str]] = set()  # (gist_id, filename)
        self.requests: list[httpx.Request] = []
        self.fail_all: int | None = None
        self.fail_list: int | None = None
        self.fail_create: int | None = None
        self.on_create: Callable[["FakeGitHub", str], None] | None = None
        self._n = 0

    # -- setup helpers
    def add_gist(
        self,
        gist_id: str,
        *,
        description: str = "",
        files: dict[str, str] | None = None,
        public: bool = True,
        created_at: datetime | None = None,
    ) -> dict[str, str]:
        self._n += 1
        created = created_at or datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=self._n)
        self.gists[gist_id] = {
            "description": description,
            "public": public,
            "files": dict(files or {}),
            "created_at": created,
        }
        return self.gists[gist_id]["files"]

    def add_store_gist(self, gist_id: str, *, manifest: str = VALID_MANIFEST,
                       created_at: datetime | None = None, description: str = MARKER) -> dict[str, str]:
        return self.add_gist(gist_id, description=description, files={"manifest.json": manifest},
                             created_at=created_at)

    # -- request inspection
    def _by(self, method: str, path: str | None = None) -> list[httpx.Request]:
        return [r for r in self.requests
                if r.method == method and r.url.host == "api.github.com"
                and (path is None or r.url.path == path)]

    def lists(self) -> list[httpx.Request]:
        return self._by("GET", "/gists")

    def posts(self) -> list[httpx.Request]:
        return self._by("POST", "/gists")

    def patches(self) -> list[httpx.Request]:
        return self._by("PATCH")

    def deletes(self) -> list[httpx.Request]:
        return self._by("DELETE")

    def raw_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == RAW_HOST]

    # -- payloads
    def _payload(self, gist_id: str, *, content: bool) -> dict:
        g = self.gists[gist_id]
        files = {}
        for name, text in g["files"].items():
            entry = {"filename": name, "raw_url": f"https://{RAW_HOST}/u/{gist_id}/raw/{name}",
                     "size": len(text)}
            if content:
                truncated = (gist_id, name) in self.truncate
                entry["content"] = text[:10] if truncated else text
                entry["truncated"] = truncated
            files[name] = entry
        return {"id": gist_id, "description": g["description"], "public": g["public"],
                "html_url": f"https://gist.github.com/{gist_id}",
                "created_at": g["created_at"].isoformat().replace("+00:00", "Z"), "files": files}

    # -- the transport
    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail_all:
            return httpx.Response(self.fail_all, json={})
        url = request.url
        if url.host == RAW_HOST:
            parts = url.path.split("/")  # ['', 'u', gist_id, 'raw', name]
            return httpx.Response(200, text=self.gists[parts[2]]["files"][parts[4]])

        if url.path == "/gists" and request.method == "GET":
            if self.fail_list:
                return httpx.Response(self.fail_list, json={})
            page = int(url.params.get("page", 1))
            per_page = int(url.params.get("per_page", 30))
            ordered = sorted(self.gists, key=lambda i: self.gists[i]["created_at"], reverse=True)
            chunk = ordered[(page - 1) * per_page: page * per_page]
            return httpx.Response(200, json=[self._payload(i, content=False) for i in chunk])

        if url.path == "/gists" and request.method == "POST":
            if self.fail_create:
                return httpx.Response(self.fail_create, json={})
            body = json.loads(request.read())
            gist_id = f"new{len(self.gists) + 1}"
            self.add_gist(gist_id, description=body["description"], public=body["public"],
                          files={n: f["content"] for n, f in body["files"].items()})
            if self.on_create:
                self.on_create(self, gist_id)
            return httpx.Response(201, json=self._payload(gist_id, content=True))

        gist_id = url.path.split("/")[2]
        if gist_id not in self.gists:
            return httpx.Response(404, json={})
        if request.method == "DELETE":
            del self.gists[gist_id]
            return httpx.Response(204)
        if request.method == "PATCH":
            for name, spec in json.loads(request.read())["files"].items():
                if spec is None:
                    self.gists[gist_id]["files"].pop(name, None)
                else:
                    self.gists[gist_id]["files"][name] = spec["content"]
        return httpx.Response(200, json=self._payload(gist_id, content=True))


def data(platform="leetcode", n=3, *, complete=True, expected=None, failed=()) -> PlatformData:
    return PlatformData(
        platform=platform,
        username="u",
        fetched_at=datetime(2026, 12, 2, tzinfo=timezone.utc),
        solved_problems=[SolvedProblem(title=f"p{i}", problem_id=str(i)) for i in range(n)],
        metadata=FetchMetadata(
            auth_status=AuthStatus.NOT_REQUIRED,
            solved_problems_status=CollectionStatus.COMPLETE if complete else CollectionStatus.PARTIAL,
            solved_problems_expected=expected,
            failed_sections=list(failed),
        ),
    )