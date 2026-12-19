from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel

from tycoon.core.destination import Destination
from tycoon.core.events import BaseEvent
from tycoon.core.ledger import (
    DbtInvocation,
    DbtInvocationSummary,
    DbtNodeResult,
    DltTrace,
    ManifestSnapshot,
    MetadataCounts,
    NodeStanding,
    SchemaChange,
)
from tycoon.core.motherduck import display_target

MetadataBackendKind = Literal["duckdb_file", "motherduck"]

_DEFAULT_STORE = Path(".tycoon") / "metadata.duckdb"


class MetadataLocation(BaseModel, frozen=True):
    """Where a project's run history lives, and where that setting came from."""

    backend: MetadataBackendKind
    target: str  # a file path, or "md:<database>"
    origin: Literal["default", "tycoon.yml", "environment"]
    project_root: Path | None = None  # makes display() relative; None prints the target as is

    @property
    def file(self) -> Path | None:
        """The store's file, or None when it isn't a local file."""
        return Path(self.target) if self.backend == "duckdb_file" else None

    def display(self) -> str:
        """The location, safe to print: never a token, relative to the project root when inside it."""
        path = self.file
        if path is None:
            return display_target(self.target)
        if self.project_root is not None and path.is_relative_to(self.project_root):
            return str(path.relative_to(self.project_root))
        return str(path)

    @classmethod
    def default(cls, project_root: Path) -> MetadataLocation:
        """``<root>/.tycoon/metadata.duckdb``, where every tycoon release has kept run history."""
        return cls(
            backend="duckdb_file",
            target=str(project_root / _DEFAULT_STORE),
            origin="default",
            project_root=project_root,
        )

    @classmethod
    def default_from_file(cls, file: Path) -> MetadataLocation:
        """The default location, given its file instead of the project root.

        For readers that still take the store's path. Each one moves to a
        resolved location once it takes a ``MetadataLocation`` itself. Any
        other file raises ``ValueError``, so a path can't be labelled as the
        default when it isn't.
        """
        location = cls.default(file.parent.parent)
        if location.file != file:
            raise ValueError(f"{file} is not a project's default metadata store")
        return location


class EventFilter(BaseModel):
    source_id: str | None = None
    event_type: str | None = None
    since: datetime | None = None


class MetadataBackend(Protocol):
    def append_event(self, event: BaseEvent) -> None: ...
    def query_events(self, filter: EventFilter | None = None) -> list[BaseEvent]: ...
    def upsert_snapshot(self, kind: str, key: str, blob: dict) -> None: ...
    def read_snapshot(self, kind: str, key: str) -> dict | None: ...

    def record_dbt_invocation(self, invocation: DbtInvocation) -> bool:
        """Record one dbt invocation and its nodes. ``False``, writing nothing, when it is already recorded."""
        ...

    def latest_manifest_snapshot(self, *, excluding: str) -> ManifestSnapshot | None:
        """The newest manifest snapshot of any invocation but ``excluding``, by generation time."""
        ...

    def record_manifest_snapshot(
        self, snapshot: ManifestSnapshot, changes: Sequence[SchemaChange], *, previous: str | None
    ) -> bool:
        """Record a manifest snapshot and its changes since the snapshot of invocation ``previous``.

        ``False``, writing nothing, when a snapshot of the same invocation is already recorded.
        """
        ...

    def mirror_dlt_loads(self, raw: Destination) -> int:
        """Copy every dlt load in ``raw``, and its row count per table, into run history.

        Loads already mirrored are left as they are. Returns how many loads
        ``raw`` holds, mirrored before or not. Only a local DuckDB file is
        read; any other destination, such as MotherDuck, returns 0 and writes
        nothing, as does a file that doesn't exist.
        """
        ...

    def has_dlt_trace(self, transaction_id: str | int) -> bool:
        """Whether a dlt run with this transaction id is already recorded."""
        ...

    def record_dlt_trace(self, trace: DltTrace) -> bool:
        """Record one dlt pipeline run, its steps and its jobs. ``False``, writing nothing, when it is already recorded."""
        ...

    def dbt_node_standings(
        self,
        unique_ids: Collection[str] | None = None,
        *,
        resource_type: str | None = None,
        commands: Collection[str] | None = None,
    ) -> dict[str, NodeStanding]:
        """Each node's newest status and last success, keyed by unique id.

        ``None`` for a filter means no filter; an empty collection matches nothing.
        """
        ...

    def dbt_invocations(
        self,
        *,
        id_prefix: str | None = None,
        command: str | None = None,
        captured_between: tuple[datetime, datetime] | None = None,
    ) -> list[DbtInvocationSummary]:
        """Captured dbt invocations, newest first.

        ``id_prefix`` matches literally (``%`` and ``_`` are not wildcards).
        ``captured_between`` is inclusive at both ends; naive bounds are read
        as UTC, as in ``query_events``. Invocations with no recorded start
        time sort after every invocation that has one.
        """
        ...

    def dbt_node_results(self, invocation_id: str) -> list[DbtNodeResult]:
        """Every node's result in one invocation, ordered by unique id."""
        ...

    def counts(self) -> MetadataCounts: ...

    def __enter__(self) -> MetadataBackend: ...
    def __exit__(self, *args: object) -> None: ...
