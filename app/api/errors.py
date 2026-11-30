"""The one place where errors become HTTP status codes."""

import logging
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from app.core.exceptions import (
    ConflictError,
    DomainError,
    InvalidInputError,
    NotFoundError,
    PayloadTooLargeError,
)
from app.core.logging import REQUEST_ID_HEADER, request_id

logger = logging.getLogger(__name__)

type Handler = Callable[[Request, Exception], Awaitable[JSONResponse]]

STATUS_BY_ERROR: dict[type[DomainError], int] = {
    NotFoundError: status.HTTP_404_NOT_FOUND,
    ConflictError: status.HTTP_409_CONFLICT,
    InvalidInputError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    PayloadTooLargeError: status.HTTP_413_CONTENT_TOO_LARGE,
}


def register_error_handlers(app: FastAPI) -> None:
    """Register the handlers that map domain errors to HTTP responses."""
    for error, status_code in STATUS_BY_ERROR.items():
        app.add_exception_handler(error, _respond_with(status_code))
    app.add_exception_handler(Exception, _unexpected_error)


def error_response(exc: DomainError) -> JSONResponse:
    """Build the mapped response for code that runs outside the handlers (middleware)."""
    status_code = next(code for error, code in STATUS_BY_ERROR.items() if isinstance(exc, error))
    return JSONResponse({"detail": str(exc)}, status_code=status_code)


def _respond_with(status_code: int) -> Handler:
    async def handle(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=status_code)

    return handle


async def _unexpected_error(request: Request, _: Exception) -> JSONResponse:
    """Any unmapped error: log the traceback, return a body that reveals nothing internal."""
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        {"detail": "Internal server error"},
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        headers={REQUEST_ID_HEADER: request_id.get()},
    )
