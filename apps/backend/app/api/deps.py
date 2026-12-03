"""Process-wide storage and refresh singletons used by the API routes."""

from functools import lru_cache

from app.config import get_settings
from app.services import RefreshService
from app.storage import GistStore


@lru_cache
def get_store() -> GistStore:
    return GistStore(settings=get_settings())


@lru_cache
def get_refresh_service() -> RefreshService:
    return RefreshService(get_store(), get_settings())
