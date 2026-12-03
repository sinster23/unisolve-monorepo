"""Re-export the storage fixtures (FakeGitHub, clock, store factory) so the services
tests can use them; conftest.py files only apply to their own directory subtree."""

from tests.storage.conftest import fake, make_store, now  # noqa: F401
