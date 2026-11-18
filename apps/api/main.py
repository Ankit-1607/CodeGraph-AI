import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from apps.api import middleware
from apps.api.routes import findings, git, graph, health, reasoning, repositories, search, symbols
from packages.core.config import get_settings
from packages.core.exceptions import CodeGraphError, NotFoundError
from packages.core.logging import configure_logging

API_V1_PREFIX = "/api/v1"
EXPLORER = Path(__file__).with_name("explorer")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    configure_logging(settings.log_level)
    logger.info("codegraph.api.startup", extra={"settings": settings.safe_dict()})
    yield
    logger.info("codegraph.api.shutdown")


def _error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"code": code, "message": message}}


def create_app() -> FastAPI:
    app = FastAPI(title="CodeGraph AI", version="0.1.0", lifespan=lifespan)
    app.include_router(health.router)
    app.include_router(repositories.router, prefix=API_V1_PREFIX)
    app.include_router(symbols.router, prefix=API_V1_PREFIX)
    app.include_router(graph.router, prefix=API_V1_PREFIX)
    app.include_router(reasoning.router, prefix=API_V1_PREFIX)
    app.include_router(search.router, prefix=API_V1_PREFIX)
    app.include_router(findings.router, prefix=API_V1_PREFIX)
    app.include_router(git.router, prefix=API_V1_PREFIX)
    app.mount("/explorer-assets", StaticFiles(directory=EXPLORER), name="explorer-assets")

    @app.get("/", include_in_schema=False)
    async def explorer() -> FileResponse:
        return FileResponse(
            EXPLORER / "index.html",
            headers={"Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'"},
        )

    middleware.install(app, get_settings)

    @app.exception_handler(NotFoundError)
    async def _not_found(_: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content=_error_body(exc.code, str(exc)))

    @app.exception_handler(CodeGraphError)
    async def _domain_error(_: Request, exc: CodeGraphError) -> JSONResponse:
        logger.warning("codegraph.api.domain_error", extra={"code": exc.code})
        return JSONResponse(status_code=400, content=_error_body(exc.code, str(exc)))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("codegraph.api.unhandled_error")
        return JSONResponse(status_code=500, content=_error_body("INTERNAL_ERROR", "internal server error"))

    return app


app = create_app()
