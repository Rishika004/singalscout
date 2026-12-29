from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from apps.api import __version__
from apps.api.routers import (
    accounts,
    analytics,
    contacts,
    health,
    integrations,
    library,
    outreach,
    sending,
)
from core.config import get_settings

log = logging.getLogger("signalscout.api")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from apps.api.services.storage import ensure_bucket

    try:
        if ensure_bucket():
            log.info("created snapshot bucket %s", get_settings().s3_bucket)
    except Exception as exc:  # /readyz reports it; don't crash the API
        log.warning("object storage not ready at startup: %s", exc)
    try:
        from apps.api.db import session_scope
        from core.pipeline import ensure_default_org

        with session_scope() as session:
            org = ensure_default_org(session)
            log.info("workspace: %s (%s)", org.name, org.id)
    except Exception as exc:
        log.warning("could not seed default workspace: %s", exc)
    yield


def create_app(*, with_lifespan: bool = True) -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)
    app = FastAPI(
        title="SignalScout API",
        version=__version__,
        description="Technographic-signal driven AI SDR worker.",
        lifespan=lifespan if with_lifespan else None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.web_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(health.router)
    app.include_router(library.router)
    app.include_router(accounts.router)
    app.include_router(integrations.router)
    app.include_router(analytics.router)
    app.include_router(contacts.router)
    app.include_router(outreach.router)
    app.include_router(sending.router)
    return app


app = create_app()
