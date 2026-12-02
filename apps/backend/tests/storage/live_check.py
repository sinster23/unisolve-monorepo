"""Live check of GistStore against your REAL GitHub account.

Run from apps/backend:   python -m tests.storage.live_check

Needs GITHUB_TOKEN (classic token with `gist` scope) in the root .env. It uses a
throwaway public Gist with a unique name (GITHUB_GIST_NAME is overridden and
GITHUB_GIST_ID is ignored), so your real snapshot Gist is never touched. The Gist is
deleted at the end. Data written is synthetic.

Covers: reads don't create, creation, discovery after a "restart", parallel cold starts,
save/load, snapshot protection, failure recording, per-platform isolation, and a >1 MB
file (GitHub truncates it, so this exercises the raw_url path).
"""

import asyncio
import sys
import uuid
from datetime import datetime, timezone

import httpx

from app.config import Settings, get_settings
from app.models.common import (
    AuthStatus,
    CollectionStatus,
    FetchMetadata,
    PlatformData,
    SolvedProblem,
)
from app.storage import GistStore, StorageError
from app.tools.github_gist import Gist, GitHubGistClient, GitHubGistError

_FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {detail}")
    if not ok:
        _FAILURES.append(name)
    return ok


def snapshot(platform: str, n: int, *, complete: bool = True, title_len: int = 12) -> PlatformData:
    return PlatformData(
        platform=platform,
        username="live-check",
        fetched_at=datetime.now(timezone.utc),
        solved_problems=[
            SolvedProblem(problem_id=str(i), title=f"{i:05d} " + "x" * title_len) for i in range(n)
        ],
        metadata=FetchMetadata(
            auth_status=AuthStatus.NOT_REQUIRED,
            solved_problems_status=CollectionStatus.COMPLETE if complete else CollectionStatus.PARTIAL,
            failed_sections=[] if complete else ["solved_problems"],
        ),
    )


async def run(base: Settings, transport: httpx.AsyncBaseTransport | None = None) -> int:
    name = f"dpa-livecheck-{uuid.uuid4().hex[:8]}"
    settings = base.model_copy(update={"github_gist_id": None, "github_gist_name": name})
    print(f"Throwaway Gist name: {name}  (GITHUB_GIST_ID ignored; Gist is deleted at the end)\n")

    client = GitHubGistClient(settings, transport=transport)

    def new_store() -> GistStore:  # a fresh store == a freshly started process (no cache)
        return GistStore(GitHubGistClient(settings, transport=transport), settings)

    async def find() -> list[Gist]:
        found: list[Gist] = []
        for page in range(1, 11):
            gists = await client.list_gists(page, 100)
            found += [g for g in gists if g.description == name]
            if len(gists) < 100:
                break
        return found

    try:
        # 1. reads never create
        store = new_store()
        check("reads on a missing Gist return empty", await store.load_all() == {}
              and await store.load("leetcode") is None)
        check("reads did not create a Gist", await find() == [])

        # 2. creation
        manifest = await store.initialize()
        gists = await find()
        if not check("initialize() created exactly one Gist", len(gists) == 1 and manifest.platforms == {}):
            return 1
        gist = gists[0]
        check("Gist is public with only manifest.json", gist.public and set(gist.files) == {"manifest.json"},
              gist.html_url)

        # 3. restart + parallel cold starts reuse it
        await new_store().initialize()
        await asyncio.gather(*(new_store().initialize() for _ in range(3)))
        check("restart and parallel cold starts reuse the same Gist", [g.id for g in await find()] == [gist.id])

        # 4. save / load roundtrip
        saved = await store.save("leetcode", snapshot("leetcode", 50))
        loaded = await new_store().load("leetcode")
        check("save + load roundtrip", saved.accepted and loaded is not None
              and len(loaded.solved_problems) == 50 and loaded.updated_at == saved.snapshot.updated_at)
        check("manifest says success/complete",
              (await store.load_manifest()).platforms["leetcode"].status == "success")

        # 5. snapshot protection
        rejected = await store.save("leetcode", snapshot("leetcode", 20, complete=False))
        after = await store.load("leetcode")
        check("partial fetch does not replace complete snapshot",
              not rejected.accepted and after is not None and len(after.solved_problems) == 50
              and after.updated_at == loaded.updated_at, rejected.reason)

        # 6. failure recording
        entry = await store.record_failure("leetcode", "live-check simulated failure")
        check("record_failure keeps snapshot and last_successful_at",
              entry.status == "failed" and entry.last_successful_at == loaded.updated_at)

        # 7. platform isolation
        before = (await store.load("leetcode")).model_dump_json()
        await store.save("cses", snapshot("cses", 5))
        check("saving another platform leaves leetcode untouched",
              (await store.load("leetcode")).model_dump_json() == before
              and set(await store.load_all()) == {"leetcode", "cses"})

        # 8. file over 1 MB -> GitHub truncates it -> raw_url path
        big = await store.save("gfg", snapshot("gfg", 4500, title_len=100))
        size = len(big.snapshot.model_dump_json(indent=2).encode())
        truncated = (await client.get(gist.id)).files["gfg.json"].truncated
        print(f"       gfg.json is {size / 1_000_000:.2f} MB; GitHub reports truncated={truncated}")
        round_tripped = await new_store().load("gfg")
        check("large file loads completely", round_tripped is not None and len(round_tripped.solved_problems) == 4500)
        if not truncated:
            print("[WARN] file was not truncated by GitHub, so the raw_url path was not exercised")
        else:
            check("truncated file was read via raw_url", True)
        return 0 if not _FAILURES else 1
    except (GitHubGistError, StorageError) as exc:
        check("live check completed", False, f"{type(exc).__name__}: {exc}")
        return 1
    finally:
        try:
            for g in await find():
                await client.delete(g.id)
            check("cleanup: throwaway Gist deleted", await find() == [])
        except GitHubGistError as exc:
            print(f"[WARN] cleanup failed ({exc}); delete Gist named '{name}' manually")
        await client.close()


async def main() -> int:
    settings = get_settings()
    has_token = bool(settings.github_token and settings.github_token.get_secret_value().strip())
    print(f"GITHUB_TOKEN set: {has_token}")
    if not has_token:
        print("[FAIL] Set GITHUB_TOKEN in the root .env (classic token, `gist` scope).")
        return 1
    code = await run(settings)
    print("\n" + ("All checks passed." if code == 0 and not _FAILURES else f"FAILED: {_FAILURES}"))
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))