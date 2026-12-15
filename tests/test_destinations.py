"""The Destination protocol and its DuckDB (gh-110) and MotherDuck (gh-616) implementations."""

from __future__ import annotations

import copy
import importlib
import importlib.machinery
import importlib.util
import os
import pickle
import secrets
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import duckdb
import pytest

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.core.destination import ColumnRef, Destination, TableRef
from tycoon.core.errors import DestinationError, DestinationUnavailable, IngestionError
from tycoon.core.motherduck import MotherDuckTokenMissing
from tycoon.destinations import DuckDBDestination, MotherDuckDestination, build_destination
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
    def test_a_motherduck_target_is_a_motherduck_destination_without_connecting(self, target, monkeypatch):
        def never_connect(*args, **kwargs):
            raise AssertionError("build_destination must not connect")

        monkeypatch.setattr(duckdb, "connect", never_connect)

        destination = build_destination(target)

        assert isinstance(destination, MotherDuckDestination)
        assert isinstance(destination, Destination)
        assert destination.kind == "motherduck"
        assert destination.target == target

    def test_a_path_with_md_further_in_stays_a_file(self):
        assert isinstance(build_destination("/backups/md:old/raw.duckdb"), DuckDBDestination)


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


# MotherDuck. No test below opens an md: connection: the token-less cases must
# not connect at all, and the others route md: to a local DuckDB file.

_DUCKDB_CONNECT = duckdb.connect


@pytest.fixture
def no_token(monkeypatch):
    monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
    monkeypatch.delenv("motherduck_token", raising=False)


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "not-a-real-token")
    monkeypatch.delenv("motherduck_token", raising=False)


@pytest.fixture
def pyarrow_installed(monkeypatch):
    """dlt's MotherDuck loader needs pyarrow; make ``find_spec`` see it without installing it."""
    if importlib.util.find_spec("pyarrow") is None:
        stub = ModuleType("pyarrow")
        stub.__spec__ = importlib.machinery.ModuleSpec("pyarrow", None)
        monkeypatch.setitem(sys.modules, "pyarrow", stub)


@pytest.fixture
def no_connections(monkeypatch):
    def never_connect(*args, **kwargs):
        raise AssertionError(f"opened a connection: {args}")

    monkeypatch.setattr(duckdb, "connect", never_connect)


@pytest.fixture
def md_on_local_file(tmp_path, monkeypatch):
    """Route md: connections to a real local DuckDB file named ``analytics``.

    A second database is attached on every connection, standing in for the
    other databases a MotherDuck account shows, so catalog scoping is tested.
    Returns the (database, kwargs) of each md: connection opened.
    """
    path = _write_raw(tmp_path / "analytics.duckdb")
    opened: list[tuple[str, dict]] = []

    def connect(database=":memory:", *args, **kwargs):
        if not str(database).lower().startswith(("md:", "motherduck:")):
            return _DUCKDB_CONNECT(database, *args, **kwargs)
        opened.append((database, kwargs))
        con = _DUCKDB_CONNECT(str(path))
        con.execute("ATTACH ':memory:' AS other_db")
        con.execute("CREATE SCHEMA other_db.raw_github")
        con.execute("CREATE TABLE other_db.raw_github.issues AS SELECT 'x' AS elsewhere")
        return con

    monkeypatch.setattr(duckdb, "connect", connect)
    return opened


class TestMotherDuckPing:
    @pytest.mark.parametrize("target", ["md:analytics", "motherduck:analytics"])
    def test_false_without_a_token_and_without_connecting(self, target, no_token, no_connections):
        assert MotherDuckDestination(target).ping() is False

    def test_true_when_the_database_answers(self, token, md_on_local_file):
        assert MotherDuckDestination("md:analytics").ping() is True
        assert md_on_local_file == [("md:analytics", {})]

    def test_a_token_in_the_query_string_is_enough(self, no_token, md_on_local_file):
        assert MotherDuckDestination("md:analytics?motherduck_token=abc").ping() is True

    def test_false_when_the_connection_fails(self, token, monkeypatch):
        def refuse(*args, **kwargs):
            raise duckdb.IOException('Failed to attach: no database/share named "analytics" found')

        monkeypatch.setattr(duckdb, "connect", refuse)

        assert MotherDuckDestination("md:analytics").ping() is False


class TestMotherDuckIntrospection:
    def test_lists_only_this_databases_tables_without_read_only(self, token, md_on_local_file):
        destination = MotherDuckDestination("md:analytics")

        assert destination.list_tables() == [
            TableRef(schema_name="raw_github", name="_dlt_loads"),
            TableRef(schema_name="raw_github", name="_dlt_version"),
            TableRef(schema_name="raw_github", name="issues"),
            TableRef(schema_name="raw_github", name="issues__labels"),
            TableRef(schema_name="raw_slack", name="messages"),
        ]
        assert destination.list_tables("raw_slack") == [TableRef(schema_name="raw_slack", name="messages")]
        # DuckDB refuses read_only for md:, so no read passes it.
        assert all(kwargs == {} for _, kwargs in md_on_local_file)

    def test_lists_only_this_databases_columns(self, token, md_on_local_file):
        assert MotherDuckDestination("md:analytics").list_columns("raw_github", "issues") == [
            ColumnRef(name="id", data_type="INTEGER"),
            ColumnRef(name="state", data_type="VARCHAR"),
        ]

    def test_ping_and_reads_share_one_connection(self, token, md_on_local_file):
        destination = MotherDuckDestination("md:analytics")

        assert destination.ping() is True
        destination.list_tables("raw_github")
        for table in ("issues", "_dlt_loads", "_dlt_version"):
            destination.list_columns("raw_github", table)

        assert md_on_local_file == [("md:analytics", {})]

    def test_a_failed_read_drops_the_connection_and_the_next_read_opens_a_fresh_one(self, token, tmp_path, monkeypatch):
        path = _write_raw(tmp_path / "analytics.duckdb")
        opened: list[duckdb.DuckDBPyConnection] = []

        def connect(database=":memory:", *args, **kwargs):
            con = _DUCKDB_CONNECT(str(path))
            opened.append(con)
            return con

        monkeypatch.setattr(duckdb, "connect", connect)
        destination = MotherDuckDestination("md:analytics")
        destination.list_tables()
        opened[0].close()  # the network dropped it

        with pytest.raises(DestinationError):
            destination.list_tables()
        assert destination.list_columns("raw_slack", "messages") == [ColumnRef(name="text", data_type="VARCHAR")]
        assert len(opened) == 2

    def test_a_read_that_fails_on_an_open_connection_closes_it(self, token, monkeypatch):
        class FailingConnection:
            closed = False

            def execute(self, *args, **kwargs):
                raise duckdb.IOException("Connection reset by peer")

            def close(self):
                self.closed = True

        opened: list[FailingConnection] = []

        def connect(database=":memory:", *args, **kwargs):
            opened.append(FailingConnection())
            return opened[-1]

        monkeypatch.setattr(duckdb, "connect", connect)
        destination = MotherDuckDestination("md:analytics")

        with pytest.raises(DestinationError):
            destination.list_tables()
        with pytest.raises(DestinationError):
            destination.list_tables()

        assert [con.closed for con in opened] == [True, True]

    def test_close_closes_the_shared_connection_and_the_next_read_reopens(self, token, md_on_local_file):
        destination = MotherDuckDestination("md:analytics")
        destination.list_tables()
        destination.close()
        destination.close()  # closing twice is harmless

        assert destination.list_columns("raw_slack", "messages") == [ColumnRef(name="text", data_type="VARCHAR")]
        assert md_on_local_file == [("md:analytics", {}), ("md:analytics", {})]

    @pytest.mark.parametrize(
        "read", [lambda d: d.list_tables(), lambda d: d.list_columns("raw_github", "issues")], ids=["tables", "columns"]
    )
    def test_no_token_is_unavailable_without_connecting(self, read, no_token, no_connections):
        with pytest.raises(MotherDuckTokenMissing) as raised:
            read(MotherDuckDestination("md:analytics?attach_mode=single"))

        assert isinstance(raised.value, DestinationUnavailable)
        assert raised.value.code == "motherduck.token_missing"
        assert str(raised.value) == "No MotherDuck token for md:analytics: export MOTHERDUCK_TOKEN and run again."

    def test_a_failed_read_is_a_destination_error_with_the_token_hidden(self, no_token, monkeypatch):
        def refuse(*args, **kwargs):
            raise duckdb.IOException("Failed to connect to md:analytics?motherduck_token=sekrit-123")

        monkeypatch.setattr(duckdb, "connect", refuse)

        with pytest.raises(DestinationError) as raised:
            MotherDuckDestination("md:analytics?motherduck_token=sekrit-123").list_tables()

        assert not isinstance(raised.value, DestinationUnavailable)
        assert "md:analytics" in str(raised.value)
        assert "sekrit-123" not in str(raised.value)
        assert isinstance(raised.value.__cause__, duckdb.Error)


class TestMotherDuckDltDestination:
    @pytest.mark.parametrize("target", ["md:x", "motherduck:x", "MD:x"])
    def test_dlt_gets_md_credentials(self, target, token, pyarrow_installed):
        dlt_destination = build_destination(target).dlt_destination()

        assert dlt_destination.destination_name == "motherduck"
        assert dlt_destination.config_params["credentials"] == "md:x"

    def test_no_token_raises_before_dlt_is_asked(self, no_token, pyarrow_installed):
        with pytest.raises(MotherDuckTokenMissing):
            MotherDuckDestination("md:x").dlt_destination()

    def test_missing_pyarrow_names_the_extra(self, token, monkeypatch):
        monkeypatch.setitem(sys.modules, "pyarrow", None)

        with pytest.raises(DestinationError) as raised:
            MotherDuckDestination("md:x").dlt_destination()

        assert "pip install 'database-tycoon[motherduck]'" in str(raised.value)
        assert raised.value.fix


class TestRawDestinationMessagesAreUnchanged:
    """What an existing MotherDuck project sees from ingestion, word for word."""

    def test_missing_token(self, no_token):
        with pytest.raises(IngestionError) as raised:
            raw_destination("md:x")

        assert str(raised.value) == (
            "database.raw is MotherDuck, but MOTHERDUCK_TOKEN is not set in the environment. Export it in the "
            "shell that runs tycoon, then run again: tycoon does not read .env files, and a token that is only "
            "in .dlt/secrets.toml is not used. Create a token at app.motherduck.com."
        )
        assert isinstance(raised.value.__cause__, MotherDuckTokenMissing)

    def test_missing_pyarrow(self, token, monkeypatch):
        monkeypatch.setitem(sys.modules, "pyarrow", None)

        with pytest.raises(IngestionError) as raised:
            raw_destination("motherduck:x")

        assert str(raised.value) == (
            "Loading into MotherDuck needs pyarrow, which tycoon does not install by default. "
            "Install the motherduck extra into the environment tycoon runs in "
            "(pip install 'database-tycoon[motherduck]') and run again."
        )


class TestUpgradeFromA025MotherDuckProject:
    """A project tycoon 0.2.5 created with a MotherDuck raw database, in either spelling.

    The shared project factory writes a local raw file only, so this
    ``tycoon.yml`` is written out in the shape 0.2.5's ``init`` gives it.
    """

    @pytest.fixture(params=["md:t_raw", "motherduck:t_raw"])
    def project(self, request, tmp_path, monkeypatch):
        (tmp_path / "tycoon.yml").write_text(
            f"name: t\ndatabase:\n  raw: '{request.param}'\n  warehouse: 'md:t'\n"
            "sources:\n  s:\n    type: rest_api\n    schema: raw_s\n"
        )
        monkeypatch.chdir(tmp_path)
        return tmp_path

    def test_sources_run_without_a_token_prints_the_same_line(self, project, no_token, monkeypatch, cli_runner):
        from tycoon.cli import app

        md_opened = []

        def connect(database=":memory:", *args, **kwargs):
            if str(database).lower().startswith(("md:", "motherduck:")):
                md_opened.append(database)
                raise duckdb.IOException("blocked: a test must not reach MotherDuck")
            return _DUCKDB_CONNECT(database, *args, **kwargs)

        monkeypatch.setattr(duckdb, "connect", connect)

        result = cli_runner.invoke(app, ["data", "sources", "run", "s"])

        assert md_opened == []
        assert result.exit_code == 1
        assert "database.raw is MotherDuck, but MOTHERDUCK_TOKEN is not set in the environment." in " ".join(
            result.output.split()
        )

    def test_the_runner_hands_dlt_the_same_motherduck_destination(self, project, token, pyarrow_installed):
        from tycoon.config import TycoonConfig

        destination = raw_destination(TycoonConfig(project_root=project).raw_target)

        assert destination.destination_name == "motherduck"
        assert destination.config_params["credentials"] == "md:t_raw"


def test_motherduck_token_missing_is_a_destination_unavailable():
    exc = MotherDuckTokenMissing("md:x")

    assert isinstance(exc, DestinationUnavailable)
    assert isinstance(exc, RuntimeError)
    assert exc.code == "motherduck.token_missing"


@pytest.mark.parametrize("clone", [pickle.loads, copy.copy, copy.deepcopy], ids=["pickle", "copy", "deepcopy"])
def test_motherduck_token_missing_survives_pickling_and_copying(clone):
    original = MotherDuckTokenMissing("md:db?motherduck_token=${MD}")
    sent = pickle.dumps(original) if clone is pickle.loads else original

    result = clone(sent)

    assert type(result) is MotherDuckTokenMissing
    assert str(result) == str(original)
    assert result.message == original.message
    assert result.target == "md:db"
    assert result.fix == original.fix


def test_only_the_adapter_builds_dlts_motherduck_destination():
    src = Path(__file__).resolve().parents[1] / "src" / "tycoon"
    callers = sorted(
        str(path.relative_to(src)) for path in src.rglob("*.py") if "dlt.destinations.motherduck(" in path.read_text()
    )

    assert callers == ["destinations/motherduck.py"]


def test_only_the_adapter_builds_dlts_duckdb_destination():
    src = Path(__file__).resolve().parents[1] / "src" / "tycoon"
    callers = sorted(
        str(path.relative_to(src)) for path in src.rglob("*.py") if "dlt.destinations.duckdb(" in path.read_text()
    )

    assert callers == ["destinations/duckdb.py"]


@pytest.mark.e2e
@pytest.mark.skipif(not os.environ.get("MOTHERDUCK_TOKEN"), reason="MOTHERDUCK_TOKEN not set")
def test_ping_reaches_a_real_motherduck_account():
    assert MotherDuckDestination("md:").ping() is True
    assert MotherDuckDestination(f"md:tycoon_e2e_missing_{secrets.token_hex(4)}").ping() is False
