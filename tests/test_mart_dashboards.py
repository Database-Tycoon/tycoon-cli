"""Tests for Rill dashboards on dbt models (gh-813)."""

from __future__ import annotations

import time
import warnings
from pathlib import Path

import duckdb
import pytest
import yaml

from tycoon.cli import app
from tycoon.commands.transform import _capture_dbt_and_refresh_safe
from tycoon.config import TycoonConfig, activated
from tycoon.deprecation import TycoonWarning


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with one raw table, a mart table built from it, and a mart left as a view over raw."""
    (tmp_path / "tycoon.yml").write_text(
        "name: demo\nsources:\n  shop:\n    type: filesystem\n    schema: raw_shop\n"
        "    config:\n      bucket_url: data/input\n"
    )
    (tmp_path / "data").mkdir()
    with duckdb.connect(str(tmp_path / "data" / "raw.duckdb")) as con:
        con.execute("CREATE SCHEMA raw_shop")
        con.execute("CREATE TABLE raw_shop.orders AS SELECT 'east' AS region, 10.5::DOUBLE AS amount")
    with duckdb.connect(str(tmp_path / "data" / "warehouse.duckdb")) as con:
        con.execute(f"ATTACH '{tmp_path / 'data' / 'raw.duckdb'}' AS raw (READ_ONLY)")
        con.execute("CREATE TABLE main.fct_orders AS SELECT * FROM raw.raw_shop.orders")
        con.execute("CREATE VIEW main.orders_view AS SELECT * FROM raw.raw_shop.orders")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _analyze(runner, project: Path, *args: str):
    with activated(TycoonConfig(project)):
        return runner.invoke(app, ["data", "analyze", *args])


def _after_dbt(project: Path, command: str = "run", exit_code: int = 0) -> None:
    with activated(TycoonConfig(project)):
        _capture_dbt_and_refresh_safe(command, started_at=time.time(), exit_code=exit_code)


def _source_path(project: Path, name: str) -> Path:
    source = yaml.safe_load((project / "rill" / "sources" / f"{name}.yaml").read_text())
    return project / "rill" / source["path"]


def _amounts(parquet: Path) -> list[float]:
    return [row[0] for row in duckdb.execute("SELECT amount FROM read_parquet(?)", [str(parquet)]).fetchall()]


def _insert(project: Path, amount: float) -> None:
    with duckdb.connect(str(project / "data" / "warehouse.duckdb")) as con:
        con.execute("INSERT INTO main.fct_orders VALUES ('west', ?)", [amount])


@pytest.mark.parametrize("name", ["fct_orders", "main.fct_orders", "orders_view"])
def test_analyze_writes_a_dashboard_for_a_model(cli_runner, project: Path, name: str) -> None:
    result = _analyze(cli_runner, project, name, "--rill")

    assert result.exit_code == 0, result.output
    table = name.rpartition(".")[2]
    metrics = yaml.safe_load((project / "rill" / "metrics" / f"{table}_mv.yaml").read_text())
    explore = yaml.safe_load((project / "rill" / "dashboards" / f"{table}.yaml").read_text())
    assert _amounts(_source_path(project, table)) == [10.5]
    assert metrics["model"] == table
    assert explore["metrics_view"] == f"{table}_mv"


@pytest.mark.parametrize("command", ["run", "build"])
def test_a_dbt_run_refreshes_the_export(cli_runner, project: Path, command: str) -> None:
    assert _analyze(cli_runner, project, "fct_orders", "--rill").exit_code == 0
    _insert(project, 99.0)

    _after_dbt(project, command)

    assert _amounts(_source_path(project, "fct_orders")) == [10.5, 99.0]


def test_a_fresh_clone_gets_its_exports_from_the_committed_yaml(cli_runner, project: Path) -> None:
    assert _analyze(cli_runner, project, "fct_orders", "--rill").exit_code == 0
    parquet = _source_path(project, "fct_orders")
    parquet.unlink()

    _after_dbt(project)

    assert _amounts(parquet) == [10.5]


@pytest.mark.parametrize(("command", "exit_code"), [("run", 1), ("test", 0)])
def test_the_export_is_left_alone_when_dbt_built_nothing(
    cli_runner, project: Path, command: str, exit_code: int
) -> None:
    assert _analyze(cli_runner, project, "fct_orders", "--rill").exit_code == 0
    _insert(project, 99.0)

    _after_dbt(project, command, exit_code)

    assert _amounts(_source_path(project, "fct_orders")) == [10.5]


def test_a_dropped_model_warns_and_the_others_still_refresh(cli_runner, project: Path) -> None:
    for name in ("fct_orders", "orders_view"):
        assert _analyze(cli_runner, project, name, "--rill").exit_code == 0
    with duckdb.connect(str(project / "data" / "warehouse.duckdb")) as con:
        con.execute("DROP TABLE main.fct_orders")
    view_export = _source_path(project, "orders_view")
    view_export.unlink()

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _after_dbt(project)

    messages = [str(w.message) for w in caught if issubclass(w.category, TycoonWarning)]
    assert any("main.fct_orders" in message and "orders_view" not in message for message in messages), messages
    assert view_export.exists()


def test_edited_files_survive_unless_forced(cli_runner, project: Path) -> None:
    assert _analyze(cli_runner, project, "fct_orders", "--rill").exit_code == 0
    dashboard = project / "rill" / "dashboards" / "fct_orders.yaml"
    dashboard.write_text("# mine\n")

    kept = _analyze(cli_runner, project, "fct_orders", "--rill")
    assert kept.exit_code == 0
    assert "--force" in kept.output
    assert dashboard.read_text() == "# mine\n"

    assert _analyze(cli_runner, project, "fct_orders", "--rill", "--force").exit_code == 0
    assert "type: explore" in dashboard.read_text()


def test_a_source_that_reads_something_else_is_not_reused(cli_runner, project: Path) -> None:
    source = project / "rill" / "sources" / "fct_orders.yaml"
    source.parent.mkdir(parents=True)
    source.write_text("type: source\nconnector: local_file\npath: tycoon_data/raw_shop/orders.parquet\n")

    result = _analyze(cli_runner, project, "fct_orders", "--rill")

    assert result.exit_code == 1
    assert "--force" in result.output
    assert not (project / "rill" / "dashboards" / "fct_orders.yaml").exists()


def test_a_name_in_two_schemas_has_to_be_qualified(cli_runner, project: Path) -> None:
    with duckdb.connect(str(project / "data" / "warehouse.duckdb")) as con:
        con.execute("CREATE SCHEMA other")
        con.execute("CREATE TABLE other.fct_orders AS SELECT 1.0::DOUBLE AS amount")

    ambiguous = _analyze(cli_runner, project, "fct_orders", "--rill")
    assert ambiguous.exit_code == 1
    assert "main.fct_orders" in ambiguous.output and "other.fct_orders" in ambiguous.output

    assert _analyze(cli_runner, project, "other.fct_orders", "--rill").exit_code == 0
    assert _amounts(_source_path(project, "fct_orders")) == [1.0]


def test_an_unknown_name_lists_the_sources(cli_runner, project: Path) -> None:
    result = _analyze(cli_runner, project, "nope", "--rill")

    assert result.exit_code == 1
    assert "shop" in result.output


def test_a_motherduck_warehouse_is_refused(cli_runner, project: Path) -> None:
    with (project / "tycoon.yml").open("a") as config:
        config.write("database:\n  warehouse: md:analytics\n")

    result = _analyze(cli_runner, project, "fct_orders", "--rill")

    assert result.exit_code == 1
    assert "MotherDuck" in result.output
