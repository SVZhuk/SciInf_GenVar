from uuid import UUID, uuid4

import pytest

from app.models import VcfFileModel
from app.parsers.vcf import ParsedVariant
from app.repositories.analysis import InMemoryAnalysisRepository, NewAnnotation, VariantFilter
from app.repositories.vcf_file import InMemoryVcfFileRepository

FILE_ID = uuid4()


def variant(
    chrom: str, qual: float | None, af: float | None, alt: str | None = "G"
) -> ParsedVariant:
    return ParsedVariant(chrom, 1, None, "A", alt, qual, None, af, {})


@pytest.fixture
async def vcf_file_id(vcf_repository: InMemoryVcfFileRepository) -> UUID:
    vcf_file = VcfFileModel(
        vcf_file_id=uuid4(),
        project_id=uuid4(),
        filename="calls.vcf",
        s3_key="calls.vcf",
        sample_count=0,
        variant_count=4,
    )
    await vcf_repository.add(vcf_file)
    await vcf_repository.add_variants(
        vcf_file.vcf_file_id,
        [
            variant("chr1", 10, 0.5),
            variant("chr2", 50, None),
            variant("chr1", None, 0.05),
            variant("chr3", 90, 1.0, alt=None),
        ],
    )
    return vcf_file.vcf_file_id


async def variant_ids(
    repository: InMemoryAnalysisRepository, vcf_file_id: UUID, where: VariantFilter
) -> list[int]:
    found = await repository.query_variants(vcf_file_id, where, 50, 0)
    return [item.variant.variant_id for item in found]


async def test_variant_keys_skip_reference_only_variants(
    analysis_repository: InMemoryAnalysisRepository, vcf_file_id: UUID
) -> None:
    keys = await analysis_repository.variant_keys(vcf_file_id, 0, 50)

    assert [key.variant_id for key in keys] == [1, 2, 3]


async def test_variant_keys_page_after_id(
    analysis_repository: InMemoryAnalysisRepository, vcf_file_id: UUID
) -> None:
    keys = await analysis_repository.variant_keys(vcf_file_id, 1, 1)

    assert [key.variant_id for key in keys] == [2]


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        (VariantFilter(), [1, 2, 3, 4]),
        (VariantFilter(min_quality=50), [2, 4]),
        (VariantFilter(max_quality=50), [1, 2]),
        (VariantFilter(min_af=0.5), [1, 4]),
        (VariantFilter(max_af=0.1), [3]),
        (VariantFilter(chrom="chr1"), [1, 3]),
        (VariantFilter(chrom="chr1", min_quality=1), [1]),
    ],
)
async def test_query_variants_filters_variant_columns(
    analysis_repository: InMemoryAnalysisRepository,
    vcf_file_id: UUID,
    where: VariantFilter,
    expected: list[int],
) -> None:
    assert await variant_ids(analysis_repository, vcf_file_id, where) == expected


async def test_gene_and_significance_must_hold_on_one_annotation(
    analysis_repository: InMemoryAnalysisRepository, vcf_file_id: UUID
) -> None:
    await analysis_repository.add_annotations(
        [
            NewAnnotation(1, FILE_ID, "BRCA1", "Benign"),
            NewAnnotation(1, uuid4(), "TP53", "Pathogenic"),
            NewAnnotation(2, FILE_ID, "BRCA1", "Pathogenic"),
        ]
    )
    where = VariantFilter(gene="BRCA1", significances=frozenset({"Pathogenic"}))

    assert await variant_ids(analysis_repository, vcf_file_id, where) == [2]


async def test_delete_annotations_returns_count(
    analysis_repository: InMemoryAnalysisRepository, vcf_file_id: UUID
) -> None:
    await analysis_repository.add_annotations(
        [NewAnnotation(1, FILE_ID, "BRCA1", None), NewAnnotation(2, FILE_ID, None, None)]
    )

    assert await analysis_repository.delete_annotations(vcf_file_id) == 2
    assert await analysis_repository.delete_annotations(vcf_file_id) == 0


async def test_quality_stats_of_file_without_variants(
    analysis_repository: InMemoryAnalysisRepository,
) -> None:
    stats = await analysis_repository.quality_stats(uuid4())

    assert (stats.count, stats.mean, stats.median) == (0, None, None)


async def test_af_histogram_puts_one_in_last_bucket(
    analysis_repository: InMemoryAnalysisRepository, vcf_file_id: UUID
) -> None:
    histogram = await analysis_repository.af_histogram(vcf_file_id, 10)

    assert histogram == {5: 1, None: 1, 0: 1, 9: 1}


async def test_top_genes_count_distinct_variants_and_are_limited(
    analysis_repository: InMemoryAnalysisRepository, vcf_file_id: UUID
) -> None:
    await analysis_repository.add_annotations(
        [
            NewAnnotation(1, FILE_ID, "TP53", None),
            NewAnnotation(1, uuid4(), "TP53", None),
            NewAnnotation(2, FILE_ID, "BRCA1", None),
            NewAnnotation(3, FILE_ID, "BRCA1", None),
        ]
    )

    genes = await analysis_repository.top_genes(vcf_file_id, 1)

    assert [(g.gene, g.variant_count) for g in genes] == [("BRCA1", 2)]
