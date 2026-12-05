from datetime import datetime, timezone

import httpx
import pytest
from pydantic import SecretStr

from app.config import Settings
from app.storage import GistStore
from app.tools.github_gist import GitHubGistClient
from tests.storage.helpers import FakeGitHub


@pytest.fixture
def fake() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def now() -> list[datetime]:
    return [datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc)]


@pytest.fixture
def make_store(fake: FakeGitHub, now: list[datetime]):
    """Factory: make_store(gist_id=None, name=None, token='t', **GistStore kwargs)."""

    def _make(*, gist_id: str | None = None, name: str | None = None, token: str | None = "t", allow_partial_snapshots: bool | None = None, **kw):
        # _env_file=None: tests must not read the developer's root .env (e.g. a local
        # ALLOW_PARTIAL_SNAPSHOTS=true would flip the default-store policy tests).
        extra = {"github_gist_name": name} if name else {}
        if allow_partial_snapshots is not None:
            extra["allow_partial_snapshots"] = allow_partial_snapshots
        settings = Settings(
            _env_file=None,
            github_token=SecretStr(token) if token else None,
            github_gist_id=gist_id,
            **extra,
        )
        client = GitHubGistClient(settings, transport=httpx.MockTransport(fake))
        return GistStore(client, clock=lambda: now[0], **kw)

    return _make