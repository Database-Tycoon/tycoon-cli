"""Destination adapters, and the one place that picks between them."""

from __future__ import annotations

from pathlib import Path

from tycoon.core.destination import Destination
from tycoon.core.motherduck import is_motherduck
from tycoon.destinations.duckdb import DuckDBDestination
from tycoon.destinations.motherduck import MotherDuckDestination

__all__ = ["DuckDBDestination", "MotherDuckDestination", "build_destination"]


def build_destination(target: str | Path) -> Destination:
    """The destination for a resolved target, such as ``config.raw_target``.

    A MotherDuck target (``md:`` or ``motherduck:``, in any case) gets a
    ``MotherDuckDestination``; anything else is a local DuckDB file path.
    Building one never connects.
    """
    text = str(target)
    if is_motherduck(text):
        return MotherDuckDestination(text)
    return DuckDBDestination(target)
