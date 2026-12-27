"""Translation of exceptions into the API's error format."""

from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from gpuqueue.api.schemas.common import ErrorBody, ErrorResponse
from gpuqueue.exceptions import (
    AuthenticationError,
    ConflictError,
    GPUQueueError,
    InvalidJobError,
    InvalidTransitionError,
    NotFoundError,
)
from gpuqueue.logging import get_logger

_log = get_logger("api")

_STATUS_BY_ERROR: tuple[tuple[type[GPUQueueError], HTTPStatus], ...] = (
    (AuthenticationError, HTTPStatus.UNAUTHORIZED),
    (NotFoundError, HTTPStatus.NOT_FOUND),
    (ConflictError, HTTPStatus.CONFLICT),
    (InvalidTransitionError, HTTPStatus.CONFLICT),
    (InvalidJobError, HTTPStatus.BAD_REQUEST),
)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(GPUQueueError)
    async def _expected(_request: Request, exc: GPUQueueError) -> JSONResponse:
        for error_type, status in _STATUS_BY_ERROR:
            if isinstance(exc, error_type):
                response = _respond(status, exc.code, exc.message, exc.details)
                if status is HTTPStatus.UNAUTHORIZED:
                    response.headers["WWW-Authenticate"] = "Bearer"
                return response
        # Anything else is a server-side fault whose message may describe internals.
        _log.error("request.failed", error_code=exc.code, error=exc.message)
        return _internal_error()

    @app.exception_handler(RequestValidationError)
    async def _invalid(_request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        if any(error["type"] == "json_invalid" for error in errors):
            return _respond(
                HTTPStatus.BAD_REQUEST, "MALFORMED_REQUEST", "The body is not valid JSON."
            )
        # Never echo the input: it can contain credentials.
        problems = [
            {
                "field": ".".join(str(part) for part in error["loc"]),
                "message": error["msg"].removeprefix("Value error, "),
            }
            for error in errors
        ]
        return _respond(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "VALIDATION_ERROR",
            "The request is invalid.",
            {"problems": problems},
        )

    @app.exception_handler(HTTPException)
    async def _http(_request: Request, exc: HTTPException) -> JSONResponse:
        status = HTTPStatus(exc.status_code)
        response = _respond(status, status.name, str(exc.detail))
        response.headers.update(exc.headers or {})
        return response

    @app.exception_handler(Exception)
    async def _unexpected(_request: Request, _exc: Exception) -> JSONResponse:
        # Starlette re-raises after responding, so the server logs the traceback.
        return _internal_error()


def _internal_error() -> JSONResponse:
    return _respond(
        HTTPStatus.INTERNAL_SERVER_ERROR,
        "INTERNAL_ERROR",
        "An internal error occurred; see the daemon log.",
    )


def _respond(
    status: HTTPStatus, code: str, message: str, details: dict[str, Any] | None = None
) -> JSONResponse:
    body = ErrorResponse(error=ErrorBody(code=code, message=message, details=details or {}))
    return JSONResponse(body.model_dump(mode="json"), status_code=status)
