"""Live end-to-end test: REAL adapters -> RefreshService -> GistStore -> REAL GitHub Gist.

Run from apps/backend:

    python -m tests.services.live_workflow                 # safe: throwaway Gist, deleted at the end
    python -m tests.services.live_workflow --keep          # keep the throwaway Gist to inspect it
    python -m tests.services.live_workflow --only leetcode,cses
    python -m tests.services.live_workflow --real-gist     # writes into YOUR configured Gist

Needs the root .env: GITHUB_TOKEN (gist scope) plus the usernames/credentials of the
platforms you want to test. Platforms without configuration are skipped.

Default mode (throwaway Gist, unique GITHUB_GIST_NAME, GITHUB_GIST_ID ignored) checks:
  1. first refresh of every configured platform (parallel) stores a snapshot when complete
  2. a fresh GistStore (= restarted process) reads the same snapshots + manifest back
  3. an immediate second refresh is served as FRESH without scraping
  4. concurrent forced refreshes of one platform share a single scrape
  5. a partial result is never stored (a real complete snapshot, if any, is kept)
  6. a real adapter failure (non-existent user) keeps the stored snapshot, records the failure
  7. no configured secret appears anywhere in the public Gist
--real-gist runs only 1, 2, 3 and 7 (no failure injection) against your configured Gist.
"""

import argparse
import asyncio
import logging
import sys
import time
import uuid
from collections import Counter
from collections.abc import Mapping

import httpx

from app.config import Settings, get_settings
from app.models.common import CollectionStatus, PlatformData
from app.services import AdapterSpec, RefreshService, RefreshStatus, build_registry
from app.services.refresh_service import _secret_values
from app.storage import GistStore, StorageError
from app.tools.github_gist import GitHubGistClient, GitHubGistError

ALL_PLATFORMS = ("leetcode", "codechef", "codeforces", "cses", "gfg", "neetcode", "code360")
PUBLIC_USER_PLATFORMS = ("codeforces", "codechef", "leetcode")  # "no such user" is a clean failure
_FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {detail}")
    if not ok:
        _FAILURES.append(name)
    return ok


def configured_platforms(s: Settings) -> list[str]:
    flags = {
        "leetcode": bool(s.leetcode_username) or s.has_leetcode_credentials,
        "codechef": bool(s.codechef_username),
        "codeforces": bool(s.codeforces_username),
        "cses": bool(s.cses_username),
        "gfg": bool(s.gfg_username) or s.has_gfg_credentials,
        "neetcode": s.has_neetcode_credentials,
        "code360": s.has_code360_credentials,
    }
    return [p for p in ALL_PLATFORMS if flags[p]]


def describe(data: PlatformData | None) -> str:
    if data is None:
        return "no snapshot"
    m = data.metadata
    return (f"solved={len(data.solved_problems)} submissions={len(data.recent_submissions)} "
            f"complete={m.is_complete} failed_sections={m.failed_sections} warnings={len(m.warnings)}")


async def timed(coro):
    start = time.perf_counter()
    try:
        return await coro, time.perf_counter() - start
    except Exception as exc:  # reported by the caller, not swallowed
        return exc, time.perf_counter() - start


async def run(
    settings: Settings,
    *,
    real_gist: bool = False,
    keep: bool = False,
    only: list[str] | None = None,
    timeout: float = 120.0,
    transport: httpx.AsyncBaseTransport | None = None,
    registry: Mapping[str, AdapterSpec] | None = None,
) -> int:
    name = f"dpa-live-workflow-{uuid.uuid4().hex[:8]}"
    if not real_gist:
        settings = settings.model_copy(update={"github_gist_id": None, "github_gist_name": name})

    platforms = [p for p in configured_platforms(settings) if not only or p in only]
    skipped = [p for p in ALL_PLATFORMS if p not in platforms]
    print(f"Mode: {'REAL configured Gist' if real_gist else f'throwaway Gist ({name})'}")
    print(f"Testing: {', '.join(platforms) or 'nothing'}   Skipped (not configured/selected): {', '.join(skipped) or '-'}\n")
    if not platforms:
        print("[FAIL] No platform is configured in the root .env.")
        return 1

    # Count real scrapes: the factory is called exactly once per scrape.
    scrapes: Counter[str] = Counter()

    def counting(spec: AdapterSpec) -> AdapterSpec:
        def factory(cfg: Settings):
            scrapes[spec.key] += 1
            return spec.factory(cfg)

        return AdapterSpec(spec.key, factory, spec.error_types)

    registry = {k: counting(v) for k, v in (registry or build_registry()).items()}

    client = GitHubGistClient(settings, transport=transport)

    def new_store() -> GistStore:  # a new store == a freshly started process
        return GistStore(GitHubGistClient(settings, transport=transport), settings)

    def new_service(store: GistStore, cfg: Settings = settings) -> RefreshService:
        return RefreshService(store, cfg, registry=registry, fetch_timeout=timeout)

    store = new_store()
    service = new_service(store)
    gist_id: str | None = None
    try:
        # ---- 1. first refresh of everything, in parallel --------------------------------
        print("== 1. first refresh (parallel)")
        started = time.perf_counter()
        outcomes = await asyncio.gather(*(timed(service.refresh(p)) for p in platforms))
        print(f"   wall time {time.perf_counter() - started:.1f}s")
        results = {}
        for p, (res, secs) in zip(platforms, outcomes):
            if isinstance(res, Exception):
                check(f"{p}: refresh ran", False, f"{type(res).__name__}: {res}")
                continue
            results[p] = res
            ok = res.status is RefreshStatus.REFRESHED
            check(f"{p}: refreshed and stored", ok,
                  f"[{res.status.value}] {secs:.1f}s  {describe(res.snapshot)}"
                  + (f"  error={res.error}" if res.error else ""))
            for warning in (res.snapshot.metadata.warnings if res.snapshot else [])[:5]:
                print(f"         warning: {warning[:200]}")
        stored = {p: r for p, r in results.items() if r.snapshot is not None}
        gist_id = store.gist_id
        if gist_id is None:
            return 1
        gist = await client.get(gist_id)
        print(f"   Gist: {gist.html_url}  (public={gist.public})")
        check("Gist is public", gist.public)

        # ---- 2. read back with a fresh store ---------------------------------------------
        print("\n== 2. read back (fresh store)")
        reader = new_store()
        loaded = await reader.load_all()
        manifest = await reader.load_manifest()
        for p, r in stored.items():
            snap = loaded.get(p)
            entry = manifest.platforms.get(p)
            check(f"{p}: snapshot + manifest round-trip",
                  snap is not None and snap.updated_at == r.snapshot.updated_at
                  and entry is not None and entry.last_successful_at == snap.updated_at
                  and entry.stored_records == len(snap.solved_problems),
                  f"manifest status={entry.status if entry else None}")
        for name_, f in (await client.get(gist_id)).files.items():
            print(f"   file {name_}: {f.size} bytes{'  (truncated by GitHub)' if f.truncated else ''}")

        # ---- 3. second refresh is served fresh -------------------------------------------
        print("\n== 3. immediate second refresh")
        again = await asyncio.gather(*(timed(service.refresh(p)) for p in stored))
        for p, (res, secs) in zip(stored, again):
            check(f"{p}: served fresh without scraping",
                  not isinstance(res, Exception) and res.status is RefreshStatus.FRESH, f"{secs:.1f}s")

        target = next((p for p, r in stored.items() if r.status is RefreshStatus.REFRESHED), None)
        if not real_gist and target:
            # ---- 4. single flight ---------------------------------------------------------
            print(f"\n== 4. concurrent forced refreshes of {target}")
            scrapes_before = scrapes[target]
            updated_before = (await store.load(target)).updated_at
            trio = await asyncio.gather(*(service.refresh(target, force=True) for _ in range(3)))
            check("3 simultaneous requests shared one scrape",
                  scrapes[target] - scrapes_before == 1 and len({r.status for r in trio}) == 1,
                  f"scrapes={scrapes[target] - scrapes_before} statuses={[r.status.value for r in trio]}")
            if trio[0].status is RefreshStatus.REJECTED:
                # A partial scrape must leave the stored complete snapshot untouched.
                check(f"{target}: partial refresh kept the stored snapshot",
                      trio[0].snapshot is not None
                      and trio[0].snapshot.updated_at == updated_before,
                      f"statuses={[r.status.value for r in trio]}")

            # ---- 5. partial must not replace complete ----------------------------------------
            complete_target = next((p for p, r in stored.items() if r.snapshot.metadata.is_complete), None)
            print(f"\n== 5. snapshot protection on real {complete_target} data")
            current = await store.load(complete_target) if complete_target else None
            if current is not None and current.solved_problems:
                partial = PlatformData(**current.model_dump(exclude={"updated_at"}))
                partial.solved_problems = partial.solved_problems[: max(1, len(partial.solved_problems) // 2)]
                partial.metadata.solved_problems_status = CollectionStatus.PARTIAL
                partial.metadata.failed_sections = ["solved_problems"]
                outcome = await store.save(complete_target, partial)
                after = await store.load(complete_target)
                check("partial snapshot rejected, complete one kept",
                      not outcome.accepted and after is not None
                      and len(after.solved_problems) == len(current.solved_problems)
                      and after.updated_at == current.updated_at, outcome.reason)
            else:
                print("   skipped: no platform produced a complete snapshot (missing credentials?)")

            # ---- 6. real adapter failure ---------------------------------------------------
            bad = next((p for p in PUBLIC_USER_PLATFORMS if p in stored), None)
            if bad:
                print(f"\n== 6. real adapter failure ({bad} with a non-existent user)")
                before = await store.load(bad)
                bad_cfg = settings.model_copy(update={f"{bad}_username": "dpa-no-such-user-xyz-98765"})
                res, secs = await timed(new_service(store, bad_cfg).refresh(bad, force=True))
                entry = (await new_store().load_manifest()).platforms.get(bad)
                check(f"{bad}: failure reported, stored snapshot untouched",
                      not isinstance(res, Exception) and res.status is RefreshStatus.FAILED
                      and res.snapshot is not None and res.snapshot.updated_at == before.updated_at,
                      f"{secs:.1f}s error={getattr(res, 'error', res)}")
                check(f"{bad}: manifest records the failure and keeps last_successful_at",
                      entry is not None and entry.status == "failed"
                      and entry.last_successful_at == before.updated_at, f"last_error={getattr(entry, 'last_error', None)}")
            else:
                print("\n== 6. skipped: none of leetcode/codechef/codeforces is configured")

        # ---- 7. no secrets in the public Gist --------------------------------------------
        print("\n== 7. secrets scan of the public Gist")
        secrets = _secret_values(settings)
        texts = []
        for f in (await client.get(gist_id)).files.values():
            texts.append(await client.fetch_raw(f.raw_url) if f.truncated or f.content is None else f.content)
        leaked = [i for i, sec in enumerate(secrets) if any(sec in t for t in texts)]
        check(f"none of {len(secrets)} configured secret values appears in the Gist", not leaked)
        return 0 if not _FAILURES else 1
    except (GitHubGistError, StorageError) as exc:
        check("workflow completed", False, f"{type(exc).__name__}: {exc}")
        return 1
    finally:
        if not real_gist and gist_id:
            if keep:
                print(f"\nKept throwaway Gist (delete it when done): https://gist.github.com/{gist_id}")
            else:
                try:
                    await client.delete(gist_id)
                    print("\nThrowaway Gist deleted.")
                except GitHubGistError as exc:
                    print(f"\n[WARN] could not delete throwaway Gist {gist_id}: {exc}")
        await client.close()


async def main() -> int:
    parser = argparse.ArgumentParser(description="Live end-to-end test of the refresh workflow.")
    parser.add_argument("--real-gist", action="store_true", help="write into your configured Gist (no failure injection)")
    parser.add_argument("--keep", action="store_true", help="keep the throwaway Gist")
    parser.add_argument("--only", default="", help="comma-separated platforms, e.g. leetcode,cses")
    parser.add_argument("--timeout", type=float, default=120.0, help="per-platform scrape timeout in seconds")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="   log: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    settings = get_settings()
    if not (settings.github_token and settings.github_token.get_secret_value().strip()):
        print("[FAIL] Set GITHUB_TOKEN in the root .env (gist scope).")
        return 1
    code = await run(settings, real_gist=args.real_gist, keep=args.keep,
                     only=[p for p in args.only.split(",") if p], timeout=args.timeout)
    print("\n" + ("All checks passed." if code == 0 and not _FAILURES else f"FAILED: {_FAILURES}"))
    return code


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))