from fastapi import APIRouter

from app.api.routes import profile, refresh

api_router = APIRouter(prefix="/api")
api_router.include_router(profile.router)
api_router.include_router(refresh.router)
