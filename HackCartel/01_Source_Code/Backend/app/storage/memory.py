"""Deterministic in-memory private storage adapter strictly for offline tests."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from urllib.parse import quote

from .base import BucketInfo, StoredObjectMetadata, validate_bucket_name, validate_object_key
from .exceptions import (
    StorageConflictError,
    StorageObjectNotFoundError,
    StorageUnavailableError,
)


class InMemoryEvidenceStorageAdapter:
    """Thread-safe in-memory storage test double supporting fault injection."""

    def __init__(
        self,
        *,
        bucket: str = "grievance-evidence",
        public: bool = False,
        file_size_limit: int = 5242880,
        allowed_mime_types: tuple[str, ...] = ("image/jpeg", "image/png", "image/webp"),
    ) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, BucketInfo] = {
            validate_bucket_name(bucket): BucketInfo(
                bucket=validate_bucket_name(bucket),
                public=public,
                file_size_limit=file_size_limit,
                allowed_mime_types=allowed_mime_types,
            )
        }
        self._objects: dict[tuple[str, str], tuple[bytes, str, str]] = {}
        self._fail_next: dict[str, BaseException] = {}
        self._signed_tokens: dict[str, tuple[str, str, float]] = {}

    def inject_failure(self, operation: str, exc: BaseException) -> None:
        with self._lock:
            self._fail_next[operation] = exc

    def _pop_failure(self, operation: str) -> None:
        exc = self._fail_next.pop(operation, None)
        if exc is not None:
            raise exc

    def upload_object(
        self,
        *,
        bucket: str,
        object_key: str,
        content: bytes,
        content_type: str,
        upsert: bool = False,
    ) -> StoredObjectMetadata:
        b = validate_bucket_name(bucket)
        k = validate_object_key(object_key)
        with self._lock:
            self._pop_failure("upload_object")
            if b not in self._buckets:
                raise StorageObjectNotFoundError("Private evidence bucket does not exist.")
            if not upsert and (b, k) in self._objects:
                raise StorageConflictError("Evidence object already exists and overwrite is forbidden.")
            etag = hashlib.sha256(content).hexdigest()[:32]
            self._objects[(b, k)] = (bytes(content), content_type, etag)
            return StoredObjectMetadata(
                bucket=b,
                object_key=k,
                content_type=content_type,
                size_bytes=len(content),
                etag=etag,
            )

    def download_object(
        self,
        *,
        bucket: str,
        object_key: str,
        max_bytes: int | None = None,
    ) -> bytes:
        b = validate_bucket_name(bucket)
        k = validate_object_key(object_key)
        with self._lock:
            self._pop_failure("download_object")
            row = self._objects.get((b, k))
            if row is None:
                raise StorageObjectNotFoundError("Requested evidence object was not found.")
            data = row[0]
            if max_bytes is not None and len(data) > max_bytes:
                raise StorageUnavailableError("Evidence object exceeds maximum permitted recovery size.")
            return data

    def create_signed_url(
        self,
        *,
        bucket: str,
        object_key: str,
        expires_in_seconds: int,
    ) -> str:
        b = validate_bucket_name(bucket)
        k = validate_object_key(object_key)
        if expires_in_seconds <= 0:
            raise StorageUnavailableError("Signed URL lifetime must be positive.")
        with self._lock:
            self._pop_failure("create_signed_url")
            if (b, k) not in self._objects:
                raise StorageObjectNotFoundError("Cannot sign URL for missing evidence object.")
            exp = time.time() + expires_in_seconds
            sig = hmac.new(b"offline-test-only", f"{b}/{k}:{exp}".encode(), hashlib.sha256).hexdigest()[:24]
            self._signed_tokens[sig] = (b, k, exp)
            return f"https://storage.example.invalid/storage/v1/object/sign/{b}/{quote(k)}?token={sig}"

    def delete_object(self, *, bucket: str, object_key: str) -> bool:
        b = validate_bucket_name(bucket)
        k = validate_object_key(object_key)
        with self._lock:
            self._pop_failure("delete_object")
            return self._objects.pop((b, k), None) is not None

    def object_exists(self, *, bucket: str, object_key: str) -> bool:
        b = validate_bucket_name(bucket)
        k = validate_object_key(object_key)
        with self._lock:
            self._pop_failure("object_exists")
            return (b, k) in self._objects

    def inspect_bucket(self, *, bucket: str) -> BucketInfo:
        b = validate_bucket_name(bucket)
        with self._lock:
            self._pop_failure("inspect_bucket")
            info = self._buckets.get(b)
            if info is None:
                raise StorageObjectNotFoundError("Private evidence bucket does not exist.")
            return info
