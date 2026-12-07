"""Logging setup, request ids and the per-request access log."""

import logging
import logging.config
import re
import time
from collections.abc import AsyncIterable, Awaitable, Callable
from contextvars import ContextVar
from uuid import uuid4

from fastapi import Request, Response

from app.core.config import Settings

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(request_id)s]: %(message)s"
REQUEST_ID_HEADER = "X-Request-ID"
# A client-sent id is logged verbatim, so only short ids of safe characters are accepted.
REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}")
NO_REQUEST = "-"
MAX_PAYLOAD_LOG_CHARS = 2000

request_id: ContextVar[str] = ContextVar("request_id", default=NO_REQUEST)

logger = logging.getLogger("app.request")
payload_logger = logging.getLogger("app.payload")


class RequestIdFilter(logging.Filter):
    """Copy the id of the current request onto every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Add the request_id attribute; never drops a record."""
        record.request_id = request_id.get()
        return True


def configure_logging(settings: Settings) -> None:
    """Configure console logging; SQL and payload loggers only when their dev switch is on."""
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
            "root": {"handlers": ["console"], "level": settings.log_level},
            "loggers": {
                "uvicorn.access": {"level": "WARNING"},
                "sqlalchemy.engine": {"level": "INFO" if settings.log_sql else "WARNING"},
                payload_logger.name: {"level": "DEBUG" if settings.log_payloads else "WARNING"},
            },
        }
    )


async def log_payloads(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Log JSON request and response bodies, truncated; registered only in development.

    Other bodies (uploaded VCF and ClinVar files) are never read here, only their size is logged.
    """
    if _is_json(request.headers.get("content-type")):
        payload_logger.debug("Request body: %s", _truncate(await request.body()))
    elif request.headers.get("content-length"):
        payload_logger.debug(
            "Request body not logged: %s, %s bytes",
            request.headers.get("content-type"),
            request.headers["content-length"],
        )
    response = await call_next(request)
    body_iterator: AsyncIterable[bytes] | None = getattr(response, "body_iterator", None)
    if body_iterator is None or not _is_json(response.headers.get("content-type")):
        return response
    body = b"".join([chunk async for chunk in body_iterator])
    payload_logger.debug("Response body: %s", _truncate(body))
    return Response(
        content=body,
        status_code=response.status_code,
        headers=dict(response.headers),
        media_type=response.media_type,
        background=response.background,
    )


def _is_json(content_type: str | None) -> bool:
    return content_type is not None and content_type.startswith("application/json")


def _truncate(body: bytes) -> str:
    text = body.decode(errors="replace")
    if len(text) <= MAX_PAYLOAD_LOG_CHARS:
        return text
    return f"{text[:MAX_PAYLOAD_LOG_CHARS]}... ({len(text)} chars)"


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
