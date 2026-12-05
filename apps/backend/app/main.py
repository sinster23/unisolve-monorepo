from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import api_router
from app.config import get_settings

app = FastAPI(
    title="Developer Profile Aggregator",
    description="Self-hosted developer profile and coding statistics API.",
    version="0.1.0",
)

# In local development, Next.js runs on port 3000 and FastAPI on port 8000.
# In production, the frontend is served by this same FastAPI application.
# Only origins listed in CORS_ORIGINS may call the API from a browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in get_settings().cors_origins.split(",")
        if origin.strip()
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.get("/api/health", tags=["health"])
@app.get("/health", tags=["health"], include_in_schema=False)
async def health_check() -> dict[str, str]:
    # /api/health is the canonical path; /health is the common default many
    # uptime probes and platform healthchecks hit first.
    return {"status": "ok"}


app.include_router(api_router)


# apps/backend/app/main.py -> repository root/apps/frontend/out
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
FRONTEND_DIST = REPOSITORY_ROOT / "apps" / "frontend" / "out"

# Register API routes before the frontend mount so /api/* is never swallowed
# by the static frontend handler.
if FRONTEND_DIST.is_dir():
    app.mount(
        "/",
        StaticFiles(directory=str(FRONTEND_DIST), html=True),
        name="frontend",
    )
else:
    @app.get("/", include_in_schema=False)
    async def development_root() -> dict[str, str]:
        return {
            "message": "Backend is running. Start the Next.js frontend on port 3000."
        }
