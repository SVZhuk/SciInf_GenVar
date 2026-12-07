"""Upload size limits: an early check on the request header and an exact one on the file."""

import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import BinaryIO

from fastapi import Request, Response, UploadFile

from app.api.errors import error_response
from app.core.config import Settings
from app.core.exceptions import PayloadTooLargeError

MULTIPART_OVERHEAD_BYTES = 64 * 1024  # boundaries and part headers around the file


@dataclass(frozen=True, slots=True)
class Upload:
    """An uploaded file, spooled by Starlette (in memory up to 1 MB, on disk above)."""

    filename: str
    file: BinaryIO
    expected_sha256: str | None


async def reject_oversized_requests(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Refuse a body announced as too large before Starlette spools it to disk."""
    settings: Settings = request.app.state.settings
    content_length = request.headers.get("content-length", "")
    limit = settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES
    if content_length.isdigit() and int(content_length) > limit:
        # Exception handlers do not run for middleware, so build the mapped response here.
        return error_response(PayloadTooLargeError(settings.max_upload_bytes))
    return await call_next(request)


def check_upload(file: UploadFile, max_bytes: int, expected_sha256: str | None) -> Upload:
    """Exact check on the spooled file; also covers bodies sent without Content-Length."""
    size = file.file.seek(0, os.SEEK_END)  # moves the file position only, reads nothing
    file.file.seek(0)
    if size > max_bytes:
        raise PayloadTooLargeError(max_bytes)
    expected = expected_sha256.lower() if expected_sha256 is not None else None
    return Upload(file.filename or "", file.file, expected)
