"""Logging setup, request ids and the per-request access log."""

import logging
import logging.config
import re
import time
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from uuid import uuid4

from fastapi import Request, Response

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(request_id)s]: %(message)s"
REQUEST_ID_HEADER = "X-Request-ID"
# A client-sent id is logged verbatim, so only short ids of safe characters are accepted.
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")
NO_REQUEST = "-"

request_id: ContextVar[str] = ContextVar("request_id", default=NO_REQUEST)

logger = logging.getLogger("app.request")


class RequestIdFilter(logging.Filter):
    """Copy the id of the current request onto every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Add the request_id attribute; never drops a record."""
        record.request_id = request_id.get()
        return True


def configure_logging(level: str) -> None:
    """Configure console logging at the given level."""
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "filters": {"request_id": {"()": RequestIdFilter}},
            "formatters": {"default": {"format": LOG_FORMAT}},
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "default",
                    "filters": ["request_id"],
                }
            },
            "root": {"handlers": ["console"], "level": level},
            "loggers": {"uvicorn.access": {"level": "WARNING"}},
        }
    )


async def log_requests(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Tag the request with an id, then log method, path, status and duration.

    Never logs query strings or bodies. The id comes from the X-Request-ID header when it is
    safe to log, otherwise a new one is generated; it is returned in the same header.
    """
    sent = request.headers.get(REQUEST_ID_HEADER, "")
    # Not reset afterwards: the handler for unexpected errors runs in an outer middleware, after
    # this function, and must still log the id. Each request runs in its own asyncio task with
    # its own copy of the context, so the value cannot leak into another request.
    request_id.set(sent if REQUEST_ID_PATTERN.fullmatch(sent) else uuid4().hex)
    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - start) * 1000
    level = logging.INFO
    if response.status_code >= 500:
        level = logging.ERROR
    elif response.status_code >= 400:
        level = logging.WARNING
    logger.log(
        level,
        "%s %s -> %d (%.1f ms)",
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    response.headers[REQUEST_ID_HEADER] = request_id.get()
    return response
