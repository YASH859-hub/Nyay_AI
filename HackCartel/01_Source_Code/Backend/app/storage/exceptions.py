"""Sanitized storage exceptions never exposing provider secrets or signed URLs."""

from __future__ import annotations


class EvidenceStorageError(RuntimeError):
    """Base error raised by private evidence storage adapters."""

    code = "EVIDENCE_STORAGE_ERROR"


class StorageConfigurationError(EvidenceStorageError):
    """Missing, invalid, or unsafe storage configuration."""

    code = "EVIDENCE_STORAGE_NOT_CONFIGURED"


class StorageUnavailableError(EvidenceStorageError):
    """Transient network, timeout, or upstream 5xx storage outage."""

    code = "EVIDENCE_STORAGE_UNAVAILABLE"


class StorageObjectNotFoundError(EvidenceStorageError):
    """Requested object or bucket does not exist in private storage."""

    code = "EVIDENCE_STORAGE_NOT_FOUND"


class StorageConflictError(EvidenceStorageError):
    """Object key already exists and overwrite protection rejected the write."""

    code = "EVIDENCE_STORAGE_CONFLICT"


class StoragePermissionError(EvidenceStorageError):
    """Storage credential rejected or insufficient permissions."""

    code = "EVIDENCE_STORAGE_PERMISSION_DENIED"
