"""Adapter registry: which platforms can be refreshed, and how to run each adapter.

Every package under app/scrapers is discovered automatically. A package is registered
when its folder name is used as the platform key, it exports a `<Name>Scraper` class,
and `exceptions.py` defines a `<Name>Error` base exception. `hackerrank` has neither,
so it is skipped until implemented.
"""

import importlib
import inspect
import pkgutil
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import app.scrapers as scrapers_package
from app.config import Settings
from app.models.common import PlatformData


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


def _scraper_class(module: object) -> type | None:
    return next(
        (obj for name, obj in vars(module).items()
         if inspect.isclass(obj) and name.endswith("Scraper")),
        None,
    )


def _error_base(package: str) -> tuple[type[Exception], ...]:
    exceptions = importlib.import_module(f"app.scrapers.{package}.exceptions")
    return tuple(
        obj for obj in vars(exceptions).values()
        if inspect.isclass(obj) and obj.__base__ is Exception
    )


def build_registry() -> dict[str, AdapterSpec]:
    registry: dict[str, AdapterSpec] = {}
    for info in sorted(pkgutil.iter_modules(scrapers_package.__path__), key=lambda i: i.name):
        if not info.ispkg:
            continue
        module = importlib.import_module(f"app.scrapers.{info.name}")
        scraper = _scraper_class(module)
        if scraper is None:
            continue
        error_types = _error_base(info.name)
        if not error_types:
            raise ImportError(
                f"app.scrapers.{info.name}.exceptions must define a base Exception subclass"
            )
        registry[info.name] = AdapterSpec(
            info.name, lambda settings, cls=scraper: cls(settings=settings), error_types
        )
    return registry
