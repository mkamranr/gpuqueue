"""FastAPI application factory."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Protocol

from fastapi import FastAPI

from gpuqueue import __version__
from gpuqueue.api.dashboard import install_dashboard
from gpuqueue.api.dependencies import Components
from gpuqueue.api.errors import install_error_handlers
from gpuqueue.api.routes import gpus, health, jobs, queue, system
from gpuqueue.api.schemas.common import ErrorResponse
from gpuqueue.constants import API_PREFIX


class Service(Protocol):
    def start(self) -> None: ...

    def stop(self) -> None: ...


def create_app(
    components: Components,
    *,
    api_key: str | None,
    services: Sequence[Service] = (),
) -> FastAPI:
    """Build the API. The database must already be migrated, and the caller keeps owning it.

    ``services`` run for as long as the application does. They are started in order and stopped in
    reverse. ``api_key=None`` disables authentication.
    """

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        started: list[Service] = []
        try:
            for service in services:
                service.start()
                started.append(service)
            yield
        finally:
            for service in reversed(started):
                await asyncio.to_thread(service.stop)

    app = FastAPI(
        title="GPUQueue",
        version=__version__,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=None,
        lifespan=lifespan,
        responses={422: {"model": ErrorResponse, "description": "Validation error"}},
    )
    app.state.components = components
    app.state.api_key = api_key
    install_error_handlers(app)
    for router in (
        health.router,
        jobs.router,
        jobs.progress_router,
        queue.router,
        gpus.router,
        system.router,
    ):
        app.include_router(router, prefix=API_PREFIX)
    if components.settings.server.dashboard_enabled:
        install_dashboard(app)
    return app
