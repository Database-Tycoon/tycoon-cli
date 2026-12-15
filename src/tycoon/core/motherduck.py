"""What counts as a MotherDuck target, how to print one safely, and whether a token is available.

This module imports only the standard library and ``tycoon.core.errors``, so
any caller can use it without loading typer, rich, pydantic or the
``tycoon.config`` singleton.

A token counts as available when any of these holds:

* ``MOTHERDUCK_TOKEN`` or ``motherduck_token`` is set in the environment.
  MotherDuck documents both spellings, and #450 and #477 accept both.
* The connection string carries ``motherduck_token=<value>`` in its query part,
  and the value holds no ``${...}``. tycoon.yml interpolation leaves ``${VAR}``
  in place when ``VAR`` is unset, and ``data sync --from`` and a source passed
  to the city directly are never interpolated, so DuckDB would read the literal
  text as the token and start the browser sign-in (#554).

The file ``~/.duckdb/motherduck_token`` is deliberately not a token source. On
DuckDB 1.5.4 with both variables unset, a valid token written to that file
still started the browser sign-in (#460), so a check that accepted the file
would let through exactly the case it exists to stop.

The city renderer keeps its own copies of these rules in
``tycoon_city.export.build`` (the token check), ``tycoon_city.catalog.tycoon_project``
(the prefixes) and ``tycoon_city.catalog.loader`` (redaction). Keep them in step
until #491 decides whether the city imports this module instead.
"""

from __future__ import annotations

import copyreg
import os
import re

from tycoon.core.errors import DestinationUnavailable

# DuckDB and dbt-duckdb treat both schemes as the same MotherDuck connection.
MOTHERDUCK_PREFIX = "md:"
MOTHERDUCK_PREFIXES = (MOTHERDUCK_PREFIX, "motherduck:")

TOKEN_ENV = "MOTHERDUCK_TOKEN"
TOKEN_ENV_NAMES = (TOKEN_ENV, "motherduck_token")
MISSING_TOKEN_FIX = f"export {TOKEN_ENV} and run again"

_QUERY_TOKEN_RE = re.compile(r"[?&]motherduck_token=([^&\s]*)", re.IGNORECASE)
# Any ``${...}``: ``${VAR}``, ``${VAR:-default}``, or text no interpolation would expand.
_ENV_REFERENCE_RE = re.compile(r"\$\{([^}]*)\}")
_VARIABLE_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MD_QUERY_RE = re.compile(r"((?:md|motherduck):[^\s'\"?]*)\?[^\s'\"]*", re.IGNORECASE)
# The key, any spaces around "=", and an opening quote stay; the value is masked
# and stops at a quote, so a closing quote survives too (SET motherduck_token = '...').
_MD_TOKEN_RE = re.compile(r"(motherduck_token\s*=\s*['\"]?)[^\s&'\"]+", re.IGNORECASE)


def _without_query(target: str) -> str:
    return target.split("?", 1)[0]


def is_motherduck(target: str) -> bool:
    """True when ``target`` is a MotherDuck connection string (``md:`` or ``motherduck:``).

    Only the start of the string counts, so a path that contains ``md:`` further in is a file.
    The scheme is matched case-insensitively, as DuckDB and dbt-duckdb do; callers keep the string as written.
    """
    return target.lower().startswith(MOTHERDUCK_PREFIXES)


def display_target(target: str) -> str:
    """A connection target that is safe to print.

    An ``md:`` or ``motherduck:`` string loses everything from ``?`` onwards, where a
    ``motherduck_token`` can sit; a local path is returned unchanged.
    """
    if is_motherduck(target):
        return _without_query(target)
    return target


def redact_secrets(text: str) -> str:
    """Strip md: query strings and motherduck_token values from free text, such as a DuckDB error."""
    return _MD_TOKEN_RE.sub(r"\1***", _MD_QUERY_RE.sub(r"\1", text))


def _query_token_values(target: str) -> list[str]:
    return [match.group(1) for match in _QUERY_TOKEN_RE.finditer(target)]


def is_token_value(value: str) -> bool:
    """True when ``value`` could be a token: not blank, and no ``${...}`` left unexpanded in it."""
    return bool(value.strip()) and not _ENV_REFERENCE_RE.search(value)


def unexpanded_token_reference(target: str) -> str | None:
    """The ``${VAR}`` a ``motherduck_token=`` value in ``target`` still refers to, or None.

    Only the variable name is kept, as ``${VAR}``: the rest of the reference, such as
    the default in ``${VAR:-default}``, can be the token itself and must not be printed.
    A reference that starts with no variable name is shown as ``${...}``.
    """
    for value in _query_token_values(target):
        reference = _ENV_REFERENCE_RE.search(value)
        if reference:
            name = _VARIABLE_NAME_RE.match(reference.group(1))
            return "${" + (name.group(0) if name else "...") + "}"
    return None


def has_motherduck_token(target: str) -> bool:
    """True when a token is available from the environment or from ``target`` itself."""
    if any(os.environ.get(name, "").strip() for name in TOKEN_ENV_NAMES):
        return True
    return any(is_token_value(value) for value in _query_token_values(target))


def missing_token_message(target: str) -> str:
    """The one line shown when ``target`` has no token. The query part is dropped, as ``display_target`` does.

    An unexpanded ``${...}`` is named as such, not as a variable to export: on paths that
    never interpolate (``data sync --from``, the city) exporting it would change nothing,
    while ``MOTHERDUCK_TOKEN`` works on every path.
    """
    reference = unexpanded_token_reference(target)
    reason = "" if reference is None else f"motherduck_token holds {reference}, which was not expanded; "
    return f"No MotherDuck token for {_without_query(target)}: {reason}{MISSING_TOKEN_FIX}."


class MotherDuckTokenMissing(DestinationUnavailable):
    """A MotherDuck target was about to be opened with no token available.

    Opening it anyway would start DuckDB's browser sign-in and block, so callers
    raise this instead. ``message`` is safe to print; ``fix`` is the action to take.
    """

    code = "motherduck.token_missing"

    def __init__(self, target: str) -> None:
        super().__init__(missing_token_message(target), fix=MISSING_TOKEN_FIX)
        self.target = _without_query(target)

    def __reduce__(self) -> tuple[object, ...]:
        # The default replays ``args`` (the message) as ``target``. Rebuild without
        # ``__init__`` so the message, including any unexpanded-reference reason the
        # stripped ``target`` no longer carries, comes back as it was.
        return (copyreg.__newobj__, (type(self), *self.args), self.__dict__)
