"""Warning categories tycoon emits, and the helpers that emit them.

Warnings go through the standard library's `warnings` module, so library
callers filter, escalate and assert them with the usual tools (`-W`,
`PYTHONWARNINGS`, `warnings.filterwarnings`, `pytest.warns`). The CLI renders
them to stderr; see `tycoon.utils.console.render_tycoon_warning_once`.
"""

from __future__ import annotations

import warnings


class TycoonWarning(UserWarning):
    """Base for every warning tycoon emits. Filter it with -W or PYTHONWARNINGS."""


class TycoonConfigWarning(TycoonWarning):
    """tycoon.yml holds something tycoon ignores or no longer acts on."""


class TycoonDeprecationWarning(TycoonWarning, FutureWarning):
    """A user-facing feature is deprecated.

    FutureWarning rather than DeprecationWarning, because Python hides
    DeprecationWarning outside `__main__` and the audience is end users.
    """


def deprecated(
    what: str,
    *,
    removed_in: str,
    replacement: str | None = None,
    since: str | None = None,
    how_to_migrate: str | None = None,
    stacklevel: int = 2,
) -> None:
    """Warn that `what` is deprecated and will be removed in tycoon `removed_in`.

    `stacklevel` means what it means to `warnings.warn` called where
    `deprecated()` is called: the default 2 blames the caller of the
    deprecated function. Pass `removed_in` as a string literal: a test reads
    every call in `src/` and fails once the installed version reaches it.
    """
    since_clause = f" since tycoon {since}" if since else ""
    parts = [f"{what} is deprecated{since_clause} and will be removed in tycoon {removed_in}."]
    if replacement:
        parts.append(f"Use {replacement} instead.")
    if how_to_migrate:
        parts.append(how_to_migrate)
    warnings.warn(" ".join(parts), TycoonDeprecationWarning, stacklevel=stacklevel + 1)


def config_warning(message: str, *, stacklevel: int = 2) -> None:
    """Warn that tycoon.yml holds something tycoon ignores or no longer acts on."""
    warnings.warn(message, TycoonConfigWarning, stacklevel=stacklevel + 1)
