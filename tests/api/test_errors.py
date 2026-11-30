import logging
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.core.logging import REQUEST_ID_HEADER, RequestIdFilter
from app.main import create_app

BOOM = "/boom"


async def _boom() -> None:
    raise RuntimeError("secret internal detail")


@pytest_asyncio.fixture
async def failing_client(settings: Settings) -> AsyncIterator[AsyncClient]:
    """App with one route that raises an unmapped error, returned as a response, not raised."""
    app = create_app(settings)
    app.add_api_route(BOOM, _boom)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_unexpected_error_returns_generic_500(failing_client: AsyncClient) -> None:
    response = await failing_client.get(BOOM)

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}


async def test_unexpected_error_is_logged_with_traceback(
    failing_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR, logger="app.api.errors"):
        await failing_client.get(BOOM)

    record = next(r for r in caplog.records if r.name == "app.api.errors")
    assert record.getMessage() == f"Unhandled error on GET {BOOM}"
    assert record.exc_info is not None


async def test_unexpected_error_keeps_the_request_id(
    failing_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.handler.addFilter(RequestIdFilter())
    with caplog.at_level(logging.ERROR, logger="app.api.errors"):
        response = await failing_client.get(BOOM, headers={REQUEST_ID_HEADER: "trace-500"})

    record = next(r for r in caplog.records if r.name == "app.api.errors")
    assert response.headers[REQUEST_ID_HEADER] == "trace-500"
    assert getattr(record, "request_id", None) == "trace-500"
