"""Refuse to open a MotherDuck target when no token is available (#460).

With no token, DuckDB's MotherDuck extension starts a browser sign-in and
waits for it to finish. At a terminal that is a surprise; in a script, a CI
job or a coding agent it is a hang. Commands that open an ``md:`` or
``motherduck:`` target call :func:`require_motherduck_token` first and exit
with one line instead.

The rule for what counts as a token lives in :mod:`tycoon.core.motherduck`,
which imports only the standard library. This module is the command-line
edge of that rule: it prints the message and exits.
"""

from __future__ import annotations

import typer

from tycoon.core.motherduck import (
    TOKEN_ENV as TOKEN_ENV,
    has_motherduck_token as has_motherduck_token,
    is_motherduck,
    missing_token_message as missing_token_message,
)
from tycoon.utils.console import error


def require_motherduck_token(target: str) -> None:
    """Exit 1 with one line when ``target`` is MotherDuck and no token is available.

    A local path returns at once: it never reaches the token lookup.
    """
    if not is_motherduck(target):
        return
    if has_motherduck_token(target):
        return
    error(missing_token_message(target))
    raise typer.Exit(1)
