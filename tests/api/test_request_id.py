import logging
import re

import pytest
from httpx import AsyncClient

from app.core.logging import REQUEST_ID_HEADER, RequestIdFilter
from tests.api.helpers import PROJECTS


async def test_response_carries_a_generated_request_id(client: AsyncClient) -> None:
    response = await client.get("/health")

    assert re.fullmatch(r"[0-9a-f]{32}", response.headers[REQUEST_ID_HEADER])


async def test_safe_request_id_from_client_is_kept(client: AsyncClient) -> None:
    response = await client.get("/health", headers={REQUEST_ID_HEADER: "trace-42.a_b"})

    assert response.headers[REQUEST_ID_HEADER] == "trace-42.a_b"


@pytest.mark.parametrize("sent", ["has space", "x" * 65, "line\\nbreak", ""])
async def test_unsafe_request_id_from_client_is_replaced(client: AsyncClient, sent: str) -> None:
    response = await client.get("/health", headers={REQUEST_ID_HEADER: sent})

    assert re.fullmatch(r"[0-9a-f]{32}", response.headers[REQUEST_ID_HEADER])


async def test_every_log_line_of_a_request_has_its_id(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.handler.addFilter(RequestIdFilter())
    with caplog.at_level(logging.INFO, logger="app"):
        response = await client.post(PROJECTS, json={"name": "BRCA", "lead_scientist": "R. F."})

    request_ids = {
        getattr(record, "request_id", None)
        for record in caplog.records
        if record.name.startswith("app")
    }
    assert len(caplog.records) >= 2  # the service line and the access line
    assert request_ids == {response.headers[REQUEST_ID_HEADER]}
