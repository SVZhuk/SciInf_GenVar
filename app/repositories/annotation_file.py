"""Data access for annotation files (Repository pattern)."""

from typing import Protocol

from app.models import AnnotationFileModel
from app.repositories.project_file import (
    InMemoryProjectFileRepository,
    ProjectFileRepository,
    SqlAlchemyProjectFileRepository,
)


class AnnotationFileRepository(ProjectFileRepository[AnnotationFileModel], Protocol):
    """Persistence of annotation files."""

    async def add(self, annotation_file: AnnotationFileModel) -> AnnotationFileModel:
        """Store an annotation file."""
        ...


class SqlAlchemyAnnotationFileRepository(SqlAlchemyProjectFileRepository[AnnotationFileModel]):
    """Annotation file repository backed by the database."""

    model = AnnotationFileModel

    async def add(self, annotation_file: AnnotationFileModel) -> AnnotationFileModel:
        """Store an annotation file."""
        await self._insert(annotation_file)
        return annotation_file


class InMemoryAnnotationFileRepository(InMemoryProjectFileRepository[AnnotationFileModel]):
    """Annotation file repository held in memory."""

    async def add(self, annotation_file: AnnotationFileModel) -> AnnotationFileModel:
        """Store an annotation file."""
        self._insert(annotation_file)
        return annotation_file
