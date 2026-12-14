"""Tests for dlt trace capture (v0.1.3 — observability v2a).

These tests exercise ``capture_dlt_trace_from_dict`` with a hand-built
trace dict that mirrors what ``PipelineTrace.asdict()`` produces on a real
run. Working from a dict avoids a hard dependency on dlt's internal
pickle format in the test fixtures.
"""

from __future__ import annotations

import pickle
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
