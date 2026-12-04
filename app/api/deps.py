"""Dependency Injection wiring: the only place that picks concrete implementations."""

from typing import Annotated

from fastapi import Depends, Header, Request, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.uploads import Upload, check_upload
from app.core.config import Settings
from app.db.session import get_session
from app.db.unit_of_work import AfterCommit, get_after_commit
from app.repositories.analysis import SqlAlchemyAnalysisRepository
from app.repositories.annotation_file import SqlAlchemyAnnotationFileRepository
from app.repositories.project import SqlAlchemyProjectRepository
from app.repositories.vcf_file import SqlAlchemyVcfFileRepository
from app.services.analysis import AnalysisService
from app.services.annotation_file import AnnotationFileService
from app.services.project import ProjectService
from app.services.vcf_file import VcfFileService
from app.storage.files import FileStorage, TransactionalFileStorage

SHA256_HEX_PATTERN = r"^[0-9a-fA-F]{64}$"

SessionDep = Annotated[AsyncSession, Depends(get_session, scope="function")]


def get_file_storage(
    request: Request, after_commit: Annotated[AfterCommit, Depends(get_after_commit)]
) -> FileStorage:
    """Provide file storage whose deletes wait for the commit."""
    storage: FileStorage = request.app.state.file_storage
    return TransactionalFileStorage(storage, after_commit)


FileStorageDep = Annotated[FileStorage, Depends(get_file_storage)]


def get_max_upload_bytes(request: Request) -> int:
    """Return the configured upload size limit."""
    settings: Settings = request.app.state.settings
    return settings.max_upload_bytes


MaxUploadBytesDep = Annotated[int, Depends(get_max_upload_bytes)]


def get_upload(
    file: UploadFile,
    max_bytes: MaxUploadBytesDep,
    x_checksum_sha256: Annotated[str | None, Header(pattern=SHA256_HEX_PATTERN)] = None,
) -> Upload:
    """Return the uploaded file with the SHA-256 the client sent, enforcing the size limit."""
    return check_upload(file, max_bytes, x_checksum_sha256)


UploadDep = Annotated[Upload, Depends(get_upload)]


def get_project_service(session: SessionDep, storage: FileStorageDep) -> ProjectService:
    """Build the project service for the request."""
    return ProjectService(SqlAlchemyProjectRepository(session), storage)


def get_vcf_file_service(
    session: SessionDep, storage: FileStorageDep, max_bytes: MaxUploadBytesDep
) -> VcfFileService:
    """Build the VCF file service for the request."""
    return VcfFileService(
        SqlAlchemyProjectRepository(session),
        SqlAlchemyVcfFileRepository(session),
        storage,
        max_bytes,
    )


def get_annotation_file_service(
    session: SessionDep, storage: FileStorageDep, max_bytes: MaxUploadBytesDep
) -> AnnotationFileService:
    """Build the annotation file service for the request."""
    return AnnotationFileService(
        SqlAlchemyProjectRepository(session),
        SqlAlchemyAnnotationFileRepository(session),
        storage,
        max_bytes,
    )


def get_analysis_service(
    session: SessionDep, storage: FileStorageDep, max_bytes: MaxUploadBytesDep
) -> AnalysisService:
    """Build the analysis service for the request."""
    return AnalysisService(
        SqlAlchemyVcfFileRepository(session),
        SqlAlchemyAnnotationFileRepository(session),
        SqlAlchemyAnalysisRepository(session),
        storage,
        max_bytes,
    )


ProjectServiceDep = Annotated[ProjectService, Depends(get_project_service)]
VcfFileServiceDep = Annotated[VcfFileService, Depends(get_vcf_file_service)]
AnnotationFileServiceDep = Annotated[AnnotationFileService, Depends(get_annotation_file_service)]
AnalysisServiceDep = Annotated[AnalysisService, Depends(get_analysis_service)]
