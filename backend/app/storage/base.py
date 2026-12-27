"""Storage port contracts and opaque private key validation for grievance evidence."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Protocol
import uuid

_EVIDENCE_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")
_EVIDENCE_OBJECT_KEY_RE = re.compile(
    r"^v1/[0-9a-f]{4}/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/(image|thumbnail)\.webp$"
)


def validate_bucket_name(bucket: str) -> str:
    cleaned = bucket.strip() if isinstance(bucket, str) else ""
    if not _EVIDENCE_BUCKET_RE.fullmatch(cleaned):
        raise ValueError("Storage bucket name is invalid.")
    return cleaned


def validate_object_key(object_key: str) -> str:
    """Validate strict opaque key format; reject traversal, queries, or identifiers."""
    if not isinstance(object_key, str) or not object_key:
        raise ValueError("Storage object key must be non-empty.")
    if (
        object_key != object_key.strip()
        or ".." in object_key
        or "\\" in object_key
        or "?" in object_key
        or "#" in object_key
        or object_key.startswith("/")
    ):
        raise ValueError("Storage object key contains unsafe path characters.")
    if not _EVIDENCE_OBJECT_KEY_RE.fullmatch(object_key):
        raise ValueError("Storage object key does not match canonical opaque scheme.")
    return object_key


def generate_opaque_object_keys(attachment_id: uuid.UUID) -> tuple[str, str]:
    """Generate cryptographically random opaque object & thumbnail keys."""
    partition = uuid.uuid4().hex[:4]
    att_str = str(attachment_id).lower()
    image_key = f"v1/{partition}/{att_str}/image.webp"
    thumb_key = f"v1/{partition}/{att_str}/thumbnail.webp"
    return validate_object_key(image_key), validate_object_key(thumb_key)


@dataclass(frozen=True, slots=True)
class StoredObjectMetadata:
    bucket: str
    object_key: str
    content_type: str
    size_bytes: int
    etag: str | None = None


@dataclass(frozen=True, slots=True)
class BucketInfo:
    bucket: str
    public: bool
    file_size_limit: int | None = None
    allowed_mime_types: tuple[str, ...] | None = None


class EvidenceStoragePort(Protocol):
    """Port interface implemented by SupabaseStorageAdapter and offline test doubles."""

    def upload_object(
        self,
        *,
        bucket: str,
        object_key: str,
        content: bytes,
        content_type: str,
        upsert: bool = False,
    ) -> StoredObjectMetadata: ...

    def download_object(
        self,
        *,
        bucket: str,
        object_key: str,
        max_bytes: int | None = None,
    ) -> bytes: ...

    def create_signed_url(
        self,
        *,
        bucket: str,
        object_key: str,
        expires_in_seconds: int,
    ) -> str: ...

    def delete_object(
        self,
        *,
        bucket: str,
        object_key: str,
    ) -> bool: ...

    def object_exists(
        self,
        *,
        bucket: str,
        object_key: str,
    ) -> bool: ...

    def inspect_bucket(
        self,
        *,
        bucket: str,
    ) -> BucketInfo: ...
