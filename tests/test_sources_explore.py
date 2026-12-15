"""`tycoon data sources explore <name>` names the cause when a read fails (gh-694)."""

from __future__ import annotations

import warnings
from pathlib import Path

import duckdb
import pytest

from tycoon.cli import app
from tycoon.commands import source_explorer
from tycoon.deprecation import TycoonWarning
from tycoon.observability import metadata_db_path

_PROJECT_YML = """name: test
version: 0.1.0
database:
  raw: data/raw.duckdb
  warehouse: data/warehouse.duckdb
sources:
  shop:
    type: rest_api
    schema_name: shop_data
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "tycoon.yml").write_text(_PROJECT_YML)
    (tmp_path / "data").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _corrupt(path: Path) -> None:
    path.write_bytes(b"this is not a duckdb file " * 200)


def test_explore_names_the_cause_when_the_raw_database_is_corrupt(project, cli_runner):
    _corrupt(project / "data" / "raw.duckdb")

    result = cli_runner.invoke(app, ["data", "sources", "explore", "shop"])

    assert result.exit_code == 0, result.output
    assert "Could not read the schema of 'shop_data'" in result.output
    assert "IOException" in result.output


def test_explore_stays_quiet_on_a_healthy_raw_database(project, cli_runner):
    with duckdb.connect(str(project / "data" / "raw.duckdb")) as con:
        con.execute("CREATE SCHEMA shop_data")
        con.execute("CREATE TABLE shop_data.orders (id INTEGER)")
        con.execute("INSERT INTO shop_data.orders VALUES (1)")

    result = cli_runner.invoke(app, ["data", "sources", "explore", "shop"])

    assert result.exit_code == 0, result.output
    assert "Could not read" not in result.output


def test_sample_read_warns_with_the_cause_when_the_table_cannot_be_queried(tmp_path):
    raw_db = tmp_path / "raw.duckdb"
    with duckdb.connect(str(raw_db)) as con:
        con.execute("CREATE SCHEMA shop_data")
        con.execute("CREATE TABLE shop_data.base (id INTEGER)")
        con.execute("CREATE VIEW shop_data.broken AS SELECT * FROM shop_data.base")
        con.execute("DROP TABLE shop_data.base")

    with pytest.warns(TycoonWarning, match=r"Could not read sample rows from 'shop_data.broken' \(CatalogException"):
        rows = source_explorer._sample_rows(raw_db, "shop_data", "broken")

    assert rows is None


def test_health_stays_silent_when_run_history_tables_are_missing(tmp_path):
    meta_db = metadata_db_path(tmp_path)
    meta_db.parent.mkdir(parents=True)
    duckdb.connect(str(meta_db)).close()

    with warnings.catch_warnings():
        warnings.simplefilter("error", TycoonWarning)
        health = source_explorer._source_health(meta_db, "shop_data")

    assert health["runs"] == 0


def test_health_warns_with_the_cause_when_the_metadata_database_is_corrupt(tmp_path):
    meta_db = metadata_db_path(tmp_path)
    meta_db.parent.mkdir(parents=True)
    _corrupt(meta_db)

    with pytest.warns(TycoonWarning, match=r"Could not read run history from .* \(IOException"):
        health = source_explorer._source_health(meta_db, "shop_data")

    assert health["runs"] == 0
