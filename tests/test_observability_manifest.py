"""Tests for dbt manifest capture + schema diff (v0.1.3 — observability v2b).

These tests exercise the manifest fingerprint / diff pipeline using hand-built
manifest dicts, plus a round-trip through ``capture_dbt_manifest`` writing a
``target/manifest.json`` file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import warnings
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest

from tycoon.core.errors import MetadataUnavailable
from tycoon.deprecation import TycoonWarning
from tycoon.observability import (
    capture_dbt_manifest,
    capture_dbt_manifest_safe,
    capture_dbt_safe,
    ensure_schema,
    export_to_parquet,
    metadata_db_path,
)
from tests.fixtures.metadata_stores import v0_2_6_store
from tycoon.observability.dbt_capture import (
    _diff_fingerprints,
    _extract_manifest_fingerprint,
    is_metadata_store_failure,
)


def _manifest(
    invocation_id: str = "inv-001",
    nodes: dict | None = None,
) -> dict:
    """Return a minimal manifest.json in the shape dbt emits."""
    return {
        "metadata": {
            "invocation_id": invocation_id,
            "generated_at": "2026-04-19T12:00:00.000000Z",
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/manifest/v12.json",
        },
        "nodes": nodes
        if nodes is not None
        else {
            "model.demo.stg_widgets": {
                "unique_id": "model.demo.stg_widgets",
                "resource_type": "model",
                "checksum": {"name": "sha256", "checksum": "aaaa1111"},
                "columns": {
                    "widget_id": {"name": "widget_id", "data_type": "INTEGER"},
                    "quantity": {"name": "quantity", "data_type": "INTEGER"},
                },
            }
        },
    }


class TestExtractFingerprint:
    def test_keeps_only_model_seed_snapshot(self) -> None:
        manifest = {
            "nodes": {
                "model.a.b": {
                    "resource_type": "model",
                    "checksum": {"checksum": "x"},
                    "columns": {"c1": {"data_type": "VARCHAR"}},
                },
                "seed.a.s": {
                    "resource_type": "seed",
                    "checksum": {"checksum": "y"},
                    "columns": {},
                },
                "test.a.t": {"resource_type": "test"},
                "analysis.a.an": {"resource_type": "analysis"},
            }
        }
        fp = _extract_manifest_fingerprint(manifest)
        assert set(fp.keys()) == {"model.a.b", "seed.a.s"}
        assert fp["model.a.b"]["checksum"] == "x"
        assert fp["model.a.b"]["columns"] == {"c1": "VARCHAR"}

    def test_handles_missing_checksum_and_columns(self) -> None:
        manifest = {
            "nodes": {
                "model.a.b": {"resource_type": "model"},
            }
        }
        fp = _extract_manifest_fingerprint(manifest)
        assert fp["model.a.b"]["checksum"] == ""
        assert fp["model.a.b"]["columns"] == {}

    def test_non_string_checksum_and_type_are_stored_as_text(self) -> None:
        manifest = _manifest(
            nodes={
                "model.demo.a": {
                    "resource_type": "model",
                    "checksum": {"checksum": 1234},
                    "columns": {"id": {"data_type": 7}},
                }
            }
        )
        fp = _extract_manifest_fingerprint(manifest)
        assert fp["model.demo.a"]["checksum"] == "1234"
        assert fp["model.demo.a"]["columns"] == {"id": "7"}


class TestDiffFingerprints:
    def test_no_previous_yields_empty_diff(self) -> None:
        curr = _extract_manifest_fingerprint(_manifest())
        assert _diff_fingerprints(None, curr) == []

    def test_model_added(self) -> None:
        prev = {}
        curr = {"model.a.b": {"resource_type": "model", "checksum": "x", "columns": {}}}
        changes = _diff_fingerprints(prev, curr)
        assert len(changes) == 1
        assert changes[0]["change_type"] == "model_added"
        assert changes[0]["unique_id"] == "model.a.b"

    def test_model_removed(self) -> None:
        prev = {"model.a.b": {"resource_type": "model", "checksum": "x", "columns": {}}}
        curr = {}
        changes = _diff_fingerprints(prev, curr)
        assert len(changes) == 1
        assert changes[0]["change_type"] == "model_removed"
        assert changes[0]["unique_id"] == "model.a.b"

    def test_sql_changed(self) -> None:
        prev = {"model.a.b": {"resource_type": "model", "checksum": "aaa", "columns": {}}}
        curr = {"model.a.b": {"resource_type": "model", "checksum": "bbb", "columns": {}}}
        changes = _diff_fingerprints(prev, curr)
        assert [c["change_type"] for c in changes] == ["sql_changed"]
        assert changes[0]["old_value"] == "aaa"
        assert changes[0]["new_value"] == "bbb"

    def test_column_added_removed_and_type_changed(self) -> None:
        prev = {
            "model.a.b": {
                "resource_type": "model",
                "checksum": "x",
                "columns": {"keep": "INTEGER", "drop": "VARCHAR", "retype": "INTEGER"},
            }
        }
        curr = {
            "model.a.b": {
                "resource_type": "model",
                "checksum": "x",
                "columns": {"keep": "INTEGER", "new": "TIMESTAMP", "retype": "BIGINT"},
            }
        }
        changes = _diff_fingerprints(prev, curr)
        types = {c["change_type"]: c for c in changes}
        assert types.keys() == {"column_added", "column_removed", "column_type_changed"}
        assert types["column_added"]["column_name"] == "new"
        assert types["column_added"]["new_value"] == "TIMESTAMP"
        assert types["column_removed"]["column_name"] == "drop"
        assert types["column_type_changed"]["column_name"] == "retype"
        assert types["column_type_changed"]["old_value"] == "INTEGER"
        assert types["column_type_changed"]["new_value"] == "BIGINT"

    def test_first_snapshot_captures_but_records_no_changes(self, tmp_path: Path) -> None:
        """Round-trip: writing a manifest.json with no prior snapshot should
        insert the snapshot row and zero change rows."""
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        dbt_dir = tmp_path / "dbt_project"
        (dbt_dir / "target").mkdir(parents=True)
        (dbt_dir / "target" / "manifest.json").write_text(json.dumps(_manifest()))

        result = capture_dbt_manifest(meta, dbt_dir)
        assert result == ("inv-001", 0)

        con = duckdb.connect(str(meta), read_only=True)
        try:
            snap = con.execute("SELECT invocation_id FROM dbt_manifest_snapshots").fetchall()
            assert snap == [("inv-001",)]
            changes = con.execute("SELECT count(*) FROM dbt_schema_changes").fetchone()
            assert changes == (0,)
        finally:
            con.close()


class TestCaptureDbtManifestRoundTrip:
    def _write_manifest(self, dbt_dir: Path, manifest: dict) -> None:
        target = dbt_dir / "target"
        target.mkdir(parents=True, exist_ok=True)
        (target / "manifest.json").write_text(json.dumps(manifest))

    def test_two_snapshots_produce_diff_rows(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        dbt_dir = tmp_path / "dbt_project"

        # First snapshot — baseline. No prior, so no changes recorded.
        self._write_manifest(dbt_dir, _manifest(invocation_id="inv-001"))
        capture_dbt_manifest(meta, dbt_dir)

        # Second snapshot — add a column, drop a column, change SQL.
        second = _manifest(
            invocation_id="inv-002",
            nodes={
                "model.demo.stg_widgets": {
                    "unique_id": "model.demo.stg_widgets",
                    "resource_type": "model",
                    "checksum": {"name": "sha256", "checksum": "zzzz9999"},
                    "columns": {
                        "widget_id": {"data_type": "INTEGER"},
                        # 'quantity' removed
                        "name": {"data_type": "VARCHAR"},
                    },
                }
            },
        )
        self._write_manifest(dbt_dir, second)
        result = capture_dbt_manifest(meta, dbt_dir)
        assert result is not None
        assert result[0] == "inv-002"
        # Expect: sql_changed + column_removed(quantity) + column_added(name)
        assert result[1] == 3

        con = duckdb.connect(str(meta), read_only=True)
        try:
            types = [
                r[0]
                for r in con.execute(
                    "SELECT change_type FROM dbt_schema_changes WHERE invocation_id = 'inv-002' ORDER BY change_type"
                ).fetchall()
            ]
            assert types == ["column_added", "column_removed", "sql_changed"]
            prev = con.execute(
                "SELECT DISTINCT prev_invocation_id FROM dbt_schema_changes WHERE invocation_id = 'inv-002'"
            ).fetchall()
            assert prev == [("inv-001",)]
        finally:
            con.close()

    def test_duplicate_invocation_is_noop(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        dbt_dir = tmp_path / "dbt_project"
        self._write_manifest(dbt_dir, _manifest(invocation_id="inv-dup"))
        first = capture_dbt_manifest(meta, dbt_dir)
        second = capture_dbt_manifest(meta, dbt_dir)
        assert first == ("inv-dup", 0)
        assert second is None

    def test_missing_manifest_is_noop(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        dbt_dir = tmp_path / "dbt_project"
        dbt_dir.mkdir()
        assert capture_dbt_manifest(meta, dbt_dir) is None

    def test_safe_wrapper_skips_an_invalid_manifest_silently(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        dbt_dir = tmp_path / "dbt_project"
        target = dbt_dir / "target"
        target.mkdir(parents=True)
        (target / "manifest.json").write_text("{not valid json")

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert capture_dbt_manifest_safe(meta, dbt_dir) is None

    def test_a_stored_fingerprint_of_the_wrong_shape_is_diffed_against_nothing(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        dbt_dir = tmp_path / "dbt_project"
        self._write_manifest(dbt_dir, _manifest(invocation_id="inv-001"))
        capture_dbt_manifest(meta, dbt_dir)
        with duckdb.connect(str(meta)) as con:
            con.execute("""UPDATE dbt_manifest_snapshots SET fingerprint_json = '{"model.demo.stg_widgets": "x"}'""")

        self._write_manifest(dbt_dir, _manifest(invocation_id="inv-002"))
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert capture_dbt_manifest_safe(meta, dbt_dir) is None

        with duckdb.connect(str(meta), read_only=True) as con:
            snapshots = con.execute(
                "SELECT invocation_id FROM dbt_manifest_snapshots ORDER BY invocation_id"
            ).fetchall()
            changes = con.execute("SELECT count(*) FROM dbt_schema_changes").fetchone()
        assert snapshots == [("inv-001",), ("inv-002",)]
        assert changes == (0,)


def _corrupt_metadata_db(project_root: Path) -> Path:
    meta = metadata_db_path(project_root)
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_bytes(b"this is not a duckdb file\n" * 64)
    return meta


def _write_run_results(dbt_dir: Path) -> None:
    target = dbt_dir / "target"
    target.mkdir(parents=True, exist_ok=True)
    run_results = {"metadata": {"invocation_id": "inv-run-001"}, "args": {"which": "build"}, "results": []}
    (target / "run_results.json").write_text(json.dumps(run_results))


def _assert_store_unavailable(error: object) -> None:
    """The backend could not open the file: DuckDB's IOException, carried with its own words."""
    assert isinstance(error, MetadataUnavailable)
    assert isinstance(error.__cause__, duckdb.IOException)
    assert str(error) == str(error.__cause__)


class TestSafeWrappersWarnWithTheCause:
    def test_manifest_capture_on_a_corrupt_metadata_file_warns(self, tmp_path: Path) -> None:
        meta = _corrupt_metadata_db(tmp_path)
        dbt_dir = tmp_path / "dbt_project"
        (dbt_dir / "target").mkdir(parents=True)
        (dbt_dir / "target" / "manifest.json").write_text(json.dumps(_manifest()))

        with pytest.warns(TycoonWarning, match=r"Could not record dbt schema changes .*IOException") as record:
            error = capture_dbt_manifest_safe(meta, dbt_dir)

        _assert_store_unavailable(error)
        assert len(record) == 1
        assert str(meta) in str(record[0].message)
        assert record[0].filename == __file__
        assert str(record[0].message).endswith(f"(IOException: {error}); the dbt command itself was not affected.")

    def test_run_capture_on_a_corrupt_metadata_file_warns(self, tmp_path: Path) -> None:
        meta = _corrupt_metadata_db(tmp_path)
        dbt_dir = tmp_path / "dbt_project"
        _write_run_results(dbt_dir)

        with pytest.warns(TycoonWarning, match=r"Could not record the dbt run .*IOException") as record:
            error = capture_dbt_safe(meta, dbt_dir, command="build", exit_code=0)

        _assert_store_unavailable(error)
        assert len(record) == 1
        assert str(meta) in str(record[0].message)
        assert str(record[0].message).endswith(f"(IOException: {error}); the dbt command itself was not affected.")

    def test_a_store_failure_the_caller_reported_is_returned_without_a_warning(self, tmp_path: Path) -> None:
        meta = _corrupt_metadata_db(tmp_path)
        dbt_dir = tmp_path / "dbt_project"
        _write_run_results(dbt_dir)
        (dbt_dir / "target" / "manifest.json").write_text(json.dumps(_manifest()))

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            run_error = capture_dbt_safe(meta, dbt_dir, command="build", exit_code=0, store_failure_reported=True)
            manifest_error = capture_dbt_manifest_safe(meta, dbt_dir, store_failure_reported=True)

        _assert_store_unavailable(run_error)
        _assert_store_unavailable(manifest_error)
        assert is_metadata_store_failure(run_error)
        assert is_metadata_store_failure(manifest_error)

    def test_a_reported_store_failure_does_not_hide_another_duckdb_error(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        dbt_dir = tmp_path / "dbt_project"
        (dbt_dir / "target").mkdir(parents=True)
        run_results = {"metadata": {"invocation_id": "inv-bad-elapsed"}, "elapsed_time": "abc", "results": []}
        (dbt_dir / "target" / "run_results.json").write_text(json.dumps(run_results))

        with pytest.warns(TycoonWarning, match=r"Could not record the dbt run .*ConversionException"):
            error = capture_dbt_safe(meta, dbt_dir, command="build", exit_code=0, store_failure_reported=True)

        assert isinstance(error, duckdb.ConversionException)

    def test_a_reported_store_failure_does_not_hide_a_failed_snapshot_lookup(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        meta.parent.mkdir(parents=True)
        with duckdb.connect(str(meta)) as con:
            con.execute(
                "CREATE TABLE dbt_manifest_snapshots ("
                "invocation_id VARCHAR PRIMARY KEY, dbt_schema_version VARCHAR, "
                "fingerprint_json VARCHAR, captured_at TIMESTAMP)"
            )
        dbt_dir = tmp_path / "dbt_project"
        (dbt_dir / "target").mkdir(parents=True)
        (dbt_dir / "target" / "manifest.json").write_text(json.dumps(_manifest()))

        with pytest.warns(TycoonWarning, match=r"Could not record dbt schema changes .*BinderException"):
            error = capture_dbt_manifest_safe(meta, dbt_dir, store_failure_reported=True)

        assert isinstance(error, MetadataUnavailable)
        assert isinstance(error.__cause__, duckdb.BinderException)
        assert not is_metadata_store_failure(error)

    def test_a_manifest_whose_nodes_are_a_list_is_skipped_silently(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)
        dbt_dir = tmp_path / "dbt_project"
        (dbt_dir / "target").mkdir(parents=True)
        manifest = {"metadata": {"invocation_id": "inv-list-nodes"}, "nodes": ["model.demo.a"]}
        (dbt_dir / "target" / "manifest.json").write_text(json.dumps(manifest))

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            assert capture_dbt_manifest_safe(meta, dbt_dir) is None

        con = duckdb.connect(str(meta), read_only=True)
        try:
            assert con.execute("SELECT count(*) FROM dbt_manifest_snapshots").fetchone() == (0,)
        finally:
            con.close()

    def test_missing_artifacts_stay_silent(self, tmp_path: Path) -> None:
        meta = _corrupt_metadata_db(tmp_path)
        dbt_dir = tmp_path / "dbt_project"
        dbt_dir.mkdir()

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            capture_dbt_safe(meta, dbt_dir, command="build", exit_code=0)
            capture_dbt_manifest_safe(meta, dbt_dir)

    def test_healthy_capture_stays_silent(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        dbt_dir = tmp_path / "dbt_project"
        _write_run_results(dbt_dir)
        (dbt_dir / "target" / "manifest.json").write_text(json.dumps(_manifest()))

        with warnings.catch_warnings():
            warnings.simplefilter("error")
            capture_dbt_safe(meta, dbt_dir, command="build", exit_code=0)
            capture_dbt_manifest_safe(meta, dbt_dir)

        con = duckdb.connect(str(meta), read_only=True)
        try:
            assert con.execute("SELECT invocation_id FROM dbt_runs").fetchall() == [("inv-run-001",)]
            assert con.execute("SELECT invocation_id FROM dbt_manifest_snapshots").fetchall() == [("inv-001",)]
        finally:
            con.close()


class TestManifestParquetExport:
    def test_manifest_tables_included(self, tmp_path: Path) -> None:
        meta = metadata_db_path(tmp_path)
        ensure_schema(meta)

        parquet_dir = tmp_path / "parquet"
        exported = export_to_parquet(meta, parquet_dir)

        assert "dbt_manifest_snapshots" in exported
        assert "dbt_schema_changes" in exported
        assert exported["dbt_manifest_snapshots"].exists()


# The statement v0.2.6's capture_dbt_manifest ran to store a snapshot.
_V0_2_6_SNAPSHOT_INSERT = """
            INSERT INTO dbt_manifest_snapshots
              (invocation_id, generated_at, dbt_schema_version,
               fingerprint_json, captured_at)
            VALUES (?, ?, ?, ?, ?)
            """


def _write_v0_2_6_snapshot(meta: Path, manifest: dict, captured_at: datetime) -> None:
    """Store ``manifest``'s snapshot as v0.2.6 did: aware times bound into naive columns."""
    metadata = manifest["metadata"]
    generated_at = datetime.fromisoformat(metadata["generated_at"].replace("Z", "+00:00"))
    fingerprint = json.dumps(_extract_manifest_fingerprint(manifest), sort_keys=True)
    with duckdb.connect(str(meta)) as con:
        con.execute(
            _V0_2_6_SNAPSHOT_INSERT,
            [metadata["invocation_id"], generated_at, metadata["dbt_schema_version"], fingerprint, captured_at],
        )


class TestCaptureIntoAV0_2_6Store:
    def test_the_diff_runs_against_the_snapshot_v0_2_6_stored(self, tmp_path: Path) -> None:
        meta = v0_2_6_store(metadata_db_path(tmp_path))
        _write_v0_2_6_snapshot(meta, _manifest(invocation_id="inv-old"), datetime(2026, 4, 19, 12, 1, tzinfo=UTC))
        dbt_dir = tmp_path / "dbt_project"
        (dbt_dir / "target").mkdir(parents=True)
        retyped = _manifest(invocation_id="inv-new")
        retyped["metadata"]["generated_at"] = "2026-04-20T12:00:00.000000Z"
        columns = retyped["nodes"]["model.demo.stg_widgets"]["columns"]
        columns["quantity"]["data_type"] = "BIGINT"
        (dbt_dir / "target" / "manifest.json").write_text(json.dumps(retyped))

        assert capture_dbt_manifest(meta, dbt_dir) == ("inv-new", 1)

        with duckdb.connect(str(meta), read_only=True) as con:
            changes = con.execute(
                "SELECT invocation_id, prev_invocation_id, change_type, unique_id, column_name, old_value, new_value "
                "FROM dbt_schema_changes"
            ).fetchall()
        assert changes == [
            ("inv-new", "inv-old", "column_type_changed", "model.demo.stg_widgets", "quantity", "INTEGER", "BIGINT")
        ]

    def test_capture_into_an_open_backend_leaves_it_open(self, tmp_path: Path) -> None:
        from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

        dbt_dir = tmp_path / "dbt_project"
        (dbt_dir / "target").mkdir(parents=True)
        (dbt_dir / "target" / "manifest.json").write_text(json.dumps(_manifest()))

        with DuckDBFileBackend(metadata_db_path(tmp_path)) as backend:
            assert capture_dbt_manifest(backend, dbt_dir) == ("inv-001", 0)
            assert capture_dbt_manifest(backend, dbt_dir) is None
            snapshot = backend.latest_manifest_snapshot(excluding="inv-other")

        assert snapshot is not None
        assert snapshot.fingerprint == _extract_manifest_fingerprint(_manifest())


@pytest.mark.parametrize("tz", ["America/New_York", "Asia/Tokyo"])
def test_a_captured_snapshot_stores_what_v0_2_6_stored(tmp_path: Path, tz: str) -> None:
    """In a non-UTC zone, a snapshot's times are stored as v0.2.6's SQL stored them."""
    script = (
        "import json, sys\n"
        "from datetime import UTC, datetime\n"
        "from pathlib import Path\n"
        "import duckdb\n"
        "from tests.fixtures.metadata_stores import v0_2_6_store\n"
        "from tests.test_observability_manifest import _manifest, _write_v0_2_6_snapshot\n"
        "from tycoon.observability import capture_dbt_manifest\n"
        "root = Path(sys.argv[1])\n"
        "old = v0_2_6_store(root / 'old.duckdb')\n"
        "dbt_dir = root / 'dbt_project'\n"
        "(dbt_dir / 'target').mkdir(parents=True)\n"
        "(dbt_dir / 'target' / 'manifest.json').write_text(json.dumps(_manifest()))\n"
        "before = datetime.now(tz=UTC)\n"
        "capture_dbt_manifest(root / 'new.duckdb', dbt_dir)\n"
        "after = datetime.now(tz=UTC)\n"
        "_write_v0_2_6_snapshot(old, _manifest(), before)\n"
        "def rows(db):\n"
        "    with duckdb.connect(str(db), read_only=True) as con:\n"
        "        return con.execute(\n"
        "            'SELECT generated_at, dbt_schema_version, fingerprint_json, captured_at::TIMESTAMPTZ '\n"
        "            'FROM dbt_manifest_snapshots').fetchone()\n"
        "old_row, new_row = rows(old), rows(root / 'new.duckdb')\n"
        "print(json.dumps({\n"
        "    'stored': [[str(v) for v in old_row[:3]], [str(v) for v in new_row[:3]]],\n"
        "    'captured_in_window': before <= new_row[3] <= after,\n"
        "    'old_captured_is_before': old_row[3] == before,\n"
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
    old_stored, new_stored = result["stored"]
    assert new_stored == old_stored
    assert new_stored[0] != "2026-04-19 12:00:00"  # stored as the local wall clock, as v0.2.6 did
    assert result["captured_in_window"] is True
    assert result["old_captured_is_before"] is True
