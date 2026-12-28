import logging
from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import get_refresh_service, get_store
from app.api.schemas import ProfileResponse
from app.config import Settings, get_settings
from app.owner import load_owner_profile
from app.platform_icons import PLATFORM_ICONS
from app.services import RefreshService
from app.storage import GistStore, StorageError
from app.tools.github_gist import GitHubGistError

logger = logging.getLogger(__name__)
router = APIRouter(tags=["profile"])


@router.get("/profile", response_model=ProfileResponse)
async def get_profile(
    store: Annotated[GistStore, Depends(get_store)],
    service: Annotated[RefreshService, Depends(get_refresh_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProfileResponse:
    """Platforms set up in env, plus the public snapshot Gist.

    If no Gist exists yet it is created here (manifest.json only; platform files appear when
    each platform's first snapshot is stored). A storage failure never hides the platform list:
    the Gist fields are null and the error is logged.
    """
    gist_url: str | None = None
    try:
        gist_url = await store.gist_url()
        if gist_url is None:
            await store.initialize()
            gist_url = await store.gist_url()
    except (StorageError, GitHubGistError):
        logger.warning("Could not locate or create the snapshot Gist.", exc_info=True)
        gist_url = None

    # profile.json (+ PROFILE_* overrides) is mirrored into the Gist, so the frontend can read
    # it from there. Only written when it changed; a failure never hides the response.
    owner = load_owner_profile(settings)
    if owner is not None and gist_url is not None:
        try:
            await store.sync_owner(owner)
        except (StorageError, GitHubGistError):
            logger.warning("Could not store profile.json in the Gist.", exc_info=True)

    return ProfileResponse(
        gist_id=store.gist_id if gist_url else None,
        gist_url=gist_url,
        configured_platforms={
            platform: (PLATFORM_ICONS.get(platform) or "").strip()
            for platform in service.supported_platforms
            if settings.is_platform_configured(platform)
        },
        owner=owner,
    )