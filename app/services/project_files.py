"""Steps shared by every service that works with files inside a project."""

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from itertools import batched
from uuid import UUID

from app.core.exceptions import (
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
