"""dbt source freshness results: reading dbt's artifacts, the event, and history.

The payloads below are trimmed copies of what dbt-core 1.12 with dbt-duckdb
writes for ``dbt source freshness --log-format-file json``: ``sources.json``
rows for pass, warn and error, and a runtime error that only the JSON log
records. ``test_real_dbt_runtime_error_is_recovered_from_the_log`` checks
those shapes against the installed dbt.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest
from pydantic import TypeAdapter

from tycoon.core.events import Event, SourceFreshnessChecked, SourceFreshnessResult
from tycoon.core.history import HistoryRepository
from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
from tycoon.observability import (
    FRESHNESS_LOG_DIR,
    FreshnessArtifacts,
    freshness_event,
    read_freshness_artifacts,
)

INVOCATION = "5b2c0d86-473e-439e-aad7-a6feb63e3e4d"
EARLIER_INVOCATION = "0d4f1a52-9c2e-4b5e-8a51-3f0f9a1c2b77"
CAST_ERROR = (
    "Runtime Error in source bad_tbl (models/sources.yml)\n"
    '  Conversion Error: timestamp field value out of range: "1732000000.123" '
    "when casting from source column _dlt_load_id\n"
    "  \n"
    "  LINE 3:       max(_dlt_load_id::timestamp) as max_loaded_at,\n"
    "                                ^"
)


def _sources_row(name: str, status: str, age: float) -> dict:
    return {
        "unique_id": f"source.fresh.raw.{name}",
        "max_loaded_at": "2026-12-03T01:43:45.301251+00:00",
        "snapshotted_at": "2026-12-03T04:43:50.981649+00:00",
        "max_loaded_at_time_ago_in_s": age,
        "status": status,
        "criteria": {
            "warn_after": {"count": 1, "period": "hour"},
            "error_after": {"count": None, "period": None},
            "filter": None,
        },
        "adapter_response": {},
        "timing": [],
        "thread_id": "Thread-1 (worker)",
        "execution_time": 0.0055,
    }


def _sources_json(rows: list[dict], invocation_id: str = INVOCATION) -> dict:
    return {
        "metadata": {
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/sources/v3.json",
            "dbt_version": "1.12.0",
            "generated_at": "2026-12-03T04:43:51.000880Z",
            "invocation_id": invocation_id,
            "invocation_started_at": "2026-12-03T04:43:49.799326Z",
            "env": {},
        },
        "results": rows,
        "elapsed_time": 0.102,
    }


def _log_line(name: str, invocation_id: str, ts: datetime, data: dict) -> str:
    info = {
        "category": "",
        "code": "",
        "extra": {},
        "invocation_id": invocation_id,
        "level": "info",
        "msg": "",
        "name": name,
        "pid": 41704,
        "thread": "MainThread",
        "ts": ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
    }
    return json.dumps({"data": data, "info": info})


def _node(name: str) -> dict:
    return {"node_name": name, "resource_type": "source", "unique_id": f"source.fresh.raw.{name}"}


def _invocation_log(invocation_id: str, ts: datetime, statuses: dict[str, str], errors: dict[str, str]) -> list[str]:
    lines = [_log_line("MainReportVersion", invocation_id, ts, {"log_version": 3, "version": "=1.12.0"})]
    for name, status in statuses.items():
        data = {"node_info": _node(name), "source_name": "raw", "status": status, "table_name": name}
        lines.append(_log_line("LogFreshnessResult", invocation_id, ts, data))
    for name, msg in errors.items():
        lines.append(_log_line("RunResultError", invocation_id, ts, {"msg": msg, "node_info": _node(name)}))
    return lines


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "target").mkdir()
    (tmp_path / FRESHNESS_LOG_DIR).mkdir(parents=True)
    return tmp_path


def _write_sources_json(project: Path, payload: dict) -> Path:
    path = project / "target" / "sources.json"
    path.write_text(json.dumps(payload))
    return path


def _write_log(project: Path, lines: list[str]) -> None:
    (project / FRESHNESS_LOG_DIR / "dbt.log").write_text("\n".join(lines) + "\n")


def _read(project: Path, started_at: float) -> FreshnessArtifacts:
    return read_freshness_artifacts(
        project / "target" / "sources.json", project / FRESHNESS_LOG_DIR, started_at=started_at
    )


def _cast_failure_run(project: Path) -> float:
    """A run with pass, warn and error rows, and one runtime error only in the log."""
    started_at = time.time() - 5
    _write_sources_json(
        project,
        _sources_json(
            [
                _sources_row("err_tbl", "error", 10805.7),
                _sources_row("ok_tbl", "pass", 5.7),
                _sources_row("warn_tbl", "warn", 10805.7),
            ]
        ),
    )
    statuses = {"bad_tbl": "runtime error", "err_tbl": "error", "ok_tbl": "pass", "warn_tbl": "warn"}
    now = datetime.now(tz=UTC)
    _write_log(project, _invocation_log(INVOCATION, now, statuses, {"bad_tbl": CAST_ERROR}))
    return started_at


# ---------------------------------------------------------------------------
# Reading dbt's artifacts
# ---------------------------------------------------------------------------


def test_sources_json_rows_are_read_with_dbt_verdicts(project: Path) -> None:
    started_at = _cast_failure_run(project)

    artifacts = _read(project, started_at)

    by_id = {r.unique_id: r for r in artifacts.results}
    assert by_id["source.fresh.raw.ok_tbl"].status == "pass"
    assert by_id["source.fresh.raw.warn_tbl"].warned
    assert by_id["source.fresh.raw.err_tbl"].errored
    assert by_id["source.fresh.raw.ok_tbl"].age_seconds == pytest.approx(5.7)
    assert by_id["source.fresh.raw.ok_tbl"].max_loaded_at == datetime(2026, 12, 3, 1, 43, 45, 301251, tzinfo=UTC)
    assert artifacts.invocation_id == INVOCATION
    assert artifacts.elapsed_seconds == pytest.approx(0.102)
    assert artifacts.problem is None


def test_an_empty_source_is_recorded_with_no_last_load_time_or_age(project: Path) -> None:
    started_at = time.time() - 5
    empty = _sources_row("empty_tbl", "error", 63113904000.0)
    empty["max_loaded_at"] = "0001-01-01T00:00:00+00:00"
    _write_sources_json(project, _sources_json([empty, _sources_row("ok_tbl", "pass", 5.7)]))

    artifacts = _read(project, started_at)

    by_id = {r.unique_id: r for r in artifacts.results}
    empty_result = by_id["source.fresh.raw.empty_tbl"]
    assert empty_result.status == "error"
    assert empty_result.max_loaded_at is None
    assert empty_result.age_seconds is None
    assert empty_result.snapshotted_at == datetime(2026, 12, 3, 4, 43, 50, 981649, tzinfo=UTC)
    ok = by_id["source.fresh.raw.ok_tbl"]
    assert ok.max_loaded_at == datetime(2026, 12, 3, 1, 43, 45, 301251, tzinfo=UTC)
    assert ok.age_seconds == pytest.approx(5.7)


def test_runtime_error_missing_from_sources_json_is_taken_from_the_log(project: Path) -> None:
    started_at = _cast_failure_run(project)

    artifacts = _read(project, started_at)

    [bad] = [r for r in artifacts.results if r.unique_id == "source.fresh.raw.bad_tbl"]
    assert bad.status == "runtime error"
    assert bad.errored
    assert bad.max_loaded_at is None
    assert bad.error == CAST_ERROR
    assert len(artifacts.results) == 4


def test_runtime_error_already_in_sources_json_is_not_duplicated(project: Path) -> None:
    started_at = time.time() - 5
    row = {"unique_id": "source.fresh.raw.bad_tbl", "status": "runtime error", "error": "from the artifact"}
    _write_sources_json(project, _sources_json([row]))
    now = datetime.now(tz=UTC)
    _write_log(project, _invocation_log(INVOCATION, now, {"bad_tbl": "runtime error"}, {"bad_tbl": CAST_ERROR}))

    artifacts = _read(project, started_at)

    assert [(r.unique_id, r.error) for r in artifacts.results] == [("source.fresh.raw.bad_tbl", "from the artifact")]


def test_stale_sources_json_is_ignored_and_the_log_names_the_invocation(project: Path) -> None:
    path = _write_sources_json(project, _sources_json([_sources_row("ok_tbl", "pass", 5.0)], EARLIER_INVOCATION))
    an_hour_ago = time.time() - 3600
    os.utime(path, (an_hour_ago, an_hour_ago))
    started_at = time.time() - 5
    now = datetime.now(tz=UTC)
    _write_log(project, _invocation_log(INVOCATION, now, {"bad_tbl": "runtime error"}, {"bad_tbl": CAST_ERROR}))

    artifacts = _read(project, started_at)

    assert artifacts.invocation_id == INVOCATION
    assert [r.unique_id for r in artifacts.results] == ["source.fresh.raw.bad_tbl"]
    assert artifacts.elapsed_seconds is None
    assert artifacts.problem is not None
    assert "not written by this dbt run" in artifacts.problem


def test_log_lines_from_an_earlier_invocation_are_ignored(project: Path) -> None:
    started_at = time.time() - 5
    _write_sources_json(project, _sources_json([_sources_row("ok_tbl", "pass", 5.0)]))
    earlier = datetime.fromtimestamp(started_at - 3600, tz=UTC)
    now = datetime.now(tz=UTC)
    _write_log(
        project,
        _invocation_log(EARLIER_INVOCATION, earlier, {"old_tbl": "runtime error"}, {"old_tbl": "old failure"})
        + _invocation_log(INVOCATION, now, {"ok_tbl": "pass"}, {}),
    )

    artifacts = _read(project, started_at)

    assert [r.unique_id for r in artifacts.results] == ["source.fresh.raw.ok_tbl"]


def test_without_sources_json_an_earlier_invocation_in_the_log_is_not_adopted(project: Path) -> None:
    started_at = time.time() - 5
    earlier = datetime.fromtimestamp(started_at - 3600, tz=UTC)
    _write_log(project, _invocation_log(EARLIER_INVOCATION, earlier, {"old_tbl": "runtime error"}, {}))

    artifacts = _read(project, started_at)

    assert artifacts.invocation_id is None
    assert artifacts.results == ()


@pytest.mark.parametrize(
    "content",
    ['{"metadata": {"invocation_id": "x"}, "results": [', '{"results": [{"status": "pass"}]}'],
    ids=["truncated-json", "row-without-unique-id"],
)
def test_unreadable_sources_json_is_reported_not_raised(project: Path, content: str) -> None:
    started_at = time.time() - 5
    path = project / "target" / "sources.json"
    path.write_text(content)

    artifacts = _read(project, started_at)

    assert artifacts.results == ()
    assert artifacts.problem is not None
    assert str(path) in artifacts.problem


def test_one_malformed_row_is_skipped_and_the_rest_are_kept(project: Path) -> None:
    started_at = time.time() - 5
    bad = _sources_row("odd_tbl", "pass", 1.0) | {"max_loaded_at": "not a timestamp"}
    _write_sources_json(project, _sources_json([_sources_row("ok_tbl", "pass", 5.0), bad, {"status": "pass"}]))

    artifacts = _read(project, started_at)

    assert [r.unique_id for r in artifacts.results] == ["source.fresh.raw.ok_tbl"]
    assert artifacts.invocation_id == INVOCATION
    assert artifacts.problem is not None
    assert "skipped 2 unreadable row(s)" in artifacts.problem
    assert "source.fresh.raw.odd_tbl" in artifacts.problem
    assert "row 2" in artifacts.problem


def test_a_log_rollover_mid_run_keeps_the_runtime_error(project: Path) -> None:
    started_at = time.time() - 5
    _write_sources_json(project, _sources_json([_sources_row("ok_tbl", "pass", 5.0)]))
    now = datetime.now(tz=UTC)
    run = _invocation_log(INVOCATION, now, {"bad_tbl": "runtime error", "ok_tbl": "pass"}, {"bad_tbl": CAST_ERROR})
    log_dir = project / FRESHNESS_LOG_DIR
    (log_dir / "dbt.log.1").write_text("\n".join(run[:-1]) + "\n")
    (log_dir / "dbt.log").write_text(run[-1] + "\n")

    artifacts = _read(project, started_at)

    [bad] = [r for r in artifacts.results if r.unique_id == "source.fresh.raw.bad_tbl"]
    assert bad.error == CAST_ERROR
    assert artifacts.problem is None


def test_undecodable_log_lines_are_skipped(project: Path) -> None:
    started_at = _cast_failure_run(project)
    log = project / FRESHNESS_LOG_DIR / "dbt.log"
    log.write_text("04:43:49  Running with dbt=1.12.0\n" + log.read_text() + '{"data": {"msg": "cut sh')

    artifacts = _read(project, started_at)

    assert len(artifacts.results) == 4
    assert artifacts.problem is None


def test_missing_artifacts_yield_an_empty_result_with_a_problem(project: Path) -> None:
    artifacts = _read(project, time.time())

    assert artifacts == FreshnessArtifacts(
        invocation_id=None,
        elapsed_seconds=None,
        results=(),
        problem=f"{project / 'target' / 'sources.json'} was not written by this dbt run",
    )


# ---------------------------------------------------------------------------
# Building the event
# ---------------------------------------------------------------------------


def _event(artifacts: FreshnessArtifacts, exit_code: int, output_error: str | None = None) -> SourceFreshnessChecked:
    return freshness_event(
        artifacts,
        target="dev",
        select="source:raw",
        exit_code=exit_code,
        started_at=1_764_736_000.0,
        finished_at=1_764_736_003.5,
        output_error=output_error,
    )


def test_event_from_a_run_with_a_runtime_error(project: Path) -> None:
    artifacts = _read(project, _cast_failure_run(project))

    event = _event(artifacts, exit_code=1, output_error="Runtime Error in source bad_tbl")

    assert event.source_id == "dbt"
    assert event.runtime_id == "dbt"
    assert event.target == "dev"
    assert event.select == "source:raw"
    assert event.dbt_invocation_id == INVOCATION
    assert event.duration_seconds == pytest.approx(0.102)
    assert event.timestamp == datetime.fromtimestamp(1_764_736_000.0, tz=UTC)
    assert event.error is None
    assert event.failed
    assert not event.warned


def test_event_for_a_dbt_crash_carries_dbt_output_as_the_error() -> None:
    artifacts = FreshnessArtifacts(invocation_id=None, elapsed_seconds=None, results=(), problem="no sources.json")

    event = _event(artifacts, exit_code=2, output_error="Could not find profile named 'fresh'")

    assert event.error == "Could not find profile named 'fresh'"
    assert event.sources == []
    assert event.duration_seconds == pytest.approx(3.5)
    assert event.failed


def test_event_reports_an_artifact_problem_when_dbt_succeeded() -> None:
    artifacts = FreshnessArtifacts(invocation_id=None, elapsed_seconds=None, results=(), problem="unreadable")

    event = _event(artifacts, exit_code=0)

    assert event.error == "unreadable"
    assert not event.failed


def test_event_with_only_warnings_is_warned_not_failed() -> None:
    warn = SourceFreshnessResult(unique_id="source.fresh.raw.warn_tbl", status="warn")
    artifacts = FreshnessArtifacts(invocation_id=INVOCATION, elapsed_seconds=1.0, results=(warn,), problem=None)

    event = _event(artifacts, exit_code=0)

    assert event.warned
    assert not event.failed
    assert event.error is None


def test_event_round_trips_through_the_event_union(project: Path) -> None:
    event = _event(_read(project, _cast_failure_run(project)), exit_code=1)

    restored = TypeAdapter(Event).validate_json(event.model_dump_json())

    assert isinstance(restored, SourceFreshnessChecked)
    assert restored == event


def test_a_status_from_a_later_dbt_does_not_invalidate_the_event() -> None:
    event = SourceFreshnessChecked(
        source_id="dbt",
        runtime_id="dbt",
        target="dev",
        exit_code=0,
        sources=[SourceFreshnessResult(unique_id="source.fresh.raw.t", status="skipped by policy")],
    )

    restored = TypeAdapter(Event).validate_json(event.model_dump_json())

    assert isinstance(restored, SourceFreshnessChecked)
    assert not restored.failed
    assert not restored.warned


# ---------------------------------------------------------------------------
# data history's read model, on a metadata file an older tycoon wrote
# ---------------------------------------------------------------------------


def _insert_raw_event(backend: DuckDBFileBackend, event_type: str, ts: datetime, payload: dict) -> None:
    event_id = payload["event_id"]
    backend.connection.execute(
        "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
        [event_id, event_type, payload["source_id"], payload["runtime_id"], ts, json.dumps(payload)],
    )


def _seed_025_metadata(meta: Path) -> None:
    """Rows as tycoon 0.2.5 wrote them: no exit_code on dbt, no zero_rows on dlt."""
    dlt_ts = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    dbt_ts = datetime(2026, 11, 20, 9, 5, tzinfo=UTC)
    with DuckDBFileBackend(meta) as backend:
        _insert_raw_event(
            backend,
            "run_completed",
            dlt_ts,
            {
                "event_id": "11111111-0000-0000-0000-000000000000",
                "event_type": "run_completed",
                "source_id": "orders",
                "runtime_id": "dlt-managed",
                "timestamp": dlt_ts.isoformat(),
                "load_id": "1763629200.0",
                "duration_seconds": 4.2,
                "rows_loaded": {"orders": 12},
                "tables_created": ["orders"],
                "tables_updated": [],
            },
        )
        _insert_raw_event(
            backend,
            "dbt_run_completed",
            dbt_ts,
            {
                "event_id": "22222222-0000-0000-0000-000000000000",
                "event_type": "dbt_run_completed",
                "source_id": "dbt",
                "runtime_id": "dbt",
                "timestamp": dbt_ts.isoformat(),
                "command": "build",
                "target": "dev",
                "models_run": 3,
                "models_passed": 3,
                "models_errored": 0,
                "duration_seconds": 2.0,
                "error": None,
            },
        )


def test_history_reads_a_025_metadata_file_with_a_freshness_row_added(tmp_path: Path, project: Path) -> None:
    meta = tmp_path / ".tycoon" / "metadata.duckdb"
    _seed_025_metadata(meta)
    freshness = _event(_read(project, _cast_failure_run(project)), exit_code=1)
    freshness = freshness.model_copy(update={"timestamp": datetime(2026, 12, 3, 4, 43, tzinfo=UTC)})
    with DuckDBFileBackend(meta) as backend:
        backend.append_event(freshness)

    with DuckDBFileBackend(meta, read_only=True) as backend:
        repo = HistoryRepository(backend)
        runs = repo.list_runs()
        detail = repo.get_run(freshness.event_id[:8])

    assert [(r.command, r.status) for r in runs] == [
        ("source freshness", "failed"),
        ("build", "success"),
        (None, "success"),
    ]
    summary = runs[0]
    assert summary.run_id == freshness.event_id
    assert summary.source_id == "dbt"
    assert summary.rows_total == 4
    assert not summary.zero_rows
    assert not summary.warned
    assert runs[2].rows_total == 12
    assert not runs[2].zero_rows

    assert detail is not None
    assert detail.error == "dbt exited with code 1: 2 sources in error"
    assert [r.status for r in detail.freshness] == ["error", "pass", "warn", "runtime error"]
    assert detail.freshness[3].error == CAST_ERROR


def test_history_marks_a_warning_run_and_an_empty_run(tmp_path: Path) -> None:
    meta = tmp_path / ".tycoon" / "metadata.duckdb"
    warned = SourceFreshnessChecked(
        source_id="dbt",
        runtime_id="dbt",
        target="dev",
        exit_code=0,
        sources=[SourceFreshnessResult(unique_id="source.fresh.raw.warn_tbl", status="warn")],
        timestamp=datetime(2026, 12, 3, 5, 0, tzinfo=UTC),
    )
    empty = SourceFreshnessChecked(
        source_id="dbt",
        runtime_id="dbt",
        target="dev",
        exit_code=0,
        timestamp=datetime(2026, 12, 3, 4, 0, tzinfo=UTC),
    )
    with DuckDBFileBackend(meta) as backend:
        backend.append_event(warned)
        backend.append_event(empty)
        runs = HistoryRepository(backend).list_runs()

    assert [(r.status, r.warned, r.zero_rows) for r in runs] == [("success", True, False), ("success", False, True)]


# ---------------------------------------------------------------------------
# The shapes above, checked against the installed dbt
# ---------------------------------------------------------------------------


def _dbt_executable() -> str | None:
    beside_python = Path(sys.executable).parent / "dbt"
    if beside_python.exists():
        return str(beside_python)
    return shutil.which("dbt")


@pytest.mark.offline_e2e
def test_real_dbt_runtime_error_is_recovered_from_the_log(tmp_path_factory: pytest.TempPathFactory) -> None:
    dbt = _dbt_executable()
    if dbt is None:
        pytest.skip("dbt is not installed")
    pytest.importorskip("dbt.adapters.duckdb")

    # One level below the temp dir: `tycoon init` tests detect a dbt project in
    # any sibling of their own temp dir, and would offer this one.
    tmp_path = tmp_path_factory.mktemp("real-dbt") / "project"
    (tmp_path / "models").mkdir(parents=True)
    (tmp_path / "dbt_project.yml").write_text("name: fresh\nversion: '1.0'\nprofile: fresh\n")
    (tmp_path / "profiles.yml").write_text(
        "fresh:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: fresh.duckdb\n"
    )
    (tmp_path / "models" / "sources.yml").write_text(
        "version: 2\n"
        "sources:\n"
        "  - name: raw\n"
        "    schema: main\n"
        "    freshness:\n"
        "      warn_after: {count: 1, period: hour}\n"
        "    tables:\n"
        "      - name: ok_tbl\n"
        "        loaded_at_field: ts\n"
        "      - name: bad_tbl\n"
        '        loaded_at_field: "_dlt_load_id::timestamp"\n'
    )
    con = duckdb.connect(str(tmp_path / "fresh.duckdb"))
    try:
        con.execute("CREATE TABLE ok_tbl AS SELECT now() AS ts")
        con.execute("CREATE TABLE bad_tbl AS SELECT '1732000000.123' AS _dlt_load_id")
    finally:
        con.close()

    # A developer's DBT_* settings could move target/ or switch the file log
    # off, which would fail this test for reasons unrelated to the reader.
    env = {k: v for k, v in os.environ.items() if not k.startswith("DBT_")}
    env["DBT_SEND_ANONYMOUS_USAGE_STATS"] = "false"
    log_dir = tmp_path / FRESHNESS_LOG_DIR
    started_at = time.time()
    completed = subprocess.run(
        [dbt, "source", "freshness", "--profiles-dir", str(tmp_path)]
        + ["--log-format-file", "json", "--log-path", str(log_dir)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    finished_at = time.time()

    artifacts = read_freshness_artifacts(tmp_path / "target" / "sources.json", log_dir, started_at=started_at)
    event = freshness_event(
        artifacts,
        target="dev",
        select=None,
        exit_code=completed.returncode,
        started_at=started_at,
        finished_at=finished_at,
        output_error=None,
    )

    assert completed.returncode == 1, completed.stdout
    by_id = {r.unique_id: r for r in event.sources}
    assert by_id["source.fresh.raw.ok_tbl"].status == "pass"
    assert by_id["source.fresh.raw.bad_tbl"].status == "runtime error"
    assert "Conversion Error" in (by_id["source.fresh.raw.bad_tbl"].error or "")
    assert event.dbt_invocation_id is not None
    assert event.error is None
    assert event.failed
