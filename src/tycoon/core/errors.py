"""Typed errors shared across tycoon's layers.

Every tycoon failure that callers can act on derives from ``TycoonError``, so
a caller can catch one base, read a stable ``code`` instead of matching on
message text, and show the ``fix`` when there is one. The base is a
``RuntimeError`` so existing ``except RuntimeError`` handlers keep matching.
"""

from __future__ import annotations

from typing import ClassVar


class TycoonError(RuntimeError):
    """Base for tycoon's own errors. ``str(exc)`` is the message alone."""

    code: ClassVar[str] = "tycoon_error"

    def __init__(self, message: str, *, fix: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.fix = fix


class IngestionError(TycoonError):
    """Raised by ingestion with a user-friendly message already set."""

    code = "ingestion_failed"
