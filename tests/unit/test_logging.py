import logging
from collections.abc import Iterator

import pytest

from app.core.config import Settings
from app.core.logging import configure_logging, log_payloads
from app.main import create_app

SQL_LOGGER = logging.getLogger("sqlalchemy.engine")


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """Undo the global changes configure_logging makes, so other tests see the defaults."""
    loggers = [logging.getLogger(), SQL_LOGGER, logging.getLogger("app.payload")]
    handlers, levels = logging.getLogger().handlers[:], [logger.level for logger in loggers]
    yield
    logging.getLogger().handlers[:] = handlers
    for logger, level in zip(loggers, levels, strict=True):
        logger.setLevel(level)


@pytest.mark.usefixtures("restore_logging")
def test_sql_logging_is_off_by_default(settings: Settings) -> None:
    configure_logging(settings)

    assert not SQL_LOGGER.isEnabledFor(logging.INFO)


@pytest.mark.usefixtures("restore_logging")
def test_sql_switch_logs_statements_at_info(settings: Settings) -> None:
    configure_logging(settings.model_copy(update={"log_sql": True}))

    assert SQL_LOGGER.isEnabledFor(logging.INFO)


def test_payload_middleware_is_not_registered_by_default(settings: Settings) -> None:
    app = create_app(settings)

    assert all(m.kwargs.get("dispatch") is not log_payloads for m in app.user_middleware)
