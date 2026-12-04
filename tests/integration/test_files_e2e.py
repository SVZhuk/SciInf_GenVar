"""Full stack against Postgres: upload, read and delete files, then delete the project."""

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app.storage.files import InMemoryFileStorage
from tests.samples import (
    VCF_RECORDS,
    analysis_clinvar,
    analysis_vcf,
    sample_clinvar,
    sample_vcf,
    sha256_hex,
    vcf_text,
)

pytestmark = pytest.mark.integration

PROJECTS = "/api/v1/projects/"


async def test_file_lifecycle(e2e_client: AsyncClient, storage: InMemoryFileStorage) -> None:
    payload = {"name": f"e2e-{uuid4()}", "lead_scientist": "Rosalind Franklin"}
    project_id = (await e2e_client.post(PROJECTS, json=payload)).json()["project_id"]
    base = f"{PROJECTS}{project_id}"

    vcf = await e2e_client.post(f"{base}/vcf/", files={"file": ("calls.vcf", sample_vcf())})
    annotation = await e2e_client.post(
        f"{base}/annotation/", files={"file": ("clinvar.txt", sample_clinvar())}
    )
    assert (vcf.status_code, annotation.status_code) == (201, 201)
    detail = await e2e_client.get(f"{base}/vcf/{vcf.json()['vcf_file_id']}")
    assert len(detail.json()["variants"]) == 3
    assert len(storage.objects) == 2

    deleted = await e2e_client.delete(base)

    assert deleted.status_code == 204
    assert storage.objects == {}
    assert (await e2e_client.get(f"{base}/vcf/")).status_code == 404


@pytest_asyncio.fixture
async def project_url(e2e_client: AsyncClient) -> AsyncIterator[str]:
    """A committed project, deleted afterwards so other tests see an empty table."""
    payload = {"name": f"e2e-{uuid4()}", "lead_scientist": "Rosalind Franklin"}
    url = f"{PROJECTS}{(await e2e_client.post(PROJECTS, json=payload)).json()['project_id']}"
    yield url
    await e2e_client.delete(url)


async def test_reference_only_and_repeated_lines_are_stored(
    e2e_client: AsyncClient, project_url: str
) -> None:
    record = "chr1\t100\t.\tA\t.\t.\t.\t."
    data = vcf_text(record, record).encode()

    vcf = await e2e_client.post(f"{project_url}/vcf/", files={"file": ("ref.vcf", data)})

    assert vcf.json()["variant_count"] == 2
    detail = await e2e_client.get(f"{project_url}/vcf/{vcf.json()['vcf_file_id']}")
    assert [(v["alt"], v["af"]) for v in detail.json()["variants"]] == [(None, None), (None, None)]


async def test_invalid_line_after_a_stored_batch_leaves_no_rows(
    e2e_client: AsyncClient,
    project_url: str,
    storage: InMemoryFileStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.services.vcf_file.VARIANT_BATCH_SIZE", 1)
    data = vcf_text(*VCF_RECORDS, "chr3\t300\t.\tA\tG\tbad\t.\t.").encode()

    response = await e2e_client.post(f"{project_url}/vcf/", files={"file": ("a.vcf", data)})

    assert response.status_code == 422
    assert (await e2e_client.get(f"{project_url}/vcf/")).json() == []
    assert storage.objects == {}


async def test_analysis_lifecycle(e2e_client: AsyncClient, project_url: str) -> None:
    await e2e_client.post(
        f"{project_url}/annotation/", files={"file": ("clinvar.txt", analysis_clinvar())}
    )
    vcf = await e2e_client.post(
        f"{project_url}/vcf/", files={"file": ("calls.vcf", analysis_vcf())}
    )
    analysis = f"/api/v1/analysis/{vcf.json()['vcf_file_id']}"

    first = await e2e_client.post(f"{analysis}/annotate")
    again = await e2e_client.post(f"{analysis}/annotate")

    assert (first.json()["annotations"], again.json()["annotations"]) == (4, 4)
    pathogenic = await e2e_client.get(f"{analysis}/variants", params={"significance": "Pathogenic"})
    assert [v["pos"] for v in pathogenic.json()] == [100]
    summary = (await e2e_client.get(f"{analysis}/summary")).json()
    assert (summary["total_variants"], summary["quality"]["median"]) == (6, 100.0)
    high_risk = await e2e_client.get(f"{analysis}/high-risk-variants")
    assert [v["pos"] for v in high_risk.json()] == [300]


async def test_sha256_is_persisted(e2e_client: AsyncClient, project_url: str) -> None:
    digest = sha256_hex(sample_vcf())
    vcf = await e2e_client.post(
        f"{project_url}/vcf/",
        files={"file": ("calls.vcf", sample_vcf())},
        headers={"X-Checksum-SHA256": digest},
    )

    detail = await e2e_client.get(f"{project_url}/vcf/{vcf.json()['vcf_file_id']}")

    assert detail.json()["sha256"] == digest


async def test_checksum_mismatch_leaves_no_row_or_object(
    e2e_client: AsyncClient, project_url: str, storage: InMemoryFileStorage
) -> None:
    response = await e2e_client.post(
        f"{project_url}/vcf/",
        files={"file": ("calls.vcf", sample_vcf())},
        headers={"X-Checksum-SHA256": "0" * 64},
    )

    assert response.status_code == 422
    assert (await e2e_client.get(f"{project_url}/vcf/")).json() == []
    assert storage.objects == {}
