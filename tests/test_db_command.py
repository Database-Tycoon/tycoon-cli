"""Tests for `tycoon data query`, `tycoon data schema`, and `tycoon data clean`."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

import duckdb
import pytest

from tycoon.cli import app


class TestSchema:
    def test_schema_runs(self, cli_runner):
        """data schema should run even with no databases (shows WARN status)."""
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0
        assert len(result.stdout) > 0

    def test_schema_output_contains_database_labels(self, cli_runner):
        result = cli_runner.invoke(app, ["data", "schema"])
        output = result.stdout
        assert "Raw" in output or "raw" in output or "Warehouse" in output or "warehouse" in output


class TestQuery:
    def test_query_no_database_gives_error(self, cli_runner, tmp_config, monkeypatch):
        """query should fail gracefully when the database file does not exist."""
        monkeypatch.chdir(tmp_config.root)
        if tmp_config.local_db.exists():
            tmp_config.local_db.unlink()

        result = cli_runner.invoke(app, ["data", "query", "SELECT 1"])
        assert result.exit_code != 0
        assert "Database not found" in result.output

    def test_query_with_db_flag(self, cli_runner, tmp_path):
        """--db flag should query a specific DuckDB file."""
        db_path = tmp_path / "test.duckdb"
        con = duckdb.connect(str(db_path))
        con.execute("CREATE TABLE t (id INTEGER, name VARCHAR)")
        con.execute("INSERT INTO t VALUES (1, 'alice'), (2, 'bob')")
        con.close()

        result = cli_runner.invoke(app, ["data", "query", "SELECT * FROM t", "--db", str(db_path)])
        assert result.exit_code == 0
        assert "alice" in result.stdout
        assert "bob" in result.stdout

    def test_query_with_source_flag(self, cli_runner, tmp_path, monkeypatch):
        """--source flag should find the right raw DB by schema introspection."""

        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\n")
        data_dir = tmp_path / "data"
        data_dir.mkdir()

        db_path = data_dir / "my_raw.duckdb"
        con = duckdb.connect(str(db_path))
        con.execute("CREATE SCHEMA raw_myapi")
        con.execute("CREATE TABLE raw_myapi.items (id INTEGER, val VARCHAR)")
        con.execute("INSERT INTO raw_myapi.items VALUES (1, 'hello')")
        con.close()

        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(app, ["data", "query", "SELECT * FROM raw_myapi.items", "--source", "myapi"])
        assert result.exit_code == 0
        assert "hello" in result.stdout


class TestDataHelp:
    def test_data_help_shows_query_schema_clean(self, cli_runner):
        result = cli_runner.invoke(app, ["data", "--help"])
        assert result.exit_code == 0
        assert "query" in result.stdout
        assert "schema" in result.stdout
        assert "clean" in result.stdout

    def test_query_help_shows_source_and_db_flags(self, cli_runner):
        result = cli_runner.invoke(app, ["data", "query", "--help"])
        assert result.exit_code == 0
        assert "--source" in result.stdout
        assert "--db" in result.stdout


class TestCleanMetadataPreservation:
    """tycoon data clean must preserve .tycoon/metadata.duckdb unless --metadata."""

    def _setup(self, tmp_path: Path, monkeypatch):
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\n")
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        meta_dir = tmp_path / ".tycoon"
        meta_dir.mkdir()

        # Seed raw + warehouse + metadata DBs
        raw = data_dir / "raw.duckdb"
        local = data_dir / "warehouse.duckdb"
        meta = meta_dir / "metadata.duckdb"
        for p in (raw, local, meta):
            duckdb.connect(str(p)).close()

        monkeypatch.chdir(tmp_path)
        return raw, local, meta

    def test_clean_all_preserves_metadata_by_default(self, tmp_path, monkeypatch, cli_runner):
        raw, local, meta = self._setup(tmp_path, monkeypatch)
        # Answer "y" to the confirm prompt
        result = cli_runner.invoke(app, ["data", "clean", "--all"], input="y\n")
        assert result.exit_code == 0
        assert not raw.exists()
        assert not local.exists()
        assert meta.exists(), "metadata.duckdb must survive --all by default"

    def test_clean_all_with_metadata_flag_wipes_metadata(self, tmp_path, monkeypatch, cli_runner):
        raw, local, meta = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "clean", "--all", "--metadata"], input="y\n")
        assert result.exit_code == 0
        assert not raw.exists()
        assert not local.exists()
        assert not meta.exists()

    def test_clean_metadata_alone_removes_only_metadata(self, tmp_path, monkeypatch, cli_runner):
        raw, local, meta = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "clean", "--metadata"], input="y\n")
        assert result.exit_code == 0
        assert raw.exists()
        assert local.exists()
        assert not meta.exists()

    def test_clean_help_mentions_metadata(self, cli_runner):
        result = cli_runner.invoke(app, ["data", "clean", "--help"])
        assert result.exit_code == 0
        assert "--metadata" in result.stdout


class TestMotherDuckWarehouse:
    """An ``md:`` warehouse is a DuckDB connection string, never a local file (#70)."""

    def _setup(
        self, tmp_path: Path, monkeypatch, warehouse: str = "md:x", raw: str = "data/raw.duckdb"
    ) -> list[tuple[str, dict]]:

        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text(
            f"name: test\nsources: {{}}\ndatabase:\n  warehouse: '{warehouse}'\n  raw: '{raw}'\n"
        )
        monkeypatch.chdir(tmp_path)
        # The connect is faked, but the token check before it (#460) still looks.
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "not-a-real-token")

        calls: list[tuple[str, dict]] = []
        real_connect = duckdb.connect

        def fake_connect(database: str = ":memory:", **kwargs):
            calls.append((database, kwargs))
            if str(database).startswith("md:"):
                return real_connect(":memory:")
            return real_connect(database, **kwargs)

        monkeypatch.setattr(duckdb, "connect", fake_connect)
        return calls

    def test_query_connects_to_motherduck_url(self, tmp_path, monkeypatch, cli_runner):
        calls = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "query", "SELECT 1"])
        assert result.exit_code == 0, result.stdout
        assert [c[0] for c in calls] == ["md:x"]
        assert "read_only" not in calls[0][1]

    def test_schema_connects_to_motherduck_url(self, tmp_path, monkeypatch, cli_runner):
        calls = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.stdout
        assert "md:x" in [c[0] for c in calls]
        assert not any("md:" in str(c[0]) and c[0] != "md:x" for c in calls)

    def test_clean_all_skips_motherduck_warehouse(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        raw = data_dir / "raw.duckdb"
        raw.write_bytes(b"")
        bogus = tmp_path / "md:x"
        bogus.write_bytes(b"")

        unlinked: list[Path] = []
        real_unlink = Path.unlink

        def tracking_unlink(self: Path, missing_ok: bool = False) -> None:
            unlinked.append(self)
            real_unlink(self, missing_ok=missing_ok)

        monkeypatch.setattr(Path, "unlink", tracking_unlink)

        result = cli_runner.invoke(app, ["data", "clean", "--all"], input="y\n")
        assert result.exit_code == 0, result.stdout
        assert not raw.exists()
        assert bogus.exists()
        assert not any("md:" in str(p) for p in unlinked)
        assert "MotherDuck" in result.stdout

    def test_clean_local_only_deletes_nothing(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        bogus = tmp_path / "md:x"
        bogus.write_bytes(b"")
        result = cli_runner.invoke(app, ["data", "clean", "--local"], input="y\n")
        assert result.exit_code == 0, result.stdout
        assert bogus.exists()
        assert "MotherDuck" in result.stdout

    def test_schema_hides_motherduck_token(self, tmp_path, monkeypatch, cli_runner):
        calls = self._setup(tmp_path, monkeypatch, warehouse="md:x?motherduck_token=SECRET123")
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.stdout
        assert "md:x?motherduck_token=SECRET123" in [c[0] for c in calls]
        assert "SECRET123" not in result.stdout
        assert "motherduck_token" not in result.stdout

    def test_schema_error_hides_motherduck_token(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch, warehouse="md:x?motherduck_token=SECRET123")

        def failing_connect(database: str = ":memory:", **kwargs):
            raise duckdb.IOException(f"can't open '{database}'")

        monkeypatch.setattr(duckdb, "connect", failing_connect)
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.stdout
        assert "WARN" in result.stdout
        assert "SECRET123" not in result.stdout

    def test_clean_warning_hides_motherduck_token(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch, warehouse="md:x?motherduck_token=SECRET123")
        result = cli_runner.invoke(app, ["data", "clean", "--local"], input="y\n")
        assert result.exit_code == 0, result.stdout
        assert "MotherDuck (md:x)" in result.stdout
        assert "SECRET123" not in result.stdout

    def test_clean_all_never_deletes_motherduck_raw(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch, raw="md:x_raw")
        bogus = tmp_path / "md:x_raw"
        bogus.write_bytes(b"")
        result = cli_runner.invoke(app, ["data", "clean", "--all"], input="y\n")
        assert result.exit_code == 0, result.stdout
        assert bogus.exists()
        assert "Raw database is MotherDuck (md:x_raw)" in result.stdout

    def test_schema_labels_motherduck_raw(self, tmp_path, monkeypatch, cli_runner):
        calls = self._setup(tmp_path, monkeypatch, raw="md:x_raw?motherduck_token=SECRET123")
        (tmp_path / "md:x_raw").write_bytes(b"")
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.stdout
        assert "md:x_raw?motherduck_token=SECRET123" in [c[0] for c in calls]
        assert "MotherDuck md:x_raw" in result.stdout
        assert "SECRET123" not in result.stdout

    def test_query_raw_connects_to_motherduck_url(self, tmp_path, monkeypatch, cli_runner):
        calls = self._setup(tmp_path, monkeypatch, raw="md:x_raw")
        result = cli_runner.invoke(app, ["data", "query", "--raw", "SELECT 1"])
        assert result.exit_code == 0, result.stdout
        assert [c[0] for c in calls] == ["md:x_raw"]
        assert "read_only" not in calls[0][1]


WIDE_COLUMNS = [f"metric_column_number_{i}" for i in range(12)]


def _wide_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "wide.duckdb"
    con = duckdb.connect(str(db_path))
    select = ", ".join(f"'value {i}' AS {name}" for i, name in enumerate(WIDE_COLUMNS))
    con.execute(f"CREATE TABLE wide AS SELECT 'M15' AS route_id, 1.50::DECIMAL(4,2) AS fare, NULL AS notes, {select}")
    con.close()
    return db_path


class TestQueryFormats:
    """gh-391: machine-readable output, and no squashed headers on wide results."""

    def _query(self, cli_runner, db_path: Path, *args: str):
        return cli_runner.invoke(app, ["data", "query", "SELECT * FROM wide", "--db", str(db_path), *args])

    def test_csv_prints_only_rows(self, cli_runner, tmp_path):
        result = self._query(cli_runner, _wide_db(tmp_path), "--format", "csv")
        assert result.exit_code == 0
        lines = result.stdout.splitlines()
        assert lines[0] == ",".join(["route_id", "fare", "notes", *WIDE_COLUMNS])
        assert lines[1].startswith("M15,1.50,,value 0,")
        assert len(lines) == 2

    def test_json_prints_only_parseable_rows(self, cli_runner, tmp_path):
        import json

        result = self._query(cli_runner, _wide_db(tmp_path), "--format", "json")
        assert result.exit_code == 0
        records = json.loads(result.stdout)
        assert records[0]["route_id"] == "M15"
        assert records[0]["fare"] == 1.5
        assert records[0]["notes"] is None
        assert records[0]["metric_column_number_11"] == "value 11"

    def test_markdown_escapes_pipes(self, cli_runner, tmp_path):
        db_path = tmp_path / "pipes.duckdb"
        con = duckdb.connect(str(db_path))
        con.execute("CREATE TABLE wide AS SELECT 'a|b' AS label, NULL AS notes")
        con.close()

        result = self._query(cli_runner, db_path, "-f", "markdown")
        assert result.exit_code == 0
        assert result.stdout.splitlines() == [
            "| label | notes |",
            "| --- | --- |",
            r"| a\|b |  |",
        ]

    def test_unknown_format_is_a_usage_error(self, cli_runner, tmp_path):
        result = self._query(cli_runner, _wide_db(tmp_path), "--format", "xml")
        assert result.exit_code == 2

    def test_format_name_is_case_insensitive(self, cli_runner, tmp_path):
        result = self._query(cli_runner, _wide_db(tmp_path), "--format", "CSV")
        assert result.exit_code == 0, result.stdout
        assert result.stdout.splitlines()[0].startswith("route_id,fare,")

    def test_json_turns_nan_and_inf_into_null(self, cli_runner, tmp_path):
        """JSON.parse and strict Python parsers reject the bare NaN that json.dumps emits by default."""
        import json

        db_path = tmp_path / "nonfinite.duckdb"
        con = duckdb.connect(str(db_path))
        con.execute(
            "CREATE TABLE wide AS SELECT 'nan'::DOUBLE AS n, 'inf'::DOUBLE AS i, "
            "[1.0, 'nan'::DOUBLE] AS l, {'x': '-inf'::DOUBLE} AS s"
        )
        con.close()

        result = self._query(cli_runner, db_path, "--format", "json")
        assert result.exit_code == 0, result.stdout

        def reject(constant: str) -> None:
            raise AssertionError(f"bare {constant} in JSON output")

        records = json.loads(result.stdout, parse_constant=reject)
        assert records == [{"n": None, "i": None, "l": [1.0, None], "s": {"x": None}}]

    def test_json_keeps_columns_that_share_a_name(self, cli_runner, tmp_path):
        """SELECT a.id, b.id used to keep only the last id in each JSON object."""
        import json

        db_path = tmp_path / "dupes.duckdb"
        con = duckdb.connect(str(db_path))
        con.execute("CREATE TABLE a AS SELECT 1 AS id, 'x' AS id_1")
        con.execute("CREATE TABLE b AS SELECT 2 AS id")
        con.close()

        result = cli_runner.invoke(
            app,
            ["data", "query", "SELECT a.id, b.id, a.id_1, b.id FROM a, b", "--db", str(db_path), "-f", "json"],
        )
        assert result.exit_code == 0, result.stdout
        assert json.loads(result.stdout) == [{"id": 1, "id_2": 2, "id_1": "x", "id_3": 2}]

    def test_blob_and_interval_read_outside_python(self, cli_runner, tmp_path):
        import json

        db_path = tmp_path / "typed.duckdb"
        con = duckdb.connect(str(db_path))
        con.execute("CREATE TABLE wide AS SELECT '\\xDE\\xAD'::BLOB AS b, INTERVAL '1 day 2 hours 30 minutes' AS d")
        con.close()

        as_json = self._query(cli_runner, db_path, "--format", "json")
        assert json.loads(as_json.stdout) == [{"b": "dead", "d": "P1DT2H30M"}]
        as_csv = self._query(cli_runner, db_path, "--format", "csv")
        assert as_csv.stdout.splitlines()[1] == "dead,P1DT2H30M"

    def test_wide_table_prints_one_block_per_record(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.setenv("COLUMNS", "100")
        result = self._query(cli_runner, _wide_db(tmp_path))
        assert result.exit_code == 0
        assert "metric_column_number_11" in result.stdout
        assert "record 1" in result.stdout
        assert "…" not in result.stdout
        assert "1 row(s) returned" in result.stdout

    def test_empty_wide_result_lists_every_column_name(self, cli_runner, tmp_path, monkeypatch):
        """gh-391: an empty result used to print the squashed header row the issue complains about."""
        monkeypatch.setenv("COLUMNS", "80")
        columns = [f"very_long_column_name_{i}" for i in range(30)]
        db_path = tmp_path / "empty.duckdb"
        con = duckdb.connect(str(db_path))
        con.execute(f"CREATE TABLE wide ({', '.join(f'{c} INTEGER' for c in columns)})")
        con.close()

        result = self._query(cli_runner, db_path)
        assert result.exit_code == 0, result.stdout
        listed = {line.strip(" │") for line in result.stdout.splitlines()}
        assert set(columns) <= listed
        assert "…" not in result.stdout
        assert "0 row(s) returned" in result.stdout
        assert "columns are listed" in result.stdout

    def test_narrow_table_keeps_the_column_layout(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.setenv("COLUMNS", "100")
        result = cli_runner.invoke(
            app, ["data", "query", "SELECT route_id, fare FROM wide", "--db", str(_wide_db(tmp_path))]
        )
        assert result.exit_code == 0
        assert "record 1" not in result.stdout
        header = next(line for line in result.stdout.splitlines() if "route_id" in line)
        assert "fare" in header


class TestSchemaFilters:
    """gh-393: narrow `data schema` to one database, one schema, and no dlt bookkeeping."""

    def _setup(self, tmp_path: Path, monkeypatch) -> None:
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\n")
        data_dir = tmp_path / "data"
        data_dir.mkdir()

        raw = duckdb.connect(str(data_dir / "raw.duckdb"))
        for schema_name in ("raw_bus", "raw_traffic"):
            raw.execute(f"CREATE SCHEMA {schema_name}")
            raw.execute(f"CREATE TABLE {schema_name}.events AS SELECT 1 AS id")
            raw.execute(f"CREATE TABLE {schema_name}._dlt_loads AS SELECT 1 AS load_id")
        raw.close()

        warehouse = duckdb.connect(str(data_dir / "warehouse.duckdb"))
        for schema_name in ("main_staging", "main_marts"):
            warehouse.execute(f"CREATE SCHEMA {schema_name}")
            warehouse.execute(f"CREATE TABLE {schema_name}.model_in_{schema_name} AS SELECT 1 AS id")
        warehouse.close()

        extra = duckdb.connect(str(data_dir / "snapshot.duckdb"))
        extra.execute("CREATE TABLE snapshot_table AS SELECT 1 AS id")
        extra.close()

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("COLUMNS", "200")

    def test_hides_dlt_tables_by_default(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.stdout
        assert "raw_bus.events" in result.stdout
        assert "_dlt_loads" not in result.stdout
        assert "2 _dlt_* hidden" in result.stdout
        assert "snapshot_table" in result.stdout

    def test_include_dlt_shows_them(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema", "--include-dlt"])
        assert result.exit_code == 0, result.stdout
        assert "raw_bus._dlt_loads" in result.stdout
        assert "hidden" not in result.stdout

    def test_schema_name_matches_exactly(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema", "--schema", "main_marts"])
        assert result.exit_code == 0, result.stdout
        assert "main_marts.model_in_main_marts" in result.stdout
        assert "main_staging" not in result.stdout
        assert "raw_bus" not in result.stdout

    def test_schema_glob(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema", "--schema", "RAW_*"])
        assert result.exit_code == 0, result.stdout
        assert "raw_bus.events" in result.stdout
        assert "raw_traffic.events" in result.stdout
        assert "main_marts" not in result.stdout

    def test_schema_with_no_match_warns(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema", "--schema", "nope"])
        assert result.exit_code == 0, result.stdout
        assert "No tables in a schema matching 'nope'" in result.stdout

    def test_missing_database_does_not_blame_the_pattern(self, tmp_path, monkeypatch, cli_runner):
        """gh-524: nothing was read, so "no match" would point at the wrong cause."""
        self._setup(tmp_path, monkeypatch)
        (tmp_path / "data" / "raw.duckdb").unlink()
        result = cli_runner.invoke(app, ["data", "schema", "--raw", "--schema", "raw_*"])
        assert result.exit_code == 0, result.stdout
        assert "WARN" in result.stdout
        assert "not found" in result.stdout
        assert "No tables in a schema matching" not in result.stdout

    def test_failed_motherduck_connection_does_not_blame_the_pattern(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\ndatabase:\n  warehouse: 'md:x'\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "not-a-real-token")

        def failing_connect(database: str = ":memory:", **kwargs):
            raise duckdb.IOException("connection refused")

        monkeypatch.setattr(duckdb, "connect", failing_connect)
        result = cli_runner.invoke(app, ["data", "schema", "--warehouse", "--schema", "main_marts"])
        assert result.exit_code == 0, result.stdout
        assert "WARN" in result.stdout
        assert "connection refused" in result.stdout
        assert "No tables in a schema matching" not in result.stdout

    def test_no_match_still_warns_when_another_database_is_missing(self, tmp_path, monkeypatch, cli_runner):
        """The raw database was read and has no such schema, so the line still applies."""
        self._setup(tmp_path, monkeypatch)
        (tmp_path / "data" / "warehouse.duckdb").unlink()
        result = cli_runner.invoke(app, ["data", "schema", "--schema", "nope"])
        assert result.exit_code == 0, result.stdout
        assert "not found" in result.stdout
        assert "No tables in a schema matching 'nope'" in result.stdout

    def test_raw_shows_only_the_raw_database(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema", "--raw"])
        assert result.exit_code == 0, result.stdout
        assert "Raw database" in result.stdout
        assert "Warehouse database" not in result.stdout
        assert "snapshot" not in result.stdout

    def test_warehouse_shows_only_the_warehouse(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema", "--warehouse"])
        assert result.exit_code == 0, result.stdout
        assert "Warehouse database" in result.stdout
        assert "Raw database" not in result.stdout
        assert "snapshot" not in result.stdout

    def _motherduck_listing(self, monkeypatch) -> list[str]:
        """Stub duckdb.connect with an in-memory database standing in for md:x; returns the SQL log."""
        con = duckdb.connect(":memory:")
        con.execute("CREATE SCHEMA main_marts")
        con.execute("CREATE TABLE main_marts.kept AS SELECT range AS id FROM range(3)")
        con.execute("CREATE VIEW main_marts.kept_view AS SELECT * FROM main_marts.kept")
        con.execute("CREATE TABLE main_marts._dlt_loads AS SELECT 1 AS id")
        con.execute("CREATE TABLE main.skipped AS SELECT 1 AS id")
        executed: list[str] = []

        class RecordingConnection:
            def execute(self, sql: str):
                executed.append(sql)
                return con.execute(sql)

            def close(self) -> None:
                pass

        monkeypatch.setattr(duckdb, "connect", lambda *args, **kwargs: RecordingConnection())
        return executed

    def test_motherduck_default_filters_estimates_without_counting(self, monkeypatch):
        """#310 + gh-393: the filtered listing carries estimates, and the default run issues no count(*)."""
        from tycoon.commands import db

        executed = self._motherduck_listing(monkeypatch)
        rows, shown = db._motherduck_schema_rows("md:x", "Warehouse", "main_marts", include_dlt=False)

        assert shown == 2
        assert ("  main_marts.kept", "", "~3 rows (estimate)") in rows
        assert ("  main_marts.kept_view", "", "view (use --exact to count)") in rows
        assert ("  Tables", "", "2 (1 _dlt_* hidden, --include-dlt shows them)") in rows
        assert not any("main.skipped" in row[0] for row in rows)
        assert not any("count(*)" in sql.lower() for sql in executed)

    def test_motherduck_exact_counts_only_the_tables_it_shows(self, monkeypatch):
        """With --exact, every count(*) costs a MotherDuck query, so filtered-out tables are not counted."""
        from tycoon.commands import db

        executed = self._motherduck_listing(monkeypatch)
        rows, shown = db._motherduck_schema_rows("md:x", "Warehouse", "main_marts", include_dlt=False, exact=True)

        assert shown == 2
        assert ("  main_marts.kept", "", "3 rows") in rows
        counts = [sql for sql in executed if sql.startswith("SELECT count(*)")]
        assert counts == [
            'SELECT count(*) FROM "main_marts"."kept"',
            'SELECT count(*) FROM "main_marts"."kept_view"',
        ]

    def test_cli_passes_exact_and_filters_through(self, tmp_path, monkeypatch, cli_runner):
        from tycoon.commands import db

        self._setup(tmp_path, monkeypatch)
        seen: list[tuple] = []

        def fake_rows(target, label, schema_pattern=None, include_dlt=False, exact=False):
            seen.append((target, label, schema_pattern, include_dlt, exact))
            return [(f"{label} database", "OK", "stub")], 1

        monkeypatch.setattr(db, "_motherduck_schema_rows", fake_rows)
        (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\ndatabase:\n  raw: 'md:x_raw'\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "not-a-real-token")

        result = cli_runner.invoke(app, ["data", "schema", "--raw", "--schema", "raw_*", "--include-dlt", "--exact"])
        assert result.exit_code == 0, result.stdout
        assert seen == [("md:x_raw", "Raw", "raw_*", True, True)]

    def test_token_check_covers_only_the_selected_database(self, tmp_path, monkeypatch, cli_runner):
        """A MotherDuck warehouse with no token must not block `data schema --raw` on a local raw file."""

        self._setup(tmp_path, monkeypatch)
        (tmp_path / "tycoon.yml").write_text(
            "name: test\nsources: {}\ndatabase:\n  warehouse: 'md:x'\n  raw: 'data/raw.duckdb'\n"
        )
        monkeypatch.chdir(tmp_path)
        for name in ("MOTHERDUCK_TOKEN", "motherduck_token"):
            monkeypatch.delenv(name, raising=False)

        def no_connect(database=":memory:", **kwargs):
            raise AssertionError(f"unexpected connect to {database}")

        raw_only = cli_runner.invoke(app, ["data", "schema", "--raw"])
        assert raw_only.exit_code == 0, raw_only.stdout
        assert "raw_bus.events" in raw_only.stdout

        monkeypatch.setattr(duckdb, "connect", no_connect)
        warehouse = cli_runner.invoke(app, ["data", "schema", "--warehouse"])
        assert warehouse.exit_code == 1
        assert "No MotherDuck token" in warehouse.output


class _RecordingConnection:
    """Wraps a DuckDB connection and records every statement sent to it."""

    def __init__(self, con: duckdb.DuckDBPyConnection, log: list[str]) -> None:
        self._con = con
        self._log = log

    def execute(self, sql: str, *args, **kwargs):
        self._log.append(sql)
        return self._con.execute(sql, *args, **kwargs)

    def close(self) -> None:
        self._con.close()


class TestMotherDuckSchemaRowCounts:
    """``data schema`` estimates MotherDuck row counts unless ``--exact`` (#310)."""

    def _setup(self, tmp_path: Path, monkeypatch) -> list[str]:
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text(
            "name: test\nsources: {}\ndatabase:\n  warehouse: 'md:x'\n  raw: 'data/raw.duckdb'\n"
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("MOTHERDUCK_TOKEN", "not-a-real-token")

        con = duckdb.connect(":memory:")
        con.execute("CREATE TABLE t AS SELECT range AS i FROM range(1000)")
        con.execute("CREATE TABLE empty_t (i INT)")
        con.execute("CREATE VIEW v AS SELECT * FROM t")
        statements: list[str] = []
        real_connect = duckdb.connect

        def fake_connect(database: str = ":memory:", **kwargs):
            if str(database).startswith("md:"):
                return _RecordingConnection(con, statements)
            return real_connect(database, **kwargs)

        monkeypatch.setattr(duckdb, "connect", fake_connect)
        return statements

    def test_default_reads_estimates_without_counting(self, tmp_path, monkeypatch, cli_runner):
        statements = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.stdout
        assert not any("count(*)" in sql.lower() for sql in statements)
        assert "~1,000 rows (estimate)" in result.stdout
        assert "~0 rows (estimate)" in result.stdout
        assert "view (use --exact to count)" in result.stdout

    def test_base_table_with_null_estimate_is_not_called_a_view(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)

        class _NullEstimate:
            def __init__(self, con) -> None:
                self._con = con

            def execute(self, sql: str, *args, **kwargs):
                if "duckdb_tables()" in sql:
                    sql = sql.replace("d.estimated_size", "NULL::BIGINT")
                return self._con.execute(sql, *args, **kwargs)

            def close(self) -> None:
                self._con.close()

        patched = duckdb.connect

        def connect(database: str = ":memory:", **kwargs):
            con = patched(database, **kwargs)
            return _NullEstimate(con) if str(database).startswith("md:") else con

        monkeypatch.setattr(duckdb, "connect", connect)
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.stdout
        output = " ".join(result.stdout.split())
        assert output.count("no estimate (use --exact to count)") == 2
        assert output.count("view (use --exact to count)") == 1

    def test_single_row_estimate_is_singular(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        patched = duckdb.connect

        class _OneRowEstimate:
            def __init__(self, con) -> None:
                self._con = con

            def execute(self, sql: str, *args, **kwargs):
                sql = sql.replace(
                    "d.estimated_size", "CASE WHEN d.estimated_size = 1000 THEN 1 ELSE d.estimated_size END"
                )
                return self._con.execute(sql, *args, **kwargs)

            def close(self) -> None:
                self._con.close()

        def connect(database: str = ":memory:", **kwargs):
            con = patched(database, **kwargs)
            return _OneRowEstimate(con) if str(database).startswith("md:") else con

        monkeypatch.setattr(duckdb, "connect", connect)
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.stdout
        assert "~1 row (estimate)" in result.stdout
        assert "~1 rows" not in result.stdout

    def test_exact_counts_every_table(self, tmp_path, monkeypatch, cli_runner):
        statements = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "schema", "--exact"])
        assert result.exit_code == 0, result.stdout
        assert sum("count(*)" in sql.lower() for sql in statements) == 3
        assert "1,000 rows" in result.stdout
        assert "estimate" not in result.stdout

    def test_local_project_output_is_unchanged_by_exact(self, tmp_path, monkeypatch, cli_runner):
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text("name: test\nsources: {}\n")
        (tmp_path / "data").mkdir()
        con = duckdb.connect(str(tmp_path / "data" / "warehouse.duckdb"))
        con.execute("CREATE TABLE t AS SELECT range AS i FROM range(5)")
        con.close()
        monkeypatch.chdir(tmp_path)

        default = cli_runner.invoke(app, ["data", "schema"])
        with_flag = cli_runner.invoke(app, ["data", "schema", "--exact"])
        assert default.exit_code == with_flag.exit_code == 0
        assert default.stdout == with_flag.stdout
        assert "5 rows" in default.stdout
        assert "estimate" not in default.stdout


@pytest.mark.e2e
@pytest.mark.skipif(not os.environ.get("MOTHERDUCK_TOKEN"), reason="MOTHERDUCK_TOKEN not set")
def test_schema_estimates_against_real_motherduck(tmp_path, monkeypatch, cli_runner):
    """Unmocked: estimated_size on a real database, then --exact on the same one."""

    name = f"tycoon_e2e_scratch_b{secrets.token_hex(3)}"
    assert name.startswith("tycoon_e2e_scratch_")
    admin = duckdb.connect("md:")
    try:
        admin.execute(f"CREATE DATABASE {name}")
        admin.execute(f"CREATE TABLE {name}.main.t AS SELECT range AS i FROM range(1000)")
        admin.execute(f"CREATE VIEW {name}.main.v AS SELECT * FROM {name}.main.t")

        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text(
            f"name: test\nsources: {{}}\ndatabase:\n  warehouse: 'md:{name}'\n  raw: 'data/raw.duckdb'\n"
        )
        monkeypatch.chdir(tmp_path)

        estimate = cli_runner.invoke(app, ["data", "schema"])
        assert estimate.exit_code == 0, estimate.stdout
        assert "~1,000 rows (estimate)" in estimate.stdout
        assert "view (use --exact to count)" in estimate.stdout

        admin.execute(f"DELETE FROM {name}.main.t WHERE i % 2 = 0")
        after_delete = cli_runner.invoke(app, ["data", "schema"])
        assert "~1,000 rows (estimate)" in after_delete.stdout

        exact = cli_runner.invoke(app, ["data", "schema", "--exact"])
        assert exact.exit_code == 0, exact.stdout
        assert "500 rows" in exact.stdout
        assert "estimate" not in exact.stdout
    finally:
        assert name.startswith("tycoon_e2e_scratch_")
        admin.execute(f"DROP DATABASE IF EXISTS {name}")
        admin.close()


class TestMotherDuckQueryWriteGuard:
    """``data query`` refuses writes on an md: database unless ``--allow-writes`` (#309)."""

    def _setup(self, tmp_path: Path, monkeypatch, **kwargs) -> list[tuple[str, dict]]:
        return TestMotherDuckWarehouse._setup(self, tmp_path, monkeypatch, **kwargs)  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "sql",
        [
            "DROP TABLE t",
            "INSERT INTO t VALUES (1)",
            "-- harmless\nDELETE FROM t",
            "SELECT 1; DROP TABLE t",
            "COPY t TO 'x.csv'",
            "ATTACH 'x.db'",
            "CALL pragma_version()",
            "SELEC 1 FROM",
        ],
    )
    def test_refused_statement_never_connects(self, tmp_path, monkeypatch, cli_runner, sql):
        calls = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "query", "--", sql], input="")
        assert result.exit_code == 1
        assert calls == []
        output = " ".join(result.output.split())
        assert "Refusing to run" in output
        assert "against MotherDuck (md:x)" in output
        assert "--allow-writes" in output

    def test_refusal_names_the_statement_and_the_flag(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "query", "DROP TABLE t"])
        assert (
            "Refusing to run DROP against MotherDuck (md:x). "
            "On MotherDuck, 'data query' only runs SELECT, WITH, FROM, TABLE, VALUES, DESCRIBE, SHOW, "
            "SUMMARIZE, PIVOT, UNPIVOT and EXPLAIN. Pass --allow-writes to run other statements."
        ) in " ".join(result.output.split())

    def test_deeply_nested_sql_is_refused_cleanly(self, tmp_path, monkeypatch, cli_runner):
        calls = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "query", "SELECT " + "(" * 500 + "1" + ")" * 500])
        assert result.exit_code == 1
        assert calls == []
        assert "Refusing to run a statement tycoon could not parse" in " ".join(result.output.split())
        assert "Traceback" not in result.output
        assert not isinstance(result.exception, RecursionError)

    def test_refusal_with_json_format_leaves_stdout_empty(self, tmp_path, monkeypatch, cli_runner):
        """A script reading --format json output must not mistake the refusal for rows."""
        calls = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "query", "--format", "json", "DROP TABLE t"])
        assert result.exit_code == 1
        assert calls == []
        assert result.stdout == ""
        assert "Refusing to run DROP" in " ".join(result.stderr.split())

    def test_refusal_hides_motherduck_token(self, tmp_path, monkeypatch, cli_runner):
        self._setup(tmp_path, monkeypatch, warehouse="md:x?motherduck_token=SECRET123")
        result = cli_runner.invoke(app, ["data", "query", "DROP TABLE t"])
        assert result.exit_code == 1
        assert "SECRET123" not in result.output

    @pytest.mark.parametrize(
        "sql",
        ["SELECT 1", "-- note\nSELECT 1;", "SELECT 1; SELECT 2", "FROM range(2)", "DESCRIBE SELECT 1", "SHOW TABLES"],
    )
    def test_read_only_statements_run(self, tmp_path, monkeypatch, cli_runner, sql):
        calls = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "query", "--", sql])
        assert result.exit_code == 0, result.output
        assert [c[0] for c in calls] == ["md:x"]

    def test_allow_writes_runs_the_statement(self, tmp_path, monkeypatch, cli_runner):
        calls = self._setup(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["data", "query", "--allow-writes", "CREATE TABLE t AS SELECT 1"])
        assert result.exit_code == 0, result.output
        assert [c[0] for c in calls] == ["md:x"]

    def test_raw_motherduck_database_is_guarded_too(self, tmp_path, monkeypatch, cli_runner):
        calls = self._setup(tmp_path, monkeypatch, raw="md:x_raw")
        result = cli_runner.invoke(app, ["data", "query", "--raw", "DROP TABLE t"])
        assert result.exit_code == 1
        assert calls == []
        assert "md:x_raw" in result.output

    def test_local_project_is_not_guarded(self, tmp_path, monkeypatch, cli_runner):
        db_path = tmp_path / "test.duckdb"
        con = duckdb.connect(str(db_path))
        con.execute("CREATE TABLE t (i INTEGER)")
        con.close()
        result = cli_runner.invoke(app, ["data", "query", "DROP TABLE t", "--db", str(db_path)])
        assert result.exit_code == 1
        assert "Refusing to run" not in result.output
        assert "read-only" in result.output.lower()
        assert duckdb.connect(str(db_path), read_only=True).execute("SELECT count(*) FROM t").fetchone() == (0,)


@pytest.mark.e2e
@pytest.mark.skipif(not os.environ.get("MOTHERDUCK_TOKEN"), reason="MOTHERDUCK_TOKEN not set")
def test_query_write_guard_against_real_motherduck(tmp_path, monkeypatch, cli_runner):
    """Unmocked: a refused statement changes nothing, and --allow-writes does write."""

    name = f"tycoon_e2e_scratch_b{secrets.token_hex(3)}"
    assert name.startswith("tycoon_e2e_scratch_")
    admin = duckdb.connect("md:")
    try:
        admin.execute(f"CREATE DATABASE {name}")
        admin.execute(f"CREATE TABLE {name}.main.t AS SELECT range AS i FROM range(3)")

        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text(
            f"name: test\nsources: {{}}\ndatabase:\n  warehouse: 'md:{name}'\n  raw: 'data/raw.duckdb'\n"
        )
        monkeypatch.chdir(tmp_path)

        def row_count() -> int:
            return admin.execute(f"SELECT count(*) FROM {name}.main.t").fetchone()[0]

        read = cli_runner.invoke(app, ["data", "query", "--", "-- peek\nSELECT count(*) AS n FROM t;"])
        assert read.exit_code == 0, read.output
        assert "3" in read.output

        for sql in (
            "EXPLAIN SELECT * FROM t",
            "SUMMARIZE t",
            "PIVOT t ON i USING count(*)",
            "DESCRIBE t",
            "SHOW TABLES",
        ):
            ran = cli_runner.invoke(app, ["data", "query", sql])
            assert ran.exit_code == 0, (sql, ran.output)
            assert row_count() == 3, sql

        for sql in ("DROP TABLE t", "INSERT INTO t VALUES (9)", "SELECT 1; DELETE FROM t", "COPY t TO 'x.csv'"):
            refused = cli_runner.invoke(app, ["data", "query", sql])
            assert refused.exit_code == 1, sql
            assert "Refusing to run" in refused.output
            assert row_count() == 3, sql

        allowed = cli_runner.invoke(app, ["data", "query", "--allow-writes", "INSERT INTO t VALUES (9)"])
        assert allowed.exit_code == 0, allowed.output
        assert row_count() == 4
    finally:
        assert name.startswith("tycoon_e2e_scratch_")
        admin.execute(f"DROP DATABASE IF EXISTS {name}")
        admin.close()


class TestSchemaRawNotManaged:
    """gh-731: a missing raw database is not a warning when tycoon doesn't load it."""

    def _project(self, tmp_path: Path, monkeypatch, tycoon_yml: str) -> None:
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        (tmp_path / "tycoon.yml").write_text(tycoon_yml)
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        warehouse = duckdb.connect(str(data_dir / "warehouse.duckdb"))
        warehouse.execute("CREATE TABLE t AS SELECT 1 AS id")
        warehouse.close()
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("COLUMNS", "200")

    def _raw_row(self, stdout: str) -> str:
        return next(line for line in stdout.splitlines() if "Raw database" in line)

    @pytest.mark.parametrize(
        "stack",
        [
            "stack: {ingestion_managed: false}",
            "stack: {ingestion: none}",
            "stack: {ingestion: fivetran, ingestion_managed: false}",
        ],
    )
    def test_unmanaged_ingestion_shows_not_managed(self, tmp_path, monkeypatch, cli_runner, stack):
        self._project(tmp_path, monkeypatch, f"name: test\n{stack}\nsources: {{}}\n")
        result = cli_runner.invoke(app, ["data", "schema"])
        assert result.exit_code == 0, result.stdout
        row = self._raw_row(result.stdout)
        assert "SKIP" in row
        assert "not managed by tycoon" in row
        assert "WARN" not in result.stdout

    def test_managed_ingestion_still_warns(self, tmp_path, monkeypatch, cli_runner):
        self._project(tmp_path, monkeypatch, "name: test\nsources: {}\n")
        result = cli_runner.invoke(app, ["data", "schema"])
        row = self._raw_row(result.stdout)
        assert "WARN" in row
        assert "not found" in row

    def test_explicit_stack_managed_still_warns(self, tmp_path, monkeypatch, cli_runner):
        self._project(tmp_path, monkeypatch, "name: test\nstack: {ingestion: dlt}\nsources: {}\n")
        result = cli_runner.invoke(app, ["data", "schema"])
        assert "WARN" in self._raw_row(result.stdout)

    def test_raw_flag_still_warns(self, tmp_path, monkeypatch, cli_runner):
        self._project(tmp_path, monkeypatch, "name: test\nstack: {ingestion_managed: false}\nsources: {}\n")
        result = cli_runner.invoke(app, ["data", "schema", "--raw"])
        assert "WARN" in self._raw_row(result.stdout)

    def test_existing_raw_file_is_listed(self, tmp_path, monkeypatch, cli_runner):
        self._project(tmp_path, monkeypatch, "name: test\nstack: {ingestion_managed: false}\nsources: {}\n")
        raw = duckdb.connect(str(tmp_path / "data" / "raw.duckdb"))
        raw.execute("CREATE TABLE r AS SELECT 1 AS id")
        raw.close()
        result = cli_runner.invoke(app, ["data", "schema"])
        row = self._raw_row(result.stdout)
        assert "OK" in row
        assert "not managed" not in result.stdout
