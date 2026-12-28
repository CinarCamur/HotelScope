"""Expected service failures. Keep details about inaccessible resources private."""


class BusinessError(Exception):
    """Base for failures that a future transport adapter can translate."""


class InvalidInput(BusinessError):
    """The operation input failed validation."""


class AccessDenied(BusinessError):
    """The identity or role cannot perform this operation."""


class NotFound(BusinessError):
    """No live resource is visible within the authorized scope."""


class Conflict(BusinessError):
    """A visible resource conflicts with the requested change."""
