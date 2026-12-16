"""Metadata store adapters, and the one place that picks an adapter for a location."""

from __future__ import annotations

from tycoon.core.errors import MetadataStoreMissing, MetadataUnavailable
from tycoon.core.metadata import MetadataBackend, MetadataLocation
from tycoon.core.motherduck import MISSING_TOKEN_FIX, display_target, has_motherduck_token, missing_token_message
from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend


def open_metadata_backend(location: MetadataLocation, *, read_only: bool = False) -> MetadataBackend:
    """The backend for ``location``, not yet opened: use it as a context manager.

    A read-only open of a store that doesn't exist raises ``MetadataStoreMissing``
    and creates nothing. A MotherDuck location raises ``MetadataUnavailable``
    before any connection is made: without a token it would start DuckDB's
    browser sign-in, and run history on MotherDuck is not available yet (#120).
    """
    if location.backend == "motherduck":
        if not has_motherduck_token(location.target):
            raise MetadataUnavailable(missing_token_message(location.target), fix=MISSING_TOKEN_FIX)
        if location.origin == "environment":
            fix = "Unset TYCOON_METADATA_PATH to keep run history in .tycoon/metadata.duckdb."
        else:
            fix = "Remove metadata.backend: motherduck from tycoon.yml to keep run history in .tycoon/metadata.duckdb."
        raise MetadataUnavailable(
            f"Run history on MotherDuck ({display_target(location.target)}) isn't available in this release.",
            fix=fix,
        )

    path = location.file
    assert path is not None  # every backend but motherduck is a local file
    if read_only and not path.exists():
        raise MetadataStoreMissing(
            f"No run history yet at {location.display()}.",
            fix="Run tycoon data sources run or tycoon data transform run to start capturing it.",
        )
    return DuckDBFileBackend(path, read_only=read_only)
