import gzip
import io
import logging
from uuid import UUID, uuid4

import pytest

from app.core.exceptions import FileStorageError, VcfFileNotFoundError
from app.parsers.clinvar import Assembly, ClinVarEntry
from app.repositories.analysis import VariantKey
from app.schemas.analysis import HighRiskQuery, VariantQuery
from app.services.analysis import (
    AnalysisService,
    Lookup,
    add_entries,
    match_key,
    match_variants,
)
from app.services.annotation_file import AnnotationFileService
from app.services.vcf_file import VcfFileService
from app.storage.files import InMemoryFileStorage
from tests.samples import analysis_clinvar, analysis_vcf, simplified_row


async def upload_vcf(vcf_service: VcfFileService, project_id: UUID) -> UUID:
    vcf_file = await vcf_service.upload(project_id, "calls.vcf", io.BytesIO(analysis_vcf()))
    return vcf_file.vcf_file_id


async def upload_clinvar(
    annotation_service: AnnotationFileService,
    project_id: UUID,
    data: bytes | None = None,
    filename: str = "clinvar.txt",
) -> UUID:
    annotation_file = await annotation_service.upload(
        project_id, filename, io.BytesIO(data or analysis_clinvar())
    )
    return annotation_file.annotation_file_id


@pytest.fixture
async def vcf_file_id(
    vcf_service: VcfFileService, annotation_service: AnnotationFileService, project_id: UUID
) -> UUID:
    """An uploaded VCF file whose project has the analysis ClinVar file."""
    await upload_clinvar(annotation_service, project_id)
    return await upload_vcf(vcf_service, project_id)


@pytest.fixture
async def annotated(analysis_service: AnalysisService, vcf_file_id: UUID) -> UUID:
    await analysis_service.annotate(vcf_file_id, Assembly.GRCH38)
    return vcf_file_id


def test_match_key_ignores_chr_prefix_and_case() -> None:
    assert match_key("chr1", 5, "a", "g") == match_key("1", 5, "A", "G")


def test_match_key_maps_chr_m_to_mt() -> None:
    assert match_key("chrM", 5, "A", "G") == match_key("MT", 5, "A", "G")


def test_add_entries_keeps_first_entry_of_a_file() -> None:
    lookup: Lookup = {}
    file_id = uuid4()
    entries = [
        ClinVarEntry("1", 5, "A", "G", "BRCA1", "Pathogenic"),
        ClinVarEntry("1", 5, "A", "G", "BRCA1", "Benign"),
    ]

    added = add_entries(lookup, file_id, entries)

    assert added == 1
    hits = lookup[match_key("1", 5, "A", "G")]
    assert [hit.clinical_significance for hit in hits] == ["Pathogenic"]


def test_match_variants_returns_one_annotation_per_file() -> None:
    lookup: Lookup = {}
    files = uuid4(), uuid4()
    for file_id in files:
        add_entries(lookup, file_id, [ClinVarEntry("1", 5, "A", "G", "BRCA1", "Pathogenic")])

    rows = match_variants([VariantKey(7, "chr1", 5, "A", "G")], lookup)

    assert [(row.variant_id, row.annotation_file_id) for row in rows] == [(7, f) for f in files]


async def test_annotate_returns_counts(
    analysis_service: AnalysisService, vcf_file_id: UUID
) -> None:
    run = await analysis_service.annotate(vcf_file_id, Assembly.GRCH38)

    assert (run.annotation_files, run.entries, run.annotations, run.annotated_variants) == (
        1,
        4,
        4,
        4,
    )


async def test_annotate_assigns_gene_and_significance(
    analysis_service: AnalysisService, annotated: UUID
) -> None:
    variants = await analysis_service.list_variants(annotated, VariantQuery(), 50, 0)

    found = [
        (v.chrom, v.alt, [(a.gene, a.clinical_significance) for a in v.annotations])
        for v in variants
    ]
    assert found == [
        ("chr1", "G", [("BRCA1", "Pathogenic")]),
        ("chr2", "T", [("TP53", "Likely_pathogenic")]),
        ("chr2", "A", []),
        ("chr7", "T", [("BRCA2", "Pathogenic/Likely_pathogenic")]),
        ("chrX", "C", [("BRCA1", "Benign")]),
        ("chr9", None, []),
    ]


async def test_annotate_uses_requested_assembly(
    analysis_service: AnalysisService, vcf_file_id: UUID
) -> None:
    run = await analysis_service.annotate(vcf_file_id, Assembly.GRCH37)

    assert (run.entries, run.annotations) == (1, 1)


async def test_annotate_again_replaces_annotations(
    analysis_service: AnalysisService, annotated: UUID
) -> None:
    run = await analysis_service.annotate(annotated, Assembly.GRCH38)

    variants = await analysis_service.list_variants(annotated, VariantQuery(), 50, 0)
    assert run.annotations == sum(len(v.annotations) for v in variants) == 4


async def test_annotate_applies_every_annotation_file_of_the_project(
    analysis_service: AnalysisService,
    annotation_service: AnnotationFileService,
    project_id: UUID,
    vcf_file_id: UUID,
) -> None:
    extra = analysis_clinvar(simplified_row("1", 100, "A", "G", "BRCA1", "Likely benign"))
    await upload_clinvar(annotation_service, project_id, gzip.compress(extra), "clinvar.txt.gz")

    run = await analysis_service.annotate(vcf_file_id, Assembly.GRCH38)

    assert (run.annotation_files, run.annotations, run.annotated_variants) == (2, 5, 4)


async def test_annotate_without_annotation_files_logs_warning(
    analysis_service: AnalysisService,
    vcf_service: VcfFileService,
    project_id: UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    vcf_file_id = await upload_vcf(vcf_service, project_id)

    with caplog.at_level(logging.WARNING):
        run = await analysis_service.annotate(vcf_file_id, Assembly.GRCH38)

    assert run.annotations == 0
    assert "No annotation files" in caplog.text


async def test_annotate_warns_about_file_without_entries_of_the_assembly(
    analysis_service: AnalysisService,
    vcf_service: VcfFileService,
    annotation_service: AnnotationFileService,
    project_id: UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await upload_clinvar(
        annotation_service, project_id, analysis_clinvar(simplified_row("1", 1, "A", "G"))
    )
    vcf_file_id = await upload_vcf(vcf_service, project_id)

    with caplog.at_level(logging.WARNING):
        await analysis_service.annotate(vcf_file_id, Assembly.GRCH37)

    assert "Annotation file has no entries to match" in caplog.text


async def test_annotate_logs_ids_and_counts(
    analysis_service: AnalysisService, vcf_file_id: UUID, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        await analysis_service.annotate(vcf_file_id, Assembly.GRCH38)

    assert f"VCF file annotated vcf_file_id={vcf_file_id}" in caplog.text
    assert "annotations=4" in caplog.text


@pytest.mark.parametrize(
    "call",
    ["annotate", "list_variants", "high_risk_variants", "summarize"],
)
async def test_unknown_vcf_file_raises_not_found(
    analysis_service: AnalysisService, call: str
) -> None:
    calls = {
        "annotate": lambda i: analysis_service.annotate(i, Assembly.GRCH38),
        "list_variants": lambda i: analysis_service.list_variants(i, VariantQuery(), 50, 0),
        "high_risk_variants": lambda i: analysis_service.high_risk_variants(
            i, HighRiskQuery(), 50, 0
        ),
        "summarize": analysis_service.summarize,
    }

    with pytest.raises(VcfFileNotFoundError):
        await calls[call](uuid4())


async def test_list_variants_filters_by_significance(
    analysis_service: AnalysisService, annotated: UUID
) -> None:
    query = VariantQuery(significance="Likely pathogenic")

    variants = await analysis_service.list_variants(annotated, query, 50, 0)

    assert [(v.chrom, v.alt) for v in variants] == [("chr2", "T")]


async def test_list_variants_pages(analysis_service: AnalysisService, annotated: UUID) -> None:
    variants = await analysis_service.list_variants(annotated, VariantQuery(), 2, 1)

    assert [v.pos for v in variants] == [200, 200]


async def test_high_risk_variants_use_default_thresholds(
    analysis_service: AnalysisService, annotated: UUID
) -> None:
    variants = await analysis_service.high_risk_variants(annotated, HighRiskQuery(), 50, 0)

    assert [(v.chrom, v.pos) for v in variants] == [("chr7", 300)]


async def test_high_risk_variants_with_lower_thresholds(
    analysis_service: AnalysisService, annotated: UUID
) -> None:
    query = HighRiskQuery(min_qual=0, min_af=0)

    variants = await analysis_service.high_risk_variants(annotated, query, 50, 0)

    assert [(v.chrom, v.pos) for v in variants] == [("chr1", 100), ("chr7", 300)]


async def test_summary(analysis_service: AnalysisService, annotated: UUID) -> None:
    summary = await analysis_service.summarize(annotated)

    assert summary.total_variants == 6
    assert summary.quality.model_dump() == {
        "count": 4,
        "mean": 102.5,
        "median": 100.0,
        "min": 10.0,
        "max": 200.0,
    }
    assert [b.count for b in summary.allele_frequency.buckets] == [1, 1, 2, 0, 0, 1, 0, 0, 0, 0]
    assert summary.allele_frequency.missing == 1
    assert [(g.gene, g.variant_count) for g in summary.top_genes] == [
        ("BRCA1", 2),
        ("BRCA2", 1),
        ("TP53", 1),
    ]
    assert [(s.clinical_significance, s.variant_count) for s in summary.clinical_significance] == [
        ("Benign", 1),
        ("Likely_pathogenic", 1),
        ("Pathogenic", 1),
        ("Pathogenic/Likely_pathogenic", 1),
    ]


async def test_summary_buckets_cover_zero_to_one(
    analysis_service: AnalysisService, annotated: UUID
) -> None:
    buckets = (await analysis_service.summarize(annotated)).allele_frequency.buckets

    assert (buckets[0].lower, buckets[-1].upper, len(buckets)) == (0.0, 1.0, 10)


async def test_annotate_with_missing_file_keeps_previous_annotations(
    analysis_service: AnalysisService, storage: InMemoryFileStorage, annotated: UUID
) -> None:
    storage.objects.clear()

    with pytest.raises(FileStorageError):
        await analysis_service.annotate(annotated, Assembly.GRCH38)

    variants = await analysis_service.list_variants(annotated, VariantQuery(), 50, 0)
    assert sum(len(v.annotations) for v in variants) == 4
