"""The city refuses an md: catalog with no token instead of starting a browser sign-in (#460).

HOME points at a temporary directory and both token variables are cleared, so
the developer's own token is never read, and `duckdb.connect` is replaced by a
function that fails the test: nothing here reaches MotherDuck.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.cli import app
from tycoon_city import webserve
from tycoon_city.catalog.errors import CatalogError
from tycoon_city.export import build
from tycoon_city.export.build import build_city, require_motherduck_token
from tycoon_city.export.cli import main as export_main


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("MOTHERDUCK_TOKEN", raising=False)
    monkeypatch.delenv("motherduck_token", raising=False)
    monkeypatch.delenv("MD_PROD_TOKEN", raising=False)
    return home


@pytest.fixture
def no_connect(monkeypatch) -> list[str]:
    return _forbid_connect(monkeypatch)


def _forbid_connect(monkeypatch) -> list[str]:
    """Fail any `duckdb.connect` from here on. Called directly by tests that
    build a project first, since writing its warehouse file connects."""
    calls: list[str] = []

    def forbidden(database=":memory:", *args, **kwargs):
        calls.append(str(database))
        raise AssertionError(f"duckdb.connect({database!r}) must not run")

    monkeypatch.setattr(duckdb, "connect", forbidden)
    return calls


def _store_token(home: Path, content: str = "stored-token\n") -> None:
    path = home / ".duckdb" / "motherduck_token"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


class TestRequireMotherDuckToken:
    @pytest.mark.parametrize("source", ["md:my_db", "motherduck:my_db", "MD:my_db", "MotherDuck:my_db"])
    def test_no_token_raises_naming_the_variable(self, home, source):
        with pytest.raises(CatalogError, match="MOTHERDUCK_TOKEN"):
            require_motherduck_token(source)

    def test_motherduck_prefix_with_a_token_in_the_string(self, home):
        require_motherduck_token("motherduck:my_db?motherduck_token=abc")

    def test_message_drops_the_query_string(self, home):
        with pytest.raises(CatalogError) as exc:
            require_motherduck_token("md:my_db?attach_mode=single")
        assert "attach_mode" not in str(exc.value)
        assert "md:my_db" in str(exc.value)

    @pytest.mark.parametrize("name", ["MOTHERDUCK_TOKEN", "motherduck_token"])
    def test_environment_token(self, home, monkeypatch, name):
        monkeypatch.setenv(name, "env-token")
        require_motherduck_token("md:my_db")

    def test_token_in_the_connection_string(self, home):
        require_motherduck_token("md:my_db?motherduck_token=abc")

    def test_empty_token_in_the_connection_string_is_not_a_token(self, home):
        with pytest.raises(CatalogError):
            require_motherduck_token("md:my_db?motherduck_token=")

    def test_stored_token_file_is_not_a_token(self, home):
        # DuckDB 1.5.4 still opens the browser sign-in with only this file present.
        _store_token(home)
        with pytest.raises(CatalogError, match="MOTHERDUCK_TOKEN"):
            require_motherduck_token("md:my_db")

    @pytest.mark.parametrize("source", ["/tmp/warehouse.duckdb", "/abs/md:backup/w.duckdb", "demo_project"])
    def test_local_sources_never_reach_the_lookup(self, home, monkeypatch, source):
        def forbidden(_source: str) -> bool:
            raise AssertionError("a local source must not look for a MotherDuck token")

        monkeypatch.setattr(build, "_has_motherduck_token", forbidden)
        require_motherduck_token(source)
        require_motherduck_token(Path(source))


class TestUnexpandedTokenReference:
    """#554: a `${...}` the city never expands is not a token, and the error names it."""

    @pytest.fixture(autouse=True)
    def _no_prod_token(self, monkeypatch):
        monkeypatch.delenv("MD_PROD_TOKEN", raising=False)

    @pytest.mark.parametrize(
        ("source", "reference"),
        [
            ("md:my_db?motherduck_token=${MOTHERDUCK_TOKEN}", "${MOTHERDUCK_TOKEN}"),
            ("md:my_db?attach_mode=single&motherduck_token=${MD_PROD_TOKEN}", "${MD_PROD_TOKEN}"),
            ("md:my_db?motherduck_token=${MD:x}", "${MD}"),
            ("md:my_db?motherduck_token=${MD:-fake-default-token}", "${MD}"),
            ("md:my_db?motherduck_token=${:-fake-default-token}", "${...}"),
        ],
    )
    def test_unset_variable_is_refused_naming_the_reference(self, home, source, reference):
        with pytest.raises(CatalogError) as exc:
            require_motherduck_token(source)
        assert str(exc.value) == (
            f"No MotherDuck token for md:my_db: motherduck_token holds {reference}, which was not expanded; "
            "export MOTHERDUCK_TOKEN and run again."
        )

    def test_default_value_is_never_printed(self, home):
        # A `${VAR:-default}` default can be the token itself.
        with pytest.raises(CatalogError) as exc:
            require_motherduck_token("md:my_db?motherduck_token=${MD:-fake-default-token}")
        assert "fake-default-token" not in str(exc.value)

    def test_set_variable_is_still_refused(self, home, monkeypatch):
        # The city does not expand a source given on the command line, so DuckDB would get the literal text.
        monkeypatch.setenv("MD_PROD_TOKEN", "prod-token")
        with pytest.raises(CatalogError, match="which was not expanded; export MOTHERDUCK_TOKEN and run again"):
            require_motherduck_token("md:my_db?motherduck_token=${MD_PROD_TOKEN}")

    def test_set_environment_token_passes(self, home, monkeypatch):
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "env-token")
        require_motherduck_token("md:my_db?motherduck_token=${MOTHERDUCK_TOKEN}")

    def test_export_exits_1_naming_the_reference_before_connecting(self, home, no_connect, tmp_path, capsys):
        source = "md:my_db?motherduck_token=${MD_PROD_TOKEN}"
        assert export_main([source, str(tmp_path / "out")]) == 1
        assert "${MD_PROD_TOKEN}, which was not expanded" in capsys.readouterr().err
        assert no_connect == []


def test_build_city_refuses_before_connecting(home, no_connect):
    with pytest.raises(CatalogError, match="MOTHERDUCK_TOKEN"):
        build_city("md:my_db", style_rules=[])
    assert no_connect == []


def test_export_exits_1_before_connecting(home, no_connect, tmp_path, capsys):
    assert export_main(["md:my_db", str(tmp_path / "out")]) == 1
    assert "MOTHERDUCK_TOKEN" in capsys.readouterr().err
    assert no_connect == []


class TestRunServer:
    def _run(self, monkeypatch, tmp_path: Path, db_path: str) -> list[str]:
        served: list[str] = []
        monkeypatch.setattr(webserve, "serve", lambda db, *args, **kwargs: served.append(db))
        dist = tmp_path / "dist"
        dist.mkdir()
        code = webserve.run_server(db_path=db_path, dist=dist, theme="default", pricing=None, port=0, host="127.0.0.1")
        return [str(code), *served]

    @pytest.mark.parametrize("source", ["md:my_db", "motherduck:my_db", "MD:my_db"])
    def test_no_token_exits_1_and_never_serves(self, home, no_connect, monkeypatch, tmp_path, capsys, source):
        assert self._run(monkeypatch, tmp_path, source) == ["1"]
        err = capsys.readouterr().err
        assert "MOTHERDUCK_TOKEN" in err
        assert len(err.strip().splitlines()) == 1
        assert no_connect == []

    def test_stored_token_file_alone_exits_1_and_never_serves(self, home, no_connect, monkeypatch, tmp_path):
        _store_token(home)
        assert self._run(monkeypatch, tmp_path, "md:my_db") == ["1"]
        assert no_connect == []

    def test_environment_token_serves(self, home, no_connect, monkeypatch, tmp_path):
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "env-token")
        assert self._run(monkeypatch, tmp_path, "md:my_db") == ["0", "md:my_db"]

    def test_local_file_needs_no_token(self, home, no_connect, monkeypatch, tmp_path):
        assert self._run(monkeypatch, tmp_path, str(tmp_path / "w.duckdb")) == ["0", str(tmp_path / "w.duckdb")]


# ---------------------------------------------------------------------------
# A token in the connection string never reaches what the city prints (gh-510)
# ---------------------------------------------------------------------------

_SECRET = "SEKRET-gh510"
_SOURCE = f"md:analytics?motherduck_token={_SECRET}"


class TestRedactedOutput:
    @pytest.mark.parametrize(
        "text",
        [
            _SOURCE,
            f"Could not open {_SOURCE}&x=1: failed",
            f"SET motherduck_token = '{_SECRET}'",
            "./warehouse.duckdb",
        ],
    )
    def test_redact_matches_tycoons_helper(self, text):
        # tycoon_city doesn't import tycoon at runtime, so it keeps its own copy.
        from tycoon.config import redact_secrets
        from tycoon_city.catalog.loader import redact

        assert redact(text) == redact_secrets(text)
        assert _SECRET not in redact(text)

    def test_open_error_names_the_catalog_without_the_token(self, monkeypatch):
        from tycoon_city.catalog import loader

        def failing_connect(database, *args, **kwargs):
            raise duckdb.IOException(f"Failed to attach '{database}'")

        monkeypatch.setattr(loader.duckdb, "connect", failing_connect)
        with pytest.raises(CatalogError) as info:
            loader.load_catalog(_SOURCE)
        assert _SECRET not in str(info.value)
        assert "md:analytics" in str(info.value)

    def test_project_dir_with_a_tokened_warehouse_drops_the_token(self, monkeypatch, tmp_path):
        from tycoon_city.catalog import loader

        def failing_connect(database, *args, **kwargs):
            raise duckdb.IOException(f"Failed to attach '{database}'")

        monkeypatch.setenv("MOTHERDUCK_TOKEN", _SECRET)
        monkeypatch.setattr(loader.duckdb, "connect", failing_connect)
        (tmp_path / "tycoon.yml").write_text(
            "database:\n  warehouse: md:analytics?motherduck_token=${MOTHERDUCK_TOKEN}\n"
        )
        with pytest.raises(CatalogError) as info:
            loader.load_context(tmp_path)
        assert _SECRET not in str(info.value)
        assert "md:analytics" in str(info.value)
        assert "not found" not in str(info.value)  # #511: it was joined onto the project root

    def test_serving_log_line_drops_the_query_string(self, monkeypatch, tmp_path, caplog):
        class _NoServer:
            def __init__(self, *args, **kwargs):
                pass

            def serve_forever(self):
                return None

        monkeypatch.setattr(webserve, "ThreadingHTTPServer", _NoServer)
        with caplog.at_level("INFO", logger=webserve.logger.name):
            webserve.serve(_SOURCE, tmp_path, "default", 0, "127.0.0.1")
        assert "serving md:analytics" in caplog.text
        assert _SECRET not in caplog.text


# ---------------------------------------------------------------------------
# A tycoon project whose warehouse is on MotherDuck (#511)
# ---------------------------------------------------------------------------


def _md_project(tmp_path: Path, warehouse: str = "md:analytics") -> Path:
    return make_tycoon_project(tmp_path / "fx", warehouse_value=warehouse)


class TestProjectWarehouseToken:
    def test_no_token_raises_naming_the_warehouse(self, home, tmp_path):
        with pytest.raises(CatalogError, match="No MotherDuck token for md:analytics: export MOTHERDUCK_TOKEN"):
            require_motherduck_token(_md_project(tmp_path))

    def test_message_drops_the_query_string(self, home, tmp_path):
        with pytest.raises(CatalogError) as exc:
            require_motherduck_token(_md_project(tmp_path, "motherduck:analytics?attach_mode=single"))
        assert "attach_mode" not in str(exc.value)
        assert "motherduck:analytics" in str(exc.value)

    def test_environment_token(self, home, monkeypatch, tmp_path):
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "env-token")
        require_motherduck_token(_md_project(tmp_path))

    def test_token_in_the_warehouse_string(self, home, tmp_path):
        require_motherduck_token(_md_project(tmp_path, "md:analytics?motherduck_token=abc"))

    def test_local_warehouse_needs_no_token(self, home, tmp_path):
        require_motherduck_token(make_tycoon_project(tmp_path / "fx"))

    def test_unset_reference_in_the_warehouse_is_refused_naming_it(self, home, monkeypatch, tmp_path):
        monkeypatch.delenv("MD_PROD_TOKEN", raising=False)
        with pytest.raises(CatalogError) as exc:
            require_motherduck_token(_md_project(tmp_path, "md:analytics?motherduck_token=${MD_PROD_TOKEN}"))
        assert str(exc.value) == (
            "No MotherDuck token for md:analytics: motherduck_token holds ${MD_PROD_TOKEN}, which was not expanded; "
            "export MOTHERDUCK_TOKEN and run again."
        )

    def test_set_reference_in_the_warehouse_is_expanded_into_a_token(self, home, monkeypatch, tmp_path):
        # Unlike a source on the command line, tycoon.yml has `${VAR}` expanded (but not `${VAR:-default}`).
        monkeypatch.setenv("MD_PROD_TOKEN", "prod-token")
        require_motherduck_token(_md_project(tmp_path, "md:analytics?motherduck_token=${MD_PROD_TOKEN}"))

    def test_a_broken_tycoon_yml_is_left_for_the_loader_to_report(self, home, no_connect, tmp_path):
        (tmp_path / "tycoon.yml").write_text("database: [unclosed\n")
        require_motherduck_token(tmp_path)
        with pytest.raises(CatalogError, match="could not parse"):
            build_city(tmp_path, style_rules=[])
        assert no_connect == []


def test_build_city_refuses_a_motherduck_project_before_connecting(home, monkeypatch, tmp_path):
    root = _md_project(tmp_path)
    connects = _forbid_connect(monkeypatch)
    with pytest.raises(CatalogError, match="MOTHERDUCK_TOKEN"):
        build_city(root, style_rules=[])
    assert connects == []


def test_tycoon_city_in_a_motherduck_project_with_no_token_exits_1_before_serving(
    home, tmp_path, monkeypatch, cli_runner
):
    started: list[tuple] = []

    class _RecordingServer:
        def __init__(self, address, handler):
            started.append(address)

        def serve_forever(self):
            return None

    monkeypatch.setattr(webserve, "ThreadingHTTPServer", _RecordingServer)
    dist = tmp_path / "dist"
    dist.mkdir()
    monkeypatch.chdir(_md_project(tmp_path))
    connects = _forbid_connect(monkeypatch)

    result = cli_runner.invoke(app, ["city", "--dist", str(dist)])

    assert result.exit_code == 1
    assert result.stderr.strip() == "No MotherDuck token for md:analytics: export MOTHERDUCK_TOKEN and run again."
    assert started == []
    assert connects == []


def test_a_motherduck_project_renders_with_manifest_lineage_and_run_history(home, tmp_path, monkeypatch):
    """MotherDuck itself is stood in for by the project's own local warehouse file:
    the connection string must reach `duckdb.connect` whole, and the project's
    manifest and run history must still join onto what it returns."""
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "env-token")
    root = _md_project(tmp_path)
    stand_in = root / "data" / "fx.duckdb"
    real_connect = duckdb.connect
    opened: list[str] = []

    def motherduck_stand_in(database=":memory:", *args, **kwargs):
        if str(database).lower().startswith(("md:", "motherduck:")):
            opened.append(str(database))
            return real_connect(str(stand_in), read_only=True)
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", motherduck_stand_in)

    ctx, _city = build_city(root, style_rules=[])

    assert opened == ["md:analytics"]
    assert ctx.database_name == "analytics"
    assert ctx.dbt_nodes_by_key
    assert ctx.runs is not None
    assert not any("no dbt manifest" in note for note in ctx.notes)
