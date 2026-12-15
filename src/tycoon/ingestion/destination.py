"""The dlt destination for a raw database target.

Source shims that ``tycoon data sources add`` wrote to users' disks import
``raw_destination`` from here, so its name and signature stay as they are.
"""

from __future__ import annotations

from pathlib import Path

from dlt.common.destination import Destination

from tycoon.core.errors import DestinationError, IngestionError
from tycoon.core.motherduck import MotherDuckTokenMissing
from tycoon.destinations import build_destination

RAW_TOKEN_MESSAGE = (
    "database.raw is MotherDuck, but MOTHERDUCK_TOKEN is not set in the environment. Export it in the "
    "shell that runs tycoon, then run again: tycoon does not read .env files, and a token that is only "
    "in .dlt/secrets.toml is not used. Create a token at app.motherduck.com."
)


def raw_destination(target: str | Path) -> Destination:
    """The dlt destination for ``database.raw``.

    A MotherDuck target (``md:`` or ``motherduck:``) gets dlt's motherduck
    destination, a local DuckDB file path gets the duckdb one. dlt does not
    create the MotherDuck database, which has to exist before the first run.
    A destination that cannot be loaded into raises ``IngestionError``.
    """
    try:
        return build_destination(target).dlt_destination()
    except MotherDuckTokenMissing as exc:
        raise IngestionError(RAW_TOKEN_MESSAGE, fix=exc.fix) from exc
    except DestinationError as exc:
        raise IngestionError(exc.message, fix=exc.fix) from exc
