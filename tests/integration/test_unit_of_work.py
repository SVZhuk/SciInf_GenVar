"""get_session runs commit actions after a commit and rollback actions after a rollback."""

import io
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import Request
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.db.session import get_session
from app.db.unit_of_work import AfterCommit
from app.storage.files import InMemoryFileStorage, TransactionalFileStorage
from tests.samples import sha256_hex

pytestmark = pytest.mark.integration


def fake_request(engine: AsyncEngine) -> Request:
    state = SimpleNamespace(sessionmaker=async_sessionmaker(engine, expire_on_commit=False))
    return cast(Request, SimpleNamespace(app=SimpleNamespace(state=state)))


async def record(calls: list[str]) -> None:
    calls.append("ran")


async def test_actions_run_after_commit(engine: AsyncEngine) -> None:
    calls: list[str] = []
    after_commit = AfterCommit()
    after_commit.add(lambda: record(calls))

    async with asynccontextmanager(get_session)(fake_request(engine), after_commit):
        assert calls == []

    assert calls == ["ran"]


async def test_actions_skipped_on_rollback(engine: AsyncEngine) -> None:
    calls: list[str] = []
    after_commit = AfterCommit()
    after_commit.add(lambda: record(calls))

    with pytest.raises(RuntimeError):
        async with asynccontextmanager(get_session)(fake_request(engine), after_commit):
            raise RuntimeError("request failed")

    assert calls == []


async def put_then_fail_commit(
    engine: AsyncEngine, storage: InMemoryFileStorage, after_commit: AfterCommit
) -> None:
    async with asynccontextmanager(get_session)(fake_request(engine), after_commit) as session:
        await TransactionalFileStorage(storage, after_commit).put(
            "p1/a", io.BytesIO(b"x"), sha256_hex(b"x")
        )
        # A deferred constraint is checked at COMMIT, so the commit itself fails.
        await session.execute(
            text(
                "CREATE TEMP TABLE pending (id int UNIQUE DEFERRABLE INITIALLY DEFERRED) "
                "ON COMMIT DROP"
            )
        )
        await session.execute(text("INSERT INTO pending VALUES (1), (1)"))


async def test_failed_commit_removes_objects_written_by_the_request(engine: AsyncEngine) -> None:
    storage, after_commit = InMemoryFileStorage(), AfterCommit()

    with pytest.raises(IntegrityError):
        await put_then_fail_commit(engine, storage, after_commit)

    assert storage.objects == {}
