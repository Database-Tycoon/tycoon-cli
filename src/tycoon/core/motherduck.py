"""What counts as a MotherDuck target, how to print one safely, and whether a token is available.

This module imports only the standard library, so any caller can use it
without loading typer, rich, pydantic or the ``tycoon.config`` singleton.

A token counts as available when any of these holds:

* ``MOTHERDUCK_TOKEN`` or ``motherduck_token`` is set in the environment.
  MotherDuck documents both spellings, and #450 and #477 accept both.
* The connection string carries ``motherduck_token=<value>`` in its query part,
  and the value is not an unexpanded ``${VAR}`` reference. tycoon and the city
  leave ``${VAR}`` in place when ``VAR`` is unset, and DuckDB would read the
  literal text as the token and start the browser sign-in (#554).

The file ``~/.duckdb/motherduck_token`` is deliberately not a token source. On
DuckDB 1.5.4 with both variables unset, a valid token written to that file
still started the browser sign-in (#460), so a check that accepted the file
would let through exactly the case it exists to stop.

The city renderer keeps its own copies of these rules in
``tycoon_city.export.build`` (the token check) and ``tycoon_city.catalog.loader``
(the prefixes and redaction). Keep them in step until #491 decides whether the
city imports this module instead.
"""

from __future__ import annotations

import os
import re

# DuckDB and dbt-duckdb treat both schemes as the same MotherDuck connection.
MOTHERDUCK_PREFIX = "md:"
MOTHERDUCK_PREFIXES = (MOTHERDUCK_PREFIX, "motherduck:")

TOKEN_ENV = "MOTHERDUCK_TOKEN"
TOKEN_ENV_NAMES = (TOKEN_ENV, "motherduck_token")
MISSING_TOKEN_FIX = f"export {TOKEN_ENV} and run again"

_QUERY_TOKEN_RE = re.compile(r"[?&]motherduck_token=([^&\s]*)", re.IGNORECASE)
# ``${VAR}`` and ``${VAR:-default}``, the two forms tycoon.yml interpolation reads.
_ENV_REFERENCE_RE = re.compile(r"\$\{([^}:]+)(?::-[^}]*)?\}")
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


def unset_token_variable(target: str) -> str | None:
    """The unset variable a ``motherduck_token=${VAR}`` value in ``target`` refers to, or None.

    A reference to a variable that is set but was left unexpanded is still not a
    token, but exporting that variable again would not help, so it is not named.
    """
    for value in _query_token_values(target):
        for reference in _ENV_REFERENCE_RE.finditer(value):
            variable = reference.group(1)
            if not os.environ.get(variable, "").strip():
                return variable
    return None


def has_motherduck_token(target: str) -> bool:
    """True when a token is available from the environment or from ``target`` itself."""
    if any(os.environ.get(name, "").strip() for name in TOKEN_ENV_NAMES):
        return True
    return any(value and not _ENV_REFERENCE_RE.search(value) for value in _query_token_values(target))


def missing_token_fix(target: str) -> str:
    """The action to take: export the variable ``target`` refers to but is unset, else ``MOTHERDUCK_TOKEN``."""
    variable = unset_token_variable(target)
    return MISSING_TOKEN_FIX if variable is None else f"export {variable} and run again"


def missing_token_message(target: str) -> str:
    """The one line shown when ``target`` has no token. The query part is dropped, as ``display_target`` does."""
    variable = unset_token_variable(target)
    reason = "" if variable is None else f"motherduck_token refers to ${{{variable}}}, which is not set; "
    return f"No MotherDuck token for {_without_query(target)}: {reason}{missing_token_fix(target)}."


class MotherDuckTokenMissing(RuntimeError):
    """A MotherDuck target was about to be opened with no token available.

    Opening it anyway would start DuckDB's browser sign-in and block, so callers
    raise this instead. ``message`` is safe to print; ``fix`` is the action to take.
    """

    def __init__(self, target: str) -> None:
        self.target = _without_query(target)
        self.message = missing_token_message(target)
        self.fix = missing_token_fix(target)
        super().__init__(self.message)
