"""The metadata schema and every metadata query, written once against a DuckDB connection.

The store holds two groups of tables. ``EVENTS_DDL`` creates ``events`` and
``snapshots``, which a writable backend creates when it opens.
``OBSERVABILITY_DDL`` creates the ten run-history tables, which
``tycoon.observability.ensure_schema`` creates before capture writes to them.
The two entry points stay separate so that opening a backend never adds the
run-history tables to a file that doesn't have them yet.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Self

import duckdb
from pydantic import TypeAdapter, ValidationError

from tycoon.core.events import BaseEvent, Event
from tycoon.core.metadata import EventFilter

EVENT_ADAPTER: TypeAdapter[Event] = TypeAdapter(Event)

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


class DuckDBSqlBackend:
    """Every ``MetadataBackend`` method, written once against a DuckDB connection.

    Subclasses say where the database is by implementing ``_connect``.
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
        self._con = self._connect()
        if not self._read_only:
            self._con.execute(EVENTS_DDL)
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
        rows = self.connection.execute(
            f"SELECT payload FROM events {where} ORDER BY timestamp ASC, event_id ASC",
            params,
        ).fetchall()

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
        row = self.connection.execute(
            "SELECT blob FROM snapshots WHERE kind = ? AND key = ?",
            [kind, key],
        ).fetchone()
        if row is None:
            return None
        return json.loads(row[0])
