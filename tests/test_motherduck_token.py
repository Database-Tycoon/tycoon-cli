"""Commands refuse an md: target with no token instead of starting a browser sign-in (#460).

Every test points ``HOME`` at a temporary directory and clears both token
variables, so the developer's own ``~/.duckdb/motherduck_token`` and
environment are never read, and ``duckdb.connect`` on an ``md:`` target is
faked or forbidden: nothing here reaches MotherDuck.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest
import typer

import tycoon.config
import tycoon.project
from tycoon import motherduck
from tycoon.cli import app
from tycoon.core import motherduck as core
from tycoon.core.motherduck import MotherDuckTokenMissing
from tycoon.motherduck import has_motherduck_token, missing_token_message, require_motherduck_token


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    """An empty HOME and no token in the environment."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
    monkeypatch.delenv("motherduck_token", raising=False)
    monkeypatch.delenv("MD_PROD_TOKEN", raising=False)
    return home


def _store_token(home: Path, content: str = "stored-token\n") -> Path:
    path = home / ".duckdb" / "motherduck_token"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def _flat(output: str) -> str:
    return " ".join(output.split())


class TestHasMotherDuckToken:
    def test_nothing_available(self, home):
        assert not has_motherduck_token("md:x")

    @pytest.mark.parametrize("name", ["MOTHERDUCK_TOKEN", "motherduck_token"])
    def test_environment_variable(self, home, monkeypatch, name):
        monkeypatch.setenv(name, "env-token")
        assert has_motherduck_token("md:x")

    def test_blank_environment_variable_is_not_a_token(self, home, monkeypatch):
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "  ")
        assert not has_motherduck_token("md:x")

    @pytest.mark.parametrize(
        "target",
        [
            "md:x?motherduck_token=abc",
            "motherduck:x?motherduck_token=abc",
            "md:x?attach_mode=single&motherduck_token=abc",
            "md:x?MOTHERDUCK_TOKEN=abc",
        ],
    )
    def test_token_in_the_connection_string(self, home, target):
        assert has_motherduck_token(target)

    @pytest.mark.parametrize("target", ["md:x?motherduck_token=", "md:x?motherduck_token=&a=b", "md:motherduck_token"])
    def test_empty_or_misplaced_token_in_the_string_is_not_a_token(self, home, target):
        assert not has_motherduck_token(target)

    def test_stored_token_file_is_not_a_token(self, home):
        # DuckDB 1.5.4 still opens the browser sign-in with only this file present.
        _store_token(home)
        assert not has_motherduck_token("md:x")

    @pytest.mark.parametrize(
        "target",
        [
            "md:x?motherduck_token=${MOTHERDUCK_TOKEN}",
            "md:x?attach_mode=single&motherduck_token=${MD_PROD_TOKEN}",
            "md:x?motherduck_token=${MD_PROD_TOKEN:-}",
            "md:x?motherduck_token=${MD:x}",
        ],
    )
    def test_unexpanded_variable_reference_is_not_a_token(self, home, target):
        # #554: an unset ${VAR} is left in place, and DuckDB would send it as the token.
        assert not has_motherduck_token(target)

    def test_reference_to_a_set_variable_left_unexpanded_is_not_a_token(self, home, monkeypatch):
        monkeypatch.setenv("MD_PROD_TOKEN", "prod-token")
        assert not has_motherduck_token("md:x?motherduck_token=${MD_PROD_TOKEN}")

    def test_environment_token_still_counts_beside_an_unexpanded_reference(self, home, monkeypatch):
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "env-token")
        assert has_motherduck_token("md:x?motherduck_token=${MOTHERDUCK_TOKEN}")


class TestUnexpandedReferenceMessage:
    # The reference is named as not expanded, never as the variable to export: on paths that
    # do not interpolate, exporting it changes nothing, while MOTHERDUCK_TOKEN always works.
    @pytest.mark.parametrize("set_variable", [False, True])
    def test_message_names_the_reference_and_offers_motherduck_token(self, home, monkeypatch, set_variable):
        if set_variable:
            monkeypatch.setenv("MD_PROD_TOKEN", "prod-token")
        message = missing_token_message("md:x?attach_mode=single&motherduck_token=${MD_PROD_TOKEN}")
        assert message == (
            "No MotherDuck token for md:x: motherduck_token holds ${MD_PROD_TOKEN}, which was not expanded; "
            "export MOTHERDUCK_TOKEN and run again."
        )

    @pytest.mark.parametrize(
        "target",
        [
            "md:x?motherduck_token=${MD:-fake-default-token}",
            "md:x?motherduck_token=${MD:fake-default-token}",
        ],
    )
    def test_message_names_only_the_variable_never_the_default(self, home, target):
        # A default can be the token itself, so only ${MD} is printed.
        message = missing_token_message(target)
        assert "fake-default-token" not in message
        assert message == (
            "No MotherDuck token for md:x: motherduck_token holds ${MD}, which was not expanded; "
            "export MOTHERDUCK_TOKEN and run again."
        )

    def test_reference_with_no_variable_name_is_shown_without_its_text(self, home):
        message = missing_token_message("md:x?motherduck_token=${:-fake-default-token}")
        assert "fake-default-token" not in message
        assert "motherduck_token holds ${...}, which was not expanded" in message

    def test_error_fix_is_motherduck_token(self, home):
        exc = MotherDuckTokenMissing("md:x?motherduck_token=${MD_PROD_TOKEN}")
        assert exc.fix == "export MOTHERDUCK_TOKEN and run again"
        assert "${MD_PROD_TOKEN}, which was not expanded" in exc.message

    @pytest.mark.parametrize(
        "source",
        [
            "md:x",
            "md:x?motherduck_token=",
            "md:x?motherduck_token=${MOTHERDUCK_TOKEN}",
            "md:x?attach_mode=single&motherduck_token=${MD:x}",
            "md:x?motherduck_token=${MD:-fake-default-token}",
            "md:x?motherduck_token=${:-fake-default-token}",
        ],
    )
    def test_city_copy_gives_the_same_message(self, home, source):
        # tycoon_city keeps its own copy of the check; this catches the two drifting apart.
        from tycoon_city.catalog.errors import CatalogError
        from tycoon_city.export.build import require_motherduck_token as require_in_city

        with pytest.raises(CatalogError) as exc:
            require_in_city(source)
        assert str(exc.value) == missing_token_message(source)


class TestRequireMotherDuckToken:
    @pytest.mark.parametrize(
        "target", ["data/warehouse.duckdb", "/abs/md:backup/warehouse.duckdb", "C:\\data\\w.duckdb", ":memory:"]
    )
    def test_local_targets_never_reach_the_lookup(self, home, monkeypatch, target):
        def forbidden(_target: str) -> bool:
            raise AssertionError("a local target must not look for a MotherDuck token")

        monkeypatch.setattr(motherduck, "has_motherduck_token", forbidden)
        require_motherduck_token(target)

    @pytest.mark.parametrize("target", ["md:x", "motherduck:x", "MD:x"])
    def test_motherduck_target_without_a_token_exits_1(self, home, target, capsys):
        with pytest.raises(typer.Exit) as exc:
            require_motherduck_token(target)
        assert exc.value.exit_code == 1
        assert "MOTHERDUCK_TOKEN" in _flat(capsys.readouterr().err)

    def test_motherduck_target_with_a_token_returns(self, home, monkeypatch):
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "env-token")
        require_motherduck_token("md:x")

    def test_message_is_one_line_and_drops_the_query_string(self):
        message = missing_token_message("md:x?attach_mode=single")
        assert "\n" not in message
        assert "md:x" in message
        assert "attach_mode" not in message
        assert "MOTHERDUCK_TOKEN" in message


_IMPORT_PROBE = """
import json, sys
before = set(sys.modules)
import tycoon.core.motherduck
print(json.dumps(sorted(set(sys.modules) - before)))
"""


class TestCoreModule:
    def test_import_loads_only_the_standard_library(self, tmp_path):
        env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
        result = subprocess.run(
            [sys.executable, "-c", _IMPORT_PROBE], capture_output=True, text=True, env=env, cwd=tmp_path, check=True
        )
        loaded = set(json.loads(result.stdout))
        assert not loaded & {"tycoon.config", "typer", "rich", "pydantic"}
        own = {"tycoon", "tycoon.core", "tycoon.core.errors", "tycoon.core.motherduck"}
        third_party = {m for m in loaded - own if m.split(".")[0] not in sys.stdlib_module_names}
        assert third_party == set()

    @pytest.mark.parametrize(
        ("module", "names"),
        [
            (tycoon.project, ["MOTHERDUCK_PREFIX", "is_motherduck"]),
            (tycoon.config, ["MOTHERDUCK_PREFIX", "is_motherduck", "display_target", "redact_secrets"]),
            (motherduck, ["TOKEN_ENV", "has_motherduck_token", "missing_token_message"]),
        ],
    )
    def test_existing_import_paths_still_resolve(self, module, names):
        for name in names:
            assert getattr(module, name) is getattr(core, name)

    @pytest.mark.parametrize(
        ("target", "expected"),
        [("md:x", True), ("MotherDuck:x", True), ("data/md:x.duckdb", False), (":memory:", False)],
    )
    def test_is_motherduck(self, target, expected):
        assert core.is_motherduck(target) is expected

    @pytest.mark.parametrize(
        ("target", "shown"),
        [("md:x?motherduck_token=abc", "md:x"), ("data/w.duckdb?x=1", "data/w.duckdb?x=1")],
    )
    def test_display_target(self, target, shown):
        assert core.display_target(target) == shown

    def test_redact_secrets(self):
        text = "Catalog Error opening md:x?motherduck_token=abc then SET motherduck_token = 'def'"
        assert core.redact_secrets(text) == "Catalog Error opening md:x then SET motherduck_token = '***'"

    def test_token_missing_error_carries_message_and_fix(self):
        exc = MotherDuckTokenMissing("md:x?attach_mode=single")
        assert exc.target == "md:x"
        assert exc.message == missing_token_message("md:x?attach_mode=single") == str(exc)
        assert exc.fix == "export MOTHERDUCK_TOKEN and run again"
        assert "attach_mode" not in str(exc)


def _project(tmp_path: Path, monkeypatch, warehouse: str = "data/warehouse.duckdb", raw: str = "data/raw.duckdb"):
    root = tmp_path / "project"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "test"\n')
    (root / "tycoon.yml").write_text(
        f"name: test\nsources: {{}}\ndatabase:\n  warehouse: '{warehouse}'\n  raw: '{raw}'\n"
    )
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def connects(monkeypatch) -> list[str]:
    """Record every duckdb.connect; an md: target gets an in-memory database instead of MotherDuck."""
    calls: list[str] = []
    real_connect = duckdb.connect

    def fake_connect(database: str = ":memory:", **kwargs):
        calls.append(str(database))
        if str(database).lower().startswith(("md:", "motherduck:")):
            return real_connect(":memory:")
        return real_connect(database, **kwargs)

    monkeypatch.setattr(duckdb, "connect", fake_connect)
    return calls


def _md_calls(calls: list[str]) -> list[str]:
    return [c for c in calls if c.lower().startswith(("md:", "motherduck:"))]


class TestDataQuery:
    @pytest.mark.parametrize(
        ("args", "warehouse", "raw"),
        [
            ([], "md:x", "data/raw.duckdb"),
            ([], "motherduck:x", "data/raw.duckdb"),
            (["--raw"], "data/warehouse.duckdb", "md:x_raw"),
        ],
    )
    def test_no_token_exits_1_without_connecting(
        self, tmp_path, monkeypatch, home, connects, cli_runner, args, warehouse, raw
    ):
        _project(tmp_path, monkeypatch, warehouse=warehouse, raw=raw)
        result = cli_runner.invoke(app, ["data", "query", *args, "SELECT 1"])
        assert result.exit_code == 1
        assert "MOTHERDUCK_TOKEN" in _flat(result.output)
        assert connects == []

    def test_token_in_environment_connects(self, tmp_path, monkeypatch, home, connects, cli_runner):
        _project(tmp_path, monkeypatch, warehouse="md:x")
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "env-token")
        result = cli_runner.invoke(app, ["data", "query", "SELECT 1"])
        assert result.exit_code == 0, result.output
        assert connects == ["md:x"]

    def test_token_in_connection_string_connects(self, tmp_path, monkeypatch, home, connects, cli_runner):
        _project(tmp_path, monkeypatch, warehouse="md:x?motherduck_token=abc")
        result = cli_runner.invoke(app, ["data", "query", "SELECT 1"])
        assert result.exit_code == 0, result.output
        assert connects == ["md:x?motherduck_token=abc"]

    def test_stored_token_file_alone_exits_1_without_connecting(
        self, tmp_path, monkeypatch, home, connects, cli_runner
    ):
        _project(tmp_path, monkeypatch, warehouse="md:x")
        _store_token(home)
        result = cli_runner.invoke(app, ["data", "query", "SELECT 1"])
        assert result.exit_code == 1
        assert "No MotherDuck token for" in _flat(result.output)
        assert connects == []

    def test_local_warehouse_needs_no_token(self, tmp_path, monkeypatch, home, connects, cli_runner):
        root = _project(tmp_path, monkeypatch)
        (root / "data").mkdir()
        duckdb.connect(str(root / "data" / "warehouse.duckdb")).close()
        connects.clear()
        result = cli_runner.invoke(app, ["data", "query", "SELECT 1"])
        assert result.exit_code == 0, result.output
        assert connects == [str(root / "data" / "warehouse.duckdb")]


class TestDataSchema:
    @pytest.mark.parametrize(
        ("warehouse", "raw"),
        [("md:x", "data/raw.duckdb"), ("data/warehouse.duckdb", "md:x_raw"), ("md:x", "md:x_raw")],
    )
    def test_no_token_exits_1_without_connecting(
        self, tmp_path, monkeypatch, home, connects, cli_runner, warehouse, raw
    ):
        _project(tmp_path, monkeypatch, warehouse=warehouse, raw=raw)
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 1
        assert "MOTHERDUCK_TOKEN" in _flat(result.output)
        assert _md_calls(connects) == []

    def test_local_project_needs_no_token(self, tmp_path, monkeypatch, home, connects, cli_runner):
        _project(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.output
        assert _md_calls(connects) == []


class TestDataSync:
    @pytest.fixture
    def synced(self, tmp_path, monkeypatch) -> list[list[str]]:
        """Run from a project directory and record what sync_to_local was asked to copy, without running it."""
        root = tmp_path / "sync_project"
        root.mkdir()
        (root / "tycoon.yml").write_text(
            "name: test\nsources: {}\ndatabase:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\n"
            "sync:\n  to: data/snapshot.duckdb\n  sources:\n    - from: 'md:prod'\n"
        )
        monkeypatch.chdir(root)
        calls: list[list[str]] = []

        def fake_sync(sources, to, mode="replace"):
            from tycoon.sync import SyncResult

            calls.append([s.from_ for s in sources])
            return SyncResult(dest=to)

        monkeypatch.setattr("tycoon.commands.sync_cmd.sync_to_local", fake_sync)
        return calls

    @pytest.mark.parametrize("source", ["md:prod", "motherduck:prod"])
    def test_no_token_exits_1_before_syncing(self, home, connects, synced, cli_runner, tmp_path, source):
        result = cli_runner.invoke(
            app, ["data", "sync", "--from", str(tmp_path / "local.duckdb"), "--from", source, "--to", "snap.duckdb"]
        )
        assert result.exit_code == 1
        assert "MOTHERDUCK_TOKEN" in _flat(result.output)
        assert synced == []
        assert connects == []

    def test_no_token_with_sources_from_tycoon_yml_exits_1(self, home, connects, synced, cli_runner):
        result = cli_runner.invoke(app, ["data", "sync"])
        assert result.exit_code == 1
        assert "MOTHERDUCK_TOKEN" in _flat(result.output)
        assert synced == []

    def test_env_token_lets_an_existing_sync_block_run(self, home, monkeypatch, synced, cli_runner):
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "env-token")
        result = cli_runner.invoke(app, ["data", "sync"])
        assert result.exit_code == 0, result.output
        assert synced == [["md:prod"]]

    def test_token_in_the_source_string_is_enough(self, home, synced, cli_runner):
        result = cli_runner.invoke(app, ["data", "sync", "--from", "md:prod?motherduck_token=abc", "--to", "s.duckdb"])
        assert result.exit_code == 0, result.output
        assert synced == [["md:prod?motherduck_token=abc"]]

    def test_local_source_needs_no_token(self, home, synced, cli_runner, tmp_path):
        result = cli_runner.invoke(app, ["data", "sync", "--from", str(tmp_path / "a.duckdb"), "--to", "s.duckdb"])
        assert result.exit_code == 0, result.output
        assert synced == [[str(tmp_path / "a.duckdb")]]


# A tycoon.yml as tycoon 0.2.x wrote it: no schema_version and no metadata block.
_OLD_SHAPE_WITH_TOKEN_REFERENCE = """\
name: legacy
sources: {}
database:
  raw: data/raw.duckdb
  warehouse: data/warehouse.duckdb
sync:
  to: data/snapshot.duckdb
  sources:
    - from: 'md:prod?motherduck_token=${MD_PROD_TOKEN}'
"""


class TestUpgradedProjectWithATokenReference:
    @pytest.fixture
    def legacy_root(self, tmp_path, monkeypatch) -> Path:
        root = tmp_path / "legacy"
        root.mkdir()
        (root / "tycoon.yml").write_text(_OLD_SHAPE_WITH_TOKEN_REFERENCE)
        monkeypatch.chdir(root)
        return root

    def test_unset_variable_exits_1_naming_it_without_connecting(self, home, legacy_root, connects, cli_runner):
        result = cli_runner.invoke(app, ["data", "sync"])
        assert result.exit_code == 1
        output = _flat(result.output)
        assert "${MD_PROD_TOKEN}, which was not expanded" in output
        assert "export MOTHERDUCK_TOKEN" in output
        assert connects == []

    def test_reference_on_the_command_line_is_refused_even_when_set(
        self, home, legacy_root, monkeypatch, connects, cli_runner
    ):
        # --from is never interpolated, so exporting the variable does not make it a token.
        monkeypatch.setenv("MD_PROD_TOKEN", "prod-token")
        result = cli_runner.invoke(
            app, ["data", "sync", "--from", "md:prod?motherduck_token=${MD_PROD_TOKEN}", "--to", "s.duckdb"]
        )
        assert result.exit_code == 1
        output = _flat(result.output)
        assert "${MD_PROD_TOKEN}, which was not expanded" in output
        assert "export MOTHERDUCK_TOKEN" in output
        assert connects == []

    def test_set_variable_is_expanded_into_a_token(self, home, legacy_root, monkeypatch):
        monkeypatch.setenv("MD_PROD_TOKEN", "prod-token")
        project = tycoon.project.load_project(legacy_root)
        source = project.sync.sources[0].from_
        assert source == "md:prod?motherduck_token=prod-token"
        assert has_motherduck_token(source)
