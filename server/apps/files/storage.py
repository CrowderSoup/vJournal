"""Where file contents live.

Every revision of every file is its own object, keyed by the file's internal
id and the revision number (files/<uuid>/<revision>), never by its path. A
move or rename is then only a database change, and a write can't clobber
the current version: the new object is written first, and the database
points at it only once the transaction commits. If the commit fails, the
object is an orphan, not a corrupted file.

The server is the only writer, so neither backend needs locking.
"""

from __future__ import annotations

import functools
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.conf import settings


MARKDOWN = "text/markdown; charset=utf-8"
# Below urllib3's default pool of 10 connections per host.
GET_MANY_WORKERS = 8


class FileStore:
    def put(self, key: str, data: bytes, content_type: str = MARKDOWN) -> None:
        raise NotImplementedError

    def get(self, key: str) -> bytes:
        raise NotImplementedError

    def get_many(self, keys: list[str]) -> list[bytes]:
        """Several objects, in the order asked, fetched in parallel: on Spaces
        each get is a network round trip. boto3 clients are thread-safe."""
        if len(keys) <= 1:
            return [self.get(key) for key in keys]
        with ThreadPoolExecutor(max_workers=min(GET_MANY_WORKERS, len(keys))) as pool:
            return list(pool.map(self.get, keys))


class LocalFileStore(FileStore):
    """A directory on disk. For development and tests."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ValueError(f"key escapes the store: {key!r}")
        return path

    def put(self, key: str, data: bytes, content_type: str = MARKDOWN) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()


class S3FileStore(FileStore):
    """A private DigitalOcean Spaces bucket (any S3-compatible store)."""

    def __init__(self, bucket: str, **client_kwargs):
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=client_kwargs.get("endpoint_url"),
            region_name=client_kwargs.get("region_name"),
            aws_access_key_id=client_kwargs.get("access_key_id"),
            aws_secret_access_key=client_kwargs.get("secret_access_key"),
            # Spaces doesn't accept the CRC checksums newer botocore sends by default.
            config=Config(request_checksum_calculation="when_required", response_checksum_validation="when_required"),
        )

    def put(self, key: str, data: bytes, content_type: str = MARKDOWN) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()


@functools.cache
def get_store() -> FileStore:
    if settings.FILE_STORE == "s3":
        conf = settings.FILE_STORE_S3
        if not conf["bucket"]:
            raise RuntimeError("FILE_STORE=s3 needs FILE_STORE_S3_BUCKET")
        return S3FileStore(conf["bucket"], **{k: v for k, v in conf.items() if k != "bucket"})
    if settings.FILE_STORE == "local":
        return LocalFileStore(settings.FILE_STORE_DIR)
    raise RuntimeError(f"unknown FILE_STORE {settings.FILE_STORE!r}")


def revision_key(file_id, revision: int) -> str:
    return f"files/{file_id}/{revision:08d}"
