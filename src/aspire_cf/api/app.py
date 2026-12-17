"""Application factory for the factory API."""

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI

from aspire_cf import buildinfo
from aspire_cf.api import health
from aspire_cf.api.auth import require_token
from aspire_cf.settings import Settings
from aspire_cf.store import Store

log = logging.getLogger(__name__)

v1 = APIRouter(prefix="/api/v1", dependencies=[Depends(require_token)])


@v1.get("/version")
def version() -> dict[str, str]:
    info = buildinfo.current()
    return {"version": info.version, "commit": info.commit}


def create_app(settings: Settings) -> FastAPI:
    """Build the API. ``settings`` must already be valid, so a token is always set.

    The store is opened at start-up; if it cannot be opened, the service does
    not start.
    """
    started = False

    @asynccontextmanager
    async def lifespan(instance: FastAPI) -> AsyncGenerator[None]:
        nonlocal started
        store = Store.open(settings.data_dir)
        instance.state.store = store
        log.info("store opened in %s", settings.data_dir)
        started = True
        log.info("ready")
        try:
            yield
        finally:
            started = False
            instance.state.store = None
            store.close()
            log.info("stopped")

    def database_ready() -> bool:
        store: Store | None = app.state.store
        return store is not None and store.ping()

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
    app.state.store = None
    app.state.readiness = health.Readiness()
    app.state.readiness.register("startup", lambda: started)
    app.state.readiness.register("database", database_ready)

    app.include_router(health.router)
    app.include_router(v1)
    return app
