"""Steps shared by every service that works with files inside a project."""

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from itertools import batched
from typing import BinaryIO
from uuid import UUID

from app.core.exceptions import (
    ChecksumMismatchError,
    InvalidFileFormatError,
    InvalidFilenameError,
    NotFoundError,
    ProjectNotFoundError,
)
from app.models import ProjectModel
from app.models.project_file import ProjectFileMixin
from app.parsers.text import file_extension
from app.repositories.project import ProjectRepository
from app.repositories.project_file import ProjectFileRepository

logger = logging.getLogger(__name__)

HASH_CHUNK_BYTES = 1024 * 1024  # memory held at a time while hashing an upload


async def require_project(projects: ProjectRepository, project_id: UUID) -> ProjectModel:
    """Return the project or raise if it does not exist."""
    project = await projects.get(project_id)
    if project is None:
        logger.warning("Project not found project_id=%s", project_id)
        raise ProjectNotFoundError(project_id)
    return project


async def require_file[M: ProjectFileMixin](
    projects: ProjectRepository,
    files: ProjectFileRepository[M],
    project_id: UUID,
    file_id: UUID,
    not_found: type[NotFoundError],
) -> M:
    """Return the file of a project or raise if it does not exist."""
    await require_project(projects, project_id)
    item = await files.get(project_id, file_id)
    if item is None:
        logger.warning("%s not found file_id=%s project_id=%s", not_found.kind, file_id, project_id)
        raise not_found(file_id)
    return item


def require_extension(project_id: UUID, filename: str, extensions: tuple[str, ...]) -> str:
    """Return the matched extension, or raise if the filename is not allowed."""
    try:
        return file_extension(filename, extensions)
    except InvalidFilenameError:
        logger.warning("Upload rejected: bad filename project_id=%s", project_id)
        raise


async def verify_checksum(project_id: UUID, file: BinaryIO, expected: str | None) -> str:
    """Return the SHA-256 hex digest of the file, or raise if it differs from the expected one.

    The file is hashed as received (still compressed for .gz) and left at its start.
    """
    digest = await asyncio.to_thread(_sha256, file)
    if expected is not None and digest != expected:
        logger.warning("Upload rejected: checksum mismatch project_id=%s", project_id)
        raise ChecksumMismatchError
    return digest


def _sha256(file: BinaryIO) -> str:
    file.seek(0)
    sha256 = hashlib.sha256()
    while chunk := file.read(HASH_CHUNK_BYTES):
        sha256.update(chunk)
    file.seek(0)
    return sha256.hexdigest()


@contextmanager
def logged_rejection(project_id: UUID) -> Iterator[None]:
    """Log an invalid file with its line and rule (never its content), then re-raise."""
    try:
        yield
    except InvalidFileFormatError as exc:
        logger.warning(
            "Upload rejected: project_id=%s line=%s reason=%s", project_id, exc.line_no, exc.reason
        )
        raise


async def in_thread_batches[T](items: Iterator[T], size: int) -> AsyncIterator[tuple[T, ...]]:
    """Pull batches in a worker thread, so file reads and parsing never block the event loop."""
    batches = batched(items, size, strict=False)
    while batch := await asyncio.to_thread(next, batches, None):
        yield batch
