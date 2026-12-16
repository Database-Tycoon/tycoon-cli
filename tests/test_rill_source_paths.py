"""Tests for the ``path:`` that `tycoon.scaffolding.rill_generator` writes
into Rill ``local_file`` source YAMLs.

Regression cover for gh-275: these YAMLs are committed to the user's project
repo, so an absolute path pins the generated project to one machine: it
breaks on every other clone and in CI, and rewrites itself into the diff on
each regeneration.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import duckdb
import pytest

from tycoon.cli import app
from tycoon.config import TycoonConfig, activated
from tycoon.deprecation import TycoonWarning
from tycoon.scaffolding.rill_generator import (
    _generate_source_yaml,
    _source_yaml_path,
    _write_parquet_backed_source_set,
    generate_rill_config,
)


def _path_line(yaml_text: str) -> str:
    """The value of the single ``path:`` key in a source YAML."""
    for line in yaml_text.splitlines():
        if line.startswith("path:"):
            return line.partition(":")[2].strip()
    raise AssertionError(f"no path: line in\n{yaml_text}")


class TestSourceYamlPathIsRelative:
    """The emitted path must be relative to the Rill project directory.

    Rill resolves ``local_file`` paths against its own project root, so the
    relative form is what keeps the generated project portable.
    """

    def test_sibling_data_dir_becomes_a_parent_relative_path(self, tmp_path: Path) -> None:
        # The real layout: <project>/rill/ alongside <project>/data/parquet/.
        rill_dir = tmp_path / "rill"
        parquet = tmp_path / "data" / "parquet" / "_tycoon" / "dbt_nodes.parquet"

        assert _source_yaml_path(parquet, rill_dir) == "../data/parquet/_tycoon/dbt_nodes.parquet"

    def test_generated_yaml_carries_no_absolute_path(self, tmp_path: Path) -> None:
        rill_dir = tmp_path / "rill"
        parquet = tmp_path / "data" / "parquet" / "_tycoon" / "dbt_runs.parquet"

        yaml_text = _generate_source_yaml(parquet, rill_dir)
        path_value = _path_line(yaml_text)

        assert not Path(path_value).is_absolute()
        # The machine-specific prefix must not survive into the committed file.
        assert str(tmp_path) not in yaml_text
        assert yaml_text.startswith("type: source\nconnector: local_file\n")

    def test_parquet_nested_under_the_rill_dir_needs_no_parent_hop(self, tmp_path: Path) -> None:
        rill_dir = tmp_path / "rill"
        parquet = rill_dir / "data" / "orders.parquet"

        assert _source_yaml_path(parquet, rill_dir) == "data/orders.parquet"

    def test_path_resolves_back_to_the_original_file(self, tmp_path: Path) -> None:
        """The relative path must still point at the same file from rill_dir."""
        rill_dir = tmp_path / "rill"
        rill_dir.mkdir()
        parquet = tmp_path / "data" / "parquet" / "_tycoon" / "dbt_nodes.parquet"
        parquet.parent.mkdir(parents=True)
        parquet.write_bytes(b"PAR1")

        emitted = _source_yaml_path(parquet, rill_dir)

        assert (rill_dir / emitted).resolve() == parquet.resolve()

    def test_symlinked_data_dir_stays_inside_the_project(self, tmp_path: Path) -> None:
        """A ``data/`` symlinked to another disk must not leak its target."""
        project = tmp_path / "proj"
        rill_dir = project / "rill"
        rill_dir.mkdir(parents=True)
        external = tmp_path / "ext" / "data"
        (external / "parquet").mkdir(parents=True)
        (project / "data").symlink_to(external, target_is_directory=True)
        parquet = project / "data" / "parquet" / "orders.parquet"
        parquet.write_bytes(b"PAR1")

        emitted = _source_yaml_path(parquet, rill_dir)

        assert emitted == "../data/parquet/orders.parquet"
        assert (rill_dir / emitted).resolve() == parquet.resolve()

    def test_emitted_path_uses_forward_slashes_only(self, tmp_path: Path) -> None:
        """Committed YAML must not change when a Windows checkout regenerates it."""
        rill_dir = tmp_path / "rill"
        parquet = tmp_path / "data" / "parquet" / "_tycoon" / "dbt_nodes.parquet"

        yaml_text = _generate_source_yaml(parquet, rill_dir)

        assert "\\" not in yaml_text
        assert _path_line(yaml_text) == "../data/parquet/_tycoon/dbt_nodes.parquet"


class TestWrittenObservabilitySourcesArePortable:
    """End-to-end cover through the writer that actually produced the bug.

    This is the load-bearing regression test: it goes through
    ``_write_parquet_backed_source_set``, the path that generated the
    absolute-path YAMLs found in a real project, so it fails on the old
    behaviour rather than merely failing to import.
    """

    def test_written_source_yaml_has_no_machine_specific_path(self, tmp_path: Path) -> None:
        rill_dir = tmp_path / "rill"
        parquet = tmp_path / "data" / "parquet" / "_tycoon" / "dbt_nodes.parquet"
        parquet.parent.mkdir(parents=True)
        parquet.write_bytes(b"PAR1")

        _write_parquet_backed_source_set(
            {"dbt_nodes": parquet},
            rill_dir,
            [("dbt_nodes", "_tycoon_dbt_nodes", "type: metrics_view\n", "")],
        )

        written = (rill_dir / "sources" / "_tycoon_dbt_nodes.yaml").read_text()
        path_value = _path_line(written)

        assert not Path(path_value).is_absolute(), f"source YAML pins the project to this machine: {path_value!r}"
        assert str(tmp_path) not in written
        # And it still points at the real file from the Rill project root.
        assert (rill_dir / path_value).resolve() == parquet.resolve()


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
