"""One-time creation of the public Gist that stores platform snapshots.

    python -m app.storage.bootstrap          # run from apps/backend

Prints the new Gist ID; add it to the root .env as GITHUB_GIST_ID. Refuses to run
when GITHUB_GIST_ID is already set, so a second public Gist is never created by
accident (override with --force). Only manifest.json is created: platform files
appear when each platform's first snapshot is accepted.
"""

import argparse
import asyncio
import sys

import httpx

from app.config import Settings, get_settings
from app.storage.gist_store import MANIFEST_FILE
from app.storage.models import Manifest
from app.tools.github_gist import Gist, GitHubGistClient, GitHubGistError

DESCRIPTION = "Developer Profile Aggregator - platform snapshots"


class GistAlreadyConfiguredError(Exception):
    """GITHUB_GIST_ID is already set; refusing to create another Gist."""


async def bootstrap(
    settings: Settings | None = None,
    *,
    force: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Gist:
    settings = settings or get_settings()
    if settings.github_gist_id and settings.github_gist_id.strip() and not force:
        raise GistAlreadyConfiguredError(
            f"GITHUB_GIST_ID is already set ({settings.github_gist_id.strip()}). "
            "Not creating another public Gist. Re-run with --force to create one anyway."
        )
    async with GitHubGistClient(settings, transport=transport) as client:
        return await client.create(
            {MANIFEST_FILE: Manifest().model_dump_json(indent=2)},
            description=DESCRIPTION,
            public=True,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create the public snapshot Gist (one time).")
    parser.add_argument("--force", action="store_true", help="create a Gist even if GITHUB_GIST_ID is set")
    args = parser.parse_args(argv)
    try:
        gist = asyncio.run(bootstrap(force=args.force))
    except GistAlreadyConfiguredError as exc:
        print(f"[WARN] {exc}")
        return 1
    except GitHubGistError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"Created public Gist: {gist.html_url}")
    print("Add this line to the root .env, then restart the backend:")
    print(f"GITHUB_GIST_ID={gist.id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())