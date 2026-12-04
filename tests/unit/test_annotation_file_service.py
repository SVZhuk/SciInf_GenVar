import gzip
import io
import logging
from typing import BinaryIO
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.core.exceptions import (
    AnnotationFileNotFoundError,
    ChecksumMismatchError,
    InvalidFileFormatError,
    InvalidFilenameError,
    ProjectNotFoundError,
)
from app.parsers.clinvar import ClinVarFormat
from app.repositories.annotation_file import InMemoryAnnotationFileRepository
from app.repositories.project import InMemoryProjectRepository
from app.services.annotation_file import AnnotationFileService
from app.storage.files import InMemoryFileStorage
from tests.samples import (
    SIMPLIFIED_HEADER,
    SIMPLIFIED_ROW,
    clinvar_text,
    sample_clinvar,
    sha256_hex,
)


async def test_upload_stores_metadata_and_file(
    annotation_service: AnnotationFileService, storage: InMemoryFileStorage, project_id: UUID
) -> None:
    annotation_file = await annotation_service.upload(
        project_id, "clinvar.txt", io.BytesIO(sample_clinvar())
    )

    assert annotation_file.column_format == ClinVarFormat.SIMPLIFIED
    assert annotation_file.entry_count == 1
    assert storage.objects == {annotation_file.s3_key: sample_clinvar()}


async def test_upload_gzip(annotation_service: AnnotationFileService, project_id: UUID) -> None:
    data = gzip.compress(sample_clinvar())

    annotation_file = await annotation_service.upload(
        project_id, "variant_summary.txt.gz", io.BytesIO(data)
    )

    assert annotation_file.s3_key.endswith(
        f"/annotation/{annotation_file.annotation_file_id}.txt.gz"
    )


async def test_upload_warns_about_invalid_entries(
    annotation_service: AnnotationFileService,
    project_id: UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    data = clinvar_text(SIMPLIFIED_HEADER, SIMPLIFIED_ROW, "broken row")

    with caplog.at_level(logging.INFO):
        annotation_file = await annotation_service.upload(
            project_id, "clinvar.tsv", io.BytesIO(data)
        )

    assert annotation_file.entry_count == 1
    assert "1 invalid entries" in caplog.text
    assert "entries=1 invalid=1 bytes=" in caplog.text


async def test_upload_unknown_project_raises(annotation_service: AnnotationFileService) -> None:
    with pytest.raises(ProjectNotFoundError):
        await annotation_service.upload(uuid4(), "clinvar.txt", io.BytesIO(sample_clinvar()))


async def test_upload_bad_extension_raises(
    annotation_service: AnnotationFileService, project_id: UUID
) -> None:
    with pytest.raises(InvalidFilenameError):
        await annotation_service.upload(project_id, "clinvar.vcf", io.BytesIO(sample_clinvar()))


async def test_upload_invalid_content_stores_nothing(
    annotation_service: AnnotationFileService,
    storage: InMemoryFileStorage,
    project_id: UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(InvalidFileFormatError):
        await annotation_service.upload(project_id, "clinvar.txt", io.BytesIO(b"a\tb\n"))

    assert storage.objects == {}
    assert any(record.levelno == logging.WARNING for record in caplog.records)


async def test_list_annotation_files(
    annotation_service: AnnotationFileService, project_id: UUID
) -> None:
    annotation_file = await annotation_service.upload(
        project_id, "clinvar.txt", io.BytesIO(sample_clinvar())
    )

    assert await annotation_service.list_annotation_files(project_id, 100, 0) == [annotation_file]


async def test_list_unknown_project_raises(annotation_service: AnnotationFileService) -> None:
    with pytest.raises(ProjectNotFoundError):
        await annotation_service.list_annotation_files(uuid4(), 100, 0)


async def test_delete_removes_row_and_file(
    annotation_service: AnnotationFileService, storage: InMemoryFileStorage, project_id: UUID
) -> None:
    annotation_file = await annotation_service.upload(
        project_id, "clinvar.txt", io.BytesIO(sample_clinvar())
    )

    await annotation_service.delete_annotation_file(project_id, annotation_file.annotation_file_id)

    assert await annotation_service.list_annotation_files(project_id, 100, 0) == []
    assert storage.objects == {}


async def test_delete_unknown_file_raises_and_warns(
    annotation_service: AnnotationFileService,
    project_id: UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(AnnotationFileNotFoundError):
        await annotation_service.delete_annotation_file(project_id, uuid4())

    assert any(record.levelno == logging.WARNING for record in caplog.records)


async def test_get_returns_uploaded_file(
    annotation_service: AnnotationFileService, project_id: UUID
) -> None:
    annotation_file = await annotation_service.upload(
        project_id, "clinvar.txt", io.BytesIO(sample_clinvar())
    )

    found = await annotation_service.get_annotation_file(
        project_id, annotation_file.annotation_file_id
    )

    assert found is annotation_file


async def test_get_unknown_file_raises(
    annotation_service: AnnotationFileService, project_id: UUID
) -> None:
    with pytest.raises(AnnotationFileNotFoundError):
        await annotation_service.get_annotation_file(project_id, uuid4())


async def test_delete_lost_to_concurrent_delete_raises(
    annotation_service: AnnotationFileService,
    annotation_repository: InMemoryAnnotationFileRepository,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    annotation_file = await annotation_service.upload(
        project_id, "clinvar.txt", io.BytesIO(sample_clinvar())
    )
    await annotation_repository.delete(annotation_file)  # the other request commits first
    monkeypatch.setattr(annotation_repository, "get", AsyncMock(return_value=annotation_file))

    with pytest.raises(AnnotationFileNotFoundError):
        await annotation_service.delete_annotation_file(
            project_id, annotation_file.annotation_file_id
        )


class ClosingFileStorage(InMemoryFileStorage):
    """Closes the file after storing it, as a storage client may."""

    async def put(self, key: str, file: BinaryIO, sha256: str) -> None:
        await super().put(key, file, sha256)
        file.close()


async def test_upload_works_when_storage_closes_the_file(
    repository: InMemoryProjectRepository, project_id: UUID
) -> None:
    service = AnnotationFileService(
        repository, InMemoryAnnotationFileRepository(), ClosingFileStorage(), 1024
    )

    annotation_file = await service.upload(project_id, "clinvar.txt", io.BytesIO(sample_clinvar()))

    assert annotation_file.entry_count == 1


async def test_upload_stores_sha256_of_received_bytes(
    annotation_service: AnnotationFileService, project_id: UUID
) -> None:
    annotation_file = await annotation_service.upload(
        project_id, "clinvar.txt", io.BytesIO(sample_clinvar())
    )

    assert annotation_file.sha256 == sha256_hex(sample_clinvar())


async def test_upload_with_wrong_checksum_keeps_no_row_or_object(
    annotation_service: AnnotationFileService, storage: InMemoryFileStorage, project_id: UUID
) -> None:
    with pytest.raises(ChecksumMismatchError):
        await annotation_service.upload(
            project_id, "clinvar.txt", io.BytesIO(sample_clinvar()), "0" * 64
        )

    assert await annotation_service.list_annotation_files(project_id, 100, 0) == []
    assert storage.objects == {}
