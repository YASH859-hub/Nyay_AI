"""Sanitized exceptions for reverse geocoding providers (never include coordinates, URLs, or secrets)."""

from __future__ import annotations


class GeocodingError(Exception):
    """Base error raised by reverse geocoding provider adapters."""


class GeocodingDisabledError(GeocodingError):
    """Raised when reverse geocoding is disabled by configuration."""


class GeocodingConfigurationError(GeocodingError):
    """Raised when reverse geocoding is enabled with incomplete or invalid configuration."""


class GeocodingUnavailableError(GeocodingError):
    """Raised on provider timeout, network failure, HTTP error, redirect, or invalid response."""
