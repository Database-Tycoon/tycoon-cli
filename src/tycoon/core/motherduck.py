"""What counts as a MotherDuck target, how to print one safely, and whether a token is available.

This module imports only the standard library and ``tycoon.core.errors``, so
any caller can use it without loading typer, rich, pydantic or the
``tycoon.config`` singleton.

A token counts as available when any of these holds:

* ``MOTHERDUCK_TOKEN`` or ``motherduck_token`` is set in the environment.
  MotherDuck documents both spellings, and #450 and #477 accept both.
* The connection string carries ``motherduck_token=<value>`` in its query part.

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

from tycoon.core.errors import DestinationUnavailable

# DuckDB and dbt-duckdb treat both schemes as the same MotherDuck connection.
MOTHERDUCK_PREFIX = "md:"
MOTHERDUCK_PREFIXES = (MOTHERDUCK_PREFIX, "motherduck:")

TOKEN_ENV = "MOTHERDUCK_TOKEN"
TOKEN_ENV_NAMES = (TOKEN_ENV, "motherduck_token")
MISSING_TOKEN_FIX = f"export {TOKEN_ENV} and run again"

_QUERY_TOKEN_RE = re.compile(r"[?&]motherduck_token=[^&\s]", re.IGNORECASE)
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


def has_motherduck_token(target: str) -> bool:
    """True when a token is available from the environment or from ``target`` itself."""
    if any(os.environ.get(name, "").strip() for name in TOKEN_ENV_NAMES):
        return True
    return bool(_QUERY_TOKEN_RE.search(target))


def missing_token_message(target: str) -> str:
    """The one line shown when ``target`` has no token. The query part is dropped, as ``display_target`` does."""
    return f"No MotherDuck token for {_without_query(target)}: {MISSING_TOKEN_FIX}."


class MotherDuckTokenMissing(DestinationUnavailable):
    """A MotherDuck target was about to be opened with no token available.

    Opening it anyway would start DuckDB's browser sign-in and block, so callers
    raise this instead. ``message`` is safe to print; ``fix`` is the action to take.
    """

    code = "motherduck_token_missing"

    def __init__(self, target: str) -> None:
        super().__init__(missing_token_message(target), fix=MISSING_TOKEN_FIX)
        self.target = _without_query(target)
