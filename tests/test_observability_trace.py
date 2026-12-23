"""Tests for dlt trace capture (v0.1.3 — observability v2a).

These tests exercise ``capture_dlt_trace_from_dict`` with a hand-built
trace dict that mirrors what ``PipelineTrace.asdict()`` produces on a real
run. Working from a dict avoids a hard dependency on dlt's internal
pickle format in the test fixtures.
"""

from __future__ import annotations

import json
import os
import pickle
import subprocess
import sys
import warnings
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest

from tycoon.deprecation import TycoonWarning
from tycoon.observability import (
    capture_dlt_safe,
    capture_dlt_trace,
    capture_dlt_trace_from_dict,
    capture_dlt_trace_safe,
    ensure_schema,
    export_to_parquet,
    metadata_db_path,
)


def _sample_trace(
    transaction_id: str = "txn-001",
    pipeline_name: str = "sample_pipeline",
    step_exception: str | None = None,
) -> dict:
    """Hand-built trace dict in the shape of ``PipelineTrace.asdict()``."""
    started = datetime(2026, 4, 19, 10, 0, 0, tzinfo=UTC)
    extract_end = datetime(2026, 4, 19, 10, 0, 5, tzinfo=UTC)
    normalize_end = datetime(2026, 4, 19, 10, 0, 6, tzinfo=UTC)
    load_end = datetime(2026, 4, 19, 10, 0, 8, tzinfo=UTC)

    load_packages = [
        {
            "load_id": "1234567890.000001",
            "jobs": [
                {
                    "job_id": "widgets.abc.insert_values",
                    "table_name": "widgets",
                    "file_format": "insert_values",
                    "file_size": 2048,
                    "elapsed": 0.5,
                    "state": "completed_jobs",
                    "failed_message": None,
                    "created_at": "2026-04-19 10:00:06+00:00",
                },
                {
                    "job_id": "orders.def.insert_values",
                    "table_name": "orders",
                    "file_format": "insert_values",
                    "file_size": 4096,
                    "elapsed": 0.6,
                    "state": "completed_jobs",
                    "failed_message": None,
                    "created_at": "2026-04-19 10:00:07+00:00",
                },
            ],
        }
    ]

    return {
        "transaction_id": transaction_id,
        "pipeline_name": pipeline_name,
        "started_at": started,
        "finished_at": load_end,
        "engine_version": 1,
        "steps": [
            {
                "step": "extract",
                "started_at": started,
                "finished_at": extract_end,
                "step_exception": None,
                "step_info": {},
            },
            {
                "step": "normalize",
                "started_at": extract_end,
                "finished_at": normalize_end,
                "step_exception": None,
                "step_info": {},
            },
            {
                "step": "load",
                "started_at": normalize_end,
                "finished_at": load_end,
                "step_exception": step_exception,
                "step_info": {"load_packages": load_packages},
            },
        ],
    }


class TestCaptureDltTraceFromDict:
    def test_inserts_run_steps_and_jobs(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)

        txn = capture_dlt_trace_from_dict(meta, _sample_trace())
        assert txn == "txn-001"

        con = duckdb.connect(str(meta), read_only=True)
        try:
            runs = con.execute(
                "SELECT transaction_id, pipeline_name, duration_s, success FROM dlt_trace_runs"
            ).fetchall()
            assert runs == [("txn-001", "sample_pipeline", 8.0, True)]

            steps = con.execute(
                "SELECT step FROM dlt_trace_steps WHERE transaction_id = 'txn-001' ORDER BY started_at"
            ).fetchall()
            assert [s[0] for s in steps] == ["extract", "normalize", "load"]

            jobs = con.execute(
                "SELECT job_id, table_name, file_size_bytes "
                "FROM dlt_trace_jobs WHERE transaction_id = 'txn-001' "
                "ORDER BY job_id"
            ).fetchall()
            assert len(jobs) == 2
            assert jobs[0][1] == "orders"
            assert jobs[0][2] == 4096
        finally:
            con.close()

    def test_is_idempotent_per_transaction_id(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)

        first = capture_dlt_trace_from_dict(meta, _sample_trace())
        second = capture_dlt_trace_from_dict(meta, _sample_trace())

        assert first == "txn-001"
        assert second is None  # already captured

        con = duckdb.connect(str(meta), read_only=True)
        try:
            count = con.execute("SELECT COUNT(*) FROM dlt_trace_runs").fetchone()
            assert count == (1,)
            job_count = con.execute("SELECT COUNT(*) FROM dlt_trace_jobs").fetchone()
            assert job_count == (2,)
        finally:
            con.close()

    def test_skips_missing_transaction_id(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)

        trace = _sample_trace()
        trace["transaction_id"] = None
        result = capture_dlt_trace_from_dict(meta, trace)
        assert result is None

        con = duckdb.connect(str(meta), read_only=True)
        try:
            count = con.execute("SELECT COUNT(*) FROM dlt_trace_runs").fetchone()
            assert count == (0,)
        finally:
            con.close()

    def test_records_step_exception(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)

        trace = _sample_trace(step_exception="429 rate-limited")
        capture_dlt_trace_from_dict(meta, trace)

        con = duckdb.connect(str(meta), read_only=True)
        try:
            row = con.execute("SELECT success, exception FROM dlt_trace_runs").fetchone()
            assert row == (False, "429 rate-limited")
            exc_step = con.execute("SELECT step_exception FROM dlt_trace_steps WHERE step = 'load'").fetchone()
            assert exc_step == ("429 rate-limited",)
        finally:
            con.close()


class TestCaptureDltTraceFromDisk:
    def test_missing_trace_file_is_noop(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        pipelines_dir = tmp_path / "fake_dlt_home"

        result = capture_dlt_trace(meta, "nonexistent_pipeline", pipelines_dir)
        assert result is None

    def test_safe_wrapper_skips_an_unnamed_or_missing_pipeline_silently(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert capture_dlt_trace_safe(meta, None) is None
            assert capture_dlt_trace_safe(meta, "nope", pipelines_dir=tmp_path / "x") is None

    def test_reads_real_pickle(self, tmp_path: Path) -> None:
        """Pickle a trace dict directly — the loader's fallback path handles
        the no-asdict case, which is enough for a disk round-trip test
        without needing dlt's ``PipelineTrace`` class in the fixture."""
        import pickle

        pipelines_dir = tmp_path / "dlt_home"
        pipeline_dir = pipelines_dir / "sample_pipeline"
        pipeline_dir.mkdir(parents=True)
        with (pipeline_dir / "trace.pickle").open("wb") as f:
            pickle.dump(_sample_trace(), f)

        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)

        txn = capture_dlt_trace(meta, "sample_pipeline", pipelines_dir)
        assert txn == "txn-001"


class _TraceThatCannotBeRead:
    """Stands in for a pickled dlt PipelineTrace whose ``asdict()`` fails."""

    def asdict(self) -> dict:
        raise KeyError("step_info")


def _corrupt_metadata_db(project_root: Path) -> Path:
    meta = metadata_db_path(project_root)
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_bytes(b"this is not a duckdb file\n" * 64)
    return meta


def _write_trace(pipelines_dir: Path, trace: object, pipeline_name: str = "sample_pipeline") -> None:
    pipeline_dir = pipelines_dir / pipeline_name
    pipeline_dir.mkdir(parents=True)
    with (pipeline_dir / "trace.pickle").open("wb") as f:
        pickle.dump(trace, f)


def _write_raw_db(raw_db: Path) -> None:
    con = duckdb.connect(str(raw_db))
    try:
        con.execute("CREATE SCHEMA raw_sample")
        con.execute("CREATE TABLE raw_sample.widgets (id INTEGER)")
    finally:
        con.close()


class TestSafeWrappersWarnWithTheCause:
    def test_load_capture_on_a_corrupt_metadata_file_warns(self, tmp_path: Path) -> None:
        meta = _corrupt_metadata_db(tmp_path)
        raw_db = tmp_path / "raw.duckdb"
        _write_raw_db(raw_db)

        with pytest.warns(TycoonWarning, match=r"Could not record dlt loads .*IOException") as record:
            assert capture_dlt_safe(meta, raw_db) is None

        assert len(record) == 1
        assert str(meta) in str(record[0].message)
        assert record[0].filename == __file__

    def test_trace_capture_on_a_corrupt_metadata_file_warns(self, tmp_path: Path) -> None:
        meta = _corrupt_metadata_db(tmp_path)
        pipelines_dir = tmp_path / "dlt_home"
        _write_trace(pipelines_dir, _sample_trace())

        with pytest.warns(
            TycoonWarning, match=r"Could not record the dlt trace for pipeline 'sample_pipeline'"
        ) as record:
            assert capture_dlt_trace_safe(meta, "sample_pipeline", pipelines_dir) is None

        assert str(meta) in str(record[0].message)

    def test_unreadable_trace_warns_and_captures_nothing(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        pipelines_dir = tmp_path / "dlt_home"
        _write_trace(pipelines_dir, _TraceThatCannotBeRead())

        with pytest.warns(TycoonWarning, match=r"Could not read the dlt trace .*KeyError: 'step_info'"):
            assert capture_dlt_trace(meta, "sample_pipeline", pipelines_dir) is None

        con = duckdb.connect(str(meta), read_only=True)
        try:
            assert con.execute("SELECT count(*) FROM dlt_trace_runs").fetchone() == (0,)
        finally:
            con.close()

    def test_missing_raw_db_and_trace_stay_silent(self, tmp_path: Path) -> None:
        meta = _corrupt_metadata_db(tmp_path)

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            capture_dlt_safe(meta, tmp_path / "no_raw.duckdb")
            capture_dlt_trace_safe(meta, "no_pipeline", tmp_path / "dlt_home")

    def test_healthy_trace_capture_stays_silent(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        pipelines_dir = tmp_path / "dlt_home"
        _write_trace(pipelines_dir, _sample_trace())

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            capture_dlt_trace_safe(meta, "sample_pipeline", pipelines_dir)

        con = duckdb.connect(str(meta), read_only=True)
        try:
            assert con.execute("SELECT transaction_id FROM dlt_trace_runs").fetchall() == [("txn-001",)]
        finally:
            con.close()


class TestTraceParquetExport:
    def test_trace_tables_included(self, tmp_path: Path) -> None:
        """The new trace tables should be part of the Parquet export."""
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        capture_dlt_trace_from_dict(meta, _sample_trace())

        parquet_dir = tmp_path / "parquet"
        exported = export_to_parquet(meta, parquet_dir)

        assert "dlt_trace_runs" in exported
        assert "dlt_trace_steps" in exported
        assert "dlt_trace_jobs" in exported
        assert exported["dlt_trace_runs"].exists()


class TestTraceFollowsThePipeline:
    """Capture reads the trace from wherever the pipeline actually ran (gh-394)."""

    def test_default_location_honours_dlt_data_dir(self, tmp_path: Path, monkeypatch) -> None:
        import pickle

        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_data"))
        pipeline_dir = tmp_path / "dlt_data" / "pipelines" / "sample_pipeline"
        pipeline_dir.mkdir(parents=True)
        with (pipeline_dir / "trace.pickle").open("wb") as f:
            pickle.dump(_sample_trace(), f)

        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)

        assert capture_dlt_trace(meta, "sample_pipeline") == "txn-001"

    def test_runner_capture_uses_the_pipelines_own_dir(self, tmp_path: Path, monkeypatch, tmp_config) -> None:
        import dlt

        import tycoon.config as cfg_mod
        from tycoon.ingestion import runner

        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.delenv("DLT_DATA_DIR", raising=False)
        monkeypatch.setattr(cfg_mod, "config", tmp_config)
        raw_db = tmp_path / "raw.duckdb"
        pipeline = dlt.pipeline(
            pipeline_name="trace_follow",
            pipelines_dir=str(tmp_path / "project_pipelines"),
            destination=dlt.destinations.duckdb(str(raw_db)),
            dataset_name="raw_trace_follow",
        )
        pipeline.run([{"id": 1}], table_name="widgets")

        runner._capture_and_refresh_safe(raw_db, pipeline=pipeline)

        con = duckdb.connect(str(metadata_db_path(tmp_config.root)), read_only=True)
        try:
            rows = con.execute("SELECT pipeline_name FROM dlt_trace_runs").fetchall()
        finally:
            con.close()
        assert rows == [("trace_follow",)]


class TestCaptureThroughTheMetadataBackend:
    def test_capture_into_an_open_backend_leaves_it_open(self, tmp_path: Path) -> None:
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        pipelines_dir = tmp_path / "dlt_home"
        _write_trace(pipelines_dir, _sample_trace())
        with DuckDBFileBackend(metadata_db_path(tmp_path)) as backend:
            assert capture_dlt_trace(backend, "sample_pipeline", pipelines_dir) == "txn-001"
            assert capture_dlt_trace_from_dict(backend, _sample_trace()) is None
            assert backend.connection.execute("SELECT count(*) FROM dlt_trace_jobs").fetchone() == (2,)

    def test_load_and_trace_warnings_read_as_in_v0_2_6(self, tmp_path: Path) -> None:
        """The store now fails as the backend opens it; the warning still names DuckDB's error."""
        meta = _corrupt_metadata_db(tmp_path)
        raw_db = tmp_path / "raw.duckdb"
        _write_raw_db(raw_db)
        pipelines_dir = tmp_path / "dlt_home"
        _write_trace(pipelines_dir, _sample_trace())

        with pytest.warns(TycoonWarning) as record:
            capture_dlt_safe(meta, raw_db)
            capture_dlt_trace_safe(meta, "sample_pipeline", pipelines_dir)

        loads, trace = (str(w.message) for w in record)
        assert loads.startswith(f"Could not record dlt loads in run history at {meta} (IOException: ")
        assert trace.startswith(
            f"Could not record the dlt trace for pipeline 'sample_pipeline' in run history at {meta} (IOException: "
        )
        assert loads.endswith("); the ingest itself was not affected.")
        assert trace.endswith("); the ingest itself was not affected.")

    def test_a_value_duckdb_cannot_store_warns_with_duckdbs_error(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        pipelines_dir = tmp_path / "dlt_home"
        _write_trace(pipelines_dir, {**_sample_trace(), "engine_version": "abc"})

        with pytest.warns(TycoonWarning, match=r"\(ConversionException: .*\); the ingest itself was not affected"):
            capture_dlt_trace_safe(meta, "sample_pipeline", pipelines_dir)

        with duckdb.connect(str(meta), read_only=True) as con:
            assert con.execute("SELECT count(*) FROM dlt_trace_runs").fetchone() == (0,)

    def test_a_step_of_the_wrong_shape_records_nothing(self, tmp_path: Path) -> None:
        """A hand-built trace whose load step's info is not a mapping is read before anything is written."""
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        trace = _sample_trace()
        trace["steps"][2]["step_info"] = ["not", "a", "mapping"]

        with pytest.raises(AttributeError):
            capture_dlt_trace_from_dict(meta, trace)

        with duckdb.connect(str(meta), read_only=True) as con:
            assert con.execute("SELECT count(*) FROM dlt_trace_runs").fetchone() == (0,)
            assert con.execute("SELECT count(*) FROM dlt_trace_steps").fetchone() == (0,)

    def test_a_recorded_run_is_skipped_before_its_steps_are_read(self, tmp_path: Path) -> None:
        """As in v0.2.6: a transaction id already stored returns None, whatever shape the trace's steps have."""
        meta = metadata_db_path(tmp_path)
        assert capture_dlt_trace_from_dict(meta, _sample_trace()) == "txn-001"
        trace = _sample_trace()
        trace["steps"][2]["step_info"] = ["x"]

        assert capture_dlt_trace_from_dict(meta, trace) is None

        with duckdb.connect(str(meta), read_only=True) as con:
            assert con.execute("SELECT count(*) FROM dlt_trace_jobs").fetchone() == (2,)


def _write_sample_trace_as_v0_2_6(meta: Path, captured_at: datetime) -> None:
    """Store ``_sample_trace()`` with the statements and values v0.2.6's capture bound."""

    def at(second: int) -> datetime:
        return datetime(2026, 4, 19, 10, 0, second, tzinfo=UTC)

    with duckdb.connect(str(meta)) as con:
        con.execute(
            """
            INSERT INTO dlt_trace_runs
              (transaction_id, pipeline_name, started_at, finished_at,
               duration_s, engine_version, success, exception, captured_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ["txn-001", "sample_pipeline", at(0), at(8), 8.0, 1, True, None, captured_at],
        )
        for step, started, finished in [("extract", 0, 5), ("normalize", 5, 6), ("load", 6, 8)]:
            con.execute(
                """
                INSERT INTO dlt_trace_steps
                  (transaction_id, step, started_at, finished_at,
                   duration_s, step_exception)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                ["txn-001", step, at(started), at(finished), float(finished - started), None],
            )
        for job_id, table, size, elapsed, created in [
            ("widgets.abc.insert_values", "widgets", 2048, 0.5, 6),
            ("orders.def.insert_values", "orders", 4096, 0.6, 7),
        ]:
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
                    "txn-001",
                    "1234567890.000001",
                    job_id,
                    table,
                    "insert_values",
                    "completed_jobs",
                    size,
                    elapsed,
                    None,
                    at(created),
                ],
            )


@pytest.mark.parametrize("tz", ["America/New_York", "Asia/Tokyo"])
def test_a_recorded_trace_stores_what_v0_2_6_stored(tmp_path: Path, tz: str) -> None:
    """In a non-UTC zone, a trace capture writes the same dlt_trace_* values as v0.2.6's SQL."""
    script = (
        "import json, sys\n"
        "from datetime import UTC, datetime\n"
        "from pathlib import Path\n"
        "import duckdb\n"
        "from tests.fixtures.metadata_stores import v0_2_6_store\n"
        "from tests.test_observability_trace import _sample_trace, _write_sample_trace_as_v0_2_6\n"
        "from tycoon.observability import capture_dlt_trace_from_dict\n"
        "root = Path(sys.argv[1])\n"
        "old = v0_2_6_store(root / 'old.duckdb')\n"
        "_write_sample_trace_as_v0_2_6(old, datetime.now(tz=UTC))\n"
        "new = root / 'new.duckdb'\n"
        "before = datetime.now(tz=UTC)\n"
        "capture_dlt_trace_from_dict(new, _sample_trace())\n"
        "after = datetime.now(tz=UTC)\n"
        "def rows(db, sql):\n"
        "    with duckdb.connect(str(db), read_only=True) as con:\n"
        "        return [[str(v) for v in row] for row in con.execute(sql).fetchall()]\n"
        "tables = {\n"
        "    'runs': 'SELECT * EXCLUDE (captured_at) FROM dlt_trace_runs',\n"
        "    'steps': 'SELECT * FROM dlt_trace_steps ORDER BY step',\n"
        "    'jobs': 'SELECT * FROM dlt_trace_jobs ORDER BY job_id',\n"
        "}\n"
        "with duckdb.connect(str(new), read_only=True) as con:\n"
        "    (captured,) = con.execute('SELECT captured_at::TIMESTAMPTZ FROM dlt_trace_runs').fetchone()\n"
        "print(json.dumps({\n"
        "    **{name: [rows(old, sql), rows(new, sql)] for name, sql in tables.items()},\n"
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
    for name in ("runs", "steps", "jobs"):
        old_rows, new_rows = result[name]
        assert new_rows == old_rows, name
    assert result["runs"][1][0][2] != "2026-04-19 10:00:00"  # stored as the local wall clock, as v0.2.6 did
    assert result["captured_in_window"] is True
