"""A run-history store as tycoon v0.2.6 left it on a user's disk.

A project that upgrades keeps the `.tycoon/metadata.duckdb` the old version wrote, so
tests that claim "an upgrading user sees the same thing" need to start from that file
and not from one the current code created. This module is the one place that builds it.

The DDL below is frozen on purpose. It is the text v0.2.6 shipped, not a copy of what
`metadata_backends/duckdb_sql.py` creates today. If the two were generated from the same
source, a change to the current schema would change the "old" store with it and the
upgrade tests would pass for the wrong reason. Do not edit it to follow the schema; a
schema change is judged by how it reads this store.

The row writers use the INSERT statements v0.2.6's capture ran, and the event payloads
are literal JSON as v0.2.6 wrote them. Neither goes through the current event models: a
field added to a model later would otherwise appear in a payload that predates it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import duckdb

V0_2_6_EVENTS_DDL = """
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

V0_2_6_OBSERVABILITY_DDL = """
CREATE TABLE IF NOT EXISTS dlt_runs (
    source_schema VARCHAR NOT NULL, load_id VARCHAR NOT NULL, status INTEGER, inserted_at TIMESTAMP,
    schema_version_hash VARCHAR, captured_at TIMESTAMP, PRIMARY KEY (source_schema, load_id)
);
CREATE TABLE IF NOT EXISTS dlt_rows_by_table (
    source_schema VARCHAR NOT NULL, table_name VARCHAR NOT NULL, load_id VARCHAR NOT NULL,
    rows_loaded BIGINT, captured_at TIMESTAMP, PRIMARY KEY (source_schema, table_name, load_id)
);
CREATE TABLE IF NOT EXISTS dbt_runs (
    invocation_id VARCHAR PRIMARY KEY, command VARCHAR, started_at TIMESTAMP, elapsed_s DOUBLE,
    success BOOLEAN, models_ok INTEGER, models_error INTEGER, tests_passed INTEGER, tests_failed INTEGER,
    dbt_version VARCHAR, target_name VARCHAR, captured_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS dbt_nodes (
    invocation_id VARCHAR NOT NULL, node_name VARCHAR NOT NULL, resource_type VARCHAR, status VARCHAR,
    execution_time_s DOUBLE, rows_affected BIGINT, compile_time_s DOUBLE, message VARCHAR,
    PRIMARY KEY (invocation_id, node_name)
);
CREATE TABLE IF NOT EXISTS dlt_trace_runs (
    transaction_id VARCHAR PRIMARY KEY, pipeline_name VARCHAR, started_at TIMESTAMP, finished_at TIMESTAMP,
    duration_s DOUBLE, engine_version INTEGER, success BOOLEAN, exception VARCHAR, captured_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS dlt_trace_steps (
    transaction_id VARCHAR NOT NULL, step VARCHAR NOT NULL, started_at TIMESTAMP, finished_at TIMESTAMP,
    duration_s DOUBLE, step_exception VARCHAR, PRIMARY KEY (transaction_id, step)
);
CREATE TABLE IF NOT EXISTS dlt_trace_jobs (
    transaction_id VARCHAR NOT NULL, load_id VARCHAR NOT NULL, job_id VARCHAR NOT NULL, table_name VARCHAR,
    file_format VARCHAR, state VARCHAR, file_size_bytes BIGINT, elapsed_s DOUBLE, failed_message VARCHAR,
    created_at TIMESTAMP, PRIMARY KEY (transaction_id, job_id)
);
CREATE TABLE IF NOT EXISTS dbt_manifest_snapshots (
    invocation_id VARCHAR PRIMARY KEY, generated_at TIMESTAMP, dbt_schema_version VARCHAR,
    fingerprint_json VARCHAR, captured_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS dbt_schema_changes (
    invocation_id VARCHAR NOT NULL, prev_invocation_id VARCHAR, change_type VARCHAR NOT NULL,
    unique_id VARCHAR NOT NULL, column_name VARCHAR, old_value VARCHAR, new_value VARCHAR, captured_at TIMESTAMP,
    PRIMARY KEY (invocation_id, change_type, unique_id, column_name)
);
CREATE TABLE IF NOT EXISTS fivetran_connectors (
    connector_id VARCHAR NOT NULL, name VARCHAR, service VARCHAR, schema_name VARCHAR, paused BOOLEAN,
    sync_state VARCHAR, setup_state VARCHAR, update_state VARCHAR, succeeded_at TIMESTAMP, failed_at TIMESTAMP,
    captured_at TIMESTAMP NOT NULL, PRIMARY KEY (connector_id, captured_at)
);
"""

# The payloads v0.2.6's `model_dump_json` produced for these two events.
_V0_2_6_RUN_STARTED_ID = "00000000-0000-4000-8000-000000000001"
_V0_2_6_RUN_COMPLETED_ID = "00000000-0000-4000-8000-000000000002"
_V0_2_6_RUN_STARTED_PAYLOAD = (
    f'{{"event_id":"{_V0_2_6_RUN_STARTED_ID}","event_type":"run_started","source_id":"chess",'
    '"runtime_id":"dlt-managed","timestamp":"2026-12-01T09:00:00Z","options":{}}'
)
_V0_2_6_RUN_COMPLETED_PAYLOAD = (
    f'{{"event_id":"{_V0_2_6_RUN_COMPLETED_ID}","event_type":"run_completed","source_id":"chess",'
    '"runtime_id":"dlt-managed","timestamp":"2026-12-01T09:05:00Z","load_id":"","duration_seconds":0.0,'
    '"rows_loaded":{"games":12},"tables_created":[],"tables_updated":[],"zero_rows":false,"warnings":[]}'
)


def v0_2_6_store(path: Path) -> Path:
    """Create an empty store with every table v0.2.6 created, and return its path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(path)) as con:
        con.execute(V0_2_6_EVENTS_DDL)
        con.execute(V0_2_6_OBSERVABILITY_DDL)
    return path


def write_v0_2_6_events(path: Path) -> list[str]:
    """Write a `run_started` and a `run_completed` event for source `chess`, plus a schema snapshot.

    The store at `path` must already exist (see `v0_2_6_store`). Returns the event ids in
    the order a reader should return them.
    """
    events = [
        (_V0_2_6_RUN_STARTED_ID, "run_started", datetime(2026, 12, 1, 9, tzinfo=UTC), _V0_2_6_RUN_STARTED_PAYLOAD),
        (
            _V0_2_6_RUN_COMPLETED_ID,
            "run_completed",
            datetime(2026, 12, 1, 9, 5, tzinfo=UTC),
            _V0_2_6_RUN_COMPLETED_PAYLOAD,
        ),
    ]
    with duckdb.connect(str(path)) as con:
        for event_id, event_type, timestamp, payload in events:
            con.execute(
                "INSERT INTO events VALUES (?, ?, 'chess', 'dlt-managed', ?, ?)",
                [event_id, event_type, timestamp, payload],
            )
        con.execute(
            "INSERT INTO snapshots VALUES ('schema', 'chess', ?, ?)",
            ['{"tables": ["games"]}', datetime(2026, 12, 1, 9, tzinfo=UTC)],
        )
    return [event_id for event_id, *_ in events]


def write_v0_2_6_run_rows(
    path: Path,
    *,
    invocation_id: str = "v0-2-6-invocation",
    source_schema: str = "chess",
    load_id: str = "1764579600.0",
) -> None:
    """Write one dbt invocation and one dlt load the way v0.2.6's capture recorded them.

    The store at `path` must already exist (see `v0_2_6_store`). The dbt invocation is a
    successful `build` of two models and one test, started 2026-12-01 10:00 UTC; the dlt
    load is a finished load of `source_schema` inserted at 2026-12-01 09:00 UTC. Times
    are passed timezone-aware into `TIMESTAMP` columns, as v0.2.6 did, so DuckDB stores
    them in the session's local time zone.
    """
    started_at = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    captured_at = datetime(2026, 12, 1, 10, 1, tzinfo=UTC)
    nodes = [
        ("model.shop.orders", "model", "success", 1.5, 120, 0.2, "OK"),
        ("model.shop.customers", "model", "success", 0.8, 45, 0.1, "OK"),
        ("test.shop.not_null_orders_id", "test", "pass", 0.1, None, 0.05, None),
    ]
    with duckdb.connect(str(path)) as con:
        con.execute(
            """
            INSERT INTO dbt_runs
              (invocation_id, command, started_at, elapsed_s, success,
               models_ok, models_error, tests_passed, tests_failed,
               dbt_version, target_name, captured_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [invocation_id, "build", started_at, 2.4, True, 2, 0, 1, 0, "1.9.0", "dev", captured_at],
        )
        for node_name, resource_type, status, execution_time, rows_affected, compile_time, message in nodes:
            con.execute(
                """
                INSERT INTO dbt_nodes
                  (invocation_id, node_name, resource_type, status,
                   execution_time_s, rows_affected, compile_time_s, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                [invocation_id, node_name, resource_type, status, execution_time, rows_affected, compile_time, message],
            )
        con.execute(
            """
            INSERT INTO dlt_runs
              (source_schema, load_id, status, inserted_at,
               schema_version_hash, captured_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT DO NOTHING
            """,
            [source_schema, load_id, 0, datetime(2026, 12, 1, 9, 0, tzinfo=UTC), "hash-v1", captured_at],
        )
