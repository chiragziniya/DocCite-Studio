"""Application factory: lifespan, middleware, error handling and routers."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from langchain_core.embeddings import Embeddings
from starlette.exceptions import HTTPException

from app.api import auth, chat, knowledge, pages, settings
from app.config import Settings, get_settings
from app.dependencies import require_owner
from app.errors import AppError
from app.logs import application_logging
from app.rag.generation import ChatModelFactory, create_gemini_chat_model
from app.security import SecurityMiddleware
from app.services.container import Services

logger = logging.getLogger(__name__)


def create_app(
    config: Settings | None = None,
    *,
    embeddings: Embeddings | None = None,
    chat_model_factory: ChatModelFactory = create_gemini_chat_model,
) -> FastAPI:
    config = config or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        services = Services(config, embeddings=embeddings, chat_model_factory=chat_model_factory)
        app.state.services = services
        with application_logging(config):
            services.indexer.recover()
            try:
                yield
            finally:
                services.close()

    # The interactive docs load scripts from a CDN, which the CSP forbids. The schema itself
    # is served to the signed-in owner below.
    app = FastAPI(
        title=config.app_name, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.add_middleware(SecurityMiddleware, settings=config)
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(HTTPException, _handle_http_error)
    app.add_exception_handler(Exception, _handle_unexpected_error)
    app.add_exception_handler(pages._Redirect, pages.redirect_handler)

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    for module in (auth, knowledge, chat, settings, pages):
        app.include_router(module.router)

    @app.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/openapi.json", include_in_schema=False, dependencies=[Depends(require_owner)])
    def openapi_schema() -> dict[str, Any]:
        return app.openapi()

    return app


def _error_response(request: Request, error: AppError) -> Response:
    path = request.url.path
    if path.startswith("/api/") or path == "/health" or request.headers.get("hx-request"):
        body = {"code": error.code, "message": error.message, **error.details}
        return JSONResponse({"error": body}, status_code=error.status)
    return pages.render_error_page(request, error)


async def _handle_app_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, AppError)  # noqa: S101
    return _error_response(request, exc)


async def _handle_validation_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    # Only field names and messages: Pydantic's "input" would echo passwords back.
    fields = {
        str(error["loc"][-1]): str(error["msg"]).removeprefix("Value error, ")
        for error in exc.errors()
    }
    message = next(iter(fields.values()), "The request is not valid.")
    if "body" not in fields:
        name, detail = next(iter(fields.items()), ("request", message))
        message = f"{name.replace('_', ' ').capitalize()}: {detail}"
    return _error_response(request, AppError(422, "validation_error", message, fields=fields))


async def _handle_http_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, HTTPException)  # noqa: S101
    codes = {404: "not_found", 405: "method_not_allowed", 413: "too_large"}
    message = "This page does not exist." if exc.status_code == 404 else str(exc.detail)
    return _error_response(
        request, AppError(exc.status_code, codes.get(exc.status_code, "http_error"), message)
    )


async def _handle_unexpected_error(request: Request, exc: Exception) -> Response:
    # Starlette re-raises after this handler, so the server log still gets the traceback.
    return _error_response(
        request,
        AppError(
            500,
            "internal_error",
            "Something went wrong. The log file in the data directory has details.",
        ),
    )


app = create_app()
