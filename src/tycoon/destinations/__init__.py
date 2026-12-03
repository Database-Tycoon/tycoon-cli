"""Destination adapters, and the one place that picks between them."""

from __future__ import annotations

from pathlib import Path

from tycoon.core.destination import Destination
from tycoon.core.errors import DestinationError
from tycoon.destinations.duckdb import DuckDBDestination
from tycoon.project import is_motherduck

__all__ = ["DuckDBDestination", "build_destination"]


def build_destination(target: str | Path) -> Destination:
    """The destination for a resolved target, such as ``config.raw_target``.

    A local path gets a ``DuckDBDestination``. A MotherDuck target
    (``md:`` or ``motherduck:``) has no adapter yet: #118 adds it, and until
    then ``raw_destination`` keeps loading into MotherDuck on its own.
    """
    if is_motherduck(str(target)):
        raise DestinationError(
            "MotherDuck targets are not supported here yet; only a local DuckDB file is.",
            fix="Use tycoon.ingestion.destination.raw_destination to load into MotherDuck.",
        )
    return DuckDBDestination(target)
