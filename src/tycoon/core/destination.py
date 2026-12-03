"""The Destination protocol: one object per raw or warehouse database target.

A destination answers two kinds of question about a database. tycoon's own
read-only introspection (is it reachable, which tables and columns does it
hold) goes through ``ping``, ``list_tables`` and ``list_columns``; loading
goes through ``dlt_destination``, which hands back dlt's own destination so
dlt does the writing. Implementations live in ``tycoon.destinations``.

This module holds types only: no ``duckdb``, and ``dlt`` only for type
checking, so importing it costs nothing at CLI start-up.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Protocol, runtime_checkable

from pydantic import BaseModel

if TYPE_CHECKING:
    from dlt.common.destination import Destination as DltDestination

DestinationKind = Literal["duckdb", "motherduck"]


class TableRef(BaseModel, frozen=True):
    schema_name: str
    name: str


class ColumnRef(BaseModel, frozen=True):
    name: str
    data_type: str


@runtime_checkable
class Destination(Protocol):
    @property
    def kind(self) -> DestinationKind: ...

    @property
    def target(self) -> str:
        """The target as resolved. It can carry a credential, so redact it before printing."""
        ...

    def ping(self) -> bool:
        """Whether the database can be reached. Never raises and never creates anything."""
        ...

    def list_tables(self, schema_name: str | None = None) -> list[TableRef]:
        """Every table and view outside the catalog schemas, ordered by schema then name.

        Raises ``DestinationUnavailable`` when the database cannot be reached
        and ``DestinationError`` when it cannot be read.
        """
        ...

    def list_columns(self, schema_name: str, table_name: str) -> list[ColumnRef]:
        """The table's columns in declared order; empty when there is no such table.

        Raises ``DestinationUnavailable`` when the database cannot be reached
        and ``DestinationError`` when it cannot be read.
        """
        ...

    def dlt_destination(self) -> DltDestination:
        """dlt's destination for loading into this database. Raises ``DestinationError``."""
        ...
