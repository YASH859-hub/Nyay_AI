class DatabaseConfigurationError(RuntimeError):
    """A safe, non-sensitive database configuration failure."""

    code = "configuration"


class DatabaseNotConfiguredError(DatabaseConfigurationError):
    """The application has no PostgreSQL connection URL."""

    code = "not_configured"


class InvalidDatabaseUrlError(DatabaseConfigurationError):
    """The configured PostgreSQL URL cannot be used safely."""

    code = "invalid_url"
