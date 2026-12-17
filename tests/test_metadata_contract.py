from __future__ import annotations

import json
import os
import subprocess
import sys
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
from tests.fixtures.metadata_stores import v0_2_6_store, write_v0_2_6_events, write_v0_2_6_run_rows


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


class TestSchemaOwnership:
    def test_backend_and_ensure_schema_build_the_v0_2_6_schema(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import ensure_schema

        current = tmp_path / "current" / "metadata.duckdb"
        with DuckDBFileBackend(current):
            pass
        ensure_schema(current)

        assert _schema_of(current) == _schema_of(v0_2_6_store(tmp_path / "v0_2_6" / "metadata.duckdb"))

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

    def test_a_dbt_capture_into_a_new_file_creates_both_groups(self, tmp_path):
        """Capture writes through a writable backend, so it adds the two event tables to the ten
        run-history tables it has always created; every `data transform` writes an event to the
        same file anyway."""
        from tycoon.observability import capture_dbt

        db = tmp_path / ".tycoon" / "metadata.duckdb"
        _write_run_results(tmp_path, "inv-1", _at(1), {"model.p.orders": "success"})

        assert capture_dbt(db, tmp_path / "dbt_project") == "inv-1"
        assert _tables_in(db) == _EVENT_TABLES | _OBSERVABILITY_TABLES

    def test_a_read_only_open_creates_nothing(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = tmp_path / "metadata.duckdb"
        duckdb.connect(str(db)).close()
        with DuckDBFileBackend(db, read_only=True):
            pass

        assert _tables_in(db) == set()


class TestUpgradeFromV0_2_6:
    """A store v0.2.6 wrote opens and reads the same in this version."""

    @pytest.mark.parametrize("read_only", [True, False])
    def test_events_and_snapshots_read_unchanged(self, tmp_path, read_only):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = v0_2_6_store(tmp_path / ".tycoon" / "metadata.duckdb")
        ids = write_v0_2_6_events(db)
        before = _schema_of(db)

        with DuckDBFileBackend(db, read_only=read_only) as backend:
            events = backend.query_events()
            snapshot = backend.read_snapshot("schema", "chess")

        assert [e.event_id for e in events] == ids
        assert events[1].rows_loaded == {"games": 12}
        assert snapshot == {"tables": ["games"]}
        assert _schema_of(db) == before

    def test_dbt_and_dlt_rows_read_unchanged(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = v0_2_6_store(tmp_path / ".tycoon" / "metadata.duckdb")
        write_v0_2_6_run_rows(db, invocation_id="inv-1")
        before = _schema_of(db)

        with DuckDBFileBackend(db, read_only=True) as backend:
            invocations = backend.dbt_invocations()
            results = backend.dbt_node_results("inv-1")
            standings = backend.dbt_node_standings()
            counts = backend.counts()

        assert [(i.invocation_id, i.command, i.target) for i in invocations] == [("inv-1", "build", "dev")]
        assert (invocations[0].models_ok, invocations[0].models_errored) == (2, 0)
        assert (invocations[0].tests_passed, invocations[0].tests_failed) == (1, 0)
        assert [(r.unique_id, r.resource_type, r.status) for r in results] == [
            ("model.shop.customers", "model", "success"),
            ("model.shop.orders", "model", "success"),
            ("test.shop.not_null_orders_id", "test", "pass"),
        ]
        assert {u: s.latest_status for u, s in standings.items()} == {r.unique_id: r.status for r in results}
        assert (counts.dbt_invocations, counts.dlt_loads) == (1, 1)
        assert _schema_of(db) == before

    def test_a_payload_the_reader_cannot_parse_is_skipped(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = v0_2_6_store(tmp_path / ".tycoon" / "metadata.duckdb")
        ids = write_v0_2_6_events(db)
        with duckdb.connect(str(db)) as con:
            con.execute(
                "INSERT INTO events VALUES ('broken', 'run_started', 'chess', 'dlt-managed', ?, 'not json')",
                [datetime(2026, 12, 1, 9, 1, tzinfo=UTC)],
            )

        with DuckDBFileBackend(db, read_only=True) as backend:
            assert [e.event_id for e in backend.query_events()] == ids


# ---------------------------------------------------------------------------
# dbt history, captured through the real capture_dbt path
# ---------------------------------------------------------------------------


def _write_run_results(
    root: Path,
    invocation_id: str,
    started: datetime,
    statuses: dict[str, str],
    command: str = "build",
    elapsed_time: float = 1.0,
) -> None:
    """Write dbt's run_results.json for one invocation under ``root / "dbt_project"``."""
    stamp = started.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    target = root / "dbt_project" / "target"
    target.mkdir(parents=True, exist_ok=True)
    payload = {
        "metadata": {"invocation_id": invocation_id, "generated_at": stamp},
        "args": {"which": command, "target": "dev"},
        "results": [
            {
                "unique_id": uid,
                "status": status,
                "timing": [{"name": "execute", "started_at": stamp, "completed_at": stamp}],
                "execution_time": 0.1,
            }
            for uid, status in statuses.items()
        ],
        "elapsed_time": elapsed_time,
    }
    (target / "run_results.json").write_text(json.dumps(payload))


def _capture_dbt_run(
    root: Path,
    invocation_id: str,
    started: datetime,
    statuses: dict[str, str],
    command: str = "build",
) -> Path:
    """Write dbt's run_results.json for one invocation and capture it, as `data transform` does."""
    from tycoon.observability import capture_dbt, metadata_db_path

    _write_run_results(root, invocation_id, started, statuses, command)
    meta = metadata_db_path(root)
    assert capture_dbt(meta, root / "dbt_project", command=command) == invocation_id
    return meta


def _at(day: int, hour: int = 10) -> datetime:
    return datetime(2026, 9, day, hour, tzinfo=UTC)


@pytest.fixture
def dbt_history(tmp_path) -> Path:
    """Three captured invocations: a green build, a failing build, then a run with no tests."""
    _capture_dbt_run(
        tmp_path,
        "inv-1",
        _at(1),
        {"model.p.orders": "success", "test.p.nn_id": "pass", "test.p.uq_id": "pass"},
    )
    _capture_dbt_run(
        tmp_path,
        "inv-2",
        _at(2),
        {"model.p.orders": "error", "test.p.nn_id": "fail", "test.p.uq_id": "pass"},
    )
    return _capture_dbt_run(tmp_path, "inv-3", _at(3), {"model.p.customers": "success"}, command="run")


class TestDbtNodeStandings:
    def test_newest_status_wins_and_an_older_success_stays(self, dbt_history):
        from tycoon.core.ledger import NodeStanding
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        with DuckDBFileBackend(dbt_history, read_only=True) as backend:
            standings = backend.dbt_node_standings()

        assert standings["model.p.orders"] == NodeStanding(
            unique_id="model.p.orders",
            resource_type="model",
            latest_status="error",
            latest_at=_at(2),
            last_success_at=_at(1),
        )
        assert standings["test.p.nn_id"].latest_status == "fail"
        assert standings["test.p.nn_id"].last_success_at == _at(1)
        assert standings["test.p.uq_id"].last_success_at == _at(2)
        assert standings["model.p.customers"].latest_at == _at(3)

    def test_filters(self, dbt_history):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        with DuckDBFileBackend(dbt_history, read_only=True) as backend:
            by_id = backend.dbt_node_standings(["model.p.orders", "model.p.unseen"])
            tests = backend.dbt_node_standings(resource_type="test")
            built_by_run = backend.dbt_node_standings(commands=["run"])
            nothing = backend.dbt_node_standings([])

        assert set(by_id) == {"model.p.orders"}
        assert set(tests) == {"test.p.nn_id", "test.p.uq_id"}
        assert set(built_by_run) == {"model.p.customers"}
        assert nothing == {}


class TestDbtInvocations:
    def test_newest_first_with_totals(self, dbt_history):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        with DuckDBFileBackend(dbt_history, read_only=True) as backend:
            invocations = backend.dbt_invocations()

        assert [i.invocation_id for i in invocations] == ["inv-3", "inv-2", "inv-1"]
        failing = invocations[1]
        assert (failing.command, failing.target, failing.started_at) == ("build", "dev", _at(2))
        assert (failing.models_ok, failing.models_errored, failing.tests_passed, failing.tests_failed) == (0, 1, 1, 1)

    def test_prefix_is_literal(self, dbt_history):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        with DuckDBFileBackend(dbt_history, read_only=True) as backend:
            assert [i.invocation_id for i in backend.dbt_invocations(id_prefix="inv-")] == ["inv-3", "inv-2", "inv-1"]
            assert [i.invocation_id for i in backend.dbt_invocations(id_prefix="inv-2")] == ["inv-2"]
            assert backend.dbt_invocations(id_prefix="%") == []
            assert backend.dbt_invocations(id_prefix="inv_") == []

    def test_command_and_capture_window(self, tmp_path):
        from datetime import timedelta

        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        before = datetime.now(tz=UTC)
        meta = _capture_dbt_run(tmp_path, "inv-a", _at(1), {"model.p.orders": "success"})
        _capture_dbt_run(tmp_path, "inv-b", _at(2), {"model.p.orders": "success"}, command="run")
        after = datetime.now(tz=UTC)

        with DuckDBFileBackend(meta, read_only=True) as backend:
            builds = backend.dbt_invocations(command="build")
            inside = backend.dbt_invocations(captured_between=(before, after))
            earlier = backend.dbt_invocations(captured_between=(before - timedelta(hours=1), before))

        assert [i.invocation_id for i in builds] == ["inv-a"]
        assert [i.invocation_id for i in inside] == ["inv-b", "inv-a"]
        assert earlier == []
        assert all(before <= i.captured_at <= after for i in inside)

    def test_elapsed_seconds_is_dbts_elapsed_time_or_none(self, tmp_path):
        from dataclasses import replace

        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import capture_dbt

        _write_run_results(tmp_path, "inv-timed", _at(1), {"model.p.orders": "success"}, elapsed_time=3.75)
        with DuckDBFileBackend(tmp_path / ".tycoon" / "metadata.duckdb") as backend:
            capture_dbt(backend, tmp_path / "dbt_project", command="build")
            backend.record_dbt_invocation(replace(_invocation("inv-untimed", started=_at(2)), elapsed_s=None))
            elapsed = {i.invocation_id: i.elapsed_seconds for i in backend.dbt_invocations()}

        assert elapsed == {"inv-timed": 3.75, "inv-untimed": None}


class TestDbtNodeResults:
    def test_results_of_one_invocation(self, dbt_history):
        from tycoon.core.ledger import DbtNodeResult
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        with DuckDBFileBackend(dbt_history, read_only=True) as backend:
            results = backend.dbt_node_results("inv-2")
            unknown = backend.dbt_node_results("inv-unknown")

        assert results == [
            DbtNodeResult(invocation_id="inv-2", unique_id="model.p.orders", resource_type="model", status="error"),
            DbtNodeResult(invocation_id="inv-2", unique_id="test.p.nn_id", resource_type="test", status="fail"),
            DbtNodeResult(invocation_id="inv-2", unique_id="test.p.uq_id", resource_type="test", status="pass"),
        ]
        assert unknown == []


def test_dbt_reads_on_an_events_only_store_return_empty(tmp_path):
    """A store from before the run-history tables existed reads as no dbt history."""
    from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

    db = tmp_path / ".tycoon" / "metadata.duckdb"
    with DuckDBFileBackend(db) as backend:
        backend.append_event(RunStarted(source_id="chess", runtime_id="dlt-managed"))

    with DuckDBFileBackend(db, read_only=True) as backend:
        assert backend.dbt_node_standings() == {}
        assert backend.dbt_invocations() == []
        assert backend.dbt_node_results("inv-1") == []


def test_dbt_reads_ignore_run_history_in_another_attached_database(tmp_path):
    """Only the store's own catalog counts: a connection that sees other
    databases (as a MotherDuck one does) still reads an events-only store as
    having no dbt history."""
    from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

    other = _capture_dbt_run(tmp_path / "other", "inv-x", _at(1), {"model.p.orders": "success"})
    db = tmp_path / ".tycoon" / "metadata.duckdb"
    with DuckDBFileBackend(db) as backend:
        backend.append_event(RunStarted(source_id="chess", runtime_id="dlt-managed"))

    class WithAnotherDatabase(DuckDBFileBackend):
        def _connect(self) -> duckdb.DuckDBPyConnection:
            con = super()._connect()
            con.execute(f"ATTACH '{other}' AS other (READ_ONLY)")
            return con

    with WithAnotherDatabase(db, read_only=True) as backend:
        assert backend.dbt_node_standings() == {}
        assert backend.dbt_invocations() == []
        assert backend.dbt_node_results("inv-x") == []


def test_model_builds_on_an_unreadable_store_is_empty(tmp_path):
    """The layer view still renders when the metadata file isn't a DuckDB database."""
    from tycoon.observability.dbt_builds import model_builds

    db = tmp_path / ".tycoon" / "metadata.duckdb"
    db.parent.mkdir(parents=True)
    db.write_bytes(b"not a duckdb file")

    assert model_builds(db, ["model.p.orders"]) == {}


@pytest.mark.parametrize("tz", ["America/New_York", "Asia/Tokyo"])
def test_dbt_reads_return_utc_instants_in_any_time_zone(tmp_path, tz):
    """Capture and read in a non-UTC zone; every datetime comes back as the captured instant, in UTC."""
    started = datetime(2026, 9, 1, 23, 30, tzinfo=UTC)
    stamp = started.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    target = tmp_path / "dbt_project" / "target"
    target.mkdir(parents=True)
    (target / "run_results.json").write_text(
        json.dumps(
            {
                "metadata": {"invocation_id": "inv-tz", "generated_at": stamp},
                "args": {"which": "build"},
                "results": [
                    {
                        "unique_id": "model.p.orders",
                        "status": "success",
                        "timing": [{"name": "execute", "started_at": stamp, "completed_at": stamp}],
                    }
                ],
            }
        )
    )
    script = (
        "import json, sys\n"
        "from datetime import UTC, datetime\n"
        "from pathlib import Path\n"
        "from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend\n"
        "from tycoon.observability import capture_dbt, metadata_db_path\n"
        "root = Path(sys.argv[1])\n"
        "before = datetime.now(tz=UTC)\n"
        "capture_dbt(metadata_db_path(root), root / 'dbt_project')\n"
        "after = datetime.now(tz=UTC)\n"
        "with DuckDBFileBackend(metadata_db_path(root), read_only=True) as b:\n"
        "    standing = b.dbt_node_standings()['model.p.orders']\n"
        "    (inv,) = b.dbt_invocations()\n"
        "    naive = (before.replace(tzinfo=None), after.replace(tzinfo=None))\n"
        "    in_naive_window = b.dbt_invocations(captured_between=naive)\n"
        "times = [standing.latest_at, standing.last_success_at, inv.started_at]\n"
        "print(json.dumps({\n"
        "    'times': [t.isoformat() for t in times],\n"
        "    'captured_in_window': before <= inv.captured_at <= after,\n"
        "    'naive_window_is_utc': [i.invocation_id for i in in_naive_window] == ['inv-tz'],\n"
        "    'captured_offset': inv.captured_at.utcoffset().total_seconds(),\n"
        "}))\n"
    )
    # DuckDB fixes its session time zone when the process starts, so a
    # non-UTC zone can only be exercised from a fresh interpreter.
    out = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env={**os.environ, "TZ": tz},
        capture_output=True,
        text=True,
        check=True,
    )

    result = json.loads(out.stdout)
    assert result["times"] == [started.isoformat()] * 3
    assert result["captured_in_window"] is True
    assert result["naive_window_is_utc"] is True
    assert result["captured_offset"] == 0


# ---------------------------------------------------------------------------
# dbt capture writes: record_dbt_invocation and the manifest snapshots
# ---------------------------------------------------------------------------


def _invocation(invocation_id: str = "inv-new", started: datetime | None = None):
    """The invocation write_v0_2_6_run_rows stores, as a record for the backend."""
    from tycoon.core.ledger import DbtInvocation, DbtNodeExecution

    return DbtInvocation(
        invocation_id=invocation_id,
        command="build",
        started_at=started or datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
        elapsed_s=2.4,
        success=True,
        models_ok=2,
        models_errored=0,
        tests_passed=1,
        tests_failed=0,
        dbt_version="1.9.0",
        target="dev",
        nodes=(
            DbtNodeExecution("model.shop.orders", "model", "success", 1.5, 120, 0.2, "OK"),
            DbtNodeExecution("model.shop.customers", "model", "success", 0.8, 45, 0.1, "OK"),
            DbtNodeExecution("test.shop.not_null_orders_id", "test", "pass", 0.1, None, 0.05, None),
        ),
    )


def _rows(db: Path, sql: str) -> list[tuple]:
    with duckdb.connect(str(db), read_only=True) as con:
        return con.execute(sql).fetchall()


class TestRecordDbtInvocation:
    def test_records_an_invocation_and_its_nodes_once(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = tmp_path / ".tycoon" / "metadata.duckdb"
        with DuckDBFileBackend(db) as backend:
            first = backend.record_dbt_invocation(_invocation())
            again = backend.record_dbt_invocation(_invocation())
            (summary,) = backend.dbt_invocations()
            results = backend.dbt_node_results("inv-new")

        assert (first, again) == (True, False)
        assert (summary.command, summary.target, summary.started_at) == (
            "build",
            "dev",
            datetime(2026, 12, 1, 10, tzinfo=UTC),
        )
        assert [(r.unique_id, r.status) for r in results] == [
            ("model.shop.customers", "success"),
            ("model.shop.orders", "success"),
            ("test.shop.not_null_orders_id", "pass"),
        ]
        assert _rows(db, "SELECT count(*) FROM dbt_nodes") == [(3,)]

    def test_capture_into_an_open_backend_leaves_it_open(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import capture_dbt

        _write_run_results(tmp_path, "inv-1", _at(1), {"model.p.orders": "success"})
        with DuckDBFileBackend(tmp_path / ".tycoon" / "metadata.duckdb") as backend:
            assert capture_dbt(backend, tmp_path / "dbt_project", command="build") == "inv-1"
            assert capture_dbt(backend, tmp_path / "dbt_project", command="build") is None
            assert [i.invocation_id for i in backend.dbt_invocations()] == ["inv-1"]


class TestManifestSnapshots:
    def _snapshot(self, invocation_id: str, generated_hour: int | None, fingerprint: dict | None):
        from tycoon.core.ledger import ManifestSnapshot

        generated_at = None if generated_hour is None else datetime(2026, 9, 1, generated_hour, tzinfo=UTC)
        return ManifestSnapshot(invocation_id, generated_at, "v12", fingerprint)

    def test_a_store_without_snapshots_has_no_latest(self, tmp_path):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        with DuckDBFileBackend(tmp_path / ".tycoon" / "metadata.duckdb") as backend:
            assert backend.latest_manifest_snapshot(excluding="inv-1") is None

    def test_records_once_and_the_newest_other_snapshot_is_latest(self, tmp_path):
        from tycoon.core.ledger import SchemaChange
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = tmp_path / ".tycoon" / "metadata.duckdb"
        older = self._snapshot("inv-1", 9, {"model.p.a": {"checksum": "x"}})
        newer = self._snapshot("inv-2", 10, {"model.p.b": {"checksum": "y"}})
        change = SchemaChange("model_added", "model.p.b", "", None, "model")
        with DuckDBFileBackend(db) as backend:
            assert backend.record_manifest_snapshot(older, [], previous=None) is True
            assert backend.record_manifest_snapshot(newer, [change], previous="inv-1") is True
            assert backend.record_manifest_snapshot(newer, [change], previous="inv-1") is False
            latest = backend.latest_manifest_snapshot(excluding="inv-3")
            latest_but_newest = backend.latest_manifest_snapshot(excluding="inv-2")

        assert latest == newer
        assert latest_but_newest == older
        assert _rows(
            db, "SELECT invocation_id, prev_invocation_id, change_type, unique_id, column_name FROM dbt_schema_changes"
        ) == [("inv-2", "inv-1", "model_added", "model.p.b", "")]

    @pytest.mark.parametrize(
        "stored",
        [
            "{not json",
            '["model.p.a"]',
            '{"model.p.a": "x"}',
            '{"model.p.a": {"checksum": 7}}',
            '{"model.p.a": {"columns": ["id"]}}',
            '{"model.p.a": {"columns": {"id": 1}}}',
        ],
    )
    def test_an_unreadable_fingerprint_reads_as_none(self, tmp_path, stored):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = tmp_path / ".tycoon" / "metadata.duckdb"
        with DuckDBFileBackend(db) as backend:
            backend.record_manifest_snapshot(self._snapshot("inv-1", 9, {}), [], previous=None)
        with duckdb.connect(str(db)) as con:
            con.execute("UPDATE dbt_manifest_snapshots SET fingerprint_json = ?", [stored])

        with DuckDBFileBackend(db, read_only=True) as backend:
            latest = backend.latest_manifest_snapshot(excluding="inv-2")

        assert latest is not None
        assert (latest.invocation_id, latest.fingerprint) == ("inv-1", None)

    @pytest.mark.parametrize("stored", ["infinity", "-infinity"])
    def test_an_infinite_generated_at_reads_as_none(self, tmp_path, stored):
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = tmp_path / ".tycoon" / "metadata.duckdb"
        with DuckDBFileBackend(db) as backend:
            backend.record_manifest_snapshot(self._snapshot("inv-1", 9, {}), [], previous=None)
        with duckdb.connect(str(db)) as con:
            con.execute("UPDATE dbt_manifest_snapshots SET generated_at = ?::TIMESTAMP", [stored])

        with DuckDBFileBackend(db, read_only=True) as backend:
            latest = backend.latest_manifest_snapshot(excluding="inv-2")

        assert latest is not None
        assert (latest.invocation_id, latest.generated_at, latest.fingerprint) == ("inv-1", None, {})


class TestDbtCaptureIntoAV0_2_6Store:
    def test_a_recorded_invocation_is_skipped_and_a_new_one_added(self, tmp_path):
        """A user upgrading from v0.2.6 keeps their dbt history, and a re-capture adds nothing."""
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import capture_dbt

        db = v0_2_6_store(tmp_path / ".tycoon" / "metadata.duckdb")
        write_v0_2_6_run_rows(db, invocation_id="inv-old")
        before = _schema_of(db)
        old_rows = _rows(db, "SELECT * FROM dbt_runs"), _rows(db, "SELECT * FROM dbt_nodes ORDER BY ALL")

        _write_run_results(tmp_path, "inv-old", _at(1), {"model.shop.orders": "error"})
        assert capture_dbt(db, tmp_path / "dbt_project") is None
        assert (_rows(db, "SELECT * FROM dbt_runs"), _rows(db, "SELECT * FROM dbt_nodes ORDER BY ALL")) == old_rows

        _write_run_results(tmp_path, "inv-new", datetime(2026, 12, 2, 10, tzinfo=UTC), {"model.shop.orders": "error"})
        assert capture_dbt(db, tmp_path / "dbt_project") == "inv-new"

        with DuckDBFileBackend(db, read_only=True) as backend:
            assert [i.invocation_id for i in backend.dbt_invocations()] == ["inv-new", "inv-old"]
            assert backend.dbt_node_standings(["model.shop.orders"])["model.shop.orders"].latest_status == "error"
        assert _schema_of(db) == before


@pytest.mark.parametrize("tz", ["America/New_York", "Asia/Tokyo"])
def test_a_recorded_invocation_stores_what_v0_2_6_stored(tmp_path, tz):
    """In a non-UTC zone, the backend writes the same dbt_runs and dbt_nodes values as v0.2.6's SQL."""
    script = (
        "import json, sys\n"
        "from datetime import UTC, datetime\n"
        "from pathlib import Path\n"
        "import duckdb\n"
        "from tests.fixtures.metadata_stores import v0_2_6_store, write_v0_2_6_run_rows\n"
        "from tests.test_metadata_contract import _invocation\n"
        "from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend\n"
        "root = Path(sys.argv[1])\n"
        "old = v0_2_6_store(root / 'old.duckdb')\n"
        "write_v0_2_6_run_rows(old, invocation_id='inv-new')\n"
        "new = root / 'new.duckdb'\n"
        "before = datetime.now(tz=UTC)\n"
        "with DuckDBFileBackend(new) as backend:\n"
        "    backend.record_dbt_invocation(_invocation())\n"
        "after = datetime.now(tz=UTC)\n"
        "def rows(db, sql):\n"
        "    with duckdb.connect(str(db), read_only=True) as con:\n"
        "        return [[str(v) for v in row] for row in con.execute(sql).fetchall()]\n"
        "runs = 'SELECT * EXCLUDE (captured_at) FROM dbt_runs'\n"
        "nodes = 'SELECT * FROM dbt_nodes ORDER BY node_name'\n"
        "(captured,) = duckdb.connect(str(new), read_only=True).execute(\n"
        "    'SELECT captured_at::TIMESTAMPTZ FROM dbt_runs').fetchone()\n"
        "print(json.dumps({\n"
        "    'runs': [rows(old, runs), rows(new, runs)],\n"
        "    'nodes': [rows(old, nodes), rows(new, nodes)],\n"
        "    'captured_in_window': before <= captured <= after,\n"
        "}))\n"
    )
    # DuckDB fixes its session time zone when the process starts, so a
    # non-UTC zone can only be exercised from a fresh interpreter.
    out = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env={**os.environ, "TZ": tz},
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=True,
    )

    result = json.loads(out.stdout)
    old_runs, new_runs = result["runs"]
    assert new_runs == old_runs
    assert new_runs[0][2] != "2026-12-01 10:00:00"  # stored as the local wall clock, as v0.2.6 did
    assert result["nodes"][1] == result["nodes"][0]
    assert result["captured_in_window"] is True


# ---------------------------------------------------------------------------
# Store counts, and has_any_observability_data on top of them
# ---------------------------------------------------------------------------


def _record_dlt_load(meta: Path) -> None:
    """One row in dlt_runs, written by name so the test doesn't depend on column order."""
    from tycoon.observability import ensure_schema

    ensure_schema(meta)
    with duckdb.connect(str(meta)) as con:
        con.execute(
            "INSERT INTO dlt_runs (source_schema, load_id, status, inserted_at, schema_version_hash, captured_at) "
            "VALUES ('raw_chess', '1764000000.1', 0, ?, 'hash', ?)",
            [_at(1), _at(1)],
        )


class TestCounts:
    def test_a_missing_file_has_no_history(self, tmp_path):
        from tycoon.observability import has_any_observability_data

        assert has_any_observability_data(tmp_path / ".tycoon" / "metadata.duckdb") == (False, False)

    def test_an_events_only_store_counts_zero(self, tmp_path):
        from tycoon.core.ledger import MetadataCounts
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import has_any_observability_data

        meta = tmp_path / ".tycoon" / "metadata.duckdb"
        with DuckDBFileBackend(meta) as backend:
            backend.append_event(RunStarted(source_id="chess", runtime_id="dlt-managed"))

        with DuckDBFileBackend(meta, read_only=True) as backend:
            assert backend.counts() == MetadataCounts(dlt_loads=0, dbt_invocations=0)
        assert has_any_observability_data(meta) == (False, False)

    def test_empty_run_history_tables_count_zero(self, tmp_path):
        from tycoon.core.ledger import MetadataCounts
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import ensure_schema, has_any_observability_data

        meta = tmp_path / ".tycoon" / "metadata.duckdb"
        ensure_schema(meta)

        with DuckDBFileBackend(meta, read_only=True) as backend:
            assert backend.counts() == MetadataCounts(dlt_loads=0, dbt_invocations=0)
        assert has_any_observability_data(meta) == (False, False)

    def test_dbt_runs_only(self, dbt_history):
        from tycoon.core.ledger import MetadataCounts
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import has_any_observability_data

        with DuckDBFileBackend(dbt_history, read_only=True) as backend:
            assert backend.counts() == MetadataCounts(dlt_loads=0, dbt_invocations=3)
        assert has_any_observability_data(dbt_history) == (False, True)

    def test_dlt_loads_only(self, tmp_path):
        from tycoon.core.ledger import MetadataCounts
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import has_any_observability_data

        meta = tmp_path / ".tycoon" / "metadata.duckdb"
        _record_dlt_load(meta)

        with DuckDBFileBackend(meta, read_only=True) as backend:
            assert backend.counts() == MetadataCounts(dlt_loads=1, dbt_invocations=0)
        assert has_any_observability_data(meta) == (True, False)

    def test_both(self, dbt_history):
        from tycoon.core.ledger import MetadataCounts
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import has_any_observability_data

        _record_dlt_load(dbt_history)

        with DuckDBFileBackend(dbt_history, read_only=True) as backend:
            assert backend.counts() == MetadataCounts(dlt_loads=1, dbt_invocations=3)
        assert has_any_observability_data(dbt_history) == (True, True)

    def test_an_unreadable_store_raises(self, tmp_path):
        """A file DuckDB can't open is an error, not "no history", so doctor can say it's unreadable."""
        from tycoon.core.errors import MetadataUnavailable
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
        from tycoon.observability import has_any_observability_data

        meta = tmp_path / ".tycoon" / "metadata.duckdb"
        meta.parent.mkdir(parents=True)
        meta.write_bytes(b"not a duckdb file")

        with pytest.raises(MetadataUnavailable):
            with DuckDBFileBackend(meta, read_only=True) as backend:
                backend.counts()
        with pytest.raises(MetadataUnavailable):
            has_any_observability_data(meta)


# ---------------------------------------------------------------------------
# Opening the store by location, with typed errors
# ---------------------------------------------------------------------------


class TestMetadataLocation:
    def test_default_is_the_file_every_release_has_used(self, tmp_path):
        from tycoon.core.metadata import MetadataLocation
        from tycoon.observability import metadata_db_path

        location = MetadataLocation.default(tmp_path)

        assert (location.backend, location.origin) == ("duckdb_file", "default")
        assert location.file == tmp_path / ".tycoon" / "metadata.duckdb"
        assert metadata_db_path(tmp_path) == location.file
        assert location.display() == str(Path(".tycoon") / "metadata.duckdb")

    def test_a_file_outside_the_project_displays_in_full(self, tmp_path):
        from tycoon.core.metadata import MetadataLocation

        elsewhere = tmp_path / "shared" / "history.duckdb"
        location = MetadataLocation(
            backend="duckdb_file", target=str(elsewhere), origin="tycoon.yml", project_root=tmp_path / "project"
        )

        assert location.display() == str(elsewhere)

    def test_a_motherduck_location_never_displays_its_token(self):
        from tycoon.core.metadata import MetadataLocation

        location = MetadataLocation(
            backend="motherduck", target="md:history?motherduck_token=secret-value", origin="tycoon.yml"
        )

        assert location.file is None
        assert "secret-value" not in location.display()
        assert location.display() == "md:history"

    def test_default_from_file_is_the_default_location(self, tmp_path):
        from tycoon.core.metadata import MetadataLocation
        from tycoon.observability import metadata_db_path

        assert MetadataLocation.default_from_file(metadata_db_path(tmp_path)) == MetadataLocation.default(tmp_path)

    def test_default_from_file_refuses_any_other_file(self, tmp_path):
        from tycoon.core.metadata import MetadataLocation

        with pytest.raises(ValueError, match="not a project's default metadata store"):
            MetadataLocation.default_from_file(tmp_path / "shared" / "history.duckdb")


class TestOpenMetadataBackend:
    def test_a_read_only_open_of_a_missing_store_raises_and_creates_nothing(self, tmp_path):
        from tycoon.core.errors import MetadataStoreMissing
        from tycoon.core.metadata import MetadataLocation
        from tycoon.metadata_backends import open_metadata_backend

        location = MetadataLocation.default(tmp_path)
        with pytest.raises(MetadataStoreMissing) as raised:
            open_metadata_backend(location, read_only=True)

        assert raised.value.code == "metadata.missing"
        assert str(Path(".tycoon") / "metadata.duckdb") in str(raised.value)
        assert not (tmp_path / ".tycoon").exists()

    def test_a_writable_open_creates_the_store(self, tmp_path):
        from tycoon.core.metadata import MetadataLocation
        from tycoon.metadata_backends import open_metadata_backend

        location = MetadataLocation.default(tmp_path)
        with open_metadata_backend(location) as backend:
            backend.append_event(RunStarted(source_id="chess", runtime_id="dlt-managed"))
        with open_metadata_backend(location, read_only=True) as backend:
            assert [e.source_id for e in backend.query_events()] == ["chess"]

    def test_a_file_that_is_not_duckdb_is_unavailable_with_the_cause_chained(self, tmp_path):
        from tycoon.core.errors import MetadataUnavailable
        from tycoon.core.metadata import MetadataLocation
        from tycoon.metadata_backends import open_metadata_backend

        location = MetadataLocation.default(tmp_path)
        location.file.parent.mkdir(parents=True)
        location.file.write_text("not a database")

        with pytest.raises(MetadataUnavailable) as raised:
            with open_metadata_backend(location, read_only=True):
                pass

        assert raised.value.code == "metadata.unavailable"
        assert isinstance(raised.value.__cause__, duckdb.Error)
        assert str(raised.value) == str(raised.value.__cause__)
        assert raised.value.fix

    def test_a_read_that_does_not_match_the_stores_schema_offers_no_fix(self, tmp_path):
        """Waiting or checking the file type doesn't help when a table lacks a column this version reads."""
        from tycoon.core.errors import MetadataUnavailable
        from tycoon.core.metadata import MetadataLocation
        from tycoon.metadata_backends import open_metadata_backend

        location = MetadataLocation.default(tmp_path)
        location.file.parent.mkdir(parents=True)
        with duckdb.connect(str(location.file)) as con:
            con.execute("CREATE TABLE events (event_id TEXT)")

        with pytest.raises(MetadataUnavailable) as raised:
            with open_metadata_backend(location, read_only=True) as backend:
                backend.query_events()

        assert isinstance(raised.value.__cause__, duckdb.BinderException)
        assert raised.value.fix is None

    def test_a_store_another_process_holds_for_writing_is_unavailable(self, locked_store):
        from tycoon.core.errors import MetadataUnavailable
        from tycoon.core.metadata import MetadataLocation
        from tycoon.metadata_backends import open_metadata_backend

        with pytest.raises(MetadataUnavailable) as raised:
            with open_metadata_backend(MetadataLocation.default(locked_store), read_only=True):
                pass

        assert isinstance(raised.value.__cause__, duckdb.Error)
        assert raised.value.fix

    def test_motherduck_without_a_token_fails_before_connecting(self, monkeypatch):
        from tycoon.core.errors import MetadataUnavailable
        from tycoon.core.metadata import MetadataLocation
        from tycoon.core.motherduck import MISSING_TOKEN_FIX
        from tycoon.metadata_backends import open_metadata_backend

        for name in ("MOTHERDUCK_TOKEN", "motherduck_token"):
            monkeypatch.delenv(name, raising=False)

        def refuse(*args, **kwargs):
            raise AssertionError("duckdb.connect was called for a MotherDuck metadata store")

        monkeypatch.setattr(duckdb, "connect", refuse)
        location = MetadataLocation(backend="motherduck", target="md:history", origin="tycoon.yml")

        with pytest.raises(MetadataUnavailable) as raised:
            open_metadata_backend(location, read_only=True)

        assert raised.value.code == "metadata.unavailable"
        assert raised.value.fix == MISSING_TOKEN_FIX
        assert "md:history" in str(raised.value)

    @pytest.mark.parametrize(
        ("origin", "fix_names"),
        [("tycoon.yml", "metadata.backend: motherduck from tycoon.yml"), ("environment", "TYCOON_METADATA_PATH")],
    )
    def test_motherduck_with_a_token_is_not_available_yet_and_never_prints_it(self, monkeypatch, origin, fix_names):
        from tycoon.core.errors import MetadataUnavailable
        from tycoon.core.metadata import MetadataLocation
        from tycoon.metadata_backends import open_metadata_backend

        monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
        monkeypatch.delenv("motherduck_token", raising=False)

        def refuse(*args, **kwargs):
            raise AssertionError("duckdb.connect was called for a MotherDuck metadata store")

        monkeypatch.setattr(duckdb, "connect", refuse)
        location = MetadataLocation(
            backend="motherduck", target="md:history?motherduck_token=secret-value", origin=origin
        )

        with pytest.raises(MetadataUnavailable) as raised:
            open_metadata_backend(location)

        assert "isn't available in this release" in str(raised.value)
        assert fix_names in (raised.value.fix or "")
        assert "secret-value" not in str(raised.value)
        assert "secret-value" not in (raised.value.fix or "")

    def test_a_writable_open_whose_schema_setup_fails_closes_its_connection(self, tmp_path):
        """__exit__ never runs when __enter__ raises, so the open itself must close."""
        from tycoon.core.errors import MetadataUnavailable
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        db = tmp_path / "metadata.duckdb"
        with duckdb.connect(str(db)) as con:
            con.execute("CREATE VIEW events AS SELECT 1 AS x")  # the events index can't go on a view

        opened: list[duckdb.DuckDBPyConnection] = []

        class Recording(DuckDBFileBackend):
            def _connect(self) -> duckdb.DuckDBPyConnection:
                opened.append(super()._connect())
                return opened[-1]

        with pytest.raises(MetadataUnavailable):
            with Recording(db):
                pass

        with pytest.raises(duckdb.ConnectionException):
            opened[0].execute("SELECT 1")


def test_query_events_on_a_store_without_events_reads_as_no_history(tmp_path):
    """A store only dbt has written to, or a read-only open of one, has no events table: no history yet."""
    from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
    from tycoon.observability import ensure_schema

    meta = tmp_path / ".tycoon" / "metadata.duckdb"
    ensure_schema(meta)
    assert "events" not in _tables_in(meta)

    with DuckDBFileBackend(meta, read_only=True) as backend:
        assert backend.query_events() == []
        assert backend.query_events(EventFilter(event_type="run_completed")) == []


@pytest.fixture
def locked_store(tmp_path):
    """A project whose metadata file another process holds open for writing."""
    from tycoon.observability import ensure_schema, metadata_db_path

    meta = metadata_db_path(tmp_path)
    ensure_schema(meta)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, duckdb\ncon = duckdb.connect(sys.argv[1])\nprint('ready', flush=True)\nsys.stdin.read()\n",
            str(meta),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "ready"
        yield tmp_path
    finally:
        holder.stdin.close()
        holder.wait(timeout=30)


class TestReadersOnAnUnreadableStore:
    def test_model_builds_returns_empty_on_a_locked_store(self, locked_store):
        from tycoon.observability import metadata_db_path
        from tycoon.observability.dbt_builds import model_builds

        assert model_builds(metadata_db_path(locked_store), ["model.p.orders"]) == {}

    def test_has_any_observability_data_reports_a_locked_store_with_duckdbs_words(self, locked_store):
        """tycoon doctor prints this message as "metadata DB present but unreadable (...)"."""
        from tycoon.core.errors import MetadataUnavailable
        from tycoon.observability import has_any_observability_data, metadata_db_path

        with pytest.raises(MetadataUnavailable) as raised:
            has_any_observability_data(metadata_db_path(locked_store))

        assert str(raised.value) == str(raised.value.__cause__)
