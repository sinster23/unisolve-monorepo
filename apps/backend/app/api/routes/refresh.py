from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_refresh_service, get_store
from app.api.schemas import RefreshResponse
from app.config import Settings, get_settings
from app.services import RefreshService, RefreshStatus
from app.services.exceptions import UnsupportedPlatformError
from app.storage import GistStore, StorageError
from app.tools.github_gist import GitHubGistError

router = APIRouter(tags=["refresh"])


@router.post("/refresh/{platform}", response_model=RefreshResponse)
async def refresh_platform(
    platform: str,
    service: Annotated[RefreshService, Depends(get_refresh_service)],
    store: Annotated[GistStore, Depends(get_store)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RefreshResponse:
    """Refresh one platform if stale, or return its stored snapshot and Gist link."""
    if platform not in service.supported_platforms:
        raise HTTPException(status_code=404, detail=f"Unsupported platform: {platform}")
    if not settings.is_platform_configured(platform):
        raise HTTPException(
            status_code=409, detail=f"Platform '{platform}' is not configured in the environment."
        )

    try:
        result = await service.refresh(platform)
        gist_url = await store.gist_url()
    except UnsupportedPlatformError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (StorageError, GitHubGistError) as exc:
        raise HTTPException(status_code=502, detail="Snapshot storage failed.") from exc

    if result.status is RefreshStatus.FAILED:
        raise HTTPException(
            status_code=502, detail=f"{platform} refresh failed: {result.error or 'unknown error'}"
        )

    file_url = None if gist_url is None else f"{gist_url}#file-{platform}-json"
    return RefreshResponse(
        platform=platform,
        status=result.status,
        updated=result.status is RefreshStatus.REFRESHED,
        reason=result.reason,
        snapshot=result.snapshot,
        file_url=file_url,
    )
