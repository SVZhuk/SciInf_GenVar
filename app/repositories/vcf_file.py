"""Data access for VCF files and their variants (Repository pattern)."""

import logging
from collections.abc import Sequence
from dataclasses import asdict
from itertools import batched, count
from typing import Protocol
from uuid import UUID

from sqlalchemy import insert, select

from app.models import VariantModel, VcfFileModel
from app.parsers.vcf import ParsedVariant
from app.repositories.project_file import (
    InMemoryProjectFileRepository,
    ProjectFileRepository,
    SqlAlchemyProjectFileRepository,
)

logger = logging.getLogger(__name__)

INSERT_BATCH_SIZE = 5000  # rows per insert statement, whatever batch size the caller passes


class VcfFileRepository(ProjectFileRepository[VcfFileModel], Protocol):
    """Persistence of VCF files and their variants."""

    async def add(self, vcf_file: VcfFileModel) -> VcfFileModel:
        """Store a VCF file row."""
        ...

    async def add_variants(self, vcf_file_id: UUID, variants: Sequence[ParsedVariant]) -> None:
        """Store variants of a stored VCF file; called once per batch as the file is parsed."""
        ...

    async def list_variants(self, vcf_file_id: UUID, limit: int, offset: int) -> list[VariantModel]:
        """Return a page of the variants of a VCF file."""
        ...


class SqlAlchemyVcfFileRepository(SqlAlchemyProjectFileRepository[VcfFileModel]):
    """Deleting a file row deletes its variants too (ON DELETE CASCADE)."""

    model = VcfFileModel

    async def add(self, vcf_file: VcfFileModel) -> VcfFileModel:
        """Store a VCF file row."""
        await self._insert(vcf_file)
        return vcf_file

    async def add_variants(self, vcf_file_id: UUID, variants: Sequence[ParsedVariant]) -> None:
        """Insert in batches that stay under the driver's parameter limit."""
        for batch in batched(variants, INSERT_BATCH_SIZE, strict=False):
            rows = [{"vcf_file_id": vcf_file_id, **asdict(v)} for v in batch]
            await self._session.execute(insert(VariantModel), rows)
            logger.debug("Inserted %d variant rows vcf_file_id=%s", len(rows), vcf_file_id)

    async def list_variants(self, vcf_file_id: UUID, limit: int, offset: int) -> list[VariantModel]:
        """Return a page of the variants of a VCF file."""
        result = await self._session.scalars(
            select(VariantModel)
            .where(VariantModel.vcf_file_id == vcf_file_id)
            .order_by(VariantModel.variant_id)
            .limit(limit)
            .offset(offset)
        )
        return list(result)


class InMemoryVcfFileRepository(InMemoryProjectFileRepository[VcfFileModel]):
    """Variants indexed by file id; ids come from a counter like the database identity."""

    def __init__(self) -> None:
        super().__init__()
        self._variants: dict[UUID, list[VariantModel]] = {}
        self._variant_ids = count(1)

    async def add(self, vcf_file: VcfFileModel) -> VcfFileModel:
        """Store a VCF file row."""
        self._insert(vcf_file)
        self._variants[vcf_file.vcf_file_id] = []
        return vcf_file

    async def add_variants(self, vcf_file_id: UUID, variants: Sequence[ParsedVariant]) -> None:
        """Store variants of a stored VCF file."""
        self._variants[vcf_file_id] += [
            VariantModel(variant_id=next(self._variant_ids), vcf_file_id=vcf_file_id, **asdict(v))
            for v in variants
        ]

    async def list_variants(self, vcf_file_id: UUID, limit: int, offset: int) -> list[VariantModel]:
        """Return a page of the variants of a VCF file."""
        return self._variants.get(vcf_file_id, [])[offset : offset + limit]

    async def delete(self, item: VcfFileModel) -> bool:
        """Delete a VCF file and report whether it existed."""
        self._variants.pop(item.vcf_file_id, None)
        return await super().delete(item)

    def all_variants(self, vcf_file_id: UUID) -> list[VariantModel]:
        """Return every variant of a VCF file, for the in-memory analysis repository."""
        return self._variants.get(vcf_file_id, [])
