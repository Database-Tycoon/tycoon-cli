"""`data transform run` records the run from dbt's run_results.json, whatever its entries hold.

Each test builds a real tmp project with the shared factory and runs the real
command in-process. dbt is a stub script that writes a given run_results.json
and exits 0, so a test controls the file's shape. The run is read back from the
real `.tycoon/metadata.duckdb`. Nothing in tycoon is patched.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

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
    profiles = {"fx": {"target": "dev", "outputs": {"dev": {"type": "duckdb", "path": "../data/fx.duckdb"}}}}
    (dbt_dir / "profiles.yml").write_text(yaml.dump(profiles))

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dbt = bin_dir / "dbt"
    dbt.write_text(
        f'#!/bin/sh\nmkdir -p target\ncp "{tmp_path / "run_results.json"}" target/run_results.json\nexit 0\n'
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
