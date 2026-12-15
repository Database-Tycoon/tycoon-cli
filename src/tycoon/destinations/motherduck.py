"""A MotherDuck database as a Destination."""

from __future__ import annotations

import contextlib
import importlib.util
from typing import TYPE_CHECKING, Literal

import duckdb

from tycoon.core.destination import ColumnRef, TableRef
from tycoon.core.errors import DestinationError, MissingExtra
from tycoon.core.motherduck import (
    MOTHERDUCK_PREFIX,
    MotherDuckTokenMissing,
    display_target,
    has_motherduck_token,
    redact_secrets,
)

if TYPE_CHECKING:
    from dlt.common.destination import Destination as DltDestination

_MISSING_PYARROW = (
    "Loading into MotherDuck needs pyarrow, which tycoon does not install by default. "
    "Install the motherduck extra into the environment tycoon runs in "
    "(pip install 'database-tycoon[motherduck]') and run again."
)


class MotherDuckDestination:
    """A database on MotherDuck, addressed as ``md:<name>`` or ``motherduck:<name>``.

    Nothing connects without a token: DuckDB would start a browser sign-in
    and block (#460). Reads cannot open the database ``read_only``, because
    DuckDB refuses that for an ``md:`` connection, so write protection comes
    from the token's scope, as for ``tycoon data query``.

    Every connection is a network round trip, so ``ping`` and the reads share
    one, opened on first use and closed by ``close()`` or when the object is
    discarded. A scaffold over many tables then costs one connection, not one
    per table. A failed read closes it, and the next read opens a fresh one.
    """

    def __init__(self, target: str) -> None:
        self._target = target
        self._connection: duckdb.DuckDBPyConnection | None = None

    @property
    def kind(self) -> Literal["motherduck"]:
        return "motherduck"

    @property
    def target(self) -> str:
        """The target as passed. It may hold a ``?motherduck_token=`` query, so print it through ``display_target``."""
        return self._target

    def ping(self) -> bool:
        if not has_motherduck_token(self._target):
            return False
        try:
            self._execute("SELECT 1", [])
        except duckdb.Error:
            return False
        return True

    def list_tables(self, schema_name: str | None = None) -> list[TableRef]:
        # A MotherDuck connection sees every database on the account, so the
        # catalog filter keeps the listing to this one, as `data schema` does.
        query = (
            "SELECT table_schema, table_name FROM information_schema.tables "
            "WHERE table_catalog = current_database() "
            "AND table_schema NOT IN ('information_schema', 'pg_catalog')"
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
            "WHERE table_catalog = current_database() AND table_schema = ? AND table_name = ? "
            "ORDER BY ordinal_position",
            [schema_name, table_name],
        )
        return [ColumnRef(name=name, data_type=data_type) for name, data_type in rows]

    def dlt_destination(self) -> DltDestination:
        if not has_motherduck_token(self._target):
            raise MotherDuckTokenMissing(self._target)
        if importlib.util.find_spec("pyarrow") is None:
            raise MissingExtra(_MISSING_PYARROW, extra="motherduck", fix="pip install 'database-tycoon[motherduck]'")
        # Imported here, not at module level: dlt adds about two seconds to
        # every CLI start-up, and only loading needs it.
        import dlt

        # dlt parses only the md: spelling of a MotherDuck connection string.
        return dlt.destinations.motherduck(MOTHERDUCK_PREFIX + self._target.split(":", 1)[1])

    def _fetch(self, query: str, params: list[str]) -> list[tuple]:
        if not has_motherduck_token(self._target):
            raise MotherDuckTokenMissing(self._target)
        try:
            return self._execute(query, params)
        except duckdb.Error as exc:
            raise DestinationError(
                f"Could not read the MotherDuck database {display_target(self._target)}: {redact_secrets(str(exc))}",
                fix="Check that the database exists on MotherDuck and that the token can read it.",
            ) from exc

    def _execute(self, query: str, params: list[str]) -> list[tuple]:
        if self._connection is None:
            self._connection = duckdb.connect(self._target)
        try:
            return self._connection.execute(query, params).fetchall()
        except duckdb.Error:
            self.close()
            raise

    def close(self) -> None:
        """Close the shared connection, if one is open. The next read opens a new one."""
        connection, self._connection = self._connection, None
        if connection is not None:
            with contextlib.suppress(duckdb.Error):
                connection.close()
