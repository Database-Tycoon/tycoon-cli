"""The metadata schema and every metadata query, written once against a DuckDB connection.

The store holds two groups of tables. ``EVENTS_DDL`` creates ``events`` and
``snapshots``, which a writable backend creates when it opens.
``OBSERVABILITY_DDL`` creates the ten run-history tables, which
``tycoon.observability.ensure_schema`` and every capture write create before
writing. The two stay separate so that opening a backend never adds the
run-history tables to a file that doesn't have them yet.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Self

import duckdb
from pydantic import TypeAdapter, ValidationError

from tycoon.core.destination import Destination
from tycoon.core.errors import MetadataUnavailable
from tycoon.core.events import BaseEvent, Event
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
from tycoon.core.metadata import EventFilter
from tycoon.core.motherduck import redact_secrets

EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)

_SUCCESS_STATUSES = ["success", "pass"]

_DLT_INTERNAL_TABLES = {"_dlt_loads", "_dlt_pipeline_state", "_dlt_version"}

# The name the raw database is attached under while its loads are mirrored.
_RAW_ALIAS = "_tycoon_raw_capture"


def instant(column: str) -> str:
    """SQL for a stored time as an instant.

    Capture binds aware UTC datetimes into naive ``TIMESTAMP`` columns, which
    DuckDB stores as wall-clock time in the writing session's time zone.
    Casting back to ``TIMESTAMPTZ`` reads that wall-clock time in the reading
    session's zone, which recovers the instant when both share a zone. On a
    ``TIMESTAMPTZ`` column the cast is a no-op.
    """
    return f"{column}::TIMESTAMPTZ"


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


_LOCKED_OR_UNREADABLE_FIX = (
    "Wait for the other tycoon or DuckDB process using it to finish, or check that the file is a DuckDB database."
)


@contextmanager
def _store_errors_as_unavailable() -> Iterator[None]:
    """Re-raise a DuckDB failure on the store as MetadataUnavailable, keeping DuckDB's words.

    The message is DuckDB's own text with any MotherDuck token removed, so a
    caller that prints ``str(exc)`` shows what it showed before. Only a failure
    to open or read the file (DuckDB's ``IOException``: a lock held elsewhere,
    or a file that isn't DuckDB) carries a fix; a schema mismatch has no
    single fix to suggest.
    """
    try:
        yield
    except duckdb.Error as exc:
        fix = _LOCKED_OR_UNREADABLE_FIX if isinstance(exc, duckdb.IOException) else None
        raise MetadataUnavailable(redact_secrets(str(exc)), fix=fix) from exc


EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS events (
    event_id    TEXT PRIMARY KEY,
    event_type  TEXT NOT NULL,
    source_id   TEXT NOT NULL,
    runtime_id  TEXT NOT NULL,
    timestamp   TIMESTAMPTZ NOT NULL,
    payload     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_timestamp  ON events (timestamp);
CREATE INDEX IF NOT EXISTS idx_events_source_id  ON events (source_id);
CREATE INDEX IF NOT EXISTS idx_events_event_type ON events (event_type);

CREATE TABLE IF NOT EXISTS snapshots (
    kind        TEXT NOT NULL,
    key         TEXT NOT NULL,
    blob        TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (kind, key)
);
"""

OBSERVABILITY_DDL = """
CREATE TABLE IF NOT EXISTS dlt_runs (
    source_schema        VARCHAR NOT NULL,
    load_id              VARCHAR NOT NULL,
    status               INTEGER,
    inserted_at          TIMESTAMP,
    schema_version_hash  VARCHAR,
    captured_at          TIMESTAMP,
    PRIMARY KEY (source_schema, load_id)
);

CREATE TABLE IF NOT EXISTS dlt_rows_by_table (
    source_schema  VARCHAR NOT NULL,
    table_name     VARCHAR NOT NULL,
    load_id        VARCHAR NOT NULL,
    rows_loaded    BIGINT,
    captured_at    TIMESTAMP,
    PRIMARY KEY (source_schema, table_name, load_id)
);

CREATE TABLE IF NOT EXISTS dbt_runs (
    invocation_id   VARCHAR PRIMARY KEY,
    command         VARCHAR,
    started_at      TIMESTAMP,
    elapsed_s       DOUBLE,
    success         BOOLEAN,
    models_ok       INTEGER,
    models_error    INTEGER,
    tests_passed    INTEGER,
    tests_failed    INTEGER,
    dbt_version     VARCHAR,
    target_name     VARCHAR,
    captured_at     TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dbt_nodes (
    invocation_id     VARCHAR NOT NULL,
    node_name         VARCHAR NOT NULL,
    resource_type     VARCHAR,
    status            VARCHAR,
    execution_time_s  DOUBLE,
    rows_affected     BIGINT,
    compile_time_s    DOUBLE,
    message           VARCHAR,
    PRIMARY KEY (invocation_id, node_name)
);

CREATE TABLE IF NOT EXISTS dlt_trace_runs (
    transaction_id    VARCHAR PRIMARY KEY,
    pipeline_name     VARCHAR,
    started_at        TIMESTAMP,
    finished_at       TIMESTAMP,
    duration_s        DOUBLE,
    engine_version    INTEGER,
    success           BOOLEAN,
    exception         VARCHAR,
    captured_at       TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dlt_trace_steps (
    transaction_id  VARCHAR NOT NULL,
    step            VARCHAR NOT NULL,
    started_at      TIMESTAMP,
    finished_at     TIMESTAMP,
    duration_s      DOUBLE,
    step_exception  VARCHAR,
    PRIMARY KEY (transaction_id, step)
);

CREATE TABLE IF NOT EXISTS dlt_trace_jobs (
    transaction_id   VARCHAR NOT NULL,
    load_id          VARCHAR NOT NULL,
    job_id           VARCHAR NOT NULL,
    table_name       VARCHAR,
    file_format      VARCHAR,
    state            VARCHAR,
    file_size_bytes  BIGINT,
    elapsed_s        DOUBLE,
    failed_message   VARCHAR,
    created_at       TIMESTAMP,
    PRIMARY KEY (transaction_id, job_id)
);

CREATE TABLE IF NOT EXISTS dbt_manifest_snapshots (
    invocation_id       VARCHAR PRIMARY KEY,
    generated_at        TIMESTAMP,
    dbt_schema_version  VARCHAR,
    fingerprint_json    VARCHAR,
    captured_at         TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dbt_schema_changes (
    invocation_id       VARCHAR NOT NULL,
    prev_invocation_id  VARCHAR,
    change_type         VARCHAR NOT NULL,
    unique_id           VARCHAR NOT NULL,
    column_name         VARCHAR,
    old_value           VARCHAR,
    new_value           VARCHAR,
    captured_at         TIMESTAMP,
    PRIMARY KEY (invocation_id, change_type, unique_id, column_name)
);

CREATE TABLE IF NOT EXISTS fivetran_connectors (
    connector_id   VARCHAR NOT NULL,
    name           VARCHAR,
    service        VARCHAR,
    schema_name    VARCHAR,
    paused         BOOLEAN,
    sync_state     VARCHAR,
    setup_state    VARCHAR,
    update_state   VARCHAR,
    succeeded_at   TIMESTAMP,
    failed_at      TIMESTAMP,
    captured_at    TIMESTAMP NOT NULL,
    PRIMARY KEY (connector_id, captured_at)
);
"""


def _identifier(name: str) -> str:
    """A quoted SQL identifier, for the schema and table names dlt chose."""
    return '"' + name.replace('"', '""') + '"'


def _readable_fingerprint(fingerprint_json: str | None) -> dict[str, dict] | None:
    """The stored fingerprint, or ``None`` when it isn't one tycoon wrote.

    A hand-edited row can hold valid JSON of the wrong shape. Returning it would
    crash the next manifest diff after dbt has already run, so anything but
    ``{unique_id: {checksum, resource_type, columns: {name: type}}}`` reads as
    ``None`` and the next manifest is diffed against nothing.
    """
    if not fingerprint_json:
        return None
    try:
        fingerprint = json.loads(fingerprint_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(fingerprint, dict):
        return None
    for node in fingerprint.values():
        if not isinstance(node, dict):
            return None
        if not all(isinstance(node.get(key), str | None) for key in ("checksum", "resource_type")):
            return None
        columns = node.get("columns")
        if columns is not None and not (
            isinstance(columns, dict) and all(isinstance(kind, str | None) for kind in columns.values())
        ):
            return None
    return fingerprint


class DuckDBSqlBackend:
    """Every ``MetadataBackend`` method, written once against a DuckDB connection.

    Subclasses say where the database is by implementing ``_connect``.

    Opening and every read raise ``MetadataUnavailable`` when DuckDB fails.
    Writes (``append_event``, ``upsert_snapshot``, ``mirror_dlt_loads`` and the
    ``record_*`` methods) still raise DuckDB's own ``duckdb.Error``.
    """

    def __init__(self, *, read_only: bool = False) -> None:
        self._read_only = read_only
        self._con: duckdb.DuckDBPyConnection | None = None

    def _connect(self) -> duckdb.DuckDBPyConnection:
        raise NotImplementedError

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        if self._con is None:
            raise RuntimeError(f"Backend is not open. Use {type(self).__name__} as a context manager.")
        return self._con

    def __enter__(self) -> Self:
        with _store_errors_as_unavailable():
            self._con = self._connect()
            if not self._read_only:
                try:
                    self._con.execute(EVENTS_DDL)
                except duckdb.Error:
                    # __exit__ never runs when __enter__ raises, so close here.
                    self._con.close()
                    self._con = None
                    raise
        return self

    def __exit__(self, *args: object) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None

    def append_event(self, event: BaseEvent) -> None:
        self.connection.execute(
            """
            INSERT INTO events (event_id, event_type, source_id, runtime_id, timestamp, payload)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                event.event_id,
                event.event_type,
                event.source_id,
                event.runtime_id,
                event.timestamp,
                event.model_dump_json(),
            ],
        )

    def query_events(self, filter: EventFilter | None = None) -> list[BaseEvent]:
        if not self._has_tables("events"):
            # A read-only open never creates the table, and a store only dbt has
            # written to has none: no history yet, not an unreadable store.
            return []
        where_clauses: list[str] = []
        params: list[object] = []

        if filter is not None:
            if filter.source_id is not None:
                where_clauses.append("source_id = ?")
                params.append(filter.source_id)
            if filter.event_type is not None:
                where_clauses.append("event_type = ?")
                params.append(filter.event_type)
            if filter.since is not None:
                since = filter.since
                if since.tzinfo is None:
                    since = since.replace(tzinfo=UTC)
                where_clauses.append("timestamp >= ?")
                params.append(since)

        where = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        rows = self._read(f"SELECT payload FROM events {where} ORDER BY timestamp ASC, event_id ASC", params)

        events: list[BaseEvent] = []
        for row in rows:
            try:
                events.append(EVENT_ADAPTER.validate_json(row[0]))
            except ValidationError:
                # An event type a newer tycoon wrote, or a payload this version
                # can't parse: skipping it is what keeps a downgrade readable.
                continue
        return events

    def upsert_snapshot(self, kind: str, key: str, blob: dict) -> None:
        now = datetime.now(tz=UTC)
        self.connection.execute(
            """
            INSERT INTO snapshots (kind, key, blob, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (kind, key) DO UPDATE SET blob = excluded.blob, updated_at = excluded.updated_at
            """,
            [kind, key, json.dumps(blob), now],
        )

    def read_snapshot(self, kind: str, key: str) -> dict | None:
        rows = self._read("SELECT blob FROM snapshots WHERE kind = ? AND key = ?", [kind, key])
        return json.loads(rows[0][0]) if rows else None

    def record_dbt_invocation(self, invocation: DbtInvocation) -> bool:
        con = self.connection
        con.execute(OBSERVABILITY_DDL)
        if con.execute("SELECT 1 FROM dbt_runs WHERE invocation_id = ?", [invocation.invocation_id]).fetchone():
            return False

        con.execute(
            """
            INSERT INTO dbt_runs
              (invocation_id, command, started_at, elapsed_s, success,
               models_ok, models_error, tests_passed, tests_failed,
               dbt_version, target_name, captured_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                invocation.invocation_id,
                invocation.command,
                invocation.started_at,
                invocation.elapsed_s,
                invocation.success,
                invocation.models_ok,
                invocation.models_errored,
                invocation.tests_passed,
                invocation.tests_failed,
                invocation.dbt_version,
                invocation.target,
                datetime.now(tz=UTC),
            ],
        )
        for node in invocation.nodes:
            con.execute(
                """
                INSERT INTO dbt_nodes
                  (invocation_id, node_name, resource_type, status,
                   execution_time_s, rows_affected, compile_time_s, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                [
                    invocation.invocation_id,
                    node.unique_id,
                    node.resource_type,
                    node.status,
                    node.execution_time_s,
                    node.rows_affected,
                    node.compile_time_s,
                    node.message,
                ],
            )
        return True

    def latest_manifest_snapshot(self, *, excluding: str) -> ManifestSnapshot | None:
        if not self._has_tables("dbt_manifest_snapshots"):
            return None
        rows = self._read(
            "SELECT invocation_id, "
            # a hand-edited 'infinity' would overflow Python's datetime: read it as unknown
            f"CASE WHEN isfinite(generated_at) THEN {instant('generated_at')} END, "
            "dbt_schema_version, fingerprint_json "
            "FROM dbt_manifest_snapshots WHERE invocation_id <> ? "
            "ORDER BY COALESCE(generated_at, captured_at) DESC LIMIT 1",
            [excluding],
        )
        if not rows:
            return None
        invocation_id, generated_at, dbt_schema_version, fingerprint_json = rows[0]
        fingerprint = _readable_fingerprint(fingerprint_json)
        return ManifestSnapshot(
            invocation_id=invocation_id,
            generated_at=_utc(generated_at),
            dbt_schema_version=dbt_schema_version,
            fingerprint=fingerprint,
        )

    def record_manifest_snapshot(
        self, snapshot: ManifestSnapshot, changes: Sequence[SchemaChange], *, previous: str | None
    ) -> bool:
        con = self.connection
        con.execute(OBSERVABILITY_DDL)
        exists = con.execute(
            "SELECT 1 FROM dbt_manifest_snapshots WHERE invocation_id = ?", [snapshot.invocation_id]
        ).fetchone()
        if exists:
            return False

        captured_at = datetime.now(tz=UTC)
        con.execute(
            """
            INSERT INTO dbt_manifest_snapshots
              (invocation_id, generated_at, dbt_schema_version,
               fingerprint_json, captured_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                snapshot.invocation_id,
                snapshot.generated_at,
                snapshot.dbt_schema_version,
                json.dumps(snapshot.fingerprint, sort_keys=True),
                captured_at,
            ],
        )
        for change in changes:
            con.execute(
                """
                INSERT INTO dbt_schema_changes
                  (invocation_id, prev_invocation_id, change_type, unique_id,
                   column_name, old_value, new_value, captured_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                [
                    snapshot.invocation_id,
                    previous,
                    change.change_type,
                    change.unique_id,
                    change.column_name,
                    change.old_value,
                    change.new_value,
                    captured_at,
                ],
            )
        return True

    def mirror_dlt_loads(self, raw: Destination) -> int:
        if raw.kind != "duckdb" or not raw.ping():
            return 0
        con = self.connection
        con.execute(OBSERVABILITY_DDL)
        # ATTACH, not a second connection: dlt may still hold the raw file open
        # with its own config, and DuckDB refuses a second open of the same file
        # with a different one in one process (#24). An attached file coexists.
        path = raw.target.replace("'", "''")
        con.execute(f"ATTACH '{path}' AS {_identifier(_RAW_ALIAS)} (READ_ONLY)")
        try:
            return self._mirror_attached_loads(con)
        finally:
            con.execute(f"DETACH {_identifier(_RAW_ALIAS)}")

    def _mirror_attached_loads(self, con: duckdb.DuckDBPyConnection) -> int:
        captured_at = datetime.now(tz=UTC)
        raw = _identifier(_RAW_ALIAS)
        loads_seen = 0
        schemas = con.execute(
            """
            SELECT DISTINCT table_schema
            FROM information_schema.tables
            WHERE table_catalog = ? AND table_name = '_dlt_loads'
            ORDER BY table_schema
            """,
            [_RAW_ALIAS],
        ).fetchall()
        for (schema,) in schemas:
            columns = con.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_catalog = ?
                  AND table_schema = ?
                  AND table_name = '_dlt_loads'
                """,
                [_RAW_ALIAS, schema],
            ).fetchall()
            # dlt releases before schema_version_hash existed left it out.
            svh = '"schema_version_hash"' if ("schema_version_hash",) in columns else "NULL"
            loads = con.execute(
                f"""
                SELECT load_id, status, inserted_at, {svh} AS schema_version_hash
                FROM {raw}.{_identifier(schema)}.{_identifier("_dlt_loads")}
                """
            ).fetchall()
            for load_id, status, inserted_at, schema_version_hash in loads:
                con.execute(
                    """
                    INSERT INTO dlt_runs
                      (source_schema, load_id, status, inserted_at,
                       schema_version_hash, captured_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT DO NOTHING
                    """,
                    [schema, load_id, status, inserted_at, schema_version_hash, captured_at],
                )
                loads_seen += 1

            tables = con.execute(
                """
                SELECT DISTINCT table_name
                FROM information_schema.columns
                WHERE table_catalog = ?
                  AND table_schema = ?
                  AND column_name = '_dlt_load_id'
                ORDER BY table_name
                """,
                [_RAW_ALIAS, schema],
            ).fetchall()
            # Row counts for the tables a user named: not dlt's own, not nested child tables.
            for (table,) in tables:
                if table in _DLT_INTERNAL_TABLES or "__" in table or table.startswith("_"):
                    continue
                per_load = con.execute(
                    f"""
                    SELECT _dlt_load_id, COUNT(*) AS rows_loaded
                    FROM {raw}.{_identifier(schema)}.{_identifier(table)}
                    WHERE _dlt_load_id IS NOT NULL
                    GROUP BY _dlt_load_id
                    """
                ).fetchall()
                for load_id, rows_loaded in per_load:
                    con.execute(
                        """
                        INSERT INTO dlt_rows_by_table
                          (source_schema, table_name, load_id,
                           rows_loaded, captured_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT DO NOTHING
                        """,
                        [schema, table, load_id, rows_loaded, captured_at],
                    )
        return loads_seen

    def has_dlt_trace(self, transaction_id: str | int) -> bool:
        if not self._has_tables("dlt_trace_runs"):
            return False
        return bool(self._read("SELECT 1 FROM dlt_trace_runs WHERE transaction_id = ?", [transaction_id]))

    def record_dlt_trace(self, trace: DltTrace) -> bool:
        con = self.connection
        con.execute(OBSERVABILITY_DDL)
        if con.execute("SELECT 1 FROM dlt_trace_runs WHERE transaction_id = ?", [trace.transaction_id]).fetchone():
            return False

        con.execute(
            """
            INSERT INTO dlt_trace_runs
              (transaction_id, pipeline_name, started_at, finished_at,
               duration_s, engine_version, success, exception, captured_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                trace.transaction_id,
                trace.pipeline_name,
                trace.started_at,
                trace.finished_at,
                trace.duration_s,
                trace.engine_version,
                trace.success,
                trace.exception,
                datetime.now(tz=UTC),
            ],
        )
        for step in trace.steps:
            con.execute(
                """
                INSERT INTO dlt_trace_steps
                  (transaction_id, step, started_at, finished_at,
                   duration_s, step_exception)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                [trace.transaction_id, step.step, step.started_at, step.finished_at, step.duration_s, step.exception],
            )
            for job in step.jobs:
                con.execute(
                    """
                    INSERT INTO dlt_trace_jobs
                      (transaction_id, load_id, job_id, table_name,
                       file_format, state, file_size_bytes, elapsed_s,
                       failed_message, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT DO NOTHING
                    """,
                    [
                        trace.transaction_id,
                        job.load_id,
                        job.job_id,
                        job.table_name,
                        job.file_format,
                        job.state,
                        job.file_size_bytes,
                        job.elapsed_s,
                        job.failed_message,
                        job.created_at,
                    ],
                )
        return True

    def _read(self, sql: str, params: list[object] | None = None) -> list[tuple]:
        with _store_errors_as_unavailable():
            return self.connection.execute(sql, params or []).fetchall()

    def _has_tables(self, *names: str) -> bool:
        """Whether the store holds these tables; an events-only store from 0.1.x does not."""
        rows = self._read(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_catalog = current_database() AND table_schema = 'main'"
        )
        present = {name for (name,) in rows}
        return all(name in present for name in names)

    def dbt_node_standings(
        self,
        unique_ids: Collection[str] | None = None,
        *,
        resource_type: str | None = None,
        commands: Collection[str] | None = None,
    ) -> dict[str, NodeStanding]:
        if unique_ids is not None and not unique_ids:
            return {}
        if commands is not None and not commands:
            return {}
        if not self._has_tables("dbt_runs", "dbt_nodes"):
            return {}

        where: list[str] = []
        params: list[object] = []
        if unique_ids is not None:
            where.append("list_contains(?, n.node_name)")
            params.append(list(unique_ids))
        if resource_type is not None:
            where.append("n.resource_type = ?")
            params.append(resource_type)
        if commands is not None:
            where.append("list_contains(?, r.command)")
            params.append(list(commands))
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        started = instant("r.started_at")
        rows = self._read(
            "SELECT n.node_name, any_value(n.resource_type), arg_max(n.status, r.started_at), "
            f"  max({started}), max({started}) FILTER (WHERE list_contains(?, n.status)) "
            "FROM dbt_runs r JOIN dbt_nodes n ON n.invocation_id = r.invocation_id "
            f"{clause} GROUP BY n.node_name",
            [_SUCCESS_STATUSES, *params],
        )
        return {
            unique_id: NodeStanding(
                unique_id=unique_id,
                resource_type=kind or "",
                latest_status=status or "",
                latest_at=_utc(latest_at),
                last_success_at=_utc(success_at),
            )
            for unique_id, kind, status, latest_at, success_at in rows
        }

    def dbt_invocations(
        self,
        *,
        id_prefix: str | None = None,
        command: str | None = None,
        captured_between: tuple[datetime, datetime] | None = None,
    ) -> list[DbtInvocationSummary]:
        if not self._has_tables("dbt_runs"):
            return []

        where: list[str] = []
        params: list[object] = []
        if id_prefix is not None:
            where.append("starts_with(invocation_id, ?)")
            params.append(id_prefix)
        if command is not None:
            where.append("command = ?")
            params.append(command)
        if captured_between is not None:
            where.append(f"{instant('captured_at')} BETWEEN ? AND ?")
            params.extend(bound if bound.tzinfo else bound.replace(tzinfo=UTC) for bound in captured_between)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        rows = self._read(
            "SELECT invocation_id, command, target_name, "
            f"  {instant('started_at')}, {instant('captured_at')}, elapsed_s, "
            "  COALESCE(models_ok, 0), COALESCE(models_error, 0), "
            "  COALESCE(tests_passed, 0), COALESCE(tests_failed, 0) "
            f"FROM dbt_runs {clause} "
            "ORDER BY started_at DESC, captured_at DESC, invocation_id",
            params,
        )
        return [
            DbtInvocationSummary(
                invocation_id=row[0],
                command=row[1],
                target=row[2],
                started_at=_utc(row[3]),
                captured_at=_utc(row[4]),
                elapsed_seconds=row[5],
                models_ok=row[6],
                models_errored=row[7],
                tests_passed=row[8],
                tests_failed=row[9],
            )
            for row in rows
        ]

    def dbt_node_results(self, invocation_id: str) -> list[DbtNodeResult]:
        if not self._has_tables("dbt_nodes"):
            return []
        rows = self._read(
            "SELECT node_name, COALESCE(resource_type, ''), COALESCE(status, '') "
            "FROM dbt_nodes WHERE invocation_id = ? ORDER BY node_name",
            [invocation_id],
        )
        return [
            DbtNodeResult(invocation_id=invocation_id, unique_id=unique_id, resource_type=kind, status=status)
            for unique_id, kind, status in rows
        ]

    def counts(self) -> MetadataCounts:
        def rows_in(table: str) -> int:
            if not self._has_tables(table):
                return 0
            ((count,),) = self._read(f"SELECT count(*) FROM {table}")
            return count

        return MetadataCounts(dlt_loads=rows_in("dlt_runs"), dbt_invocations=rows_in("dbt_runs"))
