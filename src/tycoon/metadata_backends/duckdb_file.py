from __future__ import annotations

from pathlib import Path

import duckdb

from tycoon.metadata_backends.duckdb_sql import EVENT_ADAPTER, DuckDBSqlBackend

# The event parser lived here before the queries moved to duckdb_sql. Tests
# that parse a stored payload directly still import it from this module.
_EVENT_ADAPTER = EVENT_ADAPTER


class DuckDBFileBackend(DuckDBSqlBackend):
    """The metadata store in a local DuckDB file."""

    def __init__(self, path: Path, read_only: bool = False) -> None:
        super().__init__(read_only=read_only)
        self._path = path

    def _connect(self) -> duckdb.DuckDBPyConnection:
        if not self._read_only:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        return duckdb.connect(str(self._path), read_only=self._read_only)
