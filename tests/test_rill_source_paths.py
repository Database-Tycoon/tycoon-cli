"""Tests for the ``path:`` that `tycoon.scaffolding.rill_generator` writes
into Rill ``local_file`` source YAMLs.

Regression cover for gh-275: these YAMLs are committed to the user's project
repo, so an absolute path pins the generated project to one machine: it
breaks on every other clone and in CI, and rewrites itself into the diff on
each regeneration. gh-807 adds that the path can't leave the Rill project.
"""

from __future__ import annotations

import shutil
import subprocess
import warnings
from pathlib import Path

import duckdb
import pytest

from tycoon.cli import app
from tycoon.config import TycoonConfig, activated
from tycoon.deprecation import TycoonWarning
from tycoon.observability import capture_dlt
from tycoon.scaffolding.rill_generator import (
    _generate_source_yaml,
    _write_parquet_backed_source_set,
    generate_rill_config,
)


def _path_line(yaml_text: str) -> str:
    """The value of the single ``path:`` key in a source YAML."""
    for line in yaml_text.splitlines():
        if line.startswith("path:"):
            return line.partition(":")[2].strip()
    raise AssertionError(f"no path: line in\n{yaml_text}")


class TestSourcePathStaysInsideTheRillProject:
    """Rill refuses a ``local_file`` path outside its own project directory (gh-807)."""

    def test_written_source_points_at_the_export_with_a_portable_path(self, tmp_path: Path) -> None:
        rill_dir = tmp_path / "rill"
        parquet = rill_dir / "tycoon_data" / "_tycoon" / "dbt_nodes.parquet"

        _write_parquet_backed_source_set(
            {"dbt_nodes": parquet},
            rill_dir,
            [("dbt_nodes", "_tycoon_dbt_nodes", "type: metrics_view\n", "")],
        )

        written = (rill_dir / "sources" / "_tycoon_dbt_nodes.yaml").read_text()
        assert written.startswith("type: source\nconnector: local_file\n")
        assert _path_line(written) == "tycoon_data/_tycoon/dbt_nodes.parquet"
        assert "\\" not in written

    def test_a_symlinked_rill_dir_does_not_leak_its_target(self, tmp_path: Path) -> None:
        (tmp_path / "elsewhere").mkdir()
        rill_dir = tmp_path / "rill"
        rill_dir.symlink_to(tmp_path / "elsewhere", target_is_directory=True)

        assert _path_line(_generate_source_yaml(rill_dir / "tycoon_data" / "t.parquet", rill_dir)) == (
            "tycoon_data/t.parquet"
        )


def _dlt_raw_db(root: Path) -> Path:
    """A raw database holding the load log dlt writes, which run history is captured from."""
    path = root / "data" / "loads.duckdb"
    con = duckdb.connect(str(path))
    try:
        con.execute("CREATE SCHEMA shop")
        con.execute(
            "CREATE TABLE shop._dlt_loads (load_id VARCHAR, schema_name VARCHAR, status BIGINT, "
            "inserted_at TIMESTAMP, schema_version_hash VARCHAR)"
        )
        con.execute("INSERT INTO shop._dlt_loads VALUES ('1', 'shop', 0, now()::TIMESTAMP, 'x')")
        con.execute("CREATE TABLE shop.orders (id INTEGER, _dlt_load_id VARCHAR)")
        con.execute("INSERT INTO shop.orders VALUES (1, '1')")
    finally:
        con.close()
    return path


def _project_with_raw_table(root: Path) -> tuple[Path, Path]:
    """A project holding a real raw.duckdb with one table, and its rill dir."""
    (root / "tycoon.yml").write_text("name: demo\n")
    raw_db = root / "data" / "raw.duckdb"
    raw_db.parent.mkdir(parents=True)
    con = duckdb.connect(str(raw_db))
    try:
        con.execute("CREATE SCHEMA shop")
        con.execute("CREATE TABLE shop.orders (id INTEGER, total DOUBLE)")
        con.execute("INSERT INTO shop.orders VALUES (1, 9.5)")
    finally:
        con.close()
    rill_dir = root / "rill"
    rill_dir.mkdir()
    return raw_db, rill_dir


def test_every_generated_source_resolves_inside_the_rill_dir(tmp_path: Path) -> None:
    """Raw tables and usage dashboards alike, over the sources v0.2.7 left behind."""
    raw_db, rill_dir = _project_with_raw_table(tmp_path)
    capture_dlt(tmp_path / ".tycoon" / "metadata.duckdb", _dlt_raw_db(tmp_path))
    old_source = rill_dir / "sources" / "_tycoon_dlt_runs.yaml"
    old_source.parent.mkdir()
    old_source.write_text("type: source\nconnector: local_file\npath: ../data/parquet/_tycoon/dlt_runs.parquet\n")

    with activated(TycoonConfig(project_root=tmp_path)):
        generate_rill_config(raw_db, "shop", "shop", rill_dir)

    sources = {path.stem: _path_line(path.read_text()) for path in (rill_dir / "sources").glob("*.yaml")}
    assert sources == {
        "stg_shop__orders": "tycoon_data/shop/orders.parquet",
        "_tycoon_dlt_runs": "tycoon_data/_tycoon/dlt_runs.parquet",
        "_tycoon_dlt_rows_by_table": "tycoon_data/_tycoon/dlt_rows_by_table.parquet",
    }
    for path in sources.values():
        assert (rill_dir / path).is_file()


def test_git_skips_the_exports_in_a_project_with_no_rule_for_them(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    raw_db, rill_dir = _project_with_raw_table(tmp_path)
    with activated(TycoonConfig(project_root=tmp_path)):
        generate_rill_config(raw_db, "shop", "shop", rill_dir)

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    staged = subprocess.run(["git", "add", "-n", "rill"], cwd=tmp_path, check=True, capture_output=True, text=True)

    assert "rill/sources/stg_shop__orders.yaml" in staged.stdout
    assert "tycoon_data" not in staged.stdout


class TestUsageDashboardRefreshDuringGenerate:
    """The usage-dashboard refresh is best-effort, but its failure is reported."""

    def test_first_run_without_run_history_emits_no_warning(self, tmp_path: Path) -> None:
        raw_db, rill_dir = _project_with_raw_table(tmp_path)

        with activated(TycoonConfig(project_root=tmp_path)), warnings.catch_warnings():
            warnings.simplefilter("error")
            generated = generate_rill_config(raw_db, "shop", "shop", rill_dir)

        assert any(path.endswith("stg_shop__orders.yaml") for path in generated)

    def test_unreadable_run_history_warns_and_still_generates_the_table_files(self, tmp_path: Path) -> None:
        raw_db, rill_dir = _project_with_raw_table(tmp_path)
        metadata = tmp_path / ".tycoon" / "metadata.duckdb"
        metadata.parent.mkdir()
        metadata.write_bytes(b"this is not a duckdb database file")

        with (
            activated(TycoonConfig(project_root=tmp_path)),
            pytest.warns(TycoonWarning, match="Could not refresh the Rill usage dashboards"),
        ):
            generated = generate_rill_config(raw_db, "shop", "shop", rill_dir)

        assert any(path.endswith("stg_shop__orders.yaml") for path in generated)
        assert (rill_dir / "sources" / "stg_shop__orders.yaml").exists()


_ANALYZE_TYCOON_YML = (
    "name: demo\n"
    "version: 0.1.0\n"
    "database:\n"
    "  raw: data/raw.duckdb\n"
    "  warehouse: data/warehouse.duckdb\n"
    "sources:\n"
    "  src_a:\n"
    "    type: rest_api\n"
    "    schema: shop\n"
)


def test_analyze_rill_on_a_corrupt_run_history_warns_and_exits_0(
    cli_runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _, rill_dir = _project_with_raw_table(tmp_path)
    (tmp_path / "tycoon.yml").write_text(_ANALYZE_TYCOON_YML)
    metadata = tmp_path / ".tycoon" / "metadata.duckdb"
    metadata.parent.mkdir()
    metadata.write_bytes(b"this is not a duckdb database file")

    result = cli_runner.invoke(app, ["data", "analyze", "src_a", "--no-dbt", "--rill"])

    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "Could not refresh the Rill usage dashboards (IOException:" in output
    assert "not a valid DuckDB database file" in output
    assert (rill_dir / "sources" / "stg_src_a__orders.yaml").exists()


def test_unexpected_refresh_error_fails_analyze_rill_with_exit_code_1(
    cli_runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only DuckDB, file and run-history (`MetadataError`) errors are downgraded to a warning; anything else is a bug."""
    monkeypatch.chdir(tmp_path)
    _project_with_raw_table(tmp_path)
    (tmp_path / "tycoon.yml").write_text(_ANALYZE_TYCOON_YML)
    metadata = tmp_path / ".tycoon" / "metadata.duckdb"
    metadata.parent.mkdir()
    duckdb.connect(str(metadata)).close()

    real_connect = duckdb.connect

    def connect(database, *args, **kwargs):
        # duckdb is the external boundary: make the metadata read fail with
        # something that is neither a duckdb.Error, an OSError nor a MetadataError.
        if str(database).endswith("metadata.duckdb"):
            raise RuntimeError("unexpected failure reading run history")
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", connect)

    result = cli_runner.invoke(app, ["data", "analyze", "src_a", "--no-dbt", "--rill"])

    assert result.exit_code == 1, result.output
    assert "Rill generation failed" in result.output
    assert "unexpected failure reading run history" in result.output
