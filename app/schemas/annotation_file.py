"""Response schema for annotation files."""

from uuid import UUID

from app.parsers.clinvar import ClinVarFormat
from app.schemas.project_file import ProjectFileRead


class AnnotationFileRead(ProjectFileRead):
    """An annotation file as returned by the API."""

    annotation_file_id: UUID
    column_format: ClinVarFormat
    entry_count: int
