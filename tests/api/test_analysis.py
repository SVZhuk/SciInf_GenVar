from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient

from tests.api.helpers import PROJECTS, create_project, upload
from tests.samples import analysis_clinvar, analysis_vcf

ANALYSIS = "/api/v1/analysis/"


@pytest.fixture
async def vcf_id(client: AsyncClient) -> str:
    """A VCF file whose project has the analysis ClinVar file."""
    project_id = await create_project(client)
    await upload(client, f"{PROJECTS}{project_id}/annotation/", "clinvar.txt", analysis_clinvar())
    body = await upload(client, f"{PROJECTS}{project_id}/vcf/", "calls.vcf", analysis_vcf())
    vcf_file_id: str = body["vcf_file_id"]
    return vcf_file_id


@pytest.fixture
async def annotated(client: AsyncClient, vcf_id: str) -> str:
    response = await client.post(f"{ANALYSIS}{vcf_id}/annotate")
    assert response.status_code == 200, response.text
    return vcf_id


async def get_variants(
    client: AsyncClient, url: str, params: dict[str, float | str] | None = None
) -> list[dict[str, Any]]:
    response = await client.get(url, params=params)
    assert response.status_code == 200, response.text
    body: list[dict[str, Any]] = response.json()
    return body


async def test_annotate_returns_200_with_counts(client: AsyncClient, vcf_id: str) -> None:
    response = await client.post(f"{ANALYSIS}{vcf_id}/annotate")

    assert response.status_code == 200
    assert response.json() == {
        "vcf_file_id": vcf_id,
        "assembly": "GRCh38",
        "annotation_files": 1,
        "entries": 4,
        "annotations": 4,
        "annotated_variants": 4,
    }


async def test_annotate_accepts_assembly(client: AsyncClient, vcf_id: str) -> None:
    response = await client.post(f"{ANALYSIS}{vcf_id}/annotate", params={"assembly": "GRCh37"})

    assert response.json()["annotations"] == 1


async def test_annotate_rejects_unknown_assembly(client: AsyncClient, vcf_id: str) -> None:
    response = await client.post(f"{ANALYSIS}{vcf_id}/annotate", params={"assembly": "hg19"})

    assert response.status_code == 422


async def test_variants_include_annotations(client: AsyncClient, annotated: str) -> None:
    body = await get_variants(client, f"{ANALYSIS}{annotated}/variants")

    assert len(body) == 6
    assert body[0]["annotations"] == [
        {
            "annotation_file_id": body[0]["annotations"][0]["annotation_file_id"],
            "gene": "BRCA1",
            "clinical_significance": "Pathogenic",
        }
    ]


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"min_quality": 100}, [300, 400]),
        ({"max_quality": 50}, [100, 500]),
        ({"min_af": 0.2}, [100, 200, 300]),
        ({"max_af": 0.05}, [400]),
        ({"chrom": "chr2"}, [200, 200]),
        ({"gene": "BRCA1"}, [100, 400]),
        ({"significance": "Likely_pathogenic"}, [200]),
        ({"gene": "BRCA1", "min_quality": 100}, [400]),
        ({"limit": 2, "offset": 1}, [200, 200]),
    ],
)
async def test_variants_are_filtered(
    client: AsyncClient, annotated: str, params: dict[str, float | str], expected: list[int]
) -> None:
    body = await get_variants(client, f"{ANALYSIS}{annotated}/variants", params)

    assert [v["pos"] for v in body] == expected


async def test_variants_limit_above_maximum_returns_422(
    client: AsyncClient, annotated: str
) -> None:
    response = await client.get(f"{ANALYSIS}{annotated}/variants", params={"limit": 1001})

    assert response.status_code == 422


@pytest.mark.parametrize(
    "params",
    [
        {"min_quality": 50, "max_quality": 10},
        {"min_af": 0.5, "max_af": 0.1},
        {"min_af": 2},
        {"min_quality": "high"},
        {"offset": -1},
    ],
)
async def test_variants_reject_invalid_filters(
    client: AsyncClient, vcf_id: str, params: dict[str, Any]
) -> None:
    response = await client.get(f"{ANALYSIS}{vcf_id}/variants", params=params)

    assert response.status_code == 422


async def test_summary(client: AsyncClient, annotated: str) -> None:
    response = await client.get(f"{ANALYSIS}{annotated}/summary")

    assert response.status_code == 200
    body = response.json()
    assert body["total_variants"] == 6
    assert body["quality"] == {
        "count": 4,
        "mean": 102.5,
        "median": 100.0,
        "min": 10.0,
        "max": 200.0,
    }
    assert body["allele_frequency"]["buckets"][0] == {"lower": 0.0, "upper": 0.1, "count": 1}
    assert body["allele_frequency"]["missing"] == 1
    assert body["top_genes"][0] == {"gene": "BRCA1", "variant_count": 2}
    assert {s["clinical_significance"] for s in body["clinical_significance"]} == {
        "Benign",
        "Likely_pathogenic",
        "Pathogenic",
        "Pathogenic/Likely_pathogenic",
    }


async def test_high_risk_variants_default_thresholds(client: AsyncClient, annotated: str) -> None:
    body = await get_variants(client, f"{ANALYSIS}{annotated}/high-risk-variants")

    assert [(v["chrom"], v["pos"]) for v in body] == [("chr7", 300)]


async def test_high_risk_variants_custom_thresholds(client: AsyncClient, annotated: str) -> None:
    body = await get_variants(
        client, f"{ANALYSIS}{annotated}/high-risk-variants", {"min_qual": 0, "min_af": 0}
    )

    assert [v["pos"] for v in body] == [100, 300]


async def test_high_risk_variants_reject_invalid_af(client: AsyncClient, vcf_id: str) -> None:
    response = await client.get(f"{ANALYSIS}{vcf_id}/high-risk-variants", params={"min_af": 5})

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "annotate"),
        ("GET", "variants"),
        ("GET", "summary"),
        ("GET", "high-risk-variants"),
    ],
)
async def test_unknown_vcf_file_returns_404(client: AsyncClient, method: str, path: str) -> None:
    response = await client.request(method, f"{ANALYSIS}{uuid4()}/{path}")

    assert response.status_code == 404
    assert "VCF file" in response.json()["detail"]


@pytest.mark.parametrize("path", ["variants", "summary", "high-risk-variants"])
async def test_bad_vcf_id_returns_422(client: AsyncClient, path: str) -> None:
    response = await client.get(f"{ANALYSIS}not-a-uuid/{path}")

    assert response.status_code == 422
