"""Response models for the public API."""

from pydantic import BaseModel

from app.models.owner import OwnerProfile
from app.services import RefreshStatus
from app.storage import StoredSnapshot


class ProfileResponse(BaseModel):
    gist_id: str | None = None  # None until the first refresh creates the Gist
    gist_url: str | None = None
    configured_platforms: dict[str, str]
    owner: OwnerProfile | None = None  # None when profile.json and PROFILE_* are all empty


class RefreshResponse(BaseModel):
    platform: str
    status: RefreshStatus
    updated: bool  # True only when the stored snapshot was replaced
    reason: str
    snapshot: StoredSnapshot | None = None
    file_url: str | None = None  # public link to <platform>.json in the Gist