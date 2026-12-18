"""`data transform run` and `data run-all` record the run from dbt's run_results.json, whatever its entries hold.

Each test builds a real tmp project with the shared factory and runs the real
command in-process. dbt is a stub script that writes a given run_results.json,
or none, and exits 0 (or non-zero for a failing build), so a test controls the file's shape. The run is read back from the
real `.tycoon/metadata.duckdb`. Nothing in tycoon is patched.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import duckdb
import pytest
import yaml

from tests.fixtures.metadata_stores import v0_2_6_store, write_v0_2_6_events, write_v0_2_6_run_rows
from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.cli import app
from tycoon.core.events import DbtRunCompleted
from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """A factory project with a dbt project, a local DuckDB profile and a stub dbt."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("MOTHERDUCK_TOKEN", "motherduck_token", "DBT_PROFILES_DIR"):
        monkeypatch.delenv(name, raising=False)

    root = make_tycoon_project(tmp_path / "project")
    dbt_dir = root / "dbt"
    (dbt_dir / "dbt_project.yml").write_text(yaml.dump({"name": "fx", "profile": "fx", "version": "1"}))
    profiles = {
        "fx": {
            "target": "dev",
            "outputs": {
                "dev": {"type": "duckdb", "path": "../data/fx.duckdb"},
                "prod": {"type": "duckdb", "path": "../data/fx_prod.duckdb"},
            },
        }
    }
    (dbt_dir / "profiles.yml").write_text(yaml.dump(profiles))

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dbt = bin_dir / "dbt"
    dbt.write_text(
        "#!/bin/sh\nmkdir -p target\n"
        f'if [ -f "{tmp_path / "run_results.json"}" ]; then cp "{tmp_path / "run_results.json"}" target/; fi\n'
        "exit 0\n"
    )
    dbt.chmod(0o755)
    # transform prefers the dbt next to the running Python.
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.chdir(root)
    return root


def _dbt_writes(project: Path, run_results: object) -> None:
    (project.parent / "run_results.json").write_text(json.dumps(run_results))


def _dbt_runs(project: Path) -> list[DbtRunCompleted]:
    # Opened for writing so an unrecorded run reads as no events rather than a missing table.
    with DuckDBFileBackend(project / ".tycoon" / "metadata.duckdb") as backend:
        return [e for e in backend.query_events() if isinstance(e, DbtRunCompleted)]


def _flat(output: str) -> str:
    return " ".join(output.split())


def test_run_results_with_odd_entries_still_records_the_run(cli_runner, project):
    _dbt_writes(project, {"elapsed_time": 1.0, "args": {}, "results": ["oops"]})

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "not recorded" not in result.output
    [run] = _dbt_runs(project)
    assert run.models_run == 0
    assert run.exit_code == 0


def test_an_entry_with_a_non_string_status_is_skipped_and_the_run_recorded(cli_runner, project):
    _dbt_writes(
        project,
        {
            "elapsed_time": 2.5,
            "args": {"target": "dev"},
            "results": [
                {"unique_id": "model.fx.odd", "status": 1},
                {"unique_id": "model.fx.orders", "status": "error", "message": "boom"},
            ],
        },
    )

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "not recorded" not in result.output
    [run] = _dbt_runs(project)
    assert run.models_run == 1
    assert run.models_errored == 1
    assert run.error == "model.fx.orders: boom"
    assert run.duration_seconds == 2.5


def test_a_node_without_a_unique_id_still_records_the_run_quietly(cli_runner, project):
    _dbt_writes(
        project,
        {
            "metadata": {"invocation_id": "inv-null-id"},
            "elapsed_time": 1.0,
            "args": {},
            "results": [{"unique_id": None, "status": "success"}],
        },
    )

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "not recorded" not in result.output
    assert "Could not record" not in result.output
    [run] = _dbt_runs(project)
    assert run.models_run == 1


def test_odd_entries_in_a_run_dbt_identified_still_record_the_run(cli_runner, project):
    _dbt_writes(
        project,
        {
            "metadata": {"invocation_id": "inv-odd"},
            "elapsed_time": 1.0,
            "args": {},
            "results": ["oops", {"unique_id": "model.fx.odd", "status": 1}],
        },
    )

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "not recorded" not in result.output
    assert "Could not record" not in result.output
    [run] = _dbt_runs(project)
    assert run.models_run == 0


@pytest.mark.parametrize(
    ("run_results", "cause"),
    [
        (["not", "an", "object"], "run_results.json is not a JSON object"),
        ({"results": 5}, "run_results.json: `results` is not a list"),
        ({"args": ["dev"], "results": []}, "run_results.json: `args` is not an object"),
        ({"elapsed_time": [1], "results": []}, "run_results.json: `elapsed_time` is not a number"),
    ],
)
def test_run_results_not_shaped_like_dbts_says_why_the_run_was_not_recorded(cli_runner, project, run_results, cause):
    _dbt_writes(project, run_results)

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "Warning: this run was not recorded in" in _flat(result.output)
    assert cause in _flat(result.output)
    assert _dbt_runs(project) == []


def test_a_dashboard_refresh_that_fails_for_another_cause_still_warns(cli_runner, project):
    _dbt_writes(
        project, {"elapsed_time": 1.0, "args": {}, "results": [{"unique_id": "model.fx.a", "status": "success"}]}
    )
    (project / "rill").mkdir()
    (project / "data" / "parquet").mkdir(parents=True)
    (project / "data" / "parquet" / "_tycoon").write_text("a file where the Parquet export directory should be\n")

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "Could not refresh the Rill usage dashboards (FileExistsError:" in _flat(result.output)
    assert "not recorded" not in result.output
    [run] = _dbt_runs(project)
    assert run.models_run == 1


def test_a_store_written_by_v0_2_6_records_the_run_and_keeps_its_history(cli_runner, project):
    # Replace the factory's store, which has today's schema, with one v0.2.6 wrote.
    meta = project / ".tycoon" / "metadata.duckdb"
    meta.unlink()
    v0_2_6_store(meta)
    old_event_ids = write_v0_2_6_events(meta)
    write_v0_2_6_run_rows(meta)
    _dbt_writes(
        project,
        {
            "metadata": {"invocation_id": "inv-after-upgrade"},
            "elapsed_time": 1.0,
            "args": {"target": "dev"},
            "results": [{"unique_id": "model.fx.a", "status": "success"}],
        },
    )
    manifest = {"metadata": {"invocation_id": "inv-after-upgrade"}, "nodes": {}}
    (project / "dbt" / "target").mkdir(parents=True, exist_ok=True)
    (project / "dbt" / "target" / "manifest.json").write_text(json.dumps(manifest))

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "not recorded" not in result.output
    assert "Could not record" not in result.output
    [run] = _dbt_runs(project)
    assert run.models_run == 1
    assert run.exit_code == 0
    with duckdb.connect(str(meta), read_only=True) as con:
        event_ids = {row[0] for row in con.execute("SELECT event_id FROM events").fetchall()}
        invocations = {row[0] for row in con.execute("SELECT invocation_id FROM dbt_runs").fetchall()}
        snapshots = con.execute("SELECT invocation_id FROM dbt_manifest_snapshots").fetchall()
    assert set(old_event_ids) <= event_ids
    assert invocations == {"v0-2-6-invocation", "inv-after-upgrade"}
    assert snapshots == [("inv-after-upgrade",)]


def test_a_capture_that_fails_on_the_open_store_leaves_the_other_writes_recorded(cli_runner, project):
    # The store opens, but its dbt_runs table lacks every column but one, so only the run capture fails.
    meta = project / ".tycoon" / "metadata.duckdb"
    with duckdb.connect(str(meta)) as con:
        con.execute("DROP TABLE IF EXISTS dbt_nodes")
        con.execute("DROP TABLE IF EXISTS dbt_runs")
        con.execute("CREATE TABLE dbt_runs (invocation_id VARCHAR)")
    _dbt_writes(
        project,
        {
            "metadata": {"invocation_id": "inv-shared"},
            "elapsed_time": 1.0,
            "args": {},
            "results": [{"unique_id": "model.fx.a", "status": "success"}],
        },
    )
    manifest = {"metadata": {"invocation_id": "inv-shared"}, "nodes": {}}
    (project / "dbt" / "target").mkdir(parents=True, exist_ok=True)
    (project / "dbt" / "target" / "manifest.json").write_text(json.dumps(manifest))

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    output = _unwrapped(result.output)
    assert _unwrapped(f"Could not record the dbt run in run history at {meta} (BinderException:") in output
    assert output.count("Couldnotrecord") == 1
    assert "notrecorded" not in output
    [run] = _dbt_runs(project)
    assert run.models_run == 1
    with duckdb.connect(str(meta), read_only=True) as con:
        assert con.execute("SELECT invocation_id FROM dbt_manifest_snapshots").fetchall() == [("inv-shared",)]


def _store_is_read_only(project: Path) -> Path:
    """Give the project a metadata store with tables, a manifest to capture and a Rill directory, then lock the store."""
    meta = project / ".tycoon" / "metadata.duckdb"
    with DuckDBFileBackend(meta):
        pass
    manifest = {"metadata": {"invocation_id": "inv-ro"}, "nodes": {}}
    (project / "dbt" / "target").mkdir(parents=True, exist_ok=True)
    (project / "dbt" / "target" / "manifest.json").write_text(json.dumps(manifest))
    (project / "rill").mkdir()
    meta.chmod(0o444)
    return meta


def _unwrapped(output: str) -> str:
    """The output with all whitespace removed, so a path the terminal wrapped can be matched."""
    return "".join(output.split())


read_only_needs_non_root = pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a read-only file"
)


@read_only_needs_non_root
def test_a_read_only_store_is_reported_on_one_line(cli_runner, project):
    _dbt_writes(
        project,
        {
            "metadata": {"invocation_id": "inv-ro"},
            "elapsed_time": 1.0,
            "args": {},
            "results": [{"unique_id": "model.fx.a", "status": "success"}],
        },
    )
    meta = _store_is_read_only(project)

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    meta.chmod(0o644)
    assert result.exit_code == 0, result.output
    output = _unwrapped(result.output)
    assert _unwrapped(f"Warning: this run was not recorded in {meta}: IO Error:") in output
    assert output.count("notrecorded") == 1
    assert "Couldnotrecord" not in output
    assert "CouldnotrefreshtheRillusagedashboards" not in output
    assert _dbt_runs(project) == []


@read_only_needs_non_root
def test_a_read_only_store_is_reported_by_the_manifest_capture_when_there_is_no_run_to_record(cli_runner, project):
    meta = _store_is_read_only(project)

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    meta.chmod(0o644)
    assert result.exit_code == 0, result.output
    output = _unwrapped(result.output)
    assert _unwrapped(f"Could not record dbt schema changes in run history at {meta} (IOException:") in output
    assert output.count("Couldnotrecord") == 1
    assert "notrecorded" not in output
    assert "CouldnotrefreshtheRillusagedashboards" not in output


def test_a_store_directory_that_cannot_be_created_is_reported_on_one_line(cli_runner, project):
    _dbt_writes(
        project, {"elapsed_time": 1.0, "args": {}, "results": [{"unique_id": "model.fx.a", "status": "success"}]}
    )
    tycoon_dir = project / ".tycoon"
    shutil.rmtree(tycoon_dir)
    tycoon_dir.write_text("a file where the metadata directory should be\n")

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    output = _unwrapped(result.output)
    assert _unwrapped(f"Warning: this run was not recorded in {tycoon_dir / 'metadata.duckdb'}: [Errno 17]") in output
    assert output.count("notrecorded") == 1
    assert "Couldnotrecord" not in output


def test_run_all_records_a_dbt_build_that_fails_before_writing_run_results(cli_runner, project):
    dbt = project.parent / "bin" / "dbt"
    dbt.write_text("#!/bin/sh\nmkdir -p target\nexit 2\n")

    result = cli_runner.invoke(app, ["data", "run-all", "--skip-ingest", "--target", "prod"])

    assert result.exit_code == 2, result.output
    [run] = _dbt_runs(project)
    assert run.command == "build"
    assert run.exit_code == 2
    assert run.target == "prod"
    assert run.models_run == 0
    assert run.failed
