"""ClinVar annotation file use cases: validate, count entries, store, list, delete."""

import asyncio
import logging
import os
import time
from typing import BinaryIO
from uuid import UUID, uuid4

from app.core.exceptions import AnnotationFileNotFoundError
from app.models import AnnotationFileModel
from app.parsers.clinvar import parse_clinvar
from app.parsers.text import iter_lines
from app.repositories.annotation_file import AnnotationFileRepository
from app.repositories.project import ProjectRepository
from app.services.project_files import (
    logged_rejection,
    require_extension,
    require_file,
    require_project,
    verify_checksum,
)
from app.storage.files import FileStorage, object_key

logger = logging.getLogger(__name__)

ANNOTATION_EXTENSIONS = (".txt.gz", ".tsv.gz", ".txt", ".tsv")


class AnnotationFileService:
    """Business rules for annotation files."""

    def __init__(
        self,
        projects: ProjectRepository,
        annotation_files: AnnotationFileRepository,
        storage: FileStorage,
        max_bytes: int,
    ) -> None:
        self._projects = projects
        self._annotation_files = annotation_files
        self._storage = storage
        self._max_bytes = max_bytes

    async def upload(
        self, project_id: UUID, filename: str, file: BinaryIO, expected_sha256: str | None = None
    ) -> AnnotationFileModel:
        """Same order and consistency rules as VcfFileService.upload; only counts are kept."""
        start = time.perf_counter()
        await require_project(self._projects, project_id)
        extension = require_extension(project_id, filename, ANNOTATION_EXTENSIONS)
        sha256 = await verify_checksum(project_id, file, expected_sha256)
        with logged_rejection(project_id):
            lines = iter_lines(file, extension.endswith(".gz"), self._max_bytes)
            summary = await asyncio.to_thread(parse_clinvar, lines)
        if summary.invalid_count:
            logger.warning(
                "Annotation file has %d invalid entries project_id=%s",
                summary.invalid_count,
                project_id,
            )
        annotation_file_id = uuid4()
        annotation_file = AnnotationFileModel(
            annotation_file_id=annotation_file_id,
            project_id=project_id,
            filename=filename,
            s3_key=object_key(project_id, "annotation", annotation_file_id, extension),
            sha256=sha256,
            column_format=summary.column_format,
            entry_count=summary.entry_count,
        )
        await self._annotation_files.add(annotation_file)
        size = file.seek(0, os.SEEK_END)  # before the put: boto3 closes the file when done
        await self._storage.put(annotation_file.s3_key, file, sha256)
        logger.info(
            "Annotation file uploaded annotation_file_id=%s project_id=%s format=%s entries=%d "
            "invalid=%d bytes=%d duration_ms=%.1f",
            annotation_file_id,
            project_id,
            summary.column_format,
            summary.entry_count,
            summary.invalid_count,
            size,
            (time.perf_counter() - start) * 1000,
        )
        return annotation_file

    async def list_annotation_files(
        self, project_id: UUID, limit: int, offset: int
    ) -> list[AnnotationFileModel]:
        """List a page of the annotation files of a project."""
        await require_project(self._projects, project_id)
        return await self._annotation_files.list_for_project(project_id, limit, offset)

    async def get_annotation_file(
        self, project_id: UUID, annotation_file_id: UUID
    ) -> AnnotationFileModel:
        """Return one annotation file of a project."""
        return await require_file(
            self._projects,
            self._annotation_files,
            project_id,
            annotation_file_id,
            AnnotationFileNotFoundError,
        )

    async def delete_annotation_file(self, project_id: UUID, annotation_file_id: UUID) -> None:
        """Delete an annotation file of a project."""
        annotation_file = await require_file(
            self._projects,
            self._annotation_files,
            project_id,
            annotation_file_id,
            AnnotationFileNotFoundError,
        )
        if not await self._annotation_files.delete(annotation_file):
            logger.warning(
                "Annotation file deleted concurrently annotation_file_id=%s", annotation_file_id
            )
            raise AnnotationFileNotFoundError(annotation_file_id)
        await self._storage.delete(annotation_file.s3_key)
        logger.info(
            "Annotation file deleted annotation_file_id=%s project_id=%s",
            annotation_file_id,
            project_id,
        )
