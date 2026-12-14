"""Typed errors shared across tycoon's layers.

Every tycoon failure that callers can act on derives from ``TycoonError``, so
a caller can catch one base, read a stable ``code`` instead of matching on
message text, and show the ``fix`` when there is one. The base is a
``RuntimeError`` so existing ``except RuntimeError`` handlers keep matching.
"""

from __future__ import annotations

from typing import Any, ClassVar


class TycoonError(RuntimeError):
    """Base for tycoon's own errors.

    Takes the same positional arguments as ``RuntimeError``, so ``str(exc)`` is
    unchanged; ``fix`` is keyword-only.
    """

    code: ClassVar[str] = "tycoon.error"

    def __init__(self, *args: object, fix: str | None = None) -> None:
        super().__init__(*args)
        self.message = str(self)
        self.fix = fix


class IngestionError(TycoonError):
    """Raised by ingestion with a user-friendly message already set."""

    code = "ingestion.failed"


class DestinationError(TycoonError):
    """A raw or warehouse database could not be read or loaded into."""

    code = "destination.error"


class DestinationUnavailable(DestinationError):
    """The database is not there to read: a missing file, or a target that cannot be reached."""

    code = "destination.unavailable"


class MissingExtra(DestinationError):
    """A destination needs an optional dependency that is not installed.

    ``extra`` names the package extra that provides it, and ``fix`` is the
    command that installs it.
    """

    code = "environment.missing_extra"

    def __init__(self, *args: object, extra: str = "", fix: str | None = None) -> None:
        super().__init__(*args, fix=fix)
        self.extra = extra

    def __reduce__(self) -> tuple[Any, ...]:
        # The default replays only ``args``; the state restores ``extra`` and ``fix``.
        return (type(self), self.args, self.__dict__)
