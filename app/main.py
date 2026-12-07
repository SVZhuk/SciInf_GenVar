"""Application factory and startup wiring."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.errors import register_error_handlers
from app.api.uploads import reject_oversized_requests
from app.api.v1.router import router as v1_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, log_payloads, log_requests
from app.db.session import database_lifespan
from app.storage.files import build_file_storage


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """Run startup and shutdown of the application."""
    settings: Settings = app.state.settings
    configure_logging(settings)
    app.state.file_storage = build_file_storage(settings)
    async with database_lifespan(app, settings):
        yield


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the FastAPI application."""
    app = FastAPI(title="Genomic Variant Analysis API", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings or get_settings()
    if app.state.settings.log_payloads:
        app.middleware("http")(log_payloads)  # innermost: runs after the size check, has the id
    app.middleware("http")(reject_oversized_requests)
    app.middleware("http")(log_requests)  # added last, runs first: logs every response
    register_error_handlers(app)
    app.include_router(v1_router)

    @app.get("/health", tags=["ops"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app
