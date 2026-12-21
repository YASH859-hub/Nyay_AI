class ServiceError(Exception):
    """Base domain error for application services."""


class ServiceValidationError(ServiceError, ValueError):
    """A service request or repository result is invalid."""


class ResourceNotFoundError(ServiceError):
    """A required authoritative resource was not found."""


class ServiceDataIntegrityError(ServiceError):
    """Required repository data is inconsistent or incomplete."""


class ServiceUnavailableError(ServiceError):
    """A repository or database operation is unavailable."""
