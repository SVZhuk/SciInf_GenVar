import gzip
import io
import logging
import threading
from collections.abc import Iterable
from typing import BinaryIO
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from app.core.exceptions import (
    ChecksumMismatchError,
    InvalidFileFormatError,
    InvalidFilenameError,
    ProjectNotFoundError,
    VcfFileNotFoundError,
)
from app.parsers.vcf import ParsedVcf, parse_vcf
from app.repositories.project import InMemoryProjectRepository
from app.repositories.vcf_file import InMemoryVcfFileRepository
from app.schemas.project import ProjectCreate
from app.services.vcf_file import VcfFileService
from app.storage.files import InMemoryFileStorage
from tests.samples import sample_vcf, sha256_hex


async def test_upload_stores_metadata_variants_and_file(
    vcf_service: VcfFileService, storage: InMemoryFileStorage, project_id: UUID
) -> None:
    vcf_file = await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))

    _, variants = await vcf_service.get_vcf_file(project_id, vcf_file.vcf_file_id, 100, 0)
    assert (vcf_file.filename, vcf_file.variant_count, vcf_file.sample_count) == ("calls.vcf", 3, 0)
    assert [v.af for v in variants] == [0.25, 0.1, 0.2]
    assert storage.objects == {vcf_file.s3_key: sample_vcf()}


async def test_upload_key_is_built_by_server(vcf_service: VcfFileService, project_id: UUID) -> None:
    vcf_file = await vcf_service.upload(project_id, "../../etc/calls.vcf", io.BytesIO(sample_vcf()))

    assert vcf_file.s3_key == f"projects/{project_id}/vcf/{vcf_file.vcf_file_id}.vcf"


async def test_upload_gzip(vcf_service: VcfFileService, project_id: UUID) -> None:
    vcf_file = await vcf_service.upload(
        project_id, "calls.vcf.gz", io.BytesIO(gzip.compress(sample_vcf()))
    )

    assert vcf_file.variant_count == 3
    assert vcf_file.s3_key.endswith(".vcf.gz")


async def test_upload_logs_ids_and_counts(
    vcf_service: VcfFileService, project_id: UUID, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        vcf_file = await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))

    assert f"vcf_file_id={vcf_file.vcf_file_id}" in caplog.text
    assert "variants=3" in caplog.text
    assert "duration_ms=" in caplog.text
    assert "calls.vcf" not in caplog.text


async def test_upload_unknown_project_raises(vcf_service: VcfFileService) -> None:
    with pytest.raises(ProjectNotFoundError):
        await vcf_service.upload(uuid4(), "calls.vcf", io.BytesIO(sample_vcf()))


async def test_upload_bad_extension_raises_and_warns(
    vcf_service: VcfFileService, project_id: UUID, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(InvalidFilenameError):
        await vcf_service.upload(project_id, "calls.csv", io.BytesIO(sample_vcf()))

    assert any(record.levelno == logging.WARNING for record in caplog.records)


async def test_upload_invalid_content_stores_nothing(
    vcf_service: VcfFileService,
    storage: InMemoryFileStorage,
    project_id: UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with pytest.raises(InvalidFileFormatError):
        await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(b"not a vcf"))

    assert storage.objects == {}
    assert await vcf_service.list_vcf_files(project_id, 100, 0) == []
    assert "line=1" in caplog.text


async def test_list_vcf_files(vcf_service: VcfFileService, project_id: UUID) -> None:
    first = await vcf_service.upload(project_id, "a.vcf", io.BytesIO(sample_vcf()))
    second = await vcf_service.upload(project_id, "b.vcf", io.BytesIO(sample_vcf()))

    assert await vcf_service.list_vcf_files(project_id, 100, 0) == [first, second]


async def test_list_unknown_project_raises(vcf_service: VcfFileService) -> None:
    with pytest.raises(ProjectNotFoundError):
        await vcf_service.list_vcf_files(uuid4(), 100, 0)


async def test_get_pages_variants(vcf_service: VcfFileService, project_id: UUID) -> None:
    vcf_file = await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))

    _, variants = await vcf_service.get_vcf_file(project_id, vcf_file.vcf_file_id, 1, 1)

    assert [v.alt for v in variants] == ["T"]


async def test_get_unknown_file_raises_and_warns(
    vcf_service: VcfFileService, project_id: UUID, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(VcfFileNotFoundError):
        await vcf_service.get_vcf_file(project_id, uuid4(), 100, 0)

    assert any(record.levelno == logging.WARNING for record in caplog.records)


async def test_get_file_of_other_project_raises(
    vcf_service: VcfFileService, repository: InMemoryProjectRepository, project_id: UUID
) -> None:
    other = await repository.add(ProjectCreate(name="other", lead_scientist="R. Franklin"))
    vcf_file = await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))

    with pytest.raises(VcfFileNotFoundError):
        await vcf_service.get_vcf_file(other.project_id, vcf_file.vcf_file_id, 100, 0)


async def test_delete_removes_rows_and_file(
    vcf_service: VcfFileService, storage: InMemoryFileStorage, project_id: UUID
) -> None:
    vcf_file = await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))

    await vcf_service.delete_vcf_file(project_id, vcf_file.vcf_file_id)

    assert await vcf_service.list_vcf_files(project_id, 100, 0) == []
    assert storage.objects == {}


async def test_delete_unknown_file_raises(vcf_service: VcfFileService, project_id: UUID) -> None:
    with pytest.raises(VcfFileNotFoundError):
        await vcf_service.delete_vcf_file(project_id, uuid4())


async def test_upload_parses_in_a_worker_thread(
    vcf_service: VcfFileService, project_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    threads: list[int] = []

    def spy(lines: Iterable[str]) -> ParsedVcf:
        threads.append(threading.get_ident())
        return parse_vcf(lines)

    monkeypatch.setattr("app.services.vcf_file.parse_vcf", spy)

    await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))

    assert threads != [threading.get_ident()]


async def test_delete_lost_to_concurrent_delete_raises(
    vcf_service: VcfFileService,
    vcf_repository: InMemoryVcfFileRepository,
    project_id: UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vcf_file = await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))
    await vcf_repository.delete(vcf_file)  # the other request commits first
    monkeypatch.setattr(vcf_repository, "get", AsyncMock(return_value=vcf_file))

    with pytest.raises(VcfFileNotFoundError):
        await vcf_service.delete_vcf_file(project_id, vcf_file.vcf_file_id)


async def test_upload_inserts_variants_batch_by_batch(
    vcf_service: VcfFileService, project_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.services.vcf_file.VARIANT_BATCH_SIZE", 2)

    vcf_file = await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))

    _, variants = await vcf_service.get_vcf_file(project_id, vcf_file.vcf_file_id, 100, 0)
    assert vcf_file.variant_count == 3
    assert [v.alt for v in variants] == ["G", "T", "A"]


class ClosingFileStorage(InMemoryFileStorage):
    """Closes the file after storing it, as a storage client may."""

    async def put(self, key: str, file: BinaryIO, sha256: str) -> None:
        await super().put(key, file, sha256)
        file.close()


async def test_upload_works_when_storage_closes_the_file(
    repository: InMemoryProjectRepository, project_id: UUID
) -> None:
    service = VcfFileService(repository, InMemoryVcfFileRepository(), ClosingFileStorage(), 1024)

    vcf_file = await service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))

    assert vcf_file.variant_count == 3


async def test_upload_stores_sha256_of_received_bytes(
    vcf_service: VcfFileService, project_id: UUID
) -> None:
    vcf_file = await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()))

    assert vcf_file.sha256 == sha256_hex(sample_vcf())


async def test_upload_with_matching_checksum_stores_file(
    vcf_service: VcfFileService, storage: InMemoryFileStorage, project_id: UUID
) -> None:
    vcf_file = await vcf_service.upload(
        project_id, "calls.vcf", io.BytesIO(sample_vcf()), sha256_hex(sample_vcf())
    )

    assert storage.objects == {vcf_file.s3_key: sample_vcf()}


async def test_upload_with_wrong_checksum_keeps_no_row_or_object(
    vcf_service: VcfFileService, storage: InMemoryFileStorage, project_id: UUID
) -> None:
    with pytest.raises(ChecksumMismatchError):
        await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(sample_vcf()), "0" * 64)

    assert await vcf_service.list_vcf_files(project_id, 100, 0) == []
    assert storage.objects == {}
