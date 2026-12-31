"""Supabase Storage REST adapter supporting JWT and sb_secret_ keys securely."""

from __future__ import annotations

import hashlib
from urllib.parse import quote, urlsplit

import httpx

from .base import BucketInfo, StoredObjectMetadata, validate_bucket_name, validate_object_key
from .exceptions import (
    StorageConfigurationError,
    StorageConflictError,
    StorageObjectNotFoundError,
    StoragePermissionError,
    StorageUnavailableError,
)

_LOOPBACK_OR_LOCAL_STORAGE_HOSTS = frozenset(
    {"127.0.0.1", "localhost", "::1", "kong", "supabase-kong", "storage", "supabase-storage"}
)
_SAFE_RETRY_STATUSES = frozenset({502, 503, 504})


def is_jwt_format(secret_key: str) -> bool:
    """Return True only when the credential is a compact 3-part JWT and not sb_secret_."""
    cleaned = secret_key.strip()
    if not cleaned or cleaned.startswith("sb_secret_"):
        return False
    parts = cleaned.split(".")
    return len(parts) == 3 and all(bool(p) for p in parts)


def build_supabase_service_headers(secret_key: str) -> dict[str, str]:
    """Build documented Supabase REST authentication headers for JWT or sb_secret_ keys."""
    cleaned = secret_key.strip()
    if not cleaned:
        raise StorageConfigurationError("Supabase storage credential is missing.")
    headers = {"apikey": cleaned}
    if is_jwt_format(cleaned):
        headers["Authorization"] = f"Bearer {cleaned}"
    return headers


def normalize_supabase_storage_origin(raw_url: str) -> str:
    """Validate and normalize Supabase base URL without redirects, queries, or credentials."""
    cleaned = raw_url.strip() if isinstance(raw_url, str) else ""
    if not cleaned:
        raise StorageConfigurationError("Supabase URL is not configured.")
    parts = urlsplit(cleaned)
    if parts.username is not None or parts.password is not None:
        raise StorageConfigurationError("Supabase URL must not embed credentials.")
    if parts.query or parts.fragment or parts.path.rstrip("/"):
        raise StorageConfigurationError("Supabase URL must be a bare origin URL.")
    scheme = parts.scheme.casefold()
    hostname = (parts.hostname or "").casefold()
    if not hostname:
        raise StorageConfigurationError("Supabase URL must include a valid host.")
    is_local = (
        hostname in _LOOPBACK_OR_LOCAL_STORAGE_HOSTS
        or "." not in hostname
        or hostname.endswith(".local")
        or hostname.endswith(".internal")
    )
    if scheme == "https":
        pass
    elif scheme == "http" and is_local:
        pass
    else:
        raise StorageConfigurationError("Supabase Storage URL must use HTTPS for non-local hosts.")
    return f"{scheme}://{parts.netloc}"


class SupabaseStorageAdapter:
    """Production Supabase Storage v1 HTTP adapter using httpx with strict timeouts."""

    def __init__(
        self,
        *,
        supabase_url: str,
        secret_key: str,
        connect_timeout_seconds: float = 5.0,
        read_timeout_seconds: float = 20.0,
        client: httpx.Client | None = None,
    ) -> None:
        self._origin = normalize_supabase_storage_origin(supabase_url)
        self._storage_base = f"{self._origin}/storage/v1"
        self._auth_headers = build_supabase_service_headers(secret_key)
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(
                connect=connect_timeout_seconds,
                read=read_timeout_seconds,
                write=read_timeout_seconds,
                pool=connect_timeout_seconds,
            ),
            follow_redirects=False,
        )

    def __repr__(self) -> str:
        return f"SupabaseStorageAdapter(origin={self._origin!r})"

    __str__ = __repr__

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "SupabaseStorageAdapter":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _encode_object_path(self, bucket: str, object_key: str) -> str:
        b = validate_bucket_name(bucket)
        k = validate_object_key(object_key)
        encoded_key = "/".join(quote(seg, safe="") for seg in k.split("/"))
        return f"{b}/{encoded_key}"

    def _request_with_safe_retry(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json_body: object = None,
        content: bytes | None = None,
        allow_retry: bool,
        expected_statuses: tuple[int, ...] = (200, 201),
    ) -> httpx.Response:
        attempts = 2 if allow_retry else 1
        last_exc: BaseException | None = None
        for attempt in range(attempts):
            try:
                resp = self._client.request(
                    method,
                    url,
                    headers=headers,
                    json=json_body,
                    content=content,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    continue
                raise StorageUnavailableError(
                    "Evidence storage request timed out or failed transport."
                ) from None

            if resp.is_redirect or 300 <= resp.status_code < 400:
                raise StorageConfigurationError(
                    "Evidence storage endpoint returned an unexpected redirect."
                )
            if resp.status_code in expected_statuses:
                return resp
            if resp.status_code in _SAFE_RETRY_STATUSES and attempt + 1 < attempts:
                continue
            self._raise_mapped_http_error(resp)

        if last_exc is not None:
            raise StorageUnavailableError("Evidence storage request failed.") from None
        raise StorageUnavailableError("Evidence storage request failed.")

    @staticmethod
    def _raise_mapped_http_error(resp: httpx.Response) -> None:
        status_code = resp.status_code
        body_lower = ""
        try:
            body_lower = resp.text[:256].casefold()
        except Exception:
            body_lower = ""

        if status_code in (401, 403):
            raise StoragePermissionError("Evidence storage denied access credentials.")
        if status_code == 409 or (status_code == 400 and ("already exists" in body_lower or "duplicate" in body_lower)):
            raise StorageConflictError("Evidence storage rejected duplicate object overwrite.")
        if status_code == 404 or (status_code == 400 and "not found" in body_lower):
            raise StorageObjectNotFoundError("Evidence storage object or bucket was not found.")
        if status_code >= 500:
            raise StorageUnavailableError("Evidence storage upstream service is temporarily unavailable.")
        raise StorageUnavailableError(f"Evidence storage rejected request (HTTP {status_code}).")

    def upload_object(
        self,
        *,
        bucket: str,
        object_key: str,
        content: bytes,
        content_type: str,
        upsert: bool = False,
    ) -> StoredObjectMetadata:
        path = self._encode_object_path(bucket, object_key)
        headers = {
            **self._auth_headers,
            "Content-Type": content_type,
            "x-upsert": "true" if upsert else "false",
        }
        url = f"{self._storage_base}/object/{path}"
        resp = self._request_with_safe_retry(
            "POST",
            url,
            headers=headers,
            content=content,
            allow_retry=False,
            expected_statuses=(200, 201),
        )
        etag = resp.headers.get("etag") or hashlib.sha256(content).hexdigest()[:32]
        return StoredObjectMetadata(
            bucket=bucket,
            object_key=object_key,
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
        path = self._encode_object_path(bucket, object_key)
        url = f"{self._storage_base}/object/authenticated/{path}"
        if max_bytes is None:
            resp = self._request_with_safe_retry(
                "GET",
                url,
                headers=dict(self._auth_headers),
                allow_retry=True,
                expected_statuses=(200,),
            )
            return bytes(resp.content)

        if max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer.")

        attempts = 2
        for attempt in range(attempts):
            try:
                with self._client.stream("GET", url, headers=dict(self._auth_headers)) as resp:
                    if resp.is_redirect or 300 <= resp.status_code < 400:
                        raise StorageConfigurationError(
                            "Evidence storage endpoint returned an unexpected redirect."
                        )
                    if resp.status_code in _SAFE_RETRY_STATUSES and attempt + 1 < attempts:
                        continue
                    if resp.status_code != 200:
                        resp.read()
                        self._raise_mapped_http_error(resp)
                    raw_len = resp.headers.get("content-length")
                    if raw_len is not None:
                        try:
                            if int(raw_len) > max_bytes:
                                raise StorageUnavailableError(
                                    "Evidence object exceeds maximum permitted recovery size."
                                )
                        except ValueError:
                            pass
                    buf = bytearray()
                    for chunk in resp.iter_bytes():
                        if not chunk:
                            continue
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            raise StorageUnavailableError(
                                "Evidence object exceeds maximum permitted recovery size."
                            )
                    return bytes(buf)
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt + 1 < attempts:
                    continue
                raise StorageUnavailableError(
                    "Evidence storage request timed out or failed transport."
                ) from None
        raise StorageUnavailableError("Evidence storage request failed.")

    def create_signed_url(
        self,
        *,
        bucket: str,
        object_key: str,
        expires_in_seconds: int,
    ) -> str:
        if type(expires_in_seconds) is not int or expires_in_seconds <= 0:
            raise ValueError("expires_in_seconds must be a positive integer.")
        path = self._encode_object_path(bucket, object_key)
        url = f"{self._storage_base}/object/sign/{path}"
        resp = self._request_with_safe_retry(
            "POST",
            url,
            headers={**self._auth_headers, "Content-Type": "application/json"},
            json_body={"expiresIn": expires_in_seconds},
            allow_retry=True,
            expected_statuses=(200,),
        )
        try:
            data = resp.json()
        except Exception:
            raise StorageUnavailableError("Evidence storage returned malformed sign response.") from None
        raw_signed = data.get("signedURL") or data.get("signedUrl") if isinstance(data, dict) else None
        if not isinstance(raw_signed, str) or not raw_signed.strip():
            raise StorageUnavailableError("Evidence storage did not return a signed URL.")
        cleaned = raw_signed.strip()
        if cleaned.startswith("https://") or cleaned.startswith("http://"):
            parsed = urlsplit(cleaned)
            origin = f"{parsed.scheme.casefold()}://{parsed.netloc}"
            if origin != self._origin:
                raise StorageConfigurationError("Signed URL origin does not match configured Storage origin.")
            return cleaned
        if cleaned.startswith("/"):
            if cleaned.startswith("/storage/v1/"):
                return f"{self._origin}{cleaned}"
            return f"{self._storage_base}{cleaned}"
        return f"{self._storage_base}/{cleaned}"

    def delete_object(self, *, bucket: str, object_key: str) -> bool:
        b = validate_bucket_name(bucket)
        k = validate_object_key(object_key)
        url = f"{self._storage_base}/object/{b}"
        try:
            resp = self._request_with_safe_retry(
                "DELETE",
                url,
                headers={**self._auth_headers, "Content-Type": "application/json"},
                json_body={"prefixes": [k]},
                allow_retry=True,
                expected_statuses=(200, 204),
            )
            return resp.status_code in (200, 204)
        except StorageObjectNotFoundError:
            return False

    def object_exists(self, *, bucket: str, object_key: str) -> bool:
        path = self._encode_object_path(bucket, object_key)
        url = f"{self._storage_base}/object/info/authenticated/{path}"
        try:
            self._request_with_safe_retry(
                "GET",
                url,
                headers=dict(self._auth_headers),
                allow_retry=True,
                expected_statuses=(200,),
            )
            return True
        except StorageObjectNotFoundError:
            return False

    def inspect_bucket(self, *, bucket: str) -> BucketInfo:
        b = validate_bucket_name(bucket)
        url = f"{self._storage_base}/bucket/{b}"
        resp = self._request_with_safe_retry(
            "GET",
            url,
            headers=dict(self._auth_headers),
            allow_retry=True,
            expected_statuses=(200,),
        )
        try:
            data = resp.json()
        except Exception:
            raise StorageUnavailableError("Evidence storage returned malformed bucket metadata.") from None
        if not isinstance(data, dict):
            raise StorageUnavailableError("Evidence storage returned unexpected bucket metadata.")

        raw_name = data.get("name") if data.get("name") is not None else data.get("id")
        if not isinstance(raw_name, str) or not raw_name.strip():
            raise StorageUnavailableError("Evidence storage bucket metadata is missing bucket identity.")
        bucket_identity = raw_name.strip()

        raw_public = data.get("public")
        if type(raw_public) is not bool:
            raise StorageUnavailableError("Evidence storage bucket metadata is missing explicit boolean public flag.")

        raw_limit = data.get("file_size_limit")
        if raw_limit is None:
            limit = None
        elif type(raw_limit) is int and raw_limit > 0:
            limit = raw_limit
        else:
            raise StorageUnavailableError("Evidence storage bucket metadata has invalid file_size_limit.")

        raw_mimes = data.get("allowed_mime_types")
        if raw_mimes is None:
            mimes: tuple[str, ...] | None = None
        elif isinstance(raw_mimes, (list, tuple)) and all(
            isinstance(m, str) and m.strip() for m in raw_mimes
        ):
            mimes = tuple(m.strip().casefold() for m in raw_mimes)
        else:
            raise StorageUnavailableError("Evidence storage bucket metadata has invalid allowed_mime_types.")

        return BucketInfo(
            bucket=bucket_identity,
            public=raw_public,
            file_size_limit=limit,
            allowed_mime_types=mimes,
        )
