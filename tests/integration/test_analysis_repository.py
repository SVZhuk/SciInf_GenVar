"""SQL analysis repository against Postgres: filters, aggregates, replace and cascades."""

from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AnnotationFileModel, AnnotationModel, VcfFileModel
from app.parsers.clinvar import ClinVarFormat
from app.parsers.vcf import ParsedVariant
from app.repositories.analysis import NewAnnotation, SqlAlchemyAnalysisRepository, VariantFilter
from app.repositories.annotation_file import SqlAlchemyAnnotationFileRepository
from app.repositories.project import SqlAlchemyProjectRepository
from app.repositories.vcf_file import SqlAlchemyVcfFileRepository
from app.schemas.project import ProjectCreate

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class Seeded:
    vcf_file_id: UUID
    annotation_file_id: UUID
    ids: list[int]  # variant ids in insert order


def variant(chrom: str, pos: int, qual: float | None, af: float | None) -> ParsedVariant:
    return ParsedVariant(chrom, pos, None, "A", "G", qual, None, af, {})


@pytest.fixture
def analysis(session: AsyncSession) -> SqlAlchemyAnalysisRepository:
    return SqlAlchemyAnalysisRepository(session)


@pytest.fixture
async def seeded(session: AsyncSession, analysis: SqlAlchemyAnalysisRepository) -> Seeded:
    """Four variants; the first two annotated, the first with two genes from two files."""
    project = await SqlAlchemyProjectRepository(session).add(
        ProjectCreate(name="BRCA", lead_scientist="R. Franklin")
    )
    vcf_files = SqlAlchemyVcfFileRepository(session)
    vcf_file = await vcf_files.add(
        VcfFileModel(
            vcf_file_id=uuid4(),
            project_id=project.project_id,
            filename="calls.vcf",
            s3_key=f"{uuid4()}.vcf",
            sample_count=0,
            variant_count=4,
        )
    )
    await vcf_files.add_variants(
        vcf_file.vcf_file_id,
        [
            variant("chr1", 1, 10, 0.5),
            variant("chr2", 2, 50, None),
            variant("chr1", 3, None, 0.05),
            variant("chr3", 4, 90, 1.0),
        ],
    )
    annotation_files = SqlAlchemyAnnotationFileRepository(session)
    file_ids = []
    for _ in range(2):
        annotation_file = await annotation_files.add(
            AnnotationFileModel(
                annotation_file_id=uuid4(),
                project_id=project.project_id,
                filename="clinvar.txt",
                s3_key=f"{uuid4()}.txt",
                column_format=ClinVarFormat.SIMPLIFIED,
                entry_count=1,
            )
        )
        file_ids.append(annotation_file.annotation_file_id)
    ids = [key.variant_id for key in await analysis.variant_keys(vcf_file.vcf_file_id, 0, 10)]
    await analysis.add_annotations(
        [
            NewAnnotation(ids[0], file_ids[0], "BRCA1", "Pathogenic"),
            NewAnnotation(ids[0], file_ids[1], "TP53", "Benign"),
            NewAnnotation(ids[1], file_ids[0], "BRCA1", "Likely_pathogenic"),
        ]
    )
    return Seeded(vcf_file.vcf_file_id, file_ids[0], ids)


async def found(
    analysis: SqlAlchemyAnalysisRepository, seeded: Seeded, where: VariantFilter
) -> list[int]:
    items = await analysis.query_variants(seeded.vcf_file_id, where, 50, 0)
    return [seeded.ids.index(item.variant.variant_id) for item in items]


async def count_annotations(session: AsyncSession) -> int:
    return await session.scalar(select(func.count()).select_from(AnnotationModel)) or 0


async def test_variant_keys_page_after_id(
    analysis: SqlAlchemyAnalysisRepository, seeded: Seeded
) -> None:
    keys = await analysis.variant_keys(seeded.vcf_file_id, seeded.ids[0], 2)

    assert [key.variant_id for key in keys] == seeded.ids[1:3]


@pytest.mark.parametrize(
    ("where", "expected"),
    [
        (VariantFilter(), [0, 1, 2, 3]),
        (VariantFilter(min_quality=50), [1, 3]),
        (VariantFilter(max_quality=50), [0, 1]),
        (VariantFilter(min_af=0.5), [0, 3]),
        (VariantFilter(max_af=0.1), [2]),
        (VariantFilter(chrom="chr1"), [0, 2]),
        (VariantFilter(gene="BRCA1"), [0, 1]),
        (VariantFilter(significances=frozenset({"Likely_pathogenic"})), [1]),
        (VariantFilter(gene="TP53", significances=frozenset({"Pathogenic"})), []),
        (VariantFilter(gene="BRCA1", min_quality=20), [1]),
    ],
)
async def test_query_variants_filters(
    analysis: SqlAlchemyAnalysisRepository,
    seeded: Seeded,
    where: VariantFilter,
    expected: list[int],
) -> None:
    assert await found(analysis, seeded, where) == expected


async def test_query_variants_returns_all_annotations_of_a_variant(
    analysis: SqlAlchemyAnalysisRepository, seeded: Seeded
) -> None:
    (item, *_) = await analysis.query_variants(seeded.vcf_file_id, VariantFilter(), 1, 0)

    assert [a.gene for a in item.annotations] == ["BRCA1", "TP53"]


async def test_quality_stats(analysis: SqlAlchemyAnalysisRepository, seeded: Seeded) -> None:
    stats = await analysis.quality_stats(seeded.vcf_file_id)

    assert stats.model_dump() == {
        "count": 3,
        "mean": 50.0,
        "median": 50.0,
        "min": 10.0,
        "max": 90.0,
    }


async def test_quality_stats_of_unknown_file(analysis: SqlAlchemyAnalysisRepository) -> None:
    stats = await analysis.quality_stats(uuid4())

    assert (stats.count, stats.mean, stats.median, stats.min) == (0, None, None, None)


async def test_af_histogram_puts_one_in_last_bucket(
    analysis: SqlAlchemyAnalysisRepository, seeded: Seeded
) -> None:
    assert await analysis.af_histogram(seeded.vcf_file_id, 10) == {5: 1, None: 1, 0: 1, 9: 1}


async def test_top_genes_count_distinct_variants(
    analysis: SqlAlchemyAnalysisRepository, seeded: Seeded
) -> None:
    genes = await analysis.top_genes(seeded.vcf_file_id, 10)

    assert [(g.gene, g.variant_count) for g in genes] == [("BRCA1", 2), ("TP53", 1)]


async def test_significance_counts(analysis: SqlAlchemyAnalysisRepository, seeded: Seeded) -> None:
    counts = await analysis.significance_counts(seeded.vcf_file_id)

    assert [(c.clinical_significance, c.variant_count) for c in counts] == [
        ("Benign", 1),
        ("Likely_pathogenic", 1),
        ("Pathogenic", 1),
    ]


async def test_delete_annotations_returns_count(
    analysis: SqlAlchemyAnalysisRepository, seeded: Seeded, session: AsyncSession
) -> None:
    assert await analysis.delete_annotations(seeded.vcf_file_id) == 3
    assert await count_annotations(session) == 0


async def test_deleting_annotation_file_cascades_to_annotations(
    seeded: Seeded, session: AsyncSession
) -> None:
    repository = SqlAlchemyAnnotationFileRepository(session)
    annotation_file = await repository.get_by_id(seeded.annotation_file_id)
    assert annotation_file is not None

    await repository.delete(annotation_file)

    assert await count_annotations(session) == 1


async def test_deleting_vcf_file_cascades_to_annotations(
    seeded: Seeded, session: AsyncSession
) -> None:
    repository = SqlAlchemyVcfFileRepository(session)
    vcf_file = await repository.get_by_id(seeded.vcf_file_id)
    assert vcf_file is not None

    await repository.delete(vcf_file)

    assert await count_annotations(session) == 0


async def test_list_all_for_project_returns_every_file(
    seeded: Seeded, session: AsyncSession
) -> None:
    repository = SqlAlchemyAnnotationFileRepository(session)
    annotation_file = await repository.get_by_id(seeded.annotation_file_id)
    assert annotation_file is not None

    files = await repository.list_all_for_project(annotation_file.project_id)

    assert len(files) == 2


async def test_lock_vcf_file_allows_replace_in_same_transaction(
    analysis: SqlAlchemyAnalysisRepository, seeded: Seeded
) -> None:
    await analysis.lock_vcf_file(seeded.vcf_file_id)

    assert await analysis.delete_annotations(seeded.vcf_file_id) == 3
