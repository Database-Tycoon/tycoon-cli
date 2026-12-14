from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import duckdb
import pytest

from tycoon.core.events import (
    BaseEvent,
    DbtRunCompleted,
    RunCompleted,
    RunStarted,
    SourceFreshnessChecked,
    SourceFreshnessResult,
)
from tycoon.core.metadata import EventFilter


@pytest.fixture(params=["duckdb_file"])
def backend(request, tmp_path):
    if request.param == "duckdb_file":
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        with DuckDBFileBackend(tmp_path / ".tycoon" / "metadata.duckdb") as b:
            yield b


def test_append_and_query_basic(backend):
    event = RunStarted(source_id="chess", runtime_id="dlt-managed")
    backend.append_event(event)
    events = backend.query_events()
    assert len(events) == 1
    assert events[0].source_id == "chess"


def test_query_run_completed_with_rows_loaded(backend):
    event = RunCompleted(
        source_id="chess",
        runtime_id="dlt-managed",
        rows_loaded={"games": 123},
    )
    backend.append_event(event)
    results = backend.query_events(EventFilter(event_type="run_completed"))
    assert len(results) == 1
    assert results[0].rows_loaded == {"games": 123}


def test_append_and_query_dbt_run_completed(backend):
    event = DbtRunCompleted(
        source_id="dbt",
        runtime_id="dbt",
        command="build",
        target="dev",
        models_run=3,
    )
    backend.append_event(event)
    results = backend.query_events(EventFilter(event_type="dbt_run_completed"))
    assert len(results) == 1
    assert results[0].models_run == 3


def test_filter_by_source_id(backend):
    backend.append_event(RunStarted(source_id="chess", runtime_id="dlt-managed"))
    backend.append_event(RunStarted(source_id="github", runtime_id="dlt-managed"))
    results = backend.query_events(EventFilter(source_id="chess"))
    assert len(results) == 1
    assert results[0].source_id == "chess"


def test_upsert_and_read_snapshot(backend):
    backend.upsert_snapshot("schema", "chess", {"tables": ["games"]})
    result = backend.read_snapshot("schema", "chess")
    assert result == {"tables": ["games"]}


def test_upsert_overwrites_snapshot(backend):
    backend.upsert_snapshot("schema", "chess", {"tables": ["games"]})
    backend.upsert_snapshot("schema", "chess", {"tables": ["games", "players"]})
    result = backend.read_snapshot("schema", "chess")
    assert result == {"tables": ["games", "players"]}


def test_read_nonexistent_snapshot_returns_none(backend):
    result = backend.read_snapshot("schema", "nonexistent")
    assert result is None


def test_since_filter_tz_aware_excludes_earlier_events(backend):
    from datetime import datetime

    early = RunStarted(source_id="early", runtime_id="dlt-managed")
    early = early.model_copy(update={"timestamp": datetime(2024, 1, 1, 10, 0, tzinfo=UTC)})
    late = RunStarted(source_id="late", runtime_id="dlt-managed")
    late = late.model_copy(update={"timestamp": datetime(2024, 1, 1, 12, 0, tzinfo=UTC)})

    backend.append_event(early)
    backend.append_event(late)

    cutoff = datetime(2024, 1, 1, 11, 0, tzinfo=UTC)
    results = backend.query_events(EventFilter(since=cutoff))
    assert len(results) == 1
    assert results[0].source_id == "late"


def test_since_filter_naive_datetime_coerced_to_utc(backend):
    from datetime import datetime

    early = RunStarted(source_id="early", runtime_id="dlt-managed")
    early = early.model_copy(update={"timestamp": datetime(2024, 1, 1, 10, 0, tzinfo=UTC)})
    late = RunStarted(source_id="late", runtime_id="dlt-managed")
    late = late.model_copy(update={"timestamp": datetime(2024, 1, 1, 12, 0, tzinfo=UTC)})

    backend.append_event(early)
    backend.append_event(late)

    # naive datetime — backend must coerce to UTC before comparing
    naive_cutoff = datetime(2024, 1, 1, 11, 0)
    results = backend.query_events(EventFilter(since=naive_cutoff))
    assert len(results) == 1
    assert results[0].source_id == "late"


def test_append_and_query_source_freshness_checked(backend):
    event = SourceFreshnessChecked(
        source_id="dbt",
        runtime_id="dbt",
        target="dev",
        exit_code=1,
        sources=[SourceFreshnessResult(unique_id="source.p.raw.orders", status="runtime error", error="boom")],
    )
    backend.append_event(event)
    results = backend.query_events(EventFilter(event_type="source_freshness_checked"))
    assert results == [event]


class _EventFromANewerTycoon(BaseEvent):
    event_type: Literal["event_from_a_newer_tycoon"] = "event_from_a_newer_tycoon"


def test_unknown_event_type_is_skipped_while_the_rest_return(backend):
    """A file written by a newer tycoon still reads in an older one.

    An older tycoon opening a metadata file that holds an event type it
    doesn't know must return every other event, which is what makes adding
    an event type (such as source_freshness_checked) safe to downgrade from.
    """

    def at(minute: int) -> datetime:
        return datetime(2026, 12, 3, 9, minute, tzinfo=UTC)

    before = RunStarted(source_id="chess", runtime_id="dlt-managed", timestamp=at(0))
    after = DbtRunCompleted(source_id="dbt", runtime_id="dbt", command="build", target="dev", timestamp=at(2))
    backend.append_event(before)
    backend.append_event(_EventFromANewerTycoon(source_id="dbt", runtime_id="dbt", timestamp=at(1)))
    backend.append_event(after)

    results = backend.query_events()

    assert [e.event_id for e in results] == [before.event_id, after.event_id]


# ---------------------------------------------------------------------------
# The schema: one module owns it, and it matches what v0.2.6 created
# ---------------------------------------------------------------------------

# The DDL text v0.2.6 shipped, frozen here so a change to the schema in
# `metadata_backends/duckdb_sql.py` fails this file instead of reaching users.
_V0_2_6_EVENTS_DDL = """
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

_V0_2_6_OBSERVABILITY_DDL = """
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

_EVENT_TABLES = {"events", "snapshots"}
_OBSERVABILITY_TABLES = {
    "dlt_runs",
    "dlt_rows_by_table",
    "dbt_runs",
    "dbt_nodes",
    "dlt_trace_runs",
    "dlt_trace_steps",
    "dlt_trace_jobs",
    "dbt_manifest_snapshots",
    "dbt_schema_changes",
    "fivetran_connectors",
}


def _schema_of(db: Path) -> dict[str, list[tuple]]:
    """Columns, keys and indexes of a DuckDB file, as DuckDB's own catalog reports them."""
    with duckdb.connect(str(db), read_only=True) as con:
        return {
            "columns": con.execute(
                "SELECT table_name, ordinal_position, column_name, data_type, is_nullable, column_default "
                "FROM information_schema.columns WHERE table_schema = 'main' ORDER BY ALL"
            ).fetchall(),
            "constraints": con.execute(
                "SELECT table_name, constraint_type, constraint_column_names "
                "FROM duckdb_constraints() WHERE schema_name = 'main' ORDER BY ALL"
            ).fetchall(),
            "indexes": con.execute(
                "SELECT table_name, index_name, is_unique, expressions FROM duckdb_indexes() "
                "WHERE schema_name = 'main' ORDER BY ALL"
            ).fetchall(),
        }


def _tables_in(db: Path) -> set[str]:
    with duckdb.connect(str(db), read_only=True) as con:
        rows = con.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'").fetchall()
    return {name for (name,) in rows}


def _v0_2_6_store(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(path)) as con:
        con.execute(_V0_2_6_EVENTS_DDL)
        con.execute(_V0_2_6_OBSERVABILITY_DDL)
    return path


class TestSchemaOwnership:
    def test_backend_and_ensure_schema_build_the_v0_2_6_schema(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import ensure_schema

        current = tmp_path / "current" / "metadata.duckdb"
        with DuckDBFileBackend(current):
            pass
        ensure_schema(current)

        assert _schema_of(current) == _schema_of(_v0_2_6_store(tmp_path / "v0_2_6" / "metadata.duckdb"))

    def test_a_writable_backend_creates_only_events_and_snapshots(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = tmp_path / ".tycoon" / "metadata.duckdb"
        with DuckDBFileBackend(db):
            pass

        assert _tables_in(db) == _EVENT_TABLES

    def test_ensure_schema_creates_only_the_run_history_tables(self, tmp_path):
        from tycoon.observability import ensure_schema

        db = tmp_path / ".tycoon" / "metadata.duckdb"
        ensure_schema(db)

        assert _tables_in(db) == _OBSERVABILITY_TABLES

    def test_a_read_only_open_creates_nothing(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = tmp_path / "metadata.duckdb"
        duckdb.connect(str(db)).close()
        with DuckDBFileBackend(db, read_only=True):
            pass

        assert _tables_in(db) == set()


class TestUpgradeFromV0_2_6:
    """A store v0.2.6 wrote opens and reads the same in this version."""

    @staticmethod
    def _write_v0_2_6_events(db: Path) -> list[str]:
        events = [
            RunStarted(source_id="chess", runtime_id="dlt-managed", timestamp=datetime(2026, 12, 1, 9, tzinfo=UTC)),
            RunCompleted(
                source_id="chess",
                runtime_id="dlt-managed",
                timestamp=datetime(2026, 12, 1, 9, 5, tzinfo=UTC),
                rows_loaded={"games": 12},
            ),
        ]
        with duckdb.connect(str(db)) as con:
            for event in events:
                con.execute(
                    "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        event.event_id,
                        event.event_type,
                        event.source_id,
                        event.runtime_id,
                        event.timestamp,
                        event.model_dump_json(),
                    ],
                )
            con.execute(
                "INSERT INTO snapshots VALUES ('schema', 'chess', ?, ?)",
                ['{"tables": ["games"]}', datetime(2026, 12, 1, 9, tzinfo=UTC)],
            )
        return [e.event_id for e in events]

    @pytest.mark.parametrize("read_only", [True, False])
    def test_events_and_snapshots_read_unchanged(self, tmp_path, read_only):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = _v0_2_6_store(tmp_path / ".tycoon" / "metadata.duckdb")
        ids = self._write_v0_2_6_events(db)
        before = _schema_of(db)

        with DuckDBFileBackend(db, read_only=read_only) as backend:
            events = backend.query_events()
            snapshot = backend.read_snapshot("schema", "chess")

        assert [e.event_id for e in events] == ids
        assert events[1].rows_loaded == {"games": 12}
        assert snapshot == {"tables": ["games"]}
        assert _schema_of(db) == before

    def test_a_payload_the_reader_cannot_parse_is_skipped(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = _v0_2_6_store(tmp_path / ".tycoon" / "metadata.duckdb")
        ids = self._write_v0_2_6_events(db)
        with duckdb.connect(str(db)) as con:
            con.execute(
                "INSERT INTO events VALUES ('broken', 'run_started', 'chess', 'dlt-managed', ?, 'not json')",
                [datetime(2026, 12, 1, 9, 1, tzinfo=UTC)],
            )

        with DuckDBFileBackend(db, read_only=True) as backend:
            assert [e.event_id for e in backend.query_events()] == ids
