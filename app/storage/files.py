"""File storage behind one Protocol: S3 in the running app, a dict in tests."""

import asyncio
import base64
import hashlib
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import TYPE_CHECKING, BinaryIO, Protocol
from uuid import UUID

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings
from app.core.exceptions import FileStorageError
from app.db.unit_of_work import AfterCommit

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client  # type stubs are a dev dependency
    from mypy_boto3_s3.type_defs import ObjectIdentifierTypeDef

logger = logging.getLogger(__name__)


def project_prefix(project_id: UUID) -> str:
    """Return the key prefix shared by every file of a project."""
    return f"projects/{project_id}/"


def object_key(project_id: UUID, kind: str, file_id: UUID, extension: str) -> str:
    """Server-built key; the client filename never becomes part of it."""
    return f"{project_prefix(project_id)}{kind}/{file_id}{extension}"


class FileStorage(Protocol):
    """Object store operations the services need."""

    async def put(self, key: str, file: BinaryIO, sha256: str) -> None:
        """Store a binary file, read from its start, if its content matches the SHA-256 hex digest.

        The file may be closed after.

        Raises:
            FileStorageError: The store failed or saw different content; no object is kept.
        """
        ...

    async def download(self, key: str, file: BinaryIO) -> None:
        """Write the content of an object into a binary file, leaving it at its end."""
        ...

    async def download(self, key: str, file: BinaryIO) -> None:
        """Write the content of an object into a binary file, leaving it at its end."""
        ...

    async def delete(self, key: str) -> None:
        """Delete an object."""
        ...

    async def delete_prefix(self, prefix: str) -> None:
        """Delete every object under a prefix."""
        ...


class S3FileStorage:
    """boto3 is blocking, so every call runs in a worker thread (boto3 clients are thread-safe)."""

    def __init__(self, client: S3Client, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    async def put(self, key: str, file: BinaryIO, sha256: str) -> None:
        """Stream the file to S3 in one PUT; S3 refuses it (BadDigest) if the content differs.

        A single PUT lets S3 check the whole object against the digest; multipart checksums are
        per part. Uploads are capped far below the 5 GB single PUT limit.
        """
        file.seek(0)
        checksum = base64.b64encode(bytes.fromhex(sha256)).decode()
        try:
            await asyncio.to_thread(
                self._client.put_object,
                Bucket=self._bucket,
                Key=key,
                Body=file,
                ChecksumSHA256=checksum,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "BadDigest":
                raise FileStorageError(f"S3 rejected checksum key={key}") from exc
            raise FileStorageError(f"S3 could not store key={key}") from exc
        except BotoCoreError as exc:
            raise FileStorageError(f"S3 could not store key={key}") from exc
        logger.debug("Stored object key=%s", key)

    async def download(self, key: str, file: BinaryIO) -> None:
        """Stream an object from S3 in parts into the file."""
        try:
            await asyncio.to_thread(self._client.download_fileobj, self._bucket, key, file)
        except (BotoCoreError, ClientError) as exc:
            raise FileStorageError(f"S3 could not read key={key}") from exc
        logger.debug("Read object key=%s", key)

    async def delete(self, key: str) -> None:
        """Delete an object."""
        try:
            await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            raise FileStorageError(f"S3 could not delete key={key}") from exc
        logger.debug("Deleted object key=%s", key)

    async def delete_prefix(self, prefix: str) -> None:
        """Delete every object under a prefix."""
        try:
            count = await asyncio.to_thread(self._delete_prefix, prefix)
        except (BotoCoreError, ClientError) as exc:
            raise FileStorageError(f"S3 could not delete prefix={prefix}") from exc
        logger.debug("Deleted %d objects under prefix=%s", count, prefix)

    def _delete_prefix(self, prefix: str) -> int:
        # list_objects_v2 returns at most 1000 keys per page, the delete_objects limit.
        count = 0
        for page in self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self._bucket, Prefix=prefix
        ):
            keys: list[ObjectIdentifierTypeDef] = [
                {"Key": obj["Key"]} for obj in page.get("Contents", []) if "Key" in obj
            ]
            if not keys:
                continue
            response = self._client.delete_objects(Bucket=self._bucket, Delete={"Objects": keys})
            if errors := response.get("Errors"):  # partial failure is HTTP 200, not an exception
                raise FileStorageError(f"S3 could not delete {len(errors)} objects")
            count += len(keys)
        return count


class InMemoryFileStorage:
    """Dict keyed by object key: O(1) put and delete."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, file: BinaryIO, sha256: str) -> None:
        """Store an object if its content matches the SHA-256 hex digest."""
        file.seek(0)
        content = file.read()
        if hashlib.sha256(content).hexdigest() != sha256:
            raise FileStorageError(f"checksum mismatch key={key}")
        self.objects[key] = content

    async def download(self, key: str, file: BinaryIO) -> None:
        """Write an object into the file."""
        try:
            file.write(self.objects[key])
        except KeyError as exc:
            raise FileStorageError(f"no object key={key}") from exc

    async def download(self, key: str, file: BinaryIO) -> None:
        """Write an object into the file."""
        try:
            file.write(self.objects[key])
        except KeyError as exc:
            raise FileStorageError(f"no object key={key}") from exc

    async def delete(self, key: str) -> None:
        """Delete an object."""
        self.objects.pop(key, None)

    async def delete_prefix(self, prefix: str) -> None:
        """Delete every object under a prefix."""
        for key in [key for key in self.objects if key.startswith(prefix)]:
            del self.objects[key]


class TransactionalFileStorage:
    """Decorator that keeps the object store in step with the request transaction.

    A put happens at once and is undone if the transaction rolls back, including a failed commit,
    so no object is left without a row. A delete waits until the commit has succeeded, so a
    rollback brings back rows whose files are still there. A cleanup that fails leaves an orphaned
    object (no row points to it): logged, not raised, because the outcome for the client is fixed.
    """

    def __init__(self, storage: FileStorage, after_commit: AfterCommit) -> None:
        self._storage = storage
        self._after_commit = after_commit

    async def put(self, key: str, file: BinaryIO, sha256: str) -> None:
        """Store an object now; remove it again if the transaction rolls back.

        The cleanup is queued first: a put that fails after S3 created the object (a timeout on
        the last part) must not leave it behind. Deleting a key that does not exist is a no-op.
        """
        self._after_commit.add_on_rollback(partial(self._run, self._storage.delete, key))
        await self._storage.put(key, file, sha256)

    async def download(self, key: str, file: BinaryIO) -> None:
        """Reads are not part of the transaction."""
        await self._storage.download(key, file)

    async def download(self, key: str, file: BinaryIO) -> None:
        """Reads are not part of the transaction."""
        await self._storage.download(key, file)

    async def delete(self, key: str) -> None:
        """Delete an object."""
        self._after_commit.add(partial(self._run, self._storage.delete, key))

    async def delete_prefix(self, prefix: str) -> None:
        """Delete every object under a prefix."""
        self._after_commit.add(partial(self._run, self._storage.delete_prefix, prefix))

    @staticmethod
    async def _run(delete: Callable[[str], Awaitable[None]], target: str) -> None:
        try:
            await delete(target)
        except FileStorageError as exc:
            logger.error("Orphaned file: %s", exc)


def build_file_storage(settings: Settings) -> S3FileStorage:
    """Credentials come from the default AWS chain (env vars locally, the ECS task role on AWS)."""
    client = boto3.client(
        "s3", region_name=settings.aws_region, endpoint_url=settings.s3_endpoint_url
    )
    return S3FileStorage(client, settings.s3_bucket)
