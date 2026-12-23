"""A captured `dbt docs generate` run is not a build or a test run (#513).

dbt writes run_results.json for `docs generate` too, with every node it
compiles marked `success`, failing tests included. Each test captures runs
through the real `capture_dbt` into a tmp project's metadata store and reads
them back with the real command.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.fixtures.tycoon_factory import RunSpec, make_tycoon_project
from tycoon.cli import app
from tycoon.core.events import DBT_EXECUTING_COMMANDS
from tycoon.observability import capture_dbt, metadata_db_path
from tycoon_city.catalog.run_history import EXECUTING_COMMANDS, read_run_history

MODEL = "model.p.stg_orders"
TEST = "test.p.not_null_stg_orders_id.abc123"


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """A project whose compiled dbt manifest holds one staging model and one test on it."""
    (tmp_path / "tycoon.yml").write_text(
        "name: test\nversion: 0.1.0\ndatabase:\n  raw: data/raw.duckdb\n"
        "  warehouse: data/warehouse.duckdb\nsources: {}\n"
    )
    target = tmp_path / "dbt_project" / "target"
    target.mkdir(parents=True)
    nodes = {
        MODEL: {
            "resource_type": "model",
            "name": "stg_orders",
            "schema": "main",
            "original_file_path": "models/staging/stg_orders.sql",
            "config": {"meta": {}},
        },
        TEST: {"resource_type": "test", "name": "not_null_stg_orders_id"},
    }
    (target / "manifest.json").write_text(json.dumps({"nodes": nodes}))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _write_run_results(project: Path, which: str, statuses: dict[str, str], *, days_ago: int) -> None:
    stamp = (datetime.now(tz=UTC) - timedelta(days=days_ago, minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    payload = {
        "metadata": {"invocation_id": f"inv-{which}-{days_ago}", "dbt_version": "1.12.0", "generated_at": stamp},
        "args": {"which": which, "target": "dev"},
        "results": [
            {
                "unique_id": unique_id,
                "status": status,
                "execution_time": 0.1,
                "timing": [{"name": "execute", "started_at": stamp, "completed_at": stamp}],
            }
            for unique_id, status in statuses.items()
        ],
        "elapsed_time": 1.0,
    }
    (project / "dbt_project" / "target" / "run_results.json").write_text(json.dumps(payload))


def _capture(project: Path, command: str, statuses: dict[str, str], *, days_ago: int) -> None:
    _write_run_results(project, command, statuses, days_ago=days_ago)
    assert capture_dbt(metadata_db_path(project), project / "dbt_project", command) is not None


def _capture_docs_run(project: Path) -> None:
    _capture(project, "docs", {MODEL: "success", TEST: "success"}, days_ago=0)


def _output(cli_runner, *args: str) -> str:
    result = cli_runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def test_status_dates_the_last_build_by_the_build(cli_runner, project):
    _capture(project, "build", {MODEL: "success"}, days_ago=3)
    _capture_docs_run(project)

    assert "1 model(s) — last build 3d ago" in _output(cli_runner, "data", "status")


def test_status_says_never_when_only_docs_ran(cli_runner, project):
    _capture_docs_run(project)

    assert "1 model(s) — last build never" in _output(cli_runner, "data", "status")


def test_layers_keeps_a_failed_build_as_the_latest_run(cli_runner, project):
    _capture(project, "build", {MODEL: "error"}, days_ago=3)
    _capture_docs_run(project)

    output = _output(cli_runner, "data", "layers")

    assert "newest successful build never, 1 failed in their latest run" in output


@pytest.mark.parametrize("command", ["fire", "firehouse"])
def test_a_failing_test_stays_on_fire(cli_runner, project, command):
    _capture(project, "build", {MODEL: "success", TEST: "fail"}, days_ago=3)
    before = _output(cli_runner, command)

    _capture_docs_run(project)

    assert _output(cli_runner, command) == before
    if command == "fire":
        assert "1 failing test(s)." in before


def test_fire_keeps_reporting_a_model_that_failed_to_build(cli_runner, project):
    _capture(project, "build", {MODEL: "error", TEST: "skipped"}, days_ago=3)
    before = _output(cli_runner, "fire")

    _capture_docs_run(project)

    assert "1 model" in before
    assert _output(cli_runner, "fire") == before


def test_fire_reads_dbts_own_results_when_only_docs_was_captured(cli_runner, project):
    _capture_docs_run(project)
    # A `dbt build` run outside tycoon is never captured.
    _write_run_results(project, "build", {MODEL: "success", TEST: "fail"}, days_ago=0)

    assert "1 failing test(s)." in _output(cli_runner, "fire")


def test_firehouse_has_no_data_when_only_docs_ran(cli_runner, project):
    _write_run_results(project, "generate", {MODEL: "success", TEST: "success"}, days_ago=0)

    assert "No data available." in _output(cli_runner, "firehouse")


@pytest.mark.parametrize("command", ["build", "retry", "run"])
def test_commands_that_build_models_count(cli_runner, project, command):
    _capture(project, command, {MODEL: "success"}, days_ago=3)

    assert "1 model(s) — last build 3d ago" in _output(cli_runner, "data", "status")


def test_the_city_counts_the_same_commands():
    assert EXECUTING_COMMANDS == DBT_EXECUTING_COMMANDS


def _city_metadata(tmp_path: Path, runs: tuple[RunSpec, ...]) -> Path:
    return make_tycoon_project(tmp_path / "fx", runs=runs) / ".tycoon" / "metadata.duckdb"


@pytest.mark.parametrize("command", ["docs", "generate", "compile"])
def test_the_city_skips_a_run_that_only_compiled(tmp_path, command):
    """`dbt docs generate` marks every node it compiles `success` (gh-513), so
    counting it would refresh the building and put out the fire on its test."""
    built = datetime(2026, 7, 1)
    path = _city_metadata(
        tmp_path,
        runs=(
            RunSpec(
                "build-1",
                "build",
                built,
                target="dev",
                nodes=(("model.fx_dbt.m", "success", 2.0), ("test.fx_dbt.t", "fail", 0.1)),
            ),
            RunSpec(
                "docs-1",
                command,
                datetime(2026, 8, 1),
                target="docs-only",
                nodes=(("model.fx_dbt.m", "success", 0.1), ("test.fx_dbt.t", "success", 0.1)),
            ),
        ),
    )

    history = read_run_history(path)

    assert [run.invocation_id for run in history.runs] == ["build-1"]
    assert history.node_results["model.fx_dbt.m"].started_at == built
    assert history.node_results["test.fx_dbt.t"].status == "fail"
    assert history.build_history["model.fx_dbt.m"] == ((built, 2.0),)
    assert set(history.run_nodes) == {"build-1"}
    assert history.notes == ("run history from target 'dev'",)


@pytest.mark.parametrize("command", ["build", "retry", "run", "seed", "snapshot", "test"])
def test_the_city_keeps_every_command_that_runs_nodes(tmp_path, command):
    path = _city_metadata(tmp_path, runs=(RunSpec("inv-1", command, datetime(2026, 8, 1)),))

    assert [run.command for run in read_run_history(path).runs] == [command]
