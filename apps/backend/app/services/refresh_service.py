"""Per-platform refresh: freshness check -> scrape -> snapshot protection -> persist.

Internal service interface only. It does not define any HTTP response shape.

Outcomes (RefreshStatus):
  fresh      stored snapshot is younger than DATA_REFRESH_INTERVAL_HOURS; nothing scraped
  refreshed  scraped and stored (complete always; partial only when ALLOW_PARTIAL_SNAPSHOTS
             is set and no complete snapshot would be regressed)
  rejected   not stored: incomplete by default (Gist untouched), or would regress a
             complete snapshot to partial
  failed     the adapter failed (or timed out); stored snapshot untouched, failure recorded
Infrastructure problems (Gist/storage errors) and unexpected exceptions propagate.

Freshness uses the stored snapshot's `updated_at` only; completeness does not matter, and
failed/rejected attempts do not make a platform fresh.
"""

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum

from pydantic import SecretStr

from app.config import Settings, get_settings
from app.models.common import PlatformData
from app.services.exceptions import UnsupportedPlatformError
from app.services.locks import InProcessSingleFlight, RefreshLock
from app.services.registry import AdapterSpec, build_registry
from app.storage import GistStore, SnapshotCorruptedError, StorageError, StoredSnapshot
from app.tools.github_gist import GitHubGistError

logger = logging.getLogger(__name__)

_REDACTED = "[redacted]"


class RefreshStatus(StrEnum):
    FRESH = "fresh"
    REFRESHED = "refreshed"
    REJECTED = "rejected"
    FAILED = "failed"


@dataclass(frozen=True)
class RefreshResult:
    platform: str
    status: RefreshStatus
    snapshot: StoredSnapshot | None  # what is stored now (None if nothing has ever been stored)
    reason: str
    error: str | None = None  # short, safe summary (no exception message) when status is FAILED


def is_fresh(updated_at: datetime, now: datetime, interval: timedelta) -> bool:
    return now - updated_at < interval


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _summarize(exc: BaseException) -> str:
    """Safe one-liner for the public manifest. Full details go to the server log only."""
    if isinstance(exc, TimeoutError):
        return "TimeoutError"
    status = getattr(exc, "status_code", None)
    return f"{type(exc).__name__} (HTTP {status})" if status else type(exc).__name__


def _secret_values(settings: Settings) -> list[str]:
    values: set[str] = set()
    for name in type(settings).model_fields:
        value = getattr(settings, name)
        if isinstance(value, SecretStr):
            secret = value.get_secret_value().strip()
            if len(secret) >= 4:
                values.add(secret)
            for part in secret.split(";"):  # cookie strings: also redact each value
                _, _, cookie_value = part.strip().partition("=")
                if len(cookie_value) >= 8:
                    values.add(cookie_value)
    return sorted(values, key=len, reverse=True)


def _redact_warnings(data: PlatformData, settings: Settings) -> None:
    """Adapter warnings embed exception text and end up in a PUBLIC Gist: scrub secrets."""
    secrets = _secret_values(settings)
    if not secrets:
        return
    cleaned = []
    for warning in data.metadata.warnings:
        for secret in secrets:
            warning = warning.replace(secret, _REDACTED)
        cleaned.append(warning)
    data.metadata.warnings = cleaned


class RefreshService:
    """Create ONE instance per process and share it: the store's write lock and the
    single-flight lock are per instance."""

    def __init__(
        self,
        store: GistStore,
        settings: Settings | None = None,
        *,
        registry: Mapping[str, AdapterSpec] | None = None,
        lock: RefreshLock | None = None,
        clock: Callable[[], datetime] = _utcnow,
        fetch_timeout: float | None = None,
    ) -> None:
        self._store = store
        self._settings = settings or get_settings()
        self._registry = dict(registry) if registry is not None else build_registry()
        self._lock = lock or InProcessSingleFlight()
        self._clock = clock
        self._fetch_timeout = fetch_timeout
        self._interval = timedelta(hours=self._settings.data_refresh_interval_hours)

    @property
    def supported_platforms(self) -> tuple[str, ...]:
        return tuple(self._registry)

    async def refresh(self, platform: str, *, force: bool = False) -> RefreshResult:
        """Refresh ONE platform if its snapshot is stale or missing (or `force`).

        `force` skips the freshness check only; snapshot protection still applies.
        Concurrent calls for the same platform in this process share one scrape.
        """
        spec = self._spec(platform)
        existing = await self._load_existing(platform)
        if not force and self._fresh(existing):
            return self._fresh_result(platform, existing)
        return await self._lock.run(platform, lambda: self._refresh_locked(spec, force))

    # ---- internals --------------------------------------------------------------
    def _spec(self, platform: str) -> AdapterSpec:
        spec = self._registry.get(platform)
        if spec is None:
            raise UnsupportedPlatformError(
                f"Unsupported platform {platform!r}. Supported: {', '.join(self._registry)}."
            )
        return spec

    async def _load_existing(self, platform: str) -> StoredSnapshot | None:
        try:
            return await self._store.load(platform)
        except SnapshotCorruptedError:
            logger.warning("Stored snapshot for %s is unreadable; treating it as missing.", platform)
            return None

    def _fresh(self, snapshot: StoredSnapshot | None) -> bool:
        return snapshot is not None and is_fresh(snapshot.updated_at, self._clock(), self._interval)

    @staticmethod
    def _fresh_result(platform: str, snapshot: StoredSnapshot | None) -> RefreshResult:
        return RefreshResult(platform, RefreshStatus.FRESH, snapshot, "stored snapshot is fresh; not scraped")

    async def _refresh_locked(self, spec: AdapterSpec, force: bool) -> RefreshResult:
        # Re-check: another caller may have refreshed between our first check and now.
        existing = await self._load_existing(spec.key)
        if not force and self._fresh(existing):
            return self._fresh_result(spec.key, existing)

        try:
            data = await self._fetch(spec)
        except (*spec.error_types, TimeoutError) as exc:
            logger.warning("Refresh of %s failed: %s", spec.key, exc, exc_info=True)
            summary = _summarize(exc)
            try:
                await self._store.record_failure(spec.key, summary)
            except (StorageError, GitHubGistError):
                logger.exception("Could not record the failed refresh of %s.", spec.key)
            return RefreshResult(spec.key, RefreshStatus.FAILED, existing, "adapter failed", summary)

        _redact_warnings(data, self._settings)
        saved = await self._store.save(spec.key, data)
        status = RefreshStatus.REFRESHED if saved.accepted else RefreshStatus.REJECTED
        return RefreshResult(spec.key, status, saved.snapshot, saved.reason)

    async def _fetch(self, spec: AdapterSpec) -> PlatformData:
        async def run() -> PlatformData:
            async with spec.factory(self._settings) as scraper:
                return await scraper.fetch_all()  # username comes from the backend's env settings

        if self._fetch_timeout is None:
            return await run()
        async with asyncio.timeout(self._fetch_timeout):
            return await run()