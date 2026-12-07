"""Data access for annotations and variant analysis (Repository pattern)."""

import logging
import statistics
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from itertools import batched, count
from typing import Protocol
from uuid import UUID

from sqlalchemy import ColumnElement, ScalarSelect, case, delete, exists, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.models import AnnotationModel, VariantModel, VcfFileModel
from app.repositories.vcf_file import INSERT_BATCH_SIZE, InMemoryVcfFileRepository
from app.schemas.analysis import GeneCount, QualityStats, SignificanceCount

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class VariantKey:
    """The columns a variant is matched on."""

    variant_id: int
    chrom: str
    pos: int
    ref: str
    alt: str


@dataclass(frozen=True, slots=True)
class NewAnnotation:
    """An annotation row to insert."""

    variant_id: int
    annotation_file_id: UUID
    gene: str | None
    clinical_significance: str | None


@dataclass(frozen=True, slots=True)
class VariantFilter:
    """Variant conditions; None means no condition. Gene and significance hold on one annotation."""

    min_quality: float | None = None
    max_quality: float | None = None
    min_af: float | None = None
    max_af: float | None = None
    chrom: str | None = None
    gene: str | None = None
    significances: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class AnnotatedVariant:
    """A variant with its annotations."""

    variant: VariantModel
    annotations: list[AnnotationModel]


class AnalysisRepository(Protocol):
    """Persistence of annotations and the queries over annotated variants."""

    async def lock_vcf_file(self, vcf_file_id: UUID) -> None:
        """Serialise annotation runs of one VCF file until the transaction ends."""
        ...

    async def variant_keys(self, vcf_file_id: UUID, after_id: int, limit: int) -> list[VariantKey]:
        """Return the next page of keys of variants with an ALT allele, by variant id."""
        ...

    async def delete_annotations(self, vcf_file_id: UUID) -> int:
        """Delete every annotation of the variants of a VCF file and return how many."""
        ...

    async def add_annotations(self, annotations: Sequence[NewAnnotation]) -> None:
        """Store annotations."""
        ...

    async def query_variants(
        self, vcf_file_id: UUID, where: VariantFilter, limit: int, offset: int
    ) -> list[AnnotatedVariant]:
        """Return a page of the matching variants of a VCF file, by variant id."""
        ...

    async def quality_stats(self, vcf_file_id: UUID) -> QualityStats:
        """Return statistics of the QUAL values of a VCF file."""
        ...

    async def af_histogram(self, vcf_file_id: UUID, buckets: int) -> dict[int | None, int]:
        """Count variants per equal-width AF bucket index (None for variants without AF)."""
        ...

    async def top_genes(self, vcf_file_id: UUID, limit: int) -> list[GeneCount]:
        """Return the genes with the most distinct variants, most first."""
        ...

    async def significance_counts(self, vcf_file_id: UUID) -> list[SignificanceCount]:
        """Count distinct variants per clinical significance, most first."""
        ...


class SqlAlchemyAnalysisRepository:
    """Analysis repository backed by the database; aggregates are computed by Postgres."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_vcf_file(self, vcf_file_id: UUID) -> None:
        """A second run waits here, then replaces the first run's rows instead of colliding."""
        await self._session.execute(
            select(VcfFileModel.vcf_file_id)
            .where(VcfFileModel.vcf_file_id == vcf_file_id)
            .with_for_update()
        )

    async def variant_keys(self, vcf_file_id: UUID, after_id: int, limit: int) -> list[VariantKey]:
        """Keyset paging over the (vcf_file_id, variant_id) index."""
        rows = await self._session.execute(
            select(
                VariantModel.variant_id,
                VariantModel.chrom,
                VariantModel.pos,
                VariantModel.ref,
                VariantModel.alt,
            )
            .where(
                VariantModel.vcf_file_id == vcf_file_id,
                VariantModel.variant_id > after_id,
                VariantModel.alt.is_not(None),
            )
            .order_by(VariantModel.variant_id)
            .limit(limit)
        )
        return [
            VariantKey(variant_id, chrom, pos, ref, alt)
            for variant_id, chrom, pos, ref, alt in rows
            if alt is not None
        ]

    async def delete_annotations(self, vcf_file_id: UUID) -> int:
        """Delete every annotation of the variants of a VCF file and return how many."""
        deleted = await self._session.scalars(
            delete(AnnotationModel)
            .where(AnnotationModel.variant_id.in_(_variant_ids(vcf_file_id)))
            .returning(AnnotationModel.annotation_id)
        )
        return len(deleted.all())

    async def add_annotations(self, annotations: Sequence[NewAnnotation]) -> None:
        """Insert in batches that stay under the driver's parameter limit."""
        for batch in batched(annotations, INSERT_BATCH_SIZE, strict=False):
            await self._session.execute(insert(AnnotationModel), [asdict(a) for a in batch])
            logger.debug("Inserted %d annotation rows", len(batch))

    async def query_variants(
        self, vcf_file_id: UUID, where: VariantFilter, limit: int, offset: int
    ) -> list[AnnotatedVariant]:
        """Return a page of the matching variants of a VCF file, by variant id."""
        variants = list(
            await self._session.scalars(
                select(VariantModel)
                .where(*_conditions(vcf_file_id, where))
                .order_by(VariantModel.variant_id)
                .limit(limit)
                .offset(offset)
            )
        )
        by_variant: dict[int, list[AnnotationModel]] = {v.variant_id: [] for v in variants}
        if by_variant:
            annotations = await self._session.scalars(
                select(AnnotationModel)
                .where(AnnotationModel.variant_id.in_(by_variant))
                .order_by(AnnotationModel.annotation_id)
            )
            for annotation in annotations:
                by_variant[annotation.variant_id].append(annotation)
        logger.debug("Variant query returned %d rows vcf_file_id=%s", len(variants), vcf_file_id)
        return [AnnotatedVariant(v, by_variant[v.variant_id]) for v in variants]

    async def quality_stats(self, vcf_file_id: UUID) -> QualityStats:
        """Return statistics of the QUAL values of a VCF file."""
        qual = VariantModel.qual
        row = (
            await self._session.execute(
                select(
                    func.count(qual),
                    func.avg(qual),
                    func.percentile_cont(0.5).within_group(qual),
                    func.min(qual),
                    func.max(qual),
                ).where(VariantModel.vcf_file_id == vcf_file_id)
            )
        ).one()
        return QualityStats(count=row[0], mean=row[1], median=row[2], min=row[3], max=row[4])

    async def af_histogram(self, vcf_file_id: UUID, buckets: int) -> dict[int | None, int]:
        """width_bucket puts AF 1.0 in bucket buckets + 1, so it is folded into the last one."""
        af = VariantModel.af
        index = func.least(func.width_bucket(af, 0.0, 1.0, buckets), buckets) - 1
        bucket = case((af.is_(None), None), else_=index)
        rows = await self._session.execute(
            select(bucket, func.count())
            .where(VariantModel.vcf_file_id == vcf_file_id)
            .group_by(bucket)
        )
        return {index: total for index, total in rows}

    async def top_genes(self, vcf_file_id: UUID, limit: int) -> list[GeneCount]:
        """Return the genes with the most distinct variants, most first, then by name."""
        rows = await self._grouped(AnnotationModel.gene, vcf_file_id, limit)
        return [GeneCount(gene=gene, variant_count=total) for gene, total in rows]

    async def significance_counts(self, vcf_file_id: UUID) -> list[SignificanceCount]:
        """Count distinct variants per clinical significance, most first, then by name."""
        rows = await self._grouped(AnnotationModel.clinical_significance, vcf_file_id, None)
        return [
            SignificanceCount(clinical_significance=value, variant_count=total)
            for value, total in rows
        ]

    async def _grouped(
        self, column: InstrumentedAttribute[str | None], vcf_file_id: UUID, limit: int | None
    ) -> list[tuple[str, int]]:
        total = func.count(AnnotationModel.variant_id.distinct())
        rows = await self._session.execute(
            select(column, total)
            .join(VariantModel, VariantModel.variant_id == AnnotationModel.variant_id)
            .where(VariantModel.vcf_file_id == vcf_file_id, column.is_not(None))
            .group_by(column)
            .order_by(total.desc(), column.collate("C"))  # code point order, as in memory
            .limit(limit)
        )
        return [(str(value), int(n)) for value, n in rows]


def _variant_ids(vcf_file_id: UUID) -> ScalarSelect[int]:
    return (
        select(VariantModel.variant_id)
        .where(VariantModel.vcf_file_id == vcf_file_id)
        .scalar_subquery()
    )


def _conditions(vcf_file_id: UUID, where: VariantFilter) -> list[ColumnElement[bool]]:
    conditions = [VariantModel.vcf_file_id == vcf_file_id]
    if where.min_quality is not None:
        conditions.append(VariantModel.qual >= where.min_quality)
    if where.max_quality is not None:
        conditions.append(VariantModel.qual <= where.max_quality)
    if where.min_af is not None:
        conditions.append(VariantModel.af >= where.min_af)
    if where.max_af is not None:
        conditions.append(VariantModel.af <= where.max_af)
    if where.chrom is not None:
        conditions.append(VariantModel.chrom == where.chrom)
    on_annotation = []
    if where.gene is not None:
        on_annotation.append(AnnotationModel.gene == where.gene)
    if where.significances is not None:
        on_annotation.append(AnnotationModel.clinical_significance.in_(where.significances))
    if on_annotation:
        conditions.append(
            exists().where(AnnotationModel.variant_id == VariantModel.variant_id, *on_annotation)
        )
    return conditions


class InMemoryAnalysisRepository:
    """Annotations indexed by variant id then annotation file id: O(1) lookup per variant.

    Variants are read from the in-memory VCF repository they belong to.
    """

    def __init__(self, vcf_files: InMemoryVcfFileRepository) -> None:
        self._vcf_files = vcf_files
        self._annotations: dict[int, dict[UUID, AnnotationModel]] = {}
        self._ids = count(1)

    async def lock_vcf_file(self, vcf_file_id: UUID) -> None:
        """Nothing runs concurrently in memory."""

    async def variant_keys(self, vcf_file_id: UUID, after_id: int, limit: int) -> list[VariantKey]:
        """Return the next page of keys of variants with an ALT allele, by variant id."""
        keys = (
            VariantKey(v.variant_id, v.chrom, v.pos, v.ref, v.alt)
            for v in self._vcf_files.all_variants(vcf_file_id)
            if v.alt is not None and v.variant_id > after_id
        )
        return [key for key, _ in zip(keys, range(limit), strict=False)]

    async def delete_annotations(self, vcf_file_id: UUID) -> int:
        """Delete every annotation of the variants of a VCF file and return how many."""
        removed = [
            self._annotations.pop(v.variant_id, {})
            for v in self._vcf_files.all_variants(vcf_file_id)
        ]
        return sum(len(rows) for rows in removed)

    async def add_annotations(self, annotations: Sequence[NewAnnotation]) -> None:
        """Store annotations."""
        for a in annotations:
            row = AnnotationModel(annotation_id=next(self._ids), **asdict(a))
            self._annotations.setdefault(a.variant_id, {})[a.annotation_file_id] = row

    async def query_variants(
        self, vcf_file_id: UUID, where: VariantFilter, limit: int, offset: int
    ) -> list[AnnotatedVariant]:
        """Return a page of the matching variants of a VCF file, by variant id."""
        annotated = (
            AnnotatedVariant(v, list(self._annotations.get(v.variant_id, {}).values()))
            for v in self._vcf_files.all_variants(vcf_file_id)
        )
        matching = [item for item in annotated if _accepts(where, item)]
        return matching[offset : offset + limit]

    async def quality_stats(self, vcf_file_id: UUID) -> QualityStats:
        """Return statistics of the QUAL values of a VCF file."""
        quals = [v.qual for v in self._vcf_files.all_variants(vcf_file_id) if v.qual is not None]
        if not quals:
            return QualityStats(count=0, mean=None, median=None, min=None, max=None)
        return QualityStats(
            count=len(quals),
            mean=statistics.fmean(quals),
            median=statistics.median(quals),
            min=min(quals),
            max=max(quals),
        )

    async def af_histogram(self, vcf_file_id: UUID, buckets: int) -> dict[int | None, int]:
        """Count variants per equal-width AF bucket index (None for variants without AF)."""
        return Counter(
            None if v.af is None else min(int(v.af * buckets), buckets - 1)
            for v in self._vcf_files.all_variants(vcf_file_id)
        )

    async def top_genes(self, vcf_file_id: UUID, limit: int) -> list[GeneCount]:
        """Return the genes with the most distinct variants, most first, then by name."""
        counts = self._distinct_counts(vcf_file_id, lambda a: a.gene)
        return [GeneCount(gene=gene, variant_count=n) for gene, n in counts[:limit]]

    async def significance_counts(self, vcf_file_id: UUID) -> list[SignificanceCount]:
        """Count distinct variants per clinical significance, most first, then by name."""
        counts = self._distinct_counts(vcf_file_id, lambda a: a.clinical_significance)
        return [
            SignificanceCount(clinical_significance=value, variant_count=n) for value, n in counts
        ]

    def _distinct_counts(
        self, vcf_file_id: UUID, value: Callable[[AnnotationModel], str | None]
    ) -> list[tuple[str, int]]:
        counts: Counter[str] = Counter()
        for v in self._vcf_files.all_variants(vcf_file_id):
            rows = self._annotations.get(v.variant_id, {}).values()
            counts.update({key for a in rows if (key := value(a)) is not None})
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def _accepts(where: VariantFilter, item: AnnotatedVariant) -> bool:
    v = item.variant
    if not (
        _within(v.qual, where.min_quality, where.max_quality)
        and _within(v.af, where.min_af, where.max_af)
        and (where.chrom is None or v.chrom == where.chrom)
    ):
        return False
    if where.gene is None and where.significances is None:
        return True
    return any(
        (where.gene is None or a.gene == where.gene)
        and (where.significances is None or a.clinical_significance in where.significances)
        for a in item.annotations
    )


def _within(value: float | None, low: float | None, high: float | None) -> bool:
    """Like SQL: a missing value fails any bound."""
    if low is None and high is None:
        return True
    return value is not None and (low is None or value >= low) and (high is None or value <= high)
