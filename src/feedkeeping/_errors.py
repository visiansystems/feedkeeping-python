from typing import Any, Optional


class FeedkeepingError(Exception):
    """Raised for every failed request.

    ``status`` is the HTTP status, or 0 when no answer came back (``connection_error``, ``timeout``,
    ``wait_timeout``). ``code`` is the API's error code, e.g. ``unknown_platform``, ``unauthorized``,
    ``not_cancellable``, ``plan_limit``. ``body`` is the parsed response body, when there was one.
    """

    def __init__(self, status: int, code: str, message: str, body: Optional[Any] = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.body = body

    def __str__(self) -> str:
        return f"{self.status} {self.code}: {self.message}"

    def __repr__(self) -> str:
        return f"FeedkeepingError(status={self.status!r}, code={self.code!r}, message={self.message!r})"
