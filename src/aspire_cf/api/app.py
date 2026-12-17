"""Application factory for the factory API."""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI

from aspire_cf import buildinfo
from aspire_cf.api import health
from aspire_cf.api.auth import require_token
from aspire_cf.settings import Settings

log = logging.getLogger(__name__)

v1 = APIRouter(prefix="/api/v1", dependencies=[Depends(require_token)])


@v1.get("/version")
def version() -> dict[str, str]:
    info = buildinfo.current()
    return {"version": info.version, "commit": info.commit}


def create_app(settings: Settings) -> FastAPI:
    """Build the API. ``settings`` must already be valid, so a token is always set."""
    started = False

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        nonlocal started
        started = True
        log.info("ready")
        yield
        started = False
        log.info("stopped")

    app = FastAPI(
        title="ASPIRE Code Factory",
        version=buildinfo.current().version,
        lifespan=lifespan,
        # No unauthenticated schema or docs pages; an authenticated schema can come later.
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.readiness = health.Readiness()
    app.state.readiness.register("startup", lambda: started)

    app.include_router(health.router)
    app.include_router(v1)
    return app
