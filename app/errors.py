"""Safe errors shared across the application boundaries."""


class NotFound(Exception):
    """The requested note does not exist."""


class DependencyUnavailable(Exception):
    """An external dependency cannot complete this operation."""


class CorruptEnvelope(Exception):
    """An envelope failed validation or authentication."""
