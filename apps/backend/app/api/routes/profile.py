from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_refresh_service, get_store
from app.api.schemas import ProfileResponse
from app.config import Settings, get_settings
from app.services import RefreshService
from app.storage import GistStore, StorageError
from app.tools.github_gist import GitHubGistError

router = APIRouter(tags=["profile"])


@router.get("/profile", response_model=ProfileResponse)
async def get_profile(
    store: Annotated[GistStore, Depends(get_store)],
    service: Annotated[RefreshService, Depends(get_refresh_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProfileResponse:
    """Public Gist that holds the platform snapshots, plus the platforms set up in env."""
    try:
        gist_url = await store.gist_url()
    except (StorageError, GitHubGistError) as exc:
        raise HTTPException(status_code=502, detail="Could not locate the snapshot Gist.") from exc
    if gist_url is None or store.gist_id is None:
        raise HTTPException(status_code=404, detail="No public snapshot Gist exists yet.")
    return ProfileResponse(
        gist_id=store.gist_id,
        gist_url=gist_url,
        configured_platforms=[
            platform
            for platform in service.supported_platforms
            if settings.is_platform_configured(platform)
        ],
    )
