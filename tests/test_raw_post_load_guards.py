"""Steps that run after a load, and `data analyze`, on a MotherDuck raw database and on a local one."""

from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import duckdb
import pytest

from tycoon.cli import app
from tycoon.commands import sources as sources_cmd
from tycoon.config import TycoonConfig
from tycoon.ingestion import runner
from tycoon.ingestion.runner import run_source
from tycoon.project import SourceConfig


def _pyarrow(monkeypatch, *, installed: bool) -> None:
    """Make pyarrow look installed or missing to ``importlib.util.find_spec``, without installing it."""
    if not installed:
        monkeypatch.setitem(sys.modules, "pyarrow", None)
    elif importlib.util.find_spec("pyarrow") is None:
        stub = types.ModuleType("pyarrow")
        stub.__spec__ = importlib.machinery.ModuleSpec("pyarrow", None)
        monkeypatch.setitem(sys.modules, "pyarrow", stub)


@pytest.fixture(autouse=True)
def _never_reach_motherduck(monkeypatch):
    """Unit tests must not open md: connections (no token means a browser sign-in prompt)."""
    real = duckdb.connect

    def guarded(database=":memory:", *args, **kwargs):
        assert not str(database).startswith(("md:", "motherduck:")), f"unit test opened {database}"
        return real(database, *args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", guarded)


class TestRunnerPostLoad:
    @pytest.fixture
    def calls(self, monkeypatch):
        calls = {"legacy_warning": 0, "capture": 0}
        pipeline = MagicMock()
        pipeline.run.return_value = SimpleNamespace(raise_on_failed_jobs=lambda: None)
        source = MagicMock()
        monkeypatch.setattr(runner.dlt, "pipeline", MagicMock(return_value=pipeline))
        monkeypatch.setattr(runner, "_NATIVE_BUILDERS", {"filesystem": lambda _cfg: source})
        monkeypatch.setattr(runner, "_complete_run", lambda *a, **k: None)
        monkeypatch.setattr(runner, "_emit_event_safe", lambda *a, **k: None)
        monkeypatch.setattr(runner, "_unmatched_local_globs", lambda *a: [])

        def count_legacy_warning(*a):
            calls["legacy_warning"] += 1

        monkeypatch.setattr(runner, "_warn_if_legacy_filesystem_table_exists", count_legacy_warning)

        def count_capture(*a):
            calls["capture"] += 1

        monkeypatch.setattr("tycoon.observability.capture_dlt_safe", count_capture)
        monkeypatch.setattr("tycoon.observability.capture_dlt_trace_safe", lambda *a, **k: None)
        monkeypatch.setattr("tycoon.scaffolding.rill_generator.refresh_usage_dashboards", lambda **k: None)
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "not-a-real-token")
        _pyarrow(monkeypatch, installed=True)
        return calls

    def _run(self, raw):
        run_source("s", SourceConfig(type="filesystem", schema="raw_s"), raw)

    def test_motherduck_raw_skips_the_legacy_table_warning_and_the_capture(self, calls):
        self._run("md:t_raw")
        assert calls == {"legacy_warning": 0, "capture": 0}

    def test_local_raw_keeps_both_steps(self, calls, tmp_path):
        self._run(tmp_path / "raw.duckdb")
        assert calls == {"legacy_warning": 1, "capture": 1}


# data analyze and the post-ingest scaffold on a MotherDuck raw database. No
# test opens an md: connection: md: is routed to a local DuckDB file, and the
# token-less cases must not connect at all.

_DUCKDB_CONNECT = duckdb.connect

# The tycoon.yml that `tycoon init -t csv-import` wrote in 0.2.5, with database.raw swapped in.
_CSV_IMPORT_0_2_5 = """\
name: csv-import
version: 0.1.0
description: Import CSV or Parquet files from a local directory into DuckDB

database:
  raw: {raw}
  warehouse: data/files_warehouse.duckdb

dbt_project_dir: dbt_project
rill_dir: rill

sources:
  files:
    type: filesystem
    schema: raw_files
    config:
      path: data/input
      file_glob: "*.csv"
{extra}"""


def _write_raw(path: Path) -> Path:
    """A raw database after a csv-import load: two tables, a nested one and dlt's bookkeeping."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _DUCKDB_CONNECT(str(path)) as con:
        con.execute("CREATE SCHEMA raw_files")
        con.execute('CREATE TABLE raw_files.users (id BIGINT, "Signed Up" DATE, _dlt_load_id VARCHAR)')
        con.execute("CREATE TABLE raw_files.orders (id BIGINT, amount DOUBLE, _dlt_id VARCHAR)")
        con.execute("CREATE TABLE raw_files.orders__items (sku VARCHAR)")
        con.execute("CREATE TABLE raw_files._dlt_loads (load_id VARCHAR)")
    return path


def _csv_import_project(root: Path, raw: str, *, extra: str = "") -> TycoonConfig:
    (root / "tycoon.yml").write_text(_CSV_IMPORT_0_2_5.format(raw=raw, extra=extra))
    (root / "dbt_project" / "models").mkdir(parents=True)
    return TycoonConfig(project_root=root)


def _files_under(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


def _staging(root: Path) -> dict[str, str]:
    return _files_under(root / "dbt_project" / "models" / "staging")


_STAGING_FILES = {"files/_files__models.yml", "files/stg_files__orders.sql", "files/stg_files__users.sql"}


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "not-a-real-token")
    monkeypatch.delenv("motherduck_token", raising=False)


@pytest.fixture
def no_token(monkeypatch):
    monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
    monkeypatch.delenv("motherduck_token", raising=False)


@pytest.fixture
def md_raw(tmp_path, monkeypatch):
    """Route md: connections to a loaded local file; return the md: targets opened.

    Each connection also attaches a second database with a same-named schema
    and table, standing in for the other databases a MotherDuck account shows.
    """
    path = _write_raw(tmp_path / "md" / "t_raw.duckdb")
    opened: list[str] = []

    def connect(database=":memory:", *args, **kwargs):
        if not str(database).lower().startswith(("md:", "motherduck:")):
            return _DUCKDB_CONNECT(database, *args, **kwargs)
        opened.append(str(database))
        con = _DUCKDB_CONNECT(str(path))
        con.execute("ATTACH ':memory:' AS other_db")
        con.execute("CREATE SCHEMA other_db.raw_files")
        con.execute("CREATE TABLE other_db.raw_files.elsewhere (x INTEGER)")
        return con

    monkeypatch.setattr(duckdb, "connect", connect)
    return opened


@pytest.fixture
def md_project(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    _csv_import_project(root, "md:t_raw")
    monkeypatch.chdir(root)
    return root


def _says(text: str, output: str) -> bool:
    """Whether ``output`` contains ``text``, ignoring the line wrapping rich adds at any width."""
    return "".join(text.split()) in "".join(output.split())


class TestAnalyzeOnMotherDuck:
    def test_lists_and_scaffolds_over_one_connection(self, md_project, token, md_raw, cli_runner):
        result = cli_runner.invoke(app, ["data", "analyze", "files"])

        assert result.exit_code == 0, result.output
        assert _says("Found 4 table(s) in schema 'raw_files'", result.output)
        assert set(_staging(md_project)) == _STAGING_FILES
        assert md_raw == ["md:t_raw"]

    def test_all_sources_scaffold_over_one_connection(self, md_project, token, md_raw, cli_runner):
        result = cli_runner.invoke(app, ["data", "analyze", "--all"])

        assert result.exit_code == 0, result.output
        assert set(_staging(md_project)) == _STAGING_FILES
        assert md_raw == ["md:t_raw"]

    def test_generates_the_same_files_as_a_local_raw_database(self, tmp_path, token, md_raw, cli_runner, monkeypatch):
        local = tmp_path / "local"
        local.mkdir()
        _csv_import_project(local, "data/files_raw.duckdb")
        _write_raw(local / "data" / "files_raw.duckdb")
        monkeypatch.chdir(local)
        assert cli_runner.invoke(app, ["data", "analyze", "files"]).exit_code == 0

        remote = tmp_path / "remote"
        remote.mkdir()
        _csv_import_project(remote, "md:t_raw")
        monkeypatch.chdir(remote)
        assert cli_runner.invoke(app, ["data", "analyze", "files"]).exit_code == 0

        assert _staging(remote) == _staging(local)
        assert "source('files', 'users')" in _staging(remote)["files/stg_files__users.sql"]

    @pytest.mark.parametrize("argv", [["files", "--rill"], ["--all", "--rill"], ["files", "--no-dbt", "--rill"]])
    def test_rill_refuses_before_writing_anything(self, md_project, token, md_raw, cli_runner, argv):
        before = _files_under(md_project)

        result = cli_runner.invoke(app, ["data", "analyze", *argv])

        assert result.exit_code == 1, result.output
        assert _says("data analyze --rill exports the raw tables from a local DuckDB file", result.output)
        assert _files_under(md_project) == before
        assert md_raw == []

    @pytest.mark.parametrize("argv", [["files"], ["--all"]])
    def test_no_token_exits_with_the_missing_token_message_without_connecting(
        self, md_project, no_token, cli_runner, argv
    ):
        # The autouse guard fails any md: connection, so reaching one would surface as an AssertionError.
        result = cli_runner.invoke(app, ["data", "analyze", *argv])

        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit)
        assert _says("No MotherDuck token for md:t_raw: export MOTHERDUCK_TOKEN and run again.", result.output)
        assert not (md_project / "dbt_project" / "models" / "staging").exists()

    @pytest.mark.parametrize("argv", [["files"], ["--all"]])
    def test_a_database_that_cannot_be_read_is_explained_with_the_token_hidden(
        self, tmp_path, no_token, cli_runner, monkeypatch, argv
    ):
        root = tmp_path / "proj"
        root.mkdir()
        _csv_import_project(root, "md:t_raw?motherduck_token=sekrit-123")
        monkeypatch.chdir(root)

        def refuse(database=":memory:", *args, **kwargs):
            if str(database).startswith("md:"):
                raise duckdb.CatalogException(f'no database/share named "t_raw" found ({database})')
            return _DUCKDB_CONNECT(database, *args, **kwargs)

        monkeypatch.setattr(duckdb, "connect", refuse)

        result = cli_runner.invoke(app, ["data", "analyze", *argv])

        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit)
        assert _says("Could not read the MotherDuck database md:t_raw", result.output)
        assert _says("Check that the database exists on MotherDuck and that the token can read it.", result.output)
        assert not _says("raw DB not found", result.output)
        assert "sekrit-123" not in result.output
        assert not (root / "dbt_project" / "models" / "staging").exists()


class TestAutoScaffoldOnMotherDuck:
    def test_scaffolds_over_one_connection_and_names_both_opt_outs(self, md_project, token, md_raw, capsys):
        cfg = TycoonConfig(project_root=md_project)

        sources_cmd._maybe_auto_scaffold("files", cfg.sources["files"], cfg=cfg, scaffold=True)

        out = capsys.readouterr().out
        assert _says("`--no-scaffold`", out)
        assert _says("`transform.auto_scaffold: false`", out)
        assert set(_staging(md_project)) == _STAGING_FILES
        assert md_raw == ["md:t_raw"]

    def test_no_scaffold_writes_nothing_and_does_not_connect(self, md_project, token, md_raw):
        cfg = TycoonConfig(project_root=md_project)

        sources_cmd._maybe_auto_scaffold("files", cfg.sources["files"], cfg=cfg, scaffold=False)

        assert _staging(md_project) == {}
        assert md_raw == []

    def test_auto_scaffold_false_writes_nothing_and_does_not_connect(self, tmp_path, token, md_raw):
        cfg = _csv_import_project(tmp_path, "md:t_raw", extra="\ntransform:\n  auto_scaffold: false\n")

        sources_cmd._maybe_auto_scaffold("files", cfg.sources["files"], cfg=cfg, scaffold=True)

        assert _staging(tmp_path) == {}
        assert md_raw == []

    def test_an_unreadable_database_is_a_soft_failure(self, md_project, token, monkeypatch, capsys):
        def refuse(database=":memory:", *args, **kwargs):
            if str(database).startswith("md:"):
                raise duckdb.IOException("Failed to connect")
            return _DUCKDB_CONNECT(database, *args, **kwargs)

        monkeypatch.setattr(duckdb, "connect", refuse)
        cfg = TycoonConfig(project_root=md_project)

        sources_cmd._maybe_auto_scaffold("files", cfg.sources["files"], cfg=cfg, scaffold=True)

        assert "Auto-scaffold failed" in capsys.readouterr().out
        assert _staging(md_project) == {}


class TestLocalRawFromAnOlderTycoon:
    """A project created by tycoon 0.2.5, with its local raw database, behaves as before."""

    @pytest.fixture
    def project(self, tmp_path, monkeypatch) -> Path:
        _csv_import_project(tmp_path, "data/files_raw.duckdb")
        monkeypatch.chdir(tmp_path)
        return tmp_path

    def test_analyze_scaffolds_the_same_files(self, project, cli_runner):
        _write_raw(project / "data" / "files_raw.duckdb")

        result = cli_runner.invoke(app, ["data", "analyze", "files"])

        assert result.exit_code == 0, result.output
        staging = _staging(project)
        assert set(staging) == _STAGING_FILES
        assert '        "id",\n        "amount"\n' in staging["files/stg_files__orders.sql"]
        assert '        "Signed Up" as "signed_up"\n' in staging["files/stg_files__users.sql"]
        assert "_dlt" not in staging["files/stg_files__orders.sql"].split("cleaned as")[1]

    def test_a_missing_raw_file_keeps_its_message_and_is_not_created(self, project, cli_runner):
        raw = project / "data" / "files_raw.duckdb"

        result = cli_runner.invoke(app, ["data", "analyze", "files"])

        assert result.exit_code == 1
        assert _says(f"Raw database not found at {raw}. Run 'tycoon data sources run files' first.", result.output)
        assert not raw.exists()

    def test_an_empty_schema_keeps_its_message(self, project, cli_runner):
        raw = project / "data" / "files_raw.duckdb"
        raw.parent.mkdir()
        _DUCKDB_CONNECT(str(raw)).close()

        result = cli_runner.invoke(app, ["data", "analyze", "files"])

        assert result.exit_code == 1
        assert _says(f"No tables found for schema 'raw_files' in {raw}.", result.output)

    @pytest.mark.parametrize("argv", [["files"], ["--all"]])
    def test_a_raw_file_that_cannot_be_read_names_duckdbs_reason(self, project, cli_runner, argv):
        raw = project / "data" / "files_raw.duckdb"
        raw.parent.mkdir()
        raw.write_text("not a duckdb file")

        result = cli_runner.invoke(app, ["data", "analyze", *argv])

        assert result.exit_code == 1
        assert _says(f"Could not read the DuckDB database at {raw}", result.output)
        assert not (project / "dbt_project" / "models" / "staging").exists()

    def test_all_sources_skip_a_missing_raw_file(self, project, cli_runner):
        result = cli_runner.invoke(app, ["data", "analyze", "--all"])

        assert result.exit_code == 0, result.output
        assert _says(f"raw DB not found at {project / 'data' / 'files_raw.duckdb'}", result.output)
        assert _says("Analyzed 0 of 1 sources", result.output)

    def test_rill_still_generates_dashboards(self, project, cli_runner):
        _write_raw(project / "data" / "files_raw.duckdb")

        result = cli_runner.invoke(app, ["data", "analyze", "files", "--rill"])

        assert result.exit_code == 0, result.output
        assert any(name.startswith("dashboards/") for name in _files_under(project / "rill"))

    def test_the_post_ingest_scaffold_writes_the_same_files(self, project):
        _write_raw(project / "data" / "files_raw.duckdb")
        cfg = TycoonConfig(project_root=project)

        sources_cmd._maybe_auto_scaffold("files", cfg.sources["files"], cfg=cfg, scaffold=True)

        assert set(_staging(project)) == _STAGING_FILES


def test_unused_ducklake_module_is_gone():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("tycoon.ingestion.ducklake_config")
