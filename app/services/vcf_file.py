"""VCF use cases: validate, parse, store the file and its variants, list, read, delete."""

import asyncio
import logging
import os
import time
from typing import BinaryIO
from uuid import UUID, uuid4

from app.core.exceptions import VcfFileNotFoundError
from app.models import VariantModel, VcfFileModel
from app.parsers.text import iter_lines
from app.parsers.vcf import parse_vcf
from app.repositories.project import ProjectRepository
from app.repositories.vcf_file import VcfFileRepository
from app.services.project_files import (
    in_thread_batches,
    logged_rejection,
    require_extension,
    require_file,
    require_project,
    verify_checksum,
)
from app.storage.files import FileStorage, object_key

logger = logging.getLogger(__name__)

VCF_EXTENSIONS = (".vcf.gz", ".vcf")
VARIANT_BATCH_SIZE = 5000  # variants held in memory at a time during an upload


class VcfFileService:
    """Business rules for VCF files."""

    def __init__(
        self,
        projects: ProjectRepository,
        vcf_files: VcfFileRepository,
        storage: FileStorage,
        max_bytes: int,
    ) -> None:
        self._projects = projects
        self._vcf_files = vcf_files
        self._storage = storage
        self._max_bytes = max_bytes

    async def upload(
        self, project_id: UUID, filename: str, file: BinaryIO, expected_sha256: str | None = None
    ) -> VcfFileModel:
        """Stream the file: variants are inserted batch by batch as they are parsed.

        The SHA-256 of the received bytes is checked against expected_sha256 first, so a
        corrupted upload is rejected before any row or object exists; S3 checks it again.

        Rows are flushed before the file is written, so an S3 failure rolls the rows back; an
        invalid line rolls back the rows inserted before it. If the commit fails after the write,
        the storage removes the object again on rollback. The same content uploaded twice is
        allowed on purpose and gets its own id, rows and object.
        """
        start = time.perf_counter()
        await require_project(self._projects, project_id)
        extension = require_extension(project_id, filename, VCF_EXTENSIONS)
        sha256 = await verify_checksum(project_id, file, expected_sha256)
        vcf_file_id = uuid4()
        with logged_rejection(project_id):
            lines = iter_lines(file, extension.endswith(".gz"), self._max_bytes)
            parsed = await asyncio.to_thread(parse_vcf, lines)
            vcf_file = await self._vcf_files.add(
                VcfFileModel(
                    vcf_file_id=vcf_file_id,
                    project_id=project_id,
                    filename=filename,
                    s3_key=object_key(project_id, "vcf", vcf_file_id, extension),
                    sha256=sha256,
                    sample_count=parsed.sample_count,
                    variant_count=0,
                )
            )
            async for batch in in_thread_batches(parsed.variants, VARIANT_BATCH_SIZE):
                await self._vcf_files.add_variants(vcf_file_id, batch)
                vcf_file.variant_count += len(batch)
        size = file.seek(0, os.SEEK_END)  # before the put: boto3 closes the file when done
        await self._storage.put(vcf_file.s3_key, file, sha256)
        logger.info(
            "VCF file uploaded vcf_file_id=%s project_id=%s variants=%d samples=%d bytes=%d "
            "duration_ms=%.1f",
            vcf_file_id,
            project_id,
            vcf_file.variant_count,
            vcf_file.sample_count,
            size,
            (time.perf_counter() - start) * 1000,
        )
        return vcf_file

    async def list_vcf_files(self, project_id: UUID, limit: int, offset: int) -> list[VcfFileModel]:
        """List a page of the VCF files of a project."""
        await require_project(self._projects, project_id)
        return await self._vcf_files.list_for_project(project_id, limit, offset)

    async def get_vcf_file(
        self, project_id: UUID, vcf_file_id: UUID, limit: int, offset: int
    ) -> tuple[VcfFileModel, list[VariantModel]]:
        """Return one VCF file of a project."""
        vcf_file = await require_file(
            self._projects, self._vcf_files, project_id, vcf_file_id, VcfFileNotFoundError
        )
        variants = await self._vcf_files.list_variants(vcf_file_id, limit, offset)
        return vcf_file, variants

    async def delete_vcf_file(self, project_id: UUID, vcf_file_id: UUID) -> None:
        """Delete a VCF file of a project."""
        vcf_file = await require_file(
            self._projects, self._vcf_files, project_id, vcf_file_id, VcfFileNotFoundError
        )
        if not await self._vcf_files.delete(vcf_file):
            logger.warning("VCF file deleted concurrently vcf_file_id=%s", vcf_file_id)
            raise VcfFileNotFoundError(vcf_file_id)
        await self._storage.delete(vcf_file.s3_key)
        logger.info("VCF file deleted vcf_file_id=%s project_id=%s", vcf_file_id, project_id)
