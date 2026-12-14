"""The raw database's dlt destination: a MotherDuck target lands in MotherDuck, a path stays a file."""

from __future__ import annotations

import importlib.machinery
import copy
import importlib.util
import os
import pickle
import secrets
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import duckdb
import pytest

from tycoon.ingestion import runner
from tycoon.ingestion.destination import raw_destination
from tycoon.ingestion.runner import IngestionError, run_source
from tycoon.ingestion.source_manager import _SHIMS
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
def _never_reach_motherduck(request, monkeypatch):
    """Unit tests must not open md: connections (no token means a browser sign-in prompt)."""
    if request.node.get_closest_marker("e2e"):
        return
    real = duckdb.connect

    def guarded(database=":memory:", *args, **kwargs):
        assert not str(database).startswith(("md:", "motherduck:")), f"unit test opened {database}"
        return real(database, *args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", guarded)


@pytest.fixture
def md_token(monkeypatch):
    _pyarrow(monkeypatch, installed=True)
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "not-a-real-token")
    monkeypatch.delenv("motherduck_token", raising=False)


@pytest.fixture
def no_md_token(monkeypatch):
    monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
    monkeypatch.delenv("motherduck_token", raising=False)


class TestRawDestination:
    @pytest.mark.parametrize("target", ["md:x", "motherduck:x"])
    def test_motherduck_targets_get_the_motherduck_destination(self, target, md_token):
        dest = raw_destination(target)
        assert dest.destination_name == "motherduck"
        assert dest.config_params["credentials"] == "md:x"

    @pytest.mark.parametrize("target", ["data/raw.duckdb", "/abs/md:backup/raw.duckdb", "C:\\data\\raw.duckdb"])
    def test_paths_get_the_duckdb_destination(self, target, no_md_token):
        assert raw_destination(target).destination_name == "duckdb"

    def test_path_object_is_accepted(self, tmp_path, no_md_token):
        assert raw_destination(tmp_path / "raw.duckdb").destination_name == "duckdb"

    def test_missing_token_names_the_variable(self, no_md_token):
        with pytest.raises(IngestionError, match="MOTHERDUCK_TOKEN"):
            raw_destination("md:x")

    def test_missing_pyarrow_says_what_to_install(self, md_token, monkeypatch):
        _pyarrow(monkeypatch, installed=False)
        with pytest.raises(IngestionError, match=r"database-tycoon\[motherduck\]"):
            raw_destination("md:x")

    def test_token_in_the_query_string_is_enough(self, no_md_token, monkeypatch):
        _pyarrow(monkeypatch, installed=True)
        assert raw_destination("md:x?motherduck_token=abc").destination_name == "motherduck"

    @pytest.mark.parametrize(
        "target", ["md:x?MOTHERDUCK_TOKEN=abc", "motherduck:x?attach_mode=single&Motherduck_Token=abc"]
    )
    def test_token_key_in_any_case_is_enough(self, target, no_md_token, monkeypatch):
        _pyarrow(monkeypatch, installed=True)
        assert raw_destination(target).destination_name == "motherduck"

    def test_token_file_in_home_does_not_count(self, no_md_token, monkeypatch, tmp_path):
        # Deliberate (#460): DuckDB 1.5.4 still opened a browser sign-in with only this file present.
        (tmp_path / ".duckdb").mkdir()
        (tmp_path / ".duckdb" / "motherduck_token").write_text("abc")
        monkeypatch.setenv("HOME", str(tmp_path))
        with pytest.raises(IngestionError, match="MOTHERDUCK_TOKEN is not set"):
            raw_destination("md:x")


class TestRunSource:
    def _run(self, monkeypatch, raw_db_path):
        pipeline = MagicMock()
        pipeline.run.return_value = SimpleNamespace(raise_on_failed_jobs=lambda: None)
        factory = MagicMock(return_value=pipeline)
        monkeypatch.setattr(runner.dlt, "pipeline", factory)
        monkeypatch.setattr(runner, "_NATIVE_BUILDERS", {"fake": lambda _cfg: object()})
        for hook in ("_complete_run", "_capture_and_refresh_safe", "_emit_event_safe"):
            monkeypatch.setattr(runner, hook, lambda *a, **k: None)
        run_source("src", SourceConfig(type="fake", schema="raw_src"), raw_db_path)
        return factory.call_args.kwargs

    def test_md_raw_reaches_dlt_pipeline_with_motherduck(self, monkeypatch, md_token):
        kwargs = self._run(monkeypatch, "md:x_raw")
        assert kwargs["destination"].destination_name == "motherduck"
        assert kwargs["dataset_name"] == "raw_src"

    def test_long_prefix_reaches_dlt_pipeline_with_motherduck(self, monkeypatch, md_token):
        assert self._run(monkeypatch, "motherduck:x_raw")["destination"].destination_name == "motherduck"

    def test_local_path_still_reaches_dlt_pipeline_with_duckdb(self, monkeypatch, tmp_path, no_md_token):
        kwargs = self._run(monkeypatch, tmp_path / "raw.duckdb")
        assert kwargs["destination"].destination_name == "duckdb"
        assert kwargs["destination"].config_params["credentials"] == str(tmp_path / "raw.duckdb")

    def test_md_raw_without_token_is_a_clear_error_not_a_trace(self, monkeypatch, no_md_token):
        with pytest.raises(IngestionError, match="MOTHERDUCK_TOKEN is not set in the environment"):
            self._run(monkeypatch, "md:x_raw")

    @pytest.mark.parametrize("name", ["nyc-dot", "mta-gtfs", "mta-bus-speeds"])
    def test_demo_pipelines_stay_local_only(self, name, monkeypatch, md_token):
        monkeypatch.setattr(runner, "_emit_event_safe", lambda *a, **k: None)
        with pytest.raises(IngestionError, match="only writes a local raw DuckDB file"):
            run_source(name, SourceConfig(type="rest_api", schema="raw"), "md:x_raw")

    def test_missing_database_says_how_to_create_it(self, monkeypatch, md_token):
        factory = MagicMock()
        factory.return_value.run.side_effect = RuntimeError('Failed to attach: no database/share named "x_raw" found')
        monkeypatch.setattr(runner.dlt, "pipeline", factory)
        monkeypatch.setattr(runner, "_NATIVE_BUILDERS", {"fake": lambda _cfg: object()})
        monkeypatch.setattr(runner, "_emit_event_safe", lambda *a, **k: None)
        with pytest.raises(IngestionError, match='CREATE DATABASE "x_raw"'):
            run_source("src", SourceConfig(type="fake", schema="raw_src"), "md:x_raw")

    def test_catalog_shim_written_before_motherduck_support_is_refused(self, monkeypatch, tmp_path, md_token):
        pkg = tmp_path / "github"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        (pkg / "_run.py").write_text("dest = dlt.destinations.duckdb(str(raw_db_path))\n")
        monkeypatch.setattr(runner, "resolve_sources_dir", lambda _root: tmp_path)
        monkeypatch.setattr(runner, "_emit_event_safe", lambda *a, **k: None)
        with pytest.raises(IngestionError, match="before MotherDuck support"):
            run_source("gh", SourceConfig(type="github", schema="raw_gh"), "md:x_raw")


class TestRenderedErrors:
    """The CLI prints errors through Rich, which eats `[...]` as markup."""

    @pytest.mark.parametrize(
        "args",
        [["data", "sources", "run", "s"], ["data", "sources", "run-all"], ["data", "run-all", "--skip-transform"]],
    )
    def test_missing_pyarrow_command_survives_rendering(self, args, tmp_path, monkeypatch, cli_runner, md_token):
        from tycoon.cli import app

        (tmp_path / "tycoon.yml").write_text(
            "name: t\ndatabase:\n  raw: 'md:t_raw'\n  warehouse: 'md:t'\nsources:\n  s:\n    type: rest_api\n    schema: raw_s\n"
        )
        monkeypatch.chdir(tmp_path)
        _pyarrow(monkeypatch, installed=False)
        monkeypatch.setattr(runner, "_emit_event_safe", lambda *a, **k: None)

        result = cli_runner.invoke(app, args)

        assert result.exit_code == 1
        assert "pip install 'database-tycoon[motherduck]'" in " ".join(result.output.split())


FAKE_TOKEN = "fake-md-token-0123456789"
LEAKY_ERROR = f"IO Error: Failed to connect to md:x_raw?motherduck_token={FAKE_TOKEN}"


class TestLoadErrorsHideTheToken:
    """dlt puts motherduck_token=<secret> in its connection string, and a failed load can echo it."""

    PROJECT = "name: t\ndatabase:\n  raw: 'md:t_raw'\n  warehouse: 'md:t'\nsources:\n  s:\n    type: rest_api\n    schema: raw_s\n"

    def test_metadata_row_is_redacted(self, monkeypatch, tmp_path, md_token):
        metadata_db = tmp_path / "metadata.duckdb"
        monkeypatch.setattr("tycoon.observability.metadata_db_path", lambda _root: metadata_db)
        factory = MagicMock()
        factory.return_value.run.side_effect = RuntimeError(LEAKY_ERROR)
        monkeypatch.setattr(runner.dlt, "pipeline", factory)
        monkeypatch.setattr(runner, "_NATIVE_BUILDERS", {"fake": lambda _cfg: object()})

        with pytest.raises(RuntimeError):
            run_source("src", SourceConfig(type="fake", schema="raw_src"), "md:x_raw")

        con = duckdb.connect(str(metadata_db), read_only=True)
        try:
            tables = [row[0] for row in con.execute("SELECT table_name FROM information_schema.tables").fetchall()]
            stored = " ".join(
                str(row) for table in tables for row in con.execute(f'SELECT * FROM "{table}"').fetchall()
            )
        finally:
            con.close()
        assert "Failed to connect" in stored
        assert FAKE_TOKEN not in stored

    def _cli(self, monkeypatch, tmp_path, cli_runner, args, message=LEAKY_ERROR):
        from tycoon.cli import app

        (tmp_path / "tycoon.yml").write_text(self.PROJECT)
        monkeypatch.chdir(tmp_path)

        def failing_run_source(**_kwargs):
            raise RuntimeError(message)

        monkeypatch.setattr(runner, "run_source", failing_run_source)
        return cli_runner.invoke(app, args)

    @pytest.mark.parametrize("args", [["data", "sources", "run", "s"], ["data", "sources", "run-all"]])
    def test_sources_commands_print_it_redacted(self, args, monkeypatch, tmp_path, cli_runner, md_token):
        result = self._cli(monkeypatch, tmp_path, cli_runner, args)
        output = " ".join(result.output.split())
        assert result.exit_code == 1
        assert "Failed to connect" in output
        assert FAKE_TOKEN not in output

    def test_run_all_prints_and_notifies_it_redacted(self, monkeypatch, tmp_path, cli_runner, md_token):
        sent = []
        monkeypatch.setenv("TYCOON_NOTIFY_WEBHOOK_URL", "https://example.invalid/hook")
        monkeypatch.setattr("tycoon.notify.send", lambda *args, **kwargs: sent.append((args, kwargs)) or True)

        result = self._cli(monkeypatch, tmp_path, cli_runner, ["data", "run-all", "--notify", "--skip-transform"])
        output = " ".join(result.output.split())

        assert result.exit_code == 1
        assert "Failed to connect" in output
        assert FAKE_TOKEN not in output
        assert sent, "the --notify webhook was not called"
        assert "Failed to connect" in str(sent)
        assert FAKE_TOKEN not in str(sent)

    def test_run_all_keeps_brackets_in_the_error(self, monkeypatch, tmp_path, cli_runner, md_token):
        # Rich reads `[...]` as markup, so an unescaped error loses it.
        result = self._cli(
            monkeypatch, tmp_path, cli_runner, ["data", "run-all", "--skip-transform"], message="install 'pkg[extra]'"
        )
        assert result.exit_code == 1
        assert "pkg[extra]" in result.output


class TestCatalogShimTarget:
    """A catalog `_run.py` outlives upgrades and may be hand-edited, so what it receives must not change."""

    SHIM = (
        "class _Info:\n"
        "    def raise_on_failed_jobs(self):\n"
        "        pass\n\n"
        "RECEIVED = []\n\n"
        "def run_pipeline(name, source_config, raw_db_path, max_records=None):\n"
        "    RECEIVED.append(raw_db_path)\n"
        "    raw_db_path.parent.mkdir(parents=True, exist_ok=True)\n"
        "    return object(), _Info()\n"
    )

    @pytest.fixture
    def sources_dir(self, monkeypatch, tmp_path):
        pkg = tmp_path / "sources" / "hubspot"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "_run.py").write_text(self.SHIM)
        monkeypatch.setattr(runner, "resolve_sources_dir", lambda _root: tmp_path / "sources")
        monkeypatch.setattr(runner, "_complete_run", lambda *a, **k: None)
        monkeypatch.setattr(runner, "_capture_and_refresh_safe", lambda *a, **k: None)
        monkeypatch.setattr(runner, "_emit_event_safe", lambda *a, **k: None)
        monkeypatch.syspath_prepend(str(tmp_path / "sources"))
        monkeypatch.delitem(sys.modules, "hubspot", raising=False)
        monkeypatch.delitem(sys.modules, "hubspot._run", raising=False)
        yield tmp_path / "sources"
        sys.modules.pop("hubspot", None)
        sys.modules.pop("hubspot._run", None)

    def test_local_project_keeps_receiving_a_path(self, sources_dir, tmp_path):
        raw = tmp_path / "data" / "raw.duckdb"
        run_source("hs", SourceConfig(type="hubspot", schema="raw_hs"), str(raw))
        received = sys.modules["hubspot._run"].RECEIVED
        assert received == [raw]
        assert isinstance(received[0], Path)
        assert raw.parent.is_dir()

    def test_unreadable_shim_for_a_motherduck_raw_names_the_file(self, sources_dir, monkeypatch, md_token):
        (sources_dir / "hubspot" / "_run.py").unlink()
        monkeypatch.setattr(runner, "is_source_installed", lambda *a, **k: True)
        with pytest.raises(IngestionError, match="missing, unreadable, or was written before"):
            run_source("hs", SourceConfig(type="hubspot", schema="raw_hs"), "md:x_raw")


def test_every_shim_builds_its_destination_through_the_helper():
    assert _SHIMS
    for source_type, shim in _SHIMS.items():
        assert "destination=raw_destination(raw_db_path)" in shim, source_type
        assert "dlt.destinations.duckdb" not in shim, source_type


class TestSourcesCommands:
    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        (tmp_path / "tycoon.yml").write_text(
            "name: t\ndatabase:\n  raw: 'md:t_raw'\n  warehouse: 'md:t'\nsources:\n  s:\n    type: rest_api\n    schema: raw_s\n"
        )
        monkeypatch.chdir(tmp_path)
        calls: list[object] = []

        def fake_run_source(**kwargs):
            calls.append(kwargs["raw_db_path"])
            return None, None

        monkeypatch.setattr("tycoon.ingestion.runner.run_source", fake_run_source)
        return calls

    @pytest.mark.parametrize(
        "argv",
        [
            ["data", "sources", "run", "s"],
            ["data", "sources", "run-all"],
            ["data", "run-all", "--skip-transform"],
        ],
    )
    def test_commands_hand_the_runner_the_raw_target(self, project, cli_runner, argv):
        from tycoon.cli import app

        result = cli_runner.invoke(app, argv)
        assert result.exit_code == 0, result.output
        assert project == ["md:t_raw"]


@pytest.mark.e2e
@pytest.mark.skipif(not os.environ.get("MOTHERDUCK_TOKEN"), reason="MOTHERDUCK_TOKEN not set")
@pytest.mark.parametrize("scheme", ["md", "motherduck"])
def test_rows_land_in_a_real_motherduck_database(scheme, tmp_path, monkeypatch):
    pytest.importorskip("pyarrow", reason="dlt's MotherDuck loader needs pyarrow (dlt[parquet])")
    import dlt

    import tycoon.config as cfg_mod

    prefix = "tycoon_e2e_scratch_"
    name = f"{prefix}a{secrets.token_hex(3)}"
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt"))
    monkeypatch.setattr(cfg_mod, "config", cfg_mod.TycoonConfig(project_root=tmp_path))

    @dlt.resource(name="items")
    def items():
        yield [{"id": 1}, {"id": 2}]

    monkeypatch.setattr(runner, "_NATIVE_BUILDERS", {"fake": lambda _cfg: items()})
    admin = duckdb.connect("md:")
    assert name.startswith(prefix)
    admin.execute(f'CREATE DATABASE "{name}"')
    try:
        run_source("src", SourceConfig(type="fake", schema="raw_src"), f"{scheme}:{name}")
        assert admin.execute(f'SELECT count(*) FROM "{name}".raw_src.items').fetchone() == (2,)
    finally:
        assert name.startswith(prefix)
        admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        admin.close()


class TestMissingExtra:
    """A caller branching on the error's code can tell a missing extra from any other destination failure."""

    MESSAGE = (
        "Loading into MotherDuck needs pyarrow, which tycoon does not install by default. "
        "Install the motherduck extra into the environment tycoon runs in "
        "(pip install 'database-tycoon[motherduck]') and run again."
    )

    def test_destination_raises_it_with_the_extra_and_the_install_command(self, md_token, monkeypatch):
        from tycoon.core.errors import DestinationError, DestinationUnavailable, MissingExtra
        from tycoon.destinations import build_destination

        _pyarrow(monkeypatch, installed=False)

        with pytest.raises(MissingExtra) as caught:
            build_destination("md:x").dlt_destination()

        assert isinstance(caught.value, DestinationError)
        assert not isinstance(caught.value, DestinationUnavailable)
        assert caught.value.code == "environment.missing_extra"
        assert caught.value.extra == "motherduck"
        assert caught.value.fix == "pip install 'database-tycoon[motherduck]'"

    @pytest.mark.parametrize("clone", [pickle.loads, copy.copy, copy.deepcopy], ids=["pickle", "copy", "deepcopy"])
    def test_it_survives_pickling_and_copying_with_its_extra(self, clone):
        from tycoon.core.errors import MissingExtra

        original = MissingExtra("needs pyarrow", extra="motherduck", fix="pip install 'database-tycoon[motherduck]'")
        sent = pickle.dumps(original) if clone is pickle.loads else original

        result = clone(sent)

        assert type(result) is MissingExtra
        assert str(result) == "needs pyarrow"
        assert result.message == "needs pyarrow"
        assert result.extra == "motherduck"
        assert result.fix == "pip install 'database-tycoon[motherduck]'"

    def test_raw_destination_keeps_the_0_2_5_ingestion_error(self, md_token, monkeypatch):
        from tycoon.core.errors import MissingExtra

        _pyarrow(monkeypatch, installed=False)

        with pytest.raises(IngestionError) as caught:
            raw_destination("md:x")

        assert str(caught.value) == self.MESSAGE
        assert caught.value.fix == "pip install 'database-tycoon[motherduck]'"
        assert caught.value.code == "ingestion.failed"
        assert isinstance(caught.value.__cause__, MissingExtra)
