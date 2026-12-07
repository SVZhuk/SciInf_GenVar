from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_annotation_file_service
from app.api.uploads import MULTIPART_OVERHEAD_BYTES
from app.core.config import Settings
from app.main import create_app
from app.services.annotation_file import AnnotationFileService
from app.storage.files import InMemoryFileStorage
from tests.api.helpers import PROJECTS, create_project, upload
from tests.samples import sample_clinvar, sha256_hex


def annotation_url(project_id: str) -> str:
    return f"{PROJECTS}{project_id}/annotation/"


async def test_upload_returns_201_with_metadata(client: AsyncClient) -> None:
    project_id = await create_project(client)

    body = await upload(client, annotation_url(project_id), "clinvar.txt", sample_clinvar())

    assert (body["column_format"], body["entry_count"]) == ("simplified", 1)
    assert set(body) == {
        "annotation_file_id",
        "project_id",
        "filename",
        "sha256",
        "column_format",
        "entry_count",
        "uploaded_at",
    }


async def test_upload_sets_location_of_new_file(client: AsyncClient) -> None:
    project_id = await create_project(client)

    response = await client.post(
        annotation_url(project_id), files={"file": ("clinvar.txt", sample_clinvar())}
    )

    location = response.headers["location"]
    assert location.endswith(f"{annotation_url(project_id)}{response.json()['annotation_file_id']}")
    assert (await client.get(location)).json() == response.json()


async def test_get_returns_file_metadata(client: AsyncClient) -> None:
    project_id = await create_project(client)
    uploaded = await upload(client, annotation_url(project_id), "clinvar.txt", sample_clinvar())

    response = await client.get(f"{annotation_url(project_id)}{uploaded['annotation_file_id']}")

    assert response.status_code == 200
    assert response.json() == uploaded


async def test_get_unknown_file_returns_404(client: AsyncClient) -> None:
    project_id = await create_project(client)

    response = await client.get(f"{annotation_url(project_id)}{uuid4()}")

    assert response.status_code == 404


async def test_upload_unknown_project_returns_404(client: AsyncClient) -> None:
    files = {"file": ("clinvar.txt", sample_clinvar())}

    response = await client.post(annotation_url(str(uuid4())), files=files)

    assert response.status_code == 404


async def test_upload_bad_extension_returns_422(client: AsyncClient) -> None:
    project_id = await create_project(client)

    response = await client.post(
        annotation_url(project_id), files={"file": ("clinvar.csv", sample_clinvar())}
    )

    assert response.status_code == 422


async def test_upload_invalid_format_returns_422(client: AsyncClient) -> None:
    project_id = await create_project(client)

    response = await client.post(
        annotation_url(project_id), files={"file": ("clinvar.txt", b"a\tb\n1\t2\n")}
    )

    assert response.status_code == 422


async def test_list_returns_uploaded_files(client: AsyncClient) -> None:
    project_id = await create_project(client)
    uploaded = await upload(client, annotation_url(project_id), "clinvar.txt", sample_clinvar())

    response = await client.get(annotation_url(project_id))

    assert response.status_code == 200
    assert response.json() == [uploaded]


async def test_list_unknown_project_returns_404(client: AsyncClient) -> None:
    response = await client.get(annotation_url(str(uuid4())))

    assert response.status_code == 404


async def test_delete_returns_204(client: AsyncClient) -> None:
    project_id = await create_project(client)
    uploaded = await upload(client, annotation_url(project_id), "clinvar.txt", sample_clinvar())

    response = await client.delete(f"{annotation_url(project_id)}{uploaded['annotation_file_id']}")

    assert response.status_code == 204
    assert (await client.get(annotation_url(project_id))).json() == []


async def test_delete_unknown_file_returns_404(client: AsyncClient) -> None:
    project_id = await create_project(client)

    response = await client.delete(f"{annotation_url(project_id)}{uuid4()}")

    assert response.status_code == 404


async def test_upload_without_file_returns_422(client: AsyncClient) -> None:
    project_id = await create_project(client)

    response = await client.post(annotation_url(project_id))

    assert response.status_code == 422


async def test_upload_too_large_returns_413(
    settings: Settings, annotation_service: AnnotationFileService
) -> None:
    app = create_app(settings.model_copy(update={"max_upload_bytes": 10}))
    app.dependency_overrides[get_annotation_file_service] = lambda: annotation_service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            annotation_url(str(uuid4())), files={"file": ("clinvar.txt", b"x" * 11)}
        )

    assert response.status_code == 413


async def test_delete_in_unknown_project_returns_404(client: AsyncClient) -> None:
    response = await client.delete(f"{annotation_url(str(uuid4()))}{uuid4()}")

    assert response.status_code == 404


async def test_list_pages_files(client: AsyncClient) -> None:
    project_id = await create_project(client)
    await upload(client, annotation_url(project_id), "a.txt", sample_clinvar())
    second = await upload(client, annotation_url(project_id), "b.txt", sample_clinvar())

    response = await client.get(annotation_url(project_id), params={"limit": 1, "offset": 1})

    assert response.json() == [second]


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 1001}, {"offset": -1}])
async def test_list_invalid_page_returns_422(client: AsyncClient, params: dict[str, int]) -> None:
    project_id = await create_project(client)

    response = await client.get(annotation_url(project_id), params=params)

    assert response.status_code == 422


async def test_same_file_uploaded_twice_is_stored_twice(
    client: AsyncClient, storage: InMemoryFileStorage
) -> None:
    project_id = await create_project(client)

    first = await upload(client, annotation_url(project_id), "a.txt", sample_clinvar())
    second = await upload(client, annotation_url(project_id), "a.txt", sample_clinvar())

    assert first["annotation_file_id"] != second["annotation_file_id"]
    assert len(storage.objects) == 2


async def test_announced_oversized_body_is_rejected_before_parsing(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"max_upload_bytes": 10}))
    body = b"x" * (MULTIPART_OVERHEAD_BYTES + 11)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            annotation_url(str(uuid4())), files={"file": ("clinvar.txt", body)}
        )

    assert response.status_code == 413


async def test_upload_with_matching_checksum_returns_it(client: AsyncClient) -> None:
    project_id = await create_project(client)
    digest = sha256_hex(sample_clinvar())

    body = await upload(client, annotation_url(project_id), "clinvar.txt", sample_clinvar(), digest)

    assert body["sha256"] == digest


async def test_upload_with_wrong_checksum_returns_422_and_keeps_nothing(
    client: AsyncClient,
) -> None:
    project_id = await create_project(client)

    response = await client.post(
        annotation_url(project_id),
        files={"file": ("clinvar.txt", sample_clinvar())},
        headers={"X-Checksum-SHA256": "0" * 64},
    )

    assert response.status_code == 422
    assert (await client.get(annotation_url(project_id))).json() == []


async def test_upload_with_malformed_checksum_returns_422(client: AsyncClient) -> None:
    project_id = await create_project(client)

    response = await client.post(
        annotation_url(project_id),
        files={"file": ("clinvar.txt", sample_clinvar())},
        headers={"X-Checksum-SHA256": "not-a-digest"},
    )

    assert response.status_code == 422
