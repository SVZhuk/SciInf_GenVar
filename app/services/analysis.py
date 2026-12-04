"""Variant analysis use cases: ClinVar annotation, queries, summary, high-risk report."""

import asyncio
import logging
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from app.core.exceptions import VcfFileNotFoundError
from app.models import AnnotationFileModel, VcfFileModel
from app.parsers.clinvar import Assembly, ClinVarEntry, iter_clinvar_entries
from app.parsers.text import iter_lines
from app.repositories.analysis import (
    AnalysisRepository,
    AnnotatedVariant,
    NewAnnotation,
    VariantFilter,
    VariantKey,
)
from app.repositories.annotation_file import AnnotationFileRepository
from app.repositories.vcf_file import VcfFileRepository
from app.schemas.analysis import (
    AfBucket,
    AfDistribution,
    AnnotatedVariantRead,
    AnnotationRead,
    AnnotationRunRead,
    HighRiskQuery,
    VariantQuery,
    VcfSummaryRead,
)
from app.schemas.vcf_file import VariantRead
from app.storage.files import FileStorage

logger = logging.getLogger(__name__)

KEY_PAGE_SIZE = 5000  # variant keys held in memory at a time while matching
AF_BUCKETS = 10
TOP_GENES = 10
HIGH_RISK_SIGNIFICANCES = frozenset(
    {"Pathogenic", "Likely_pathogenic", "Pathogenic/Likely_pathogenic"}
)

type MatchKey = tuple[str, int, str, str]


@dataclass(frozen=True, slots=True)
class Hit:
    """What an annotation file says about one variant key."""

    annotation_file_id: UUID
    gene: str | None
    clinical_significance: str | None


type Lookup = dict[MatchKey, list[Hit]]


def match_key(chrom: str, pos: int, ref: str, alt: str) -> MatchKey:
    """Key a variant the same way on both sides: chr1 and 1, chrM and MT, any letter case."""
    name = chrom.upper().removeprefix("CHR")
    return ("MT" if name == "M" else name, pos, ref.upper(), alt.upper())


def add_entries(lookup: Lookup, annotation_file_id: UUID, entries: Iterable[ClinVarEntry]) -> int:
    """Add the entries of one file to the lookup; the first entry of a file wins for a key."""
    added = 0
    for entry in entries:
        hits = lookup.setdefault(match_key(entry.chrom, entry.pos, entry.ref, entry.alt), [])
        if hits and hits[-1].annotation_file_id == annotation_file_id:
            continue
        hits.append(Hit(annotation_file_id, entry.gene, entry.clinical_significance))
        added += 1
    return added


def match_variants(keys: Iterable[VariantKey], lookup: Lookup) -> list[NewAnnotation]:
    """Return one annotation per variant and annotation file that knows the variant."""
    return [
        NewAnnotation(key.variant_id, hit.annotation_file_id, hit.gene, hit.clinical_significance)
        for key in keys
        for hit in lookup.get(match_key(key.chrom, key.pos, key.ref, key.alt), ())
    ]


class AnalysisService:
    """Business rules for analysing the variants of a VCF file."""

    def __init__(
        self,
        vcf_files: VcfFileRepository,
        annotation_files: AnnotationFileRepository,
        analysis: AnalysisRepository,
        storage: FileStorage,
        max_bytes: int,
    ) -> None:
        self._vcf_files = vcf_files
        self._annotation_files = annotation_files
        self._analysis = analysis
        self._storage = storage
        self._max_bytes = max_bytes

    async def annotate(self, vcf_file_id: UUID, assembly: Assembly) -> AnnotationRunRead:
        """Match the variants against every annotation file of the project.

        The ClinVar side is loaded into a dict (each file is capped at the upload limit, so memory
        grows with the number of annotation files); the variants are streamed in pages, so a VCF
        of any size fits. A new run replaces the annotations of the previous one, in the same
        transaction; concurrent runs on one VCF file wait for each other.
        """
        start = time.perf_counter()
        vcf_file = await self._require_vcf(vcf_file_id)
        annotation_files = await self._annotation_files.list_all_for_project(vcf_file.project_id)
        if not annotation_files:
            logger.warning(
                "No annotation files to apply vcf_file_id=%s project_id=%s",
                vcf_file_id,
                vcf_file.project_id,
            )
        lookup: Lookup = {}
        entries = 0
        for annotation_file in annotation_files:
            entries += await self._load_entries(annotation_file, assembly, lookup)
        await self._analysis.lock_vcf_file(vcf_file_id)
        replaced = await self._analysis.delete_annotations(vcf_file_id)
        annotations = annotated = after_id = 0
        while keys := await self._analysis.variant_keys(vcf_file_id, after_id, KEY_PAGE_SIZE):
            rows = match_variants(keys, lookup)
            await self._analysis.add_annotations(rows)
            annotations += len(rows)
            annotated += len({row.variant_id for row in rows})
            after_id = keys[-1].variant_id
        logger.info(
            "VCF file annotated vcf_file_id=%s assembly=%s annotation_files=%d entries=%d "
            "annotations=%d annotated_variants=%d replaced=%d duration_ms=%.1f",
            vcf_file_id,
            assembly,
            len(annotation_files),
            entries,
            annotations,
            annotated,
            replaced,
            (time.perf_counter() - start) * 1000,
        )
        return AnnotationRunRead(
            vcf_file_id=vcf_file_id,
            assembly=assembly,
            annotation_files=len(annotation_files),
            entries=entries,
            annotations=annotations,
            annotated_variants=annotated,
        )

    async def list_variants(
        self, vcf_file_id: UUID, query: VariantQuery, limit: int, offset: int
    ) -> list[AnnotatedVariantRead]:
        """Return a page of the variants of a VCF file that pass every given filter."""
        await self._require_vcf(vcf_file_id)
        where = VariantFilter(
            min_quality=query.min_quality,
            max_quality=query.max_quality,
            min_af=query.min_af,
            max_af=query.max_af,
            chrom=query.chrom,
            gene=query.gene,
            significances=None if query.significance is None else frozenset({query.significance}),
        )
        return _read(await self._analysis.query_variants(vcf_file_id, where, limit, offset))

    async def high_risk_variants(
        self, vcf_file_id: UUID, query: HighRiskQuery, limit: int, offset: int
    ) -> list[AnnotatedVariantRead]:
        """Return a page of the pathogenic and likely pathogenic variants above both thresholds."""
        await self._require_vcf(vcf_file_id)
        where = VariantFilter(
            min_quality=query.min_qual,
            min_af=query.min_af,
            significances=HIGH_RISK_SIGNIFICANCES,
        )
        return _read(await self._analysis.query_variants(vcf_file_id, where, limit, offset))

    async def summarize(self, vcf_file_id: UUID) -> VcfSummaryRead:
        """Return the scientific overview of a VCF file."""
        vcf_file = await self._require_vcf(vcf_file_id)
        histogram = await self._analysis.af_histogram(vcf_file_id, AF_BUCKETS)
        buckets = [
            AfBucket(lower=i / AF_BUCKETS, upper=(i + 1) / AF_BUCKETS, count=histogram.get(i, 0))
            for i in range(AF_BUCKETS)
        ]
        summary = VcfSummaryRead(
            vcf_file_id=vcf_file_id,
            total_variants=vcf_file.variant_count,
            quality=await self._analysis.quality_stats(vcf_file_id),
            allele_frequency=AfDistribution(buckets=buckets, missing=histogram.get(None, 0)),
            top_genes=await self._analysis.top_genes(vcf_file_id, TOP_GENES),
            clinical_significance=await self._analysis.significance_counts(vcf_file_id),
        )
        logger.debug("Summary computed vcf_file_id=%s", vcf_file_id)
        return summary

    async def _require_vcf(self, vcf_file_id: UUID) -> VcfFileModel:
        vcf_file = await self._vcf_files.get_by_id(vcf_file_id)
        if vcf_file is None:
            logger.warning("VCF file not found vcf_file_id=%s", vcf_file_id)
            raise VcfFileNotFoundError(vcf_file_id)
        return vcf_file

    async def _load_entries(
        self, annotation_file: AnnotationFileModel, assembly: Assembly, lookup: Lookup
    ) -> int:
        """Download the file to a temporary file, then parse it in a worker thread."""
        with tempfile.TemporaryFile() as file:
            await self._storage.download(annotation_file.s3_key, file)
            file.seek(0)
            lines = iter_lines(file, annotation_file.s3_key.endswith(".gz"), self._max_bytes)
            entries = iter_clinvar_entries(lines, assembly)
            added = await asyncio.to_thread(
                add_entries, lookup, annotation_file.annotation_file_id, entries
            )
        if added == 0:
            logger.warning(
                "Annotation file has no entries to match annotation_file_id=%s assembly=%s",
                annotation_file.annotation_file_id,
                assembly,
            )
        return added


def _read(items: list[AnnotatedVariant]) -> list[AnnotatedVariantRead]:
    return [
        AnnotatedVariantRead(
            **VariantRead.model_validate(item.variant).model_dump(),
            annotations=[AnnotationRead.model_validate(a) for a in item.annotations],
        )
        for item in items
    ]
