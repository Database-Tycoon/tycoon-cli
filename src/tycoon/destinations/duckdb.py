"""A local DuckDB file as a Destination."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Literal

import duckdb

from tycoon.core.destination import ColumnRef, TableRef
from tycoon.core.errors import DestinationError, DestinationUnavailable

if TYPE_CHECKING:
    from dlt.common.destination import Destination as DltDestination


class DuckDBDestination:
    """A DuckDB database file on local disk.

    Reads open the file read-only and never create it. ``target`` keeps the
    spelling the caller passed, because that exact string is what dlt
    receives as credentials.
    """

    def __init__(self, path: str | Path) -> None:
        self._target = str(path)
        self._path = Path(path)

    @property
    def kind(self) -> Literal["duckdb"]:
        return "duckdb"

    @property
    def target(self) -> str:
        return self._target

    def ping(self) -> bool:
        try:
            return self._path.is_file()
        except OSError:
            return False

    def list_tables(self, schema_name: str | None = None) -> list[TableRef]:
        query = (
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_schema NOT IN ('information_schema', 'pg_catalog')"
        )
        params: list[str] = []
        if schema_name is not None:
            query += " AND table_schema = ?"
            params.append(schema_name)
        rows = self._fetch(query + " ORDER BY table_schema, table_name", params)
        return [TableRef(schema_name=schema, name=name) for schema, name in rows]

    def list_columns(self, schema_name: str, table_name: str) -> list[ColumnRef]:
        rows = self._fetch(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position",
            [schema_name, table_name],
        )
        return [ColumnRef(name=name, data_type=data_type) for name, data_type in rows]

    def dlt_destination(self) -> DltDestination:
        # Imported here, not at module level: dlt adds about two seconds to
        # every CLI start-up, and only loading needs it.
        import dlt

        return dlt.destinations.duckdb(self._target)

    def _fetch(self, query: str, params: list[str]) -> list[tuple]:
        if not self.ping():
            raise DestinationUnavailable(
                "The DuckDB database file does not exist yet.",
                fix="It is created by the first load into it; which command does that depends on the database's role.",
            )
        try:
            with duckdb.connect(self._target, read_only=True) as con:
                return con.execute(query, params).fetchall()
        except duckdb.Error as exc:
            raise DestinationError(
                f"Could not read the DuckDB database ({type(exc).__name__}).",
                fix="Check that the file is a DuckDB database and that no other process holds it open for writing.",
            ) from exc
