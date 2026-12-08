"""Tenant-isolated object storage abstraction and MinIO adapter (CP-05)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol, TypeVar
from urllib.parse import urlencode

from minio import Minio
from minio.error import S3Error

T = TypeVar("T")

MAX_PRESIGNED_TTL_SECONDS = 300


class ObjectStorageError(RuntimeError):
    """Raised when an object-storage operation fails or violates security invariants."""


def validate_tenant_object_key(object_key: str, *, tenant_id: str | None = None) -> str:
    """Enforce clean tenant-prefixed object keys (`tenants/<tenant_id>/assets/...`)."""
    cleaned = object_key.strip().lstrip("/")
    if not cleaned or ".." in cleaned.split("/") or "\\" in cleaned:
        raise ObjectStorageError("Invalid object key path.")
    parts = cleaned.split("/")
    if len(parts) < 4 or parts[0] != "tenants" or parts[2] != "assets":
        raise ObjectStorageError("Object key must follow 'tenants/<tenant_id>/assets/...' layout.")
    if tenant_id is not None and parts[1] != tenant_id:
        raise ObjectStorageError("Cross-tenant object key access is forbidden.")
    return cleaned


def build_asset_object_key(*, tenant_id: str, asset_id: str, filename: str) -> str:
    """Construct a tenant-prefixed object key for an original or derived asset file."""
    safe_name = filename.strip().lstrip("/")
    if not safe_name or "/" in safe_name or ".." in safe_name:
        raise ObjectStorageError("Invalid asset filename.")
    return f"tenants/{tenant_id}/assets/{asset_id}/{safe_name}"


class ObjectStorageBackend(Protocol):
    """Async object storage interface decoupled from FastAPI event-loop blocking."""

    async def put_bytes(
        self,
        *,
        bucket: str,
        object_key: str,
        data: bytes,
        content_type: str,
    ) -> int: ...

    async def get_bytes(self, *, bucket: str, object_key: str) -> bytes: ...

    async def delete_object(self, *, bucket: str, object_key: str) -> None: ...

    async def object_exists(self, *, bucket: str, object_key: str) -> bool: ...

    async def presign_get(
        self,
        *,
        bucket: str,
        object_key: str,
        ttl_seconds: int = MAX_PRESIGNED_TTL_SECONDS,
    ) -> str: ...

    async def check_health(self, *, bucket: str) -> bool: ...


def ensure_private_bucket(client: Minio, *, bucket: str, region: str = "us-east-1") -> None:
    """Idempotently provision a private MinIO bucket (admin setup, never grants public access)."""
    if not client.bucket_exists(bucket):
        client.make_bucket(bucket, location=region)
    # Remove any bucket policy if present so anonymous/public access is never permitted.
    try:
        raw_policy = client.get_bucket_policy(bucket)
    except S3Error as exc:
        if exc.code in {"NoSuchBucketPolicy", "MethodNotAllowed", "NotImplemented"}:
            raw_policy = ""
        else:
            raise
    if raw_policy:
        try:
            parsed = json.loads(raw_policy)
        except ValueError:
            parsed = {}
        if parsed.get("Statement"):
            client.delete_bucket_policy(bucket)


@dataclass
class MinioObjectStorage:
    """Async wrapper over `minio.Minio` executing blocking I/O in worker threads."""

    endpoint: str
    access_key: str
    secret_key: str
    use_ssl: bool = False
    region: str = "us-east-1"

    def _build_client(self) -> Minio:
        return Minio(
            endpoint=self.endpoint,
            access_key=self.access_key,
            secret_key=self.secret_key,
            secure=self.use_ssl,
            region=self.region,
        )

    async def _run_op(self, op_name: str, fn: Callable[[], T]) -> T:
        try:
            return await asyncio.to_thread(fn)
        except ObjectStorageError:
            raise
        except Exception as exc:
            raise ObjectStorageError(f"MinIO {op_name} failed: {exc}") from exc

    async def ensure_private_bucket(self, bucket: str) -> None:
        """Idempotently ensure the target bucket exists and remains private."""

        def _op() -> None:
            ensure_private_bucket(self._build_client(), bucket=bucket, region=self.region)

        await self._run_op("ensure_private_bucket", _op)

    async def put_bytes(
        self,
        *,
        bucket: str,
        object_key: str,
        data: bytes,
        content_type: str,
    ) -> int:
        key = validate_tenant_object_key(object_key)

        def _op() -> int:
            client = self._build_client()
            stream = io.BytesIO(data)
            client.put_object(
                bucket_name=bucket,
                object_name=key,
                data=stream,
                length=len(data),
                content_type=content_type,
            )
            return len(data)

        return await self._run_op("put_bytes", _op)

    async def get_bytes(self, *, bucket: str, object_key: str) -> bytes:
        key = validate_tenant_object_key(object_key)

        def _op() -> bytes:
            client = self._build_client()
            resp = client.get_object(bucket, key)
            try:
                return resp.read()
            finally:
                resp.close()
                resp.release_conn()

        return await self._run_op("get_bytes", _op)

    async def delete_object(self, *, bucket: str, object_key: str) -> None:
        key = validate_tenant_object_key(object_key)

        def _op() -> None:
            client = self._build_client()
            client.remove_object(bucket, key)

        await self._run_op("delete_object", _op)

    async def object_exists(self, *, bucket: str, object_key: str) -> bool:
        key = validate_tenant_object_key(object_key)

        def _op() -> bool:
            client = self._build_client()
            try:
                client.stat_object(bucket, key)
                return True
            except S3Error as exc:
                if exc.code in {"NoSuchKey", "NoSuchObject", "NoSuchBucket"}:
                    return False
                raise

        return await self._run_op("object_exists", _op)

    async def presign_get(
        self,
        *,
        bucket: str,
        object_key: str,
        ttl_seconds: int = MAX_PRESIGNED_TTL_SECONDS,
    ) -> str:
        if not (1 <= ttl_seconds <= MAX_PRESIGNED_TTL_SECONDS):
            raise ObjectStorageError(
                f"Presigned GET TTL must be between 1 and {MAX_PRESIGNED_TTL_SECONDS} seconds."
            )
        key = validate_tenant_object_key(object_key)

        def _op() -> str:
            client = self._build_client()
            return client.presigned_get_object(
                bucket_name=bucket,
                object_name=key,
                expires=timedelta(seconds=ttl_seconds),
            )

        return await self._run_op("presign_get", _op)

    async def check_health(self, *, bucket: str) -> bool:
        """Verify MinIO connectivity and target bucket availability without mutating state."""

        def _op() -> bool:
            client = self._build_client()
            return bool(client.bucket_exists(bucket))

        return await self._run_op("check_health", _op)


class InMemoryObjectStorage:
    """In-memory `ObjectStorageBackend` for fast, isolated unit tests."""

    def __init__(self, *, base_url: str = "https://minio-test.local", healthy: bool = True) -> None:
        self._base_url = base_url.rstrip("/")
        self._healthy = healthy
        self._objects: dict[tuple[str, str], tuple[bytes, str]] = {}

    async def put_bytes(
        self,
        *,
        bucket: str,
        object_key: str,
        data: bytes,
        content_type: str,
    ) -> int:
        key = validate_tenant_object_key(object_key)
        self._objects[(bucket, key)] = (bytes(data), content_type)
        return len(data)

    async def get_bytes(self, *, bucket: str, object_key: str) -> bytes:
        key = validate_tenant_object_key(object_key)
        if (bucket, key) not in self._objects:
            raise ObjectStorageError(f"Object not found: {bucket}/{key}")
        return self._objects[(bucket, key)][0]

    async def delete_object(self, *, bucket: str, object_key: str) -> None:
        key = validate_tenant_object_key(object_key)
        self._objects.pop((bucket, key), None)

    async def object_exists(self, *, bucket: str, object_key: str) -> bool:
        key = validate_tenant_object_key(object_key)
        return (bucket, key) in self._objects

    async def presign_get(
        self,
        *,
        bucket: str,
        object_key: str,
        ttl_seconds: int = MAX_PRESIGNED_TTL_SECONDS,
    ) -> str:
        if not (1 <= ttl_seconds <= MAX_PRESIGNED_TTL_SECONDS):
            raise ObjectStorageError(
                f"Presigned GET TTL must be between 1 and {MAX_PRESIGNED_TTL_SECONDS} seconds."
            )
        key = validate_tenant_object_key(object_key)
        qs = urlencode({"X-Amz-Expires": str(ttl_seconds)})
        return f"{self._base_url}/{bucket}/{key}?{qs}"

    async def check_health(self, *, bucket: str) -> bool:
        del bucket
        return self._healthy
