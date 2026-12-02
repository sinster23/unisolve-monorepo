"""Adapter registry: which platforms can be refreshed, and how to run each adapter.

Adding a platform (e.g. HackerRank later) means adding one AdapterSpec here.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from app.config import Settings
from app.models.common import PlatformData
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


class Scraper(Protocol):
    """What every adapter provides: an async context manager with fetch_all()."""

    async def __aenter__(self) -> "Scraper": ...

    async def __aexit__(self, *exc_info: object) -> None: ...

    async def fetch_all(self, username: str | None = None) -> PlatformData: ...


@dataclass(frozen=True)
class AdapterSpec:
    key: str  # registry / Gist file key, e.g. "gfg" (GFG's PlatformData.platform is "geeksforgeeks")
    factory: Callable[[Settings], Scraper]
    # The adapter's own failures. These are recorded and reported as a failed refresh;
    # any other exception is a bug and propagates.
    error_types: tuple[type[Exception], ...]


def build_registry() -> dict[str, AdapterSpec]:
    specs = (
        AdapterSpec("leetcode", lambda s: LeetCodeScraper(settings=s), (LeetCodeError,)),
        AdapterSpec("codechef", lambda s: CodeChefScraper(settings=s), (CodeChefError,)),
        AdapterSpec("codeforces", lambda s: CodeforcesScraper(settings=s), (CodeforcesError,)),
        AdapterSpec("cses", lambda s: CSESScraper(settings=s), (CSESError,)),
        AdapterSpec("gfg", lambda s: GFGScraper(settings=s), (GFGError,)),
    )
    return {spec.key: spec for spec in specs}