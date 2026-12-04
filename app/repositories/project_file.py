"""Data access shared by every file type stored inside a project."""

from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import Select, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ProjectNotFoundError
from app.models.project_file import ProjectFileMixin

FOREIGN_KEY_VIOLATION_SQLSTATE = "23503"


def _is_missing_project(exc: IntegrityError) -> bool:
    """project_id is the only foreign key of a file row."""
    return getattr(exc.orig, "sqlstate", None) == FOREIGN_KEY_VIOLATION_SQLSTATE


class ProjectFileRepository[M: ProjectFileMixin](Protocol):
    """Persistence of files that belong to a project."""

    async def list_for_project(self, project_id: UUID, limit: int, offset: int) -> list[M]:
        """Return a page of the files of a project, oldest first."""
        ...

    async def list_all_for_project(self, project_id: UUID) -> list[M]:
        """Return every file of a project, oldest first."""
        ...

    async def get_by_id(self, file_id: UUID) -> M | None:
        """Return a file by its id alone, or None if it does not exist."""
        ...

    async def get(self, project_id: UUID, file_id: UUID) -> M | None:
        """Return a file of a project, or None if it does not exist."""
        ...

    async def delete(self, item: M) -> bool:
        """Delete a file and report whether it existed."""
        ...


class SqlAlchemyProjectFileRepository[M: ProjectFileMixin]:
    """File repository backed by the database."""

    model: type[M]

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_for_project(self, project_id: UUID, limit: int, offset: int) -> list[M]:
        """Return a page of the files of a project, oldest first."""
        result = await self._session.scalars(
            self._for_project(project_id).limit(limit).offset(offset)
        )
        return list(result)

    async def list_all_for_project(self, project_id: UUID) -> list[M]:
        """Return every file of a project, oldest first."""
        return list(await self._session.scalars(self._for_project(project_id)))

    async def get_by_id(self, file_id: UUID) -> M | None:
        """Return a file by its id alone, or None if it does not exist."""
        return await self._session.get(self.model, file_id)

    async def get(self, project_id: UUID, file_id: UUID) -> M | None:
        """Return a file of a project, or None if it does not exist."""
        return await self._session.scalar(
            select(self.model).where(
                self.model.file_id == file_id, self.model.project_id == project_id
            )
        )

    async def delete(self, item: M) -> bool:
        """False if the row is already gone (a concurrent request deleted it first)."""
        deleted = await self._session.scalar(
            delete(self.model)
            .where(self.model.file_id == item.file_id)
            .returning(self.model.file_id)
        )
        return deleted is not None

    def _for_project(self, project_id: UUID) -> Select[M]:
        return (
            select(self.model)
            .where(self.model.project_id == project_id)
            .order_by(self.model.uploaded_at, self.model.file_id)
        )

    async def _insert(self, item: M) -> None:
        """The project can be deleted between the service's check and this insert."""
        self._session.add(item)
        try:
            await self._session.flush()
        except IntegrityError as exc:
            if _is_missing_project(exc):
                raise ProjectNotFoundError(item.project_id) from exc
            raise


class InMemoryProjectFileRepository[M: ProjectFileMixin]:
    """Files indexed by project then id: lookups and deletes are O(1)."""

    def __init__(self) -> None:
        self._files: dict[UUID, dict[UUID, M]] = {}
        self._by_id: dict[UUID, M] = {}

    async def list_for_project(self, project_id: UUID, limit: int, offset: int) -> list[M]:
        """Return a page of the files of a project, in upload order."""
        return (await self.list_all_for_project(project_id))[offset : offset + limit]

    async def list_all_for_project(self, project_id: UUID) -> list[M]:
        """Return every file of a project, in upload order."""
        return list(self._files.get(project_id, {}).values())

    async def get_by_id(self, file_id: UUID) -> M | None:
        """Return a file by its id alone, or None if it does not exist."""
        return self._by_id.get(file_id)

    async def get(self, project_id: UUID, file_id: UUID) -> M | None:
        """Return a file of a project, or None if it does not exist."""
        return self._files.get(project_id, {}).get(file_id)

    async def delete(self, item: M) -> bool:
        """Delete a file and report whether it existed."""
        self._by_id.pop(item.file_id, None)
        return self._files.get(item.project_id, {}).pop(item.file_id, None) is not None

    def _insert(self, item: M) -> None:
        item.uploaded_at = datetime.now(UTC)
        self._files.setdefault(item.project_id, {})[item.file_id] = item
        self._by_id[item.file_id] = item
