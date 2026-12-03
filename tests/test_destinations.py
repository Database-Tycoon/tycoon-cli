"""The Destination protocol and its local DuckDB implementation (gh-110)."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.core.destination import ColumnRef, Destination, TableRef
from tycoon.core.errors import DestinationError, DestinationUnavailable
from tycoon.destinations import DuckDBDestination, build_destination
from tycoon.ingestion.destination import raw_destination
from tycoon.ingestion.source_manager import install_source
from tycoon.utils.duckdb_utils import get_tables


def _write_raw(path: Path) -> Path:
    """A raw file shaped like a dlt load: two source schemas, with dlt's own tables kept."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA raw_github")
        con.execute("CREATE TABLE raw_github.issues AS SELECT 1 AS id, 'open' AS state")
        con.execute("CREATE TABLE raw_github.issues__labels AS SELECT 1 AS _dlt_parent_id")
        con.execute("CREATE TABLE raw_github._dlt_loads AS SELECT 'l1' AS load_id, 0 AS status")
        con.execute("CREATE TABLE raw_github._dlt_version AS SELECT 1 AS version")
        con.execute("CREATE SCHEMA raw_slack")
        con.execute("CREATE TABLE raw_slack.messages AS SELECT 'hi' AS text")
    return path


class TestPing:
    def test_true_for_an_existing_file(self, tmp_path):
        assert DuckDBDestination(_write_raw(tmp_path / "raw.duckdb")).ping() is True

    def test_false_for_a_missing_file_and_creates_nothing(self, tmp_path):
        missing = tmp_path / "data" / "raw.duckdb"

        assert DuckDBDestination(missing).ping() is False
        assert not missing.exists()
        assert not missing.parent.exists()

    def test_false_for_a_directory(self, tmp_path):
        assert DuckDBDestination(tmp_path).ping() is False


class TestBuildDestination:
    @pytest.mark.parametrize("as_path", [False, True])
    def test_a_local_target_is_a_duckdb_destination(self, tmp_path, as_path):
        target = tmp_path / "raw.duckdb"

        destination = build_destination(target if as_path else str(target))

        assert isinstance(destination, DuckDBDestination)
        assert isinstance(destination, Destination)
        assert destination.kind == "duckdb"
        assert destination.target == str(target)

    @pytest.mark.parametrize("target", ["md:analytics", "motherduck:analytics", "MD:analytics"])
    def test_a_motherduck_target_is_refused_without_connecting(self, target, monkeypatch):
        def never_connect(*args, **kwargs):
            raise AssertionError("build_destination must not connect")

        monkeypatch.setattr(duckdb, "connect", never_connect)

        with pytest.raises(DestinationError) as raised:
            build_destination(target)

        assert "analytics" not in str(raised.value)
        assert raised.value.code == "destination_error"


class TestIntrospection:
    def test_lists_every_table_across_schemas_including_dlt_tables(self, tmp_path):
        destination = DuckDBDestination(_write_raw(tmp_path / "raw.duckdb"))

        assert destination.list_tables() == [
            TableRef(schema_name="raw_github", name="_dlt_loads"),
            TableRef(schema_name="raw_github", name="_dlt_version"),
            TableRef(schema_name="raw_github", name="issues"),
            TableRef(schema_name="raw_github", name="issues__labels"),
            TableRef(schema_name="raw_slack", name="messages"),
        ]

    def test_lists_one_schema(self, tmp_path):
        destination = DuckDBDestination(_write_raw(tmp_path / "raw.duckdb"))

        assert destination.list_tables("raw_slack") == [TableRef(schema_name="raw_slack", name="messages")]
        assert destination.list_tables("raw_nothing") == []

    def test_lists_columns_in_declared_order(self, tmp_path):
        destination = DuckDBDestination(_write_raw(tmp_path / "raw.duckdb"))

        assert destination.list_columns("raw_github", "issues") == [
            ColumnRef(name="id", data_type="INTEGER"),
            ColumnRef(name="state", data_type="VARCHAR"),
        ]
        assert destination.list_columns("raw_slack", "messages") == [ColumnRef(name="text", data_type="VARCHAR")]
        assert destination.list_columns("raw_slack", "issues") == []

    def test_a_missing_file_is_unavailable_and_is_not_created(self, tmp_path):
        missing = tmp_path / "raw.duckdb"
        destination = DuckDBDestination(missing)

        with pytest.raises(DestinationUnavailable) as raised:
            destination.list_tables()
        with pytest.raises(DestinationUnavailable):
            destination.list_columns("raw_github", "issues")

        assert raised.value.fix
        assert not missing.exists()
        assert get_tables(missing) == []
        assert not missing.exists()

    def test_a_file_that_is_not_duckdb_is_a_destination_error(self, tmp_path):
        not_duckdb = tmp_path / "raw.duckdb"
        not_duckdb.write_text("not a database")

        with pytest.raises(DestinationError) as raised:
            DuckDBDestination(not_duckdb).list_tables()

        assert not isinstance(raised.value, DestinationUnavailable)
        assert isinstance(raised.value.__cause__, duckdb.Error)
        assert str(not_duckdb) in str(raised.value)
        assert get_tables(not_duckdb) == []

    def test_a_file_locked_by_another_process_keeps_duckdbs_explanation(self, tmp_path):
        raw = _write_raw(tmp_path / "raw.duckdb")
        holder = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys, duckdb\ncon = duckdb.connect(sys.argv[1])\nprint('ready', flush=True)\nsys.stdin.read()\n",
                str(raw),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert holder.stdout is not None
            assert holder.stdout.readline().strip() == "ready"

            with pytest.raises(DestinationError) as raised:
                DuckDBDestination(raw).list_tables()
            assert get_tables(raw) == []
        finally:
            holder.communicate(timeout=30)

        assert "lock" in str(raised.value)
        assert str(raw) in str(raised.value)
        assert isinstance(raised.value.__cause__, duckdb.Error)

    def test_reads_do_not_take_a_write_lock(self, tmp_path):
        raw = _write_raw(tmp_path / "raw.duckdb")
        destination = DuckDBDestination(raw)
        destination.list_tables()

        with duckdb.connect(str(raw)) as writer:
            writer.execute("CREATE TABLE raw_slack.users AS SELECT 1 AS id")

        assert TableRef(schema_name="raw_slack", name="users") in destination.list_tables()


class TestDltDestination:
    """Loading still hands dlt the same credentials string it got before the protocol existed."""

    @pytest.mark.parametrize(
        "target",
        ["data/raw.duckdb", "./data/raw.duckdb", "/srv/project/data/raw.duckdb", Path("data/raw.duckdb")],
        ids=["relative", "dot-relative", "absolute", "path"],
    )
    def test_config_params_are_unchanged(self, target):
        expected = {"credentials": str(target)}

        assert raw_destination(target).config_params == expected
        assert build_destination(target).dlt_destination().config_params == expected

    def test_it_is_dlts_duckdb_destination(self, tmp_path):
        assert raw_destination(tmp_path / "raw.duckdb").destination_name == "duckdb"


def test_cli_start_up_does_not_import_dlt():
    probe = (
        "import sys\n"
        "import tycoon.cli\n"
        "import tycoon.destinations\n"
        "import tycoon.utils.duckdb_utils\n"
        "assert 'dlt' not in sys.modules, sorted(m for m in sys.modules if m.startswith('dlt'))[:5]\n"
    )

    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)

    assert result.returncode == 0, result.stderr


class TestUpgradeFromA02Project:
    """A project an older tycoon created, with a raw file already loaded by dlt."""

    @pytest.fixture
    def project(self, tmp_path) -> Path:
        root = make_tycoon_project(tmp_path / "proj")
        _write_raw(root / "data" / "raw.duckdb")
        return root

    @staticmethod
    def _schema_rows(root: Path, *flags: str) -> list[tuple[str, str, str]]:
        # A subprocess because the CLI reads the project from the working
        # directory it starts in; in-process it would need its config patched.
        env = {**os.environ, "COLUMNS": "200"}
        result = subprocess.run(
            [sys.executable, "-m", "tycoon", "data", "schema", "--raw", *flags],
            cwd=root,
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        rows = []
        for line in result.stdout.splitlines():
            cells = [cell.strip() for cell in line.split("│")[1:-1]]
            if len(cells) == 3 and cells[0] != "Component":
                rows.append((cells[0], cells[1], cells[2]))
        return rows

    def test_get_tables_returns_the_same_pairs(self, project):
        assert get_tables(project / "data" / "raw.duckdb") == [
            ("raw_github", "_dlt_loads"),
            ("raw_github", "_dlt_version"),
            ("raw_github", "issues"),
            ("raw_github", "issues__labels"),
            ("raw_slack", "messages"),
        ]

    def test_data_schema_lists_the_same_tables(self, project):
        rows = self._schema_rows(project)

        assert rows[0][:2] == ("Raw database", "OK")
        assert rows[1:] == [
            ("Tables", "", "3 (2 _dlt_* hidden, --include-dlt shows them)"),
            ("raw_github.issues", "", "1 rows"),
            ("raw_github.issues__labels", "", "1 rows"),
            ("raw_slack.messages", "", "1 rows"),
        ]

    def test_data_schema_include_dlt_lists_the_same_tables(self, project):
        rows = self._schema_rows(project, "--include-dlt")

        assert rows[1:] == [
            ("Tables", "", "5"),
            ("raw_github._dlt_loads", "", "1 rows"),
            ("raw_github._dlt_version", "", "1 rows"),
            ("raw_github.issues", "", "1 rows"),
            ("raw_github.issues__labels", "", "1 rows"),
            ("raw_slack.messages", "", "1 rows"),
        ]


def test_a_generated_shim_still_loads_into_duckdb(tmp_path, monkeypatch, sys_path_copy):
    """Shims already on users' disks import raw_destination; they keep loading into the local file.

    The slack package is pre-created so ``install_source`` skips ``dlt init``
    (no network) and only writes the ``_run.py`` shim, as it does on upgrade.
    """
    sources_dir = tmp_path / "sources"
    (sources_dir / "slack").mkdir(parents=True)
    (sources_dir / "slack" / "__init__.py").write_text("")
    (sources_dir / "slack_source.py").write_text(
        "import dlt\n\n"
        "def slack_source(access_token, channels=None):\n"
        "    @dlt.resource(name='messages')\n"
        "    def messages():\n"
        "        yield [{'id': 1, 'text': 'hi'}, {'id': 2, 'text': 'there'}]\n"
        "    return messages\n"
    )
    assert install_source("slack", sources_dir)
    shim_text = (sources_dir / "slack" / "_run.py").read_text()
    assert "from tycoon.ingestion.destination import raw_destination" in shim_text
    monkeypatch.syspath_prepend(str(sources_dir))
    for module in ("slack", "slack._run", "slack_source"):
        monkeypatch.delitem(sys.modules, module, raising=False)
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt"))
    monkeypatch.chdir(tmp_path)
    raw = tmp_path / "data" / "raw.duckdb"
    raw.parent.mkdir()
    source_config = SimpleNamespace(config={"access_token": "x", "channel_ids": ""}, schema_name="raw_slack")

    pipeline, _ = importlib.import_module("slack._run").run_pipeline("slack_upgrade", source_config, raw)

    assert pipeline.destination.destination_name == "duckdb"
    assert ("raw_slack", "messages") in get_tables(raw)
    assert DuckDBDestination(raw).list_columns("raw_slack", "messages")[:2] == [
        ColumnRef(name="id", data_type="BIGINT"),
        ColumnRef(name="text", data_type="VARCHAR"),
    ]
