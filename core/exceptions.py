"""Domain exceptions raised by the service layer.

``ServiceError`` carries a user-safe message: views catch it and surface the
message via Django messages without leaking internals. Any *unexpected*
exception (not a ServiceError) is treated as a bug and must propagate to
Django's error handling -- never swallow broad exceptions to fake success.
"""

from __future__ import annotations


class ServiceError(Exception):
    """A business-rule violation with a safe, human-readable message."""

    def __init__(self, message: str, *, code: str = "invalid"):
        super().__init__(message)
        self.code = code


class NotFoundError(ServiceError):
    """The referenced object does not exist or is not visible to the caller."""

    def __init__(self, message: str = "The requested item was not found."):
        super().__init__(message, code="not_found")


class ExternalServiceError(Exception):
    """An external integration (Open Library, SMTP) failed.

    Not a ``ServiceError``: callers translate this into graceful degradation
    (empty result / queued retry / log entry) instead of showing internals.
    """
