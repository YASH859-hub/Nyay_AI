"""Offline tests for Phase 6.3 configuration, opaque keys, and SupabaseStorageAdapter."""

from __future__ import annotations

import json
import uuid

import httpx
from pydantic import ValidationError
import pytest

from backend.app.core.config import Settings
from backend.app.schemas.evidence import EvidenceAccessResponse, EvidenceVariant
from backend.app.storage.base import generate_opaque_object_keys, validate_object_key
from backend.app.storage.exceptions import (
    StorageConfigurationError,
    StorageConflictError,
    StorageObjectNotFoundError,
    StoragePermissionError,
    StorageUnavailableError,
)
from backend.app.storage.supabase_storage import (
    SupabaseStorageAdapter,
    build_supabase_service_headers,
    is_jwt_format,
    normalize_supabase_storage_origin,
)


def test_evidence_settings_defaults_and_validators() -> None:
    s = Settings(_env_file=None)
    assert s.evidence_enabled is False
    assert s.evidence_storage_bucket == "grievance-evidence"
    assert "EVIDENCE_STORAGE_SECRET" not in repr(s)

    with pytest.raises(ValidationError):
        Settings(_env_file=None, evidence_storage_bucket="INVALID BUCKET!")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, evidence_normalized_max_edge=500, evidence_thumbnail_max_edge=600)
    with pytest.raises(ValueError):
        Settings(_env_file=None, evidence_enabled=True).require_evidence_storage_credentials()


def test_opaque_key_generation_and_traversal_rejection() -> None:
    att_id = uuid.uuid4()
    img_k, thumb_k = generate_opaque_object_keys(att_id)
    assert img_k.startswith("v1/") and img_k.endswith("/image.webp")
    assert thumb_k.startswith("v1/") and thumb_k.endswith("/thumbnail.webp")
    assert "citizen" not in img_k and "NYAY-" not in img_k

    for bad in (
        "",
        "/leading/slash.webp",
        "v1/ab/../secret/image.webp",
        "v1\\abcd\\image.webp",
        f"v1/abcd/{att_id}/image.webp?download=1",
        f"v1/abcd/{att_id}/original.jpg",
    ):
        with pytest.raises(ValueError):
            validate_object_key(bad)


def test_supabase_headers_handle_jwt_and_opaque_sb_secret_keys() -> None:
    assert is_jwt_format("eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoic2VydmljZV9yb2xlIn0.sig") is True
    assert is_jwt_format("sb_secret_abc.def.ghi") is False

    jwt_hdrs = build_supabase_service_headers("eyJaaa.eyJbbb.ccc")
    assert jwt_hdrs["apikey"] == "eyJaaa.eyJbbb.ccc"
    assert jwt_hdrs["Authorization"] == "Bearer eyJaaa.eyJbbb.ccc"

    opaque_hdrs = build_supabase_service_headers("sb_secret_non_jwt_value_123")
    assert opaque_hdrs == {"apikey": "sb_secret_non_jwt_value_123"}
    assert "Authorization" not in opaque_hdrs


def test_supabase_storage_origin_restrictions_and_mock_transport_operations() -> None:
    with pytest.raises(StorageConfigurationError):
        normalize_supabase_storage_origin("http://public-project.supabase.co")
    with pytest.raises(StorageConfigurationError):
        normalize_supabase_storage_origin("https://user:pass@project.supabase.co")
    with pytest.raises(StorageConfigurationError):
        normalize_supabase_storage_origin("https://project.supabase.co/storage/v1")

    assert normalize_supabase_storage_origin("http://127.0.0.1:54321/") == "http://127.0.0.1:54321"
    assert normalize_supabase_storage_origin("https://demo.supabase.co") == "https://demo.supabase.co"

    att_id = uuid.uuid4()
    img_k, _ = generate_opaque_object_keys(att_id)
    calls: list[tuple[str, str, dict[str, str]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, str(request.url), dict(request.headers)))
        if request.method == "POST" and "/object/sign/" in request.url.path:
            return httpx.Response(200, json={"signedURL": f"/object/sign/grievance-evidence/{img_k}?token=signedtok123"})
        if request.method == "POST" and "/object/" in request.url.path:
            return httpx.Response(200, json={"Key": f"grievance-evidence/{img_k}"}, headers={"etag": '"abc123"'})
        if request.method == "GET" and "/object/authenticated/" in request.url.path:
            return httpx.Response(200, content=b"webp-binary-data")
        if request.method == "GET" and "/object/info/authenticated/" in request.url.path:
            return httpx.Response(200, json={"name": img_k})
        if request.method == "GET" and "/bucket/" in request.url.path:
            return httpx.Response(
                200,
                json={"name": "grievance-evidence", "public": False, "file_size_limit": 5242880, "allowed_mime_types": ["image/webp"]},
            )
        if request.method == "DELETE":
            return httpx.Response(200, json=[{"name": img_k}])
        return httpx.Response(404)

    mock_client = httpx.Client(transport=httpx.MockTransport(_handler))
    secret = "sb_secret_super_secret_token_999"
    adapter = SupabaseStorageAdapter(
        supabase_url="https://demo.supabase.co",
        secret_key=secret,
        client=mock_client,
    )
    assert secret not in repr(adapter)

    up = adapter.upload_object(bucket="grievance-evidence", object_key=img_k, content=b"abc", content_type="image/webp")
    assert up.size_bytes == 3
    assert adapter.download_object(bucket="grievance-evidence", object_key=img_k) == b"webp-binary-data"
    assert adapter.object_exists(bucket="grievance-evidence", object_key=img_k) is True
    signed = adapter.create_signed_url(bucket="grievance-evidence", object_key=img_k, expires_in_seconds=120)
    assert signed.startswith("https://demo.supabase.co/storage/v1/object/sign/")
    info = adapter.inspect_bucket(bucket="grievance-evidence")
    assert info.public is False and info.file_size_limit == 5242880
    assert adapter.delete_object(bucket="grievance-evidence", object_key=img_k) is True
    # Confirm non-JWT secret was sent via apikey and NOT Authorization Bearer
    for _, _, hdrs in calls:
        assert hdrs.get("apikey") == secret
        assert "authorization" not in hdrs

    # EvidenceAccessResponse hides signed URL in repr
    acc_resp = EvidenceAccessResponse(
        attachment_id=att_id,
        variant=EvidenceVariant.THUMBNAIL,
        access_url=signed,
        expires_in_seconds=120,
    )
    assert "signedtok123" not in repr(acc_resp)


def test_supabase_storage_error_mapping_redirects_and_timeouts() -> None:
    att_id = uuid.uuid4()
    img_k, _ = generate_opaque_object_keys(att_id)

    for status_code, expected_exc in (
        (302, StorageConfigurationError),
        (401, StoragePermissionError),
        (403, StoragePermissionError),
        (404, StorageObjectNotFoundError),
        (409, StorageConflictError),
        (500, StorageUnavailableError),
    ):
        client = httpx.Client(
            transport=httpx.MockTransport(lambda _r, sc=status_code: httpx.Response(sc, text="provider error"))
        )
        adapter = SupabaseStorageAdapter(
            supabase_url="https://demo.supabase.co",
            secret_key="sb_secret_test",
            client=client,
        )
        with pytest.raises(expected_exc) as exc_info:
            adapter.upload_object(bucket="grievance-evidence", object_key=img_k, content=b"1", content_type="image/webp")
        assert "sb_secret_test" not in str(exc_info.value)

    timeout_client = httpx.Client(
        transport=httpx.MockTransport(lambda _r: (_ for _ in ()).throw(httpx.ReadTimeout("timed out")))
    )
    timeout_adapter = SupabaseStorageAdapter(
        supabase_url="https://demo.supabase.co",
        secret_key="sb_secret_test",
        client=timeout_client,
    )
    with pytest.raises(StorageUnavailableError):
        timeout_adapter.create_signed_url(bucket="grievance-evidence", object_key=img_k, expires_in_seconds=60)


def test_supabase_storage_bounded_streaming_download_max_bytes() -> None:
    att_id = uuid.uuid4()
    img_k, _ = generate_opaque_object_keys(att_id)
    payload = b"0123456789"

    # 1. Exact boundary succeeds
    ok_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, content=payload, headers={"content-length": str(len(payload))})
        )
    )
    ok_adapter = SupabaseStorageAdapter(supabase_url="https://demo.supabase.co", secret_key="sb_secret_test", client=ok_client)
    assert ok_adapter.download_object(bucket="grievance-evidence", object_key=img_k, max_bytes=len(payload)) == payload

    # 2. Content-Length exceeding max_bytes fails closed
    big_hdr_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, content=payload, headers={"content-length": "999"})
        )
    )
    big_hdr_adapter = SupabaseStorageAdapter(supabase_url="https://demo.supabase.co", secret_key="sb_secret_test", client=big_hdr_client)
    with pytest.raises(StorageUnavailableError, match="exceeds maximum"):
        big_hdr_adapter.download_object(bucket="grievance-evidence", object_key=img_k, max_bytes=len(payload))

    # 3. Stream exceeding max_bytes without Content-Length fails closed
    big_stream_client = httpx.Client(
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=payload + b"X"))
    )
    big_stream_adapter = SupabaseStorageAdapter(supabase_url="https://demo.supabase.co", secret_key="sb_secret_test", client=big_stream_client)
    with pytest.raises(StorageUnavailableError, match="exceeds maximum"):
        big_stream_adapter.download_object(bucket="grievance-evidence", object_key=img_k, max_bytes=len(payload))

    # 4. Redirect rejected on bounded stream
    redir_client = httpx.Client(
        transport=httpx.MockTransport(lambda _r: httpx.Response(302, headers={"location": "https://evil.invalid"}))
    )
    redir_adapter = SupabaseStorageAdapter(supabase_url="https://demo.supabase.co", secret_key="sb_secret_test", client=redir_client)
    with pytest.raises(StorageConfigurationError):
        redir_adapter.download_object(bucket="grievance-evidence", object_key=img_k, max_bytes=len(payload))
