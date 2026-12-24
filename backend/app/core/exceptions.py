class DatabaseConfigurationError(RuntimeError):
    """A safe, non-sensitive database configuration failure."""

    code = "configuration"


class DatabaseNotConfiguredError(DatabaseConfigurationError):
    """The application has no PostgreSQL connection URL."""

    code = "not_configured"


class InvalidDatabaseUrlError(DatabaseConfigurationError):
    """The configured PostgreSQL URL cannot be used safely."""

    code = "invalid_url"


class AuthConfigurationError(RuntimeError):
    """A safe, non-sensitive authentication configuration error."""

    code = "auth_configuration"


class AuthenticationError(Exception):
    """A sanitized credential or token authentication failure (HTTP 401)."""

    code = "authentication_failed"


class AuthorizationError(Exception):
    """A sanitized authorization or account-state denial (HTTP 403)."""

    code = "authorization_denied"


class AuthInfrastructureError(Exception):
    """A sanitized upstream auth/JWKS infrastructure error (HTTP 503)."""

    code = "auth_infrastructure_unavailable"
