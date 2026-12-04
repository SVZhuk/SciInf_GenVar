import logging

import pytest
from httpx import AsyncClient

from app.core.config import Settings
from app.core.logging import MAX_PAYLOAD_LOG_CHARS, REQUEST_ID_HEADER
from tests.api.helpers import PROJECTS, create_project
from tests.samples import sample_vcf

PROJECT = {"name": "BRCA", "lead_scientist": "R. F."}


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The shared settings with the dev payload log switched on."""
    return settings.model_copy(update={"log_payloads": True})


@pytest.fixture
def payload_logs(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.DEBUG, logger="app.payload")
    return caplog


def payload_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.name == "app.payload"]


async def test_json_request_body_is_logged(
    client: AsyncClient, payload_logs: pytest.LogCaptureFixture
) -> None:
    await client.post(PROJECTS, json=PROJECT)

    assert any(
        "Request body" in message and "BRCA" in message
        for message in payload_messages(payload_logs)
    )


async def test_json_response_body_is_logged(
    client: AsyncClient, payload_logs: pytest.LogCaptureFixture
) -> None:
    response = await client.post(PROJECTS, json=PROJECT)

    project_id = response.json()["project_id"]
    assert any(
        "Response body" in message and project_id in message
        for message in payload_messages(payload_logs)
    )


async def test_logged_response_reaches_client_unchanged(
    client: AsyncClient, payload_logs: pytest.LogCaptureFixture
) -> None:
    response = await client.post(PROJECTS, json=PROJECT)

    assert response.status_code == 201
    assert response.json()["name"] == "BRCA"
    assert REQUEST_ID_HEADER in response.headers


async def test_long_request_body_is_truncated(
    client: AsyncClient, payload_logs: pytest.LogCaptureFixture
) -> None:
    await client.post(PROJECTS, json={"name": "x" * (MAX_PAYLOAD_LOG_CHARS * 2)})

    request_message = next(
        message for message in payload_messages(payload_logs) if "Request body" in message
    )
    assert len(request_message) < MAX_PAYLOAD_LOG_CHARS + 100


async def test_uploaded_file_content_is_not_logged(
    client: AsyncClient, payload_logs: pytest.LogCaptureFixture
) -> None:
    project_id = await create_project(client)

    response = await client.post(
        f"{PROJECTS}{project_id}/vcf/", files={"file": ("a.vcf", sample_vcf())}
    )

    assert response.status_code == 201
    assert not any("#CHROM" in message for message in payload_messages(payload_logs))
