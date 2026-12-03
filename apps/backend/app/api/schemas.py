"""Response models for the public API."""

from pydantic import BaseModel

from app.services import RefreshStatus
from app.storage import StoredSnapshot


class ProfileResponse(BaseModel):
    gist_id: str
    gist_url: str
    configured_platforms: list[str]


class RefreshResponse(BaseModel):
    platform: str
    status: RefreshStatus
    updated: bool  # True only when the stored snapshot was replaced
    reason: str
    snapshot: StoredSnapshot | None = None
    file_url: str | None = None  # public link to <platform>.json in the Gist
