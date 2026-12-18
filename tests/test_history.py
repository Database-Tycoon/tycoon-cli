"""Tests for `tycoon data history` command and the status 'Runs' column."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest

from tycoon.cli import app
from tycoon.core.events import DbtRunCompleted, RunCompleted

# ---------------------------------------------------------------------------
# Fixtures and seeding helpers
# ---------------------------------------------------------------------------


def _write_tycoon_yml(root: Path, with_sources: bool = False) -> None:
    body = "name: test\nversion: 0.1.0\ndatabase:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\n"
    if with_sources:
        body += "sources:\n  src_a:\n    type: rest_api\n    schema: raw_src_a\n"
    else:
        body += "sources: {}\n"
    (root / "tycoon.yml").write_text(body)


def _seed_metadata(
    root: Path,
    *,
    dlt_runs: list[tuple] | None = None,
    dlt_rows: list[tuple] | None = None,
    dbt_runs: list[tuple] | None = None,
    dbt_nodes: list[tuple] | None = None,
) -> Path:
    """Seed .tycoon/metadata.duckdb with rows in the OLD observability schema.

    Used only by TestStatusRunsColumn. All history tests use ``_seed_events()`` instead.
    """
    from tycoon.observability import ensure_schema, metadata_db_path

    meta = metadata_db_path(root)
    ensure_schema(meta)

    now = datetime.now(tz=UTC)
    con = duckdb.connect(str(meta))
    try:
        for row in dlt_runs or []:
            con.execute(
                "INSERT INTO dlt_runs VALUES (?, ?, ?, ?, ?, ?)",
                [*row, now],
            )
        for row in dlt_rows or []:
            con.execute(
                "INSERT INTO dlt_rows_by_table VALUES (?, ?, ?, ?, ?)",
                [*row, now],
            )
        for row in dbt_runs or []:
            con.execute(
                "INSERT INTO dbt_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [*row, now],
            )
        for row in dbt_nodes or []:
            con.execute("INSERT INTO dbt_nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?)", list(row))
    finally:
        con.close()
    return meta


def _seed_events(root: Path, events: list) -> Path:
    """Seed .tycoon/metadata.duckdb with events via the new backend."""
    from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

    meta = root / ".tycoon" / "metadata.duckdb"
    with DuckDBFileBackend(meta) as b:
        for e in events:
            b.append_event(e)
    return meta


@pytest.fixture
def history_project(tmp_path: Path, monkeypatch):
    """Write tycoon.yml and run from inside the project, so the CLI builds its config from it."""
    _write_tycoon_yml(tmp_path)

    monkeypatch.chdir(tmp_path)
    return tmp_path


# ---------------------------------------------------------------------------
# history list view
# ---------------------------------------------------------------------------


class TestHistoryList:
    def test_informs_when_metadata_db_missing(self, history_project, cli_runner):
        result = cli_runner.invoke(app, ["data", "history"])
        assert result.exit_code == 0
        assert "No run history yet" in result.stdout

    def test_lists_dlt_runs(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="raw_src_a",
                    runtime_id="dlt-managed",
                    load_id="load-aaaaaaaa-001",
                    rows_loaded={"items": 100, "orders": 50},
                    timestamp=datetime(2026, 4, 19, 15, 30, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history"])
        assert result.exit_code == 0
        assert "dlt" in result.stdout
        assert "raw_src_a" in result.stdout
        assert "150" in result.stdout

    def test_lists_dbt_runs(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                DbtRunCompleted(
                    event_id="inv-abcdefgh",
                    source_id="dbt",
                    runtime_id="dbt",
                    command="build",
                    target="dev",
                    models_run=12,
                    models_passed=12,
                    models_errored=0,
                    duration_seconds=38.1,
                    timestamp=datetime(2026, 4, 19, 16, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history"])
        assert result.exit_code == 0
        assert "dbt" in result.stdout
        assert "build" in result.stdout
        assert "inv-abcd" in result.stdout
        assert "12 nodes" in result.stdout
        assert "models" not in result.stdout

    def test_dbt_row_uses_singular_node_for_one(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                DbtRunCompleted(
                    event_id="inv-onenode1",
                    source_id="dbt",
                    runtime_id="dbt",
                    command="build",
                    target="dev",
                    models_run=1,
                    models_passed=1,
                    models_errored=0,
                    duration_seconds=1.0,
                    timestamp=datetime(2026, 4, 19, 16, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history"])
        assert result.exit_code == 0
        assert "1 node" in result.stdout
        assert "1 nodes" not in result.stdout

    def test_freshness_row_uses_singular_source_for_one(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                DbtRunCompleted(
                    event_id="inv-fresh001",
                    source_id="dbt",
                    runtime_id="dbt",
                    command="source freshness",
                    target="dev",
                    models_run=1,
                    models_passed=1,
                    models_errored=0,
                    duration_seconds=1.0,
                    timestamp=datetime(2026, 4, 19, 16, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history"])
        assert result.exit_code == 0
        assert "1 source" in result.stdout
        assert "1 sources" not in result.stdout

    def test_filters_by_tool_dlt(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="s",
                    runtime_id="dlt-managed",
                    load_id="load-1",
                    timestamp=datetime(2026, 4, 19, 10, 0, tzinfo=UTC),
                ),
                DbtRunCompleted(
                    event_id="inv-1",
                    source_id="dbt",
                    runtime_id="dbt",
                    command="run",
                    target="dev",
                    timestamp=datetime(2026, 4, 19, 11, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "--tool", "dlt"])
        assert result.exit_code == 0
        # dbt invocation should be absent when filtering to dlt only
        assert "inv-1" not in result.stdout

    def test_invalid_tool_rejected(self, history_project, cli_runner):
        result = cli_runner.invoke(app, ["data", "history", "--tool", "bogus"])
        assert result.exit_code != 0

    def test_respects_limit(self, history_project, cli_runner):
        # Use prefixes that differ in the first 8 chars since the ref column
        # truncates load_ids to 8.
        prefixes = ["aardvark", "badger01", "cheetah0", "dolphin0", "eagle-01"]
        events = [
            RunCompleted(
                source_id="s",
                runtime_id="dlt-managed",
                load_id=f"{p}-{i:03d}",
                timestamp=datetime(2026, 4, 19, 10, i, tzinfo=UTC),
            )
            for i, p in enumerate(prefixes)
        ]
        _seed_events(history_project, events)
        result = cli_runner.invoke(app, ["data", "history", "--limit", "2"])
        assert result.exit_code == 0
        # Only the two newest (eagle, dolphin) should appear
        assert "eagle" in result.stdout
        assert "dolphin" in result.stdout
        assert "aardvark" not in result.stdout


class TestHistoryOnAStoreWithoutEvents:
    """A store only dbt has written to (``ensure_schema`` alone) has no events table: no runs yet, not an error."""

    @pytest.fixture
    def dbt_only_store(self, history_project):
        from tycoon.observability import ensure_schema, metadata_db_path

        ensure_schema(metadata_db_path(history_project))
        return history_project

    def test_list_says_no_runs_without_a_warning(self, dbt_only_store, cli_runner):
        result = cli_runner.invoke(app, ["data", "history"])

        assert result.exit_code == 0, result.output
        assert "No runs captured yet" in result.output
        assert "could not read run history" not in result.output

    def test_show_says_no_run_found_without_a_warning(self, dbt_only_store, cli_runner):
        result = cli_runner.invoke(app, ["data", "history", "show", "abc"])

        assert result.exit_code == 1, result.output
        assert "No run found matching prefix 'abc'" in result.output
        assert "could not read run detail" not in result.output


class TestHistorySourceFilter:
    """`--source` filters dlt runs by source_id; hides dbt runs entirely."""

    def test_source_filters_dlt_by_schema_literal(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="raw_apples",
                    runtime_id="dlt-managed",
                    load_id="apple-load-1",
                    timestamp=datetime(2026, 4, 19, 10, 0, tzinfo=UTC),
                ),
                RunCompleted(
                    source_id="raw_bananas",
                    runtime_id="dlt-managed",
                    load_id="banana-load-1",
                    timestamp=datetime(2026, 4, 19, 11, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "--source", "raw_apples"])
        assert result.exit_code == 0
        # _short() truncates load_id to 8 chars → "apple-lo"
        assert "apple-lo" in result.stdout
        assert "banana-l" not in result.stdout

    def test_source_resolves_config_name_to_schema(self, history_project, cli_runner, monkeypatch):
        # Set up tycoon.yml with a named source
        yml = (
            "name: test\n"
            "version: 0.1.0\n"
            "database:\n"
            "  raw: data/raw.duckdb\n"
            "  warehouse: data/warehouse.duckdb\n"
            "sources:\n"
            "  pokeapi:\n"
            "    type: rest_api\n"
            "    schema: raw_pokeapi\n"
        )
        (history_project / "tycoon.yml").write_text(yml)

        from tycoon.commands import history as history_mod
        from tycoon.config import TycoonConfig

        monkeypatch.setattr(history_mod, "config", TycoonConfig(project_root=history_project))

        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="pokeapi",
                    runtime_id="dlt-managed",
                    load_id="poke-load-1",
                    timestamp=datetime(2026, 4, 19, 10, 0, tzinfo=UTC),
                ),
                RunCompleted(
                    source_id="other",
                    runtime_id="dlt-managed",
                    load_id="other-load-1",
                    timestamp=datetime(2026, 4, 19, 11, 0, tzinfo=UTC),
                ),
            ],
        )
        # Events are keyed by source_id = config name (not schema)
        result = cli_runner.invoke(app, ["data", "history", "--source", "pokeapi"])
        assert result.exit_code == 0
        assert "pokeapi" in result.stdout
        assert "raw_other" not in result.stdout

    def test_source_hides_dbt_runs(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="raw_apples",
                    runtime_id="dlt-managed",
                    load_id="apple-load-1",
                    timestamp=datetime(2026, 4, 19, 10, 0, tzinfo=UTC),
                ),
                DbtRunCompleted(
                    event_id="inv-xyz",
                    source_id="dbt",
                    runtime_id="dbt",
                    command="build",
                    target="dev",
                    timestamp=datetime(2026, 4, 19, 11, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "--source", "raw_apples"])
        assert result.exit_code == 0
        assert "apple-lo" in result.stdout
        assert "inv-xyz" not in result.stdout

    def test_source_with_no_matches_informs(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="raw_apples",
                    runtime_id="dlt-managed",
                    load_id="apple-load-1",
                    timestamp=datetime(2026, 4, 19, 10, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "--source", "raw_nonexistent"])
        assert result.exit_code == 0
        assert "No dlt runs captured" in result.stdout


# ---------------------------------------------------------------------------
# history show (drilldown)
# ---------------------------------------------------------------------------


class TestHistoryShow:
    def test_show_resolves_dlt_load_by_prefix(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="raw_src",
                    runtime_id="dlt-managed",
                    load_id="load-xyz-123456",
                    rows_loaded={"items": 42},
                    tables_created=["items"],
                    timestamp=datetime(2026, 4, 19, 12, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "show", "load-xyz"])
        assert result.exit_code == 0
        assert "raw_src" in result.stdout
        assert "items" in result.stdout
        assert "42" in result.stdout

    def test_show_resolves_dbt_invocation_by_prefix(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                DbtRunCompleted(
                    event_id="deadbeef-cafe",
                    source_id="dbt",
                    runtime_id="dbt",
                    command="build",
                    target="dev",
                    models_run=1,
                    models_passed=1,
                    models_errored=0,
                    duration_seconds=5.0,
                    timestamp=datetime(2026, 4, 19, 12, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "show", "deadbeef"])
        assert result.exit_code == 0
        assert "build" in result.stdout

    def test_show_dlt_surfaces_duration(self, history_project, cli_runner):
        """Show view renders duration from the RunCompleted event."""
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="raw_src",
                    runtime_id="dlt-managed",
                    load_id="load-dur-001",
                    rows_loaded={"widgets": 42},
                    duration_seconds=3.0,
                    timestamp=datetime(2026, 4, 19, 12, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "show", "load-dur"])
        assert result.exit_code == 0
        assert "Duration" in result.stdout

    def test_show_dbt_invocation_exits_zero(self, history_project, cli_runner):
        """dbt show renders successfully even without per-node detail in M1."""
        _seed_events(
            history_project,
            [
                DbtRunCompleted(
                    event_id="inv-schema-change",
                    source_id="dbt",
                    runtime_id="dbt",
                    command="build",
                    target="dev",
                    models_run=2,
                    models_errored=0,
                    duration_seconds=3.0,
                    timestamp=datetime(2026, 4, 19, 12, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "show", "inv-schema-change"])
        assert result.exit_code == 0
        assert "build" in result.stdout

    def test_show_unknown_id_errors(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="s",
                    runtime_id="dlt-managed",
                    load_id="load-1",
                    timestamp=datetime(2026, 4, 19, 10, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "show", "nonexistent"])
        assert result.exit_code != 0

    def test_show_ambiguous_prefix_errors(self, history_project, cli_runner):
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="s1",
                    runtime_id="dlt-managed",
                    load_id="shared-prefix-aaa",
                    timestamp=datetime(2026, 4, 19, 10, 0, tzinfo=UTC),
                ),
                RunCompleted(
                    source_id="s2",
                    runtime_id="dlt-managed",
                    load_id="shared-prefix-bbb",
                    timestamp=datetime(2026, 4, 19, 11, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "show", "shared-prefix"])
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# status 'Runs' column
# ---------------------------------------------------------------------------


class TestStatusRunsColumn:
    def test_runs_column_header_present(self, history_project, cli_runner):
        # Seed sources in tycoon.yml + data dir + raw DB
        _write_tycoon_yml(history_project, with_sources=True)
        from tycoon.config import TycoonConfig

        TycoonConfig(project_root=history_project).ensure_data_dir()

        # Create raw DB with the source's schema
        raw = history_project / "data" / "raw.duckdb"
        con = duckdb.connect(str(raw))
        con.execute("CREATE SCHEMA raw_src_a")
        con.execute(
            "CREATE TABLE raw_src_a._dlt_loads "
            "(load_id VARCHAR, status INTEGER, inserted_at TIMESTAMP, "
            "schema_version_hash VARCHAR)"
        )
        con.close()

        result = cli_runner.invoke(app, ["data", "status"])
        assert result.exit_code == 0
        assert "Runs" in result.stdout

    def test_runs_column_reflects_captured_loads(self, history_project, cli_runner):
        _write_tycoon_yml(history_project, with_sources=True)
        from tycoon.config import TycoonConfig

        TycoonConfig(project_root=history_project).ensure_data_dir()

        raw = history_project / "data" / "raw.duckdb"
        con = duckdb.connect(str(raw))
        con.execute("CREATE SCHEMA raw_src_a")
        con.execute(
            "CREATE TABLE raw_src_a._dlt_loads "
            "(load_id VARCHAR, status INTEGER, inserted_at TIMESTAMP, "
            "schema_version_hash VARCHAR)"
        )
        con.close()

        _seed_events(
            history_project,
            [
                RunCompleted(source_id="src_a", runtime_id="dlt-managed", rows_loaded={"t": 10}),
                RunCompleted(source_id="src_a", runtime_id="dlt-managed", rows_loaded={"t": 20}),
                RunCompleted(source_id="src_a", runtime_id="dlt-managed", rows_loaded={"t": 30}),
            ],
        )

        result = cli_runner.invoke(app, ["data", "status"])
        assert result.exit_code == 0
        # The count 3 should appear in the Runs column
        assert "3" in result.stdout
        # Drill-in hint should be shown when metadata DB exists
        assert "tycoon data history" in result.stdout


# ---------------------------------------------------------------------------
# history --layer (v0.1.7)
# ---------------------------------------------------------------------------


def _write_manifest(dbt_dir: Path, nodes: dict) -> None:
    """Drop a minimal target/manifest.json under ``dbt_dir``."""
    import json

    target = dbt_dir / "target"
    target.mkdir(parents=True, exist_ok=True)
    (target / "manifest.json").write_text(json.dumps({"nodes": nodes}))


class TestHistoryLayerFilter:
    """`--layer` restricts dbt invocations to those touching that layer."""

    def _setup(self, history_project: Path, monkeypatch):
        """Wire tycoon.yml + a project-level manifest with three layers."""
        _write_tycoon_yml(history_project, with_sources=False)
        from tycoon.commands import history as history_mod
        from tycoon.config import TycoonConfig

        cfg = TycoonConfig(project_root=history_project)
        monkeypatch.setattr(history_mod, "config", cfg)

        _write_manifest(
            cfg.dbt_project_dir,
            {
                "model.p.stg_orders": {
                    "resource_type": "model",
                    "name": "stg_orders",
                    "schema": "main",
                    "original_file_path": "models/staging/stg_orders.sql",
                    "config": {"meta": {}},
                },
                "model.p.fct_orders": {
                    "resource_type": "model",
                    "name": "fct_orders",
                    "schema": "main",
                    "original_file_path": "models/marts/fct_orders.sql",
                    "config": {"meta": {}},
                },
            },
        )
        return cfg

    def test_layer_filter_shows_all_dbt_runs_m1_limitation(self, history_project, cli_runner, monkeypatch):
        self._setup(history_project, monkeypatch)
        _seed_events(
            history_project,
            [
                DbtRunCompleted(
                    event_id="inv-staging",
                    source_id="dbt",
                    runtime_id="dbt",
                    command="run",
                    target="dev",
                    models_run=1,
                    timestamp=datetime(2026, 5, 1, 10, 0, tzinfo=UTC),
                ),
                DbtRunCompleted(
                    event_id="inv-marts00",
                    source_id="dbt",
                    runtime_id="dbt",
                    command="build",
                    target="dev",
                    models_run=1,
                    timestamp=datetime(2026, 5, 1, 11, 0, tzinfo=UTC),
                ),
            ],
        )
        result = cli_runner.invoke(app, ["data", "history", "--layer", "mart"])
        assert result.exit_code == 0
        # M1: --layer shows all dbt runs; per-model filtering added in a later milestone.
        assert "build" in result.stdout

    def test_layer_filter_with_no_manifest_errors_out(self, history_project, cli_runner, monkeypatch):
        # No manifest written — _resolve_layer_models errors before reaching DB
        _write_tycoon_yml(history_project, with_sources=False)
        from tycoon.commands import history as history_mod
        from tycoon.config import TycoonConfig

        cfg = TycoonConfig(project_root=history_project)
        monkeypatch.setattr(history_mod, "config", cfg)

        result = cli_runner.invoke(app, ["data", "history", "--layer", "mart"])
        assert result.exit_code == 1
        assert "No dbt manifest" in (result.stderr or result.output)

    def test_invalid_layer_errors_out(self, history_project, cli_runner, monkeypatch):
        self._setup(history_project, monkeypatch)
        result = cli_runner.invoke(app, ["data", "history", "--layer", "nonsense"])
        assert result.exit_code == 1
        assert "Invalid --layer" in (result.stderr or result.output)

    def test_layer_and_source_are_mutually_exclusive(self, history_project, cli_runner, monkeypatch):
        self._setup(history_project, monkeypatch)
        result = cli_runner.invoke(
            app,
            [
                "data",
                "history",
                "--layer",
                "mart",
                "--source",
                "pokeapi",
            ],
        )
        assert result.exit_code == 1
        assert "either --source or --layer" in (result.stderr or result.output)


# ---------------------------------------------------------------------------
# dbt runs recorded by `tycoon data transform` (gh-341, gh-377)
# ---------------------------------------------------------------------------


def _result(unique_id: str, status: str, message: str | None = None) -> dict:
    return {"unique_id": unique_id, "status": status, "timing": [], "adapter_response": {}, "message": message}


def _install_fake_dbt(
    monkeypatch,
    root: Path,
    *,
    exit_code: int,
    output: str = "",
    results: list[dict] | None = None,
) -> None:
    """Stand in for the dbt binary: print ``output``, optionally write run_results.json, exit."""
    import json
    import sys

    from tycoon.commands import transform as transform_mod

    payload = root / "fake_dbt_payload.json"
    run_results = None
    if results is not None:
        run_results = {
            "metadata": {"dbt_version": "1.12.0", "invocation_id": f"inv-{len(results)}-{exit_code}"},
            "args": {"which": "build", "target": "dev"},
            "results": results,
            "elapsed_time": 1.5,
        }
    payload.write_text(json.dumps({"output": output, "run_results": run_results, "exit_code": exit_code}))
    script = root / "fake_dbt"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"p = json.loads(pathlib.Path({str(payload)!r}).read_text())\n"
        "sys.stdout.write(p['output'])\n"
        "if p['run_results'] is not None:\n"
        "    target = pathlib.Path('target')\n"
        "    target.mkdir(exist_ok=True)\n"
        "    (target / 'run_results.json').write_text(json.dumps(p['run_results']))\n"
        "sys.exit(p['exit_code'])\n"
    )
    script.chmod(0o755)
    monkeypatch.setattr(transform_mod, "_dbt_executable", lambda: str(script))


@pytest.fixture
def transform_project(history_project, monkeypatch):
    """history_project plus a dbt project dir, with transform's config rebound to it."""
    import tycoon.config as cfg_mod
    from tycoon.commands import transform as transform_mod
    from tycoon.config import TycoonConfig

    (history_project / "dbt_project").mkdir()
    cfg = TycoonConfig(project_root=history_project)
    monkeypatch.setattr(transform_mod, "config", cfg)
    monkeypatch.setattr(cfg_mod, "config", cfg)
    return history_project


def _only_dbt_row(cli_runner) -> str:
    result = cli_runner.invoke(app, ["data", "history", "--tool", "dbt"])
    assert result.exit_code == 0, result.output
    rows = [line for line in result.stdout.splitlines() if "build (" in line or "run (" in line]
    assert len(rows) == 1, result.stdout
    return rows[0]


class TestTransformRecordsDbtRuns:
    def test_build_with_no_op_results_is_success(self, transform_project, cli_runner, monkeypatch):
        """dbt >= 1.10 reports exposures as ``no-op``; the run still succeeded (gh-341)."""
        _install_fake_dbt(
            monkeypatch,
            transform_project,
            exit_code=0,
            results=[
                _result("model.demo.m", "success"),
                _result("test.demo.t", "pass"),
                _result("exposure.demo.e", "no-op"),
            ],
        )
        result = cli_runner.invoke(app, ["data", "transform", "build"])
        assert result.exit_code == 0, result.output

        row = _only_dbt_row(cli_runner)
        assert "✓" in row
        assert "✗" not in row

    def test_failure_before_run_results_is_recorded(self, transform_project, cli_runner, monkeypatch):
        """A bad target or a DuckDB lock stops dbt before it writes run_results.json (gh-377)."""
        _install_fake_dbt(
            monkeypatch,
            transform_project,
            exit_code=2,
            output=(
                "\x1b[0m14:45:23  Running with dbt=1.12.0\n"
                "\x1b[0m14:45:23  [\x1b[31mERROR\x1b[0m]: Encountered an error:\n"
                "Runtime Error\n"
                "  The profile 'p' does not have a target named 'nonexistent'.\n"
            ),
        )
        result = cli_runner.invoke(app, ["data", "transform", "run"])
        assert result.exit_code == 2
        assert "does not have a target named" in result.stdout

        row = _only_dbt_row(cli_runner)
        assert "✗" in row

        shown = _show_dbt_run(cli_runner, row)
        assert "failed" in shown
        assert "dbt exited with code 2" in shown
        assert "Runtime Error: The profile 'p' does not have a target named 'nonexistent'." in shown

    def test_failure_does_not_reuse_stale_run_results(self, transform_project, cli_runner, monkeypatch):
        """An earlier run's run_results.json must not stand in for a run that failed early."""
        _write_stale_run_results(transform_project)
        _install_fake_dbt(monkeypatch, transform_project, exit_code=2, output="IO Error: Could not set lock\n")

        result = cli_runner.invoke(app, ["data", "transform", "run"])
        assert result.exit_code == 2

        row = _only_dbt_row(cli_runner)
        assert "✗" in row
        assert "IO Error: Could not set lock" in _show_dbt_run(cli_runner, row)

    def test_failure_does_not_file_stale_run_results_as_this_run(self, transform_project, cli_runner, monkeypatch):
        """A run_results.json left by a manual ``dbt run`` must not become a ``dbt_runs`` row for a failed run."""
        _write_stale_run_results(transform_project)
        _install_fake_dbt(monkeypatch, transform_project, exit_code=2, output="IO Error: Could not set lock\n")

        result = cli_runner.invoke(app, ["data", "transform", "run"])
        assert result.exit_code == 2

        assert _dbt_runs_rows(transform_project) == []

    def test_node_errors_are_summarised(self, transform_project, cli_runner, monkeypatch):
        _install_fake_dbt(
            monkeypatch,
            transform_project,
            exit_code=1,
            results=[
                _result("model.demo.ok", "success"),
                _result("model.demo.bad", "error", "Catalog Error: Table raw.x does not exist"),
            ],
        )
        result = cli_runner.invoke(app, ["data", "transform", "build"])
        assert result.exit_code == 1

        row = _only_dbt_row(cli_runner)
        assert "✗" in row
        shown = _show_dbt_run(cli_runner, row)
        assert "dbt exited with code 1" in shown
        assert "model.demo.bad: Catalog Error: Table raw.x does not exist" in shown

    def test_real_dbt_bad_target_is_recorded(self, transform_project, cli_runner):
        """Unmocked: the real dbt binary exits 2 on an unknown target, before any run_results.json."""
        import importlib.util

        from tycoon.commands import transform as transform_mod

        if importlib.util.find_spec("dbt.adapters.duckdb") is None:
            pytest.skip("dbt-duckdb is not installed")
        try:
            transform_mod._dbt_executable()
        except Exception:
            pytest.skip("dbt binary not found")

        dbt_dir = transform_project / "dbt_project"
        (dbt_dir / "dbt_project.yml").write_text("name: p\nversion: '1.0'\nprofile: p\nconfig-version: 2\n")
        (dbt_dir / "profiles.yml").write_text(
            "p:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: wh.duckdb\n"
        )

        result = cli_runner.invoke(app, ["data", "transform", "run", "-t", "nonexistent"])
        assert result.exit_code == 2, result.output

        row = _only_dbt_row(cli_runner)
        assert "✗" in row
        shown = _show_dbt_run(cli_runner, row)
        assert "dbt exited with code 2" in shown
        assert "does not have a target named 'nonexistent'" in shown

    def test_run_that_selected_nothing_is_flagged(self, transform_project, cli_runner, monkeypatch):
        """A selector that matches no nodes exits 0 with no results; it shouldn't read as healthy (gh-377)."""
        _install_fake_dbt(
            monkeypatch,
            transform_project,
            exit_code=0,
            output="WARNING: Nothing to do. Try checking your model configs and model specification args\n",
            results=[],
        )
        result = cli_runner.invoke(app, ["data", "transform", "run", "-s", "does_not_exist"])
        assert result.exit_code == 0, result.output

        row = _only_dbt_row(cli_runner)
        assert "!" in row
        assert "✓" not in row
        assert "nothing ran" in row
        assert "success, but nothing ran" in _show_dbt_run(cli_runner, row)


def _write_stale_run_results(project: Path) -> None:
    """Leave a run_results.json from an invocation tycoon never saw, dated long before any test run."""
    import json
    import os

    target = project / "dbt_project" / "target"
    target.mkdir()
    stale = target / "run_results.json"
    stale.write_text(
        json.dumps(
            {
                "metadata": {"invocation_id": "manual-dbt-run"},
                "args": {"which": "run", "target": "prod"},
                "results": [_result("model.demo.m", "success")],
                "elapsed_time": 9.0,
            }
        )
    )
    os.utime(stale, (1_000_000_000, 1_000_000_000))


def _dbt_runs_rows(project: Path) -> list[tuple]:
    from tycoon.observability import metadata_db_path

    con = duckdb.connect(str(metadata_db_path(project)), read_only=True)
    try:
        tables = con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = 'dbt_runs'").fetchone()
        if not tables or tables[0] == 0:
            return []
        return con.execute("SELECT invocation_id, command, target_name, success FROM dbt_runs").fetchall()
    finally:
        con.close()


def _show_dbt_run(cli_runner, row: str) -> str:
    """Run `data history show` for a history row and return its output, whitespace-collapsed."""
    run_id = row.split("(", 1)[1].split(")", 1)[0]
    result = cli_runner.invoke(app, ["data", "history", "show", run_id])
    assert result.exit_code == 0, result.output
    return " ".join(result.stdout.split())


needs_tzset = pytest.mark.skipif(
    not hasattr(time, "tzset"), reason="pinning the local zone needs time.tzset, which Windows lacks"
)


class TestLocalTimeAcrossCommands:
    """`data status` and `data history` print the same run at the same local time (#322)."""

    @needs_tzset
    def test_status_and_history_show_the_same_local_clock_time(self, history_project, cli_runner, monkeypatch):
        from tycoon.utils.console import console

        monkeypatch.setattr(console, "width", 200)
        _write_tycoon_yml(history_project, with_sources=True)
        _seed_events(
            history_project,
            [
                RunCompleted(
                    source_id="src_a",
                    runtime_id="dlt-managed",
                    load_id="load-tz-1",
                    rows_loaded={"items": 7},
                    timestamp=datetime(2026, 12, 3, 19, 5, tzinfo=UTC),
                ),
            ],
        )
        with monkeypatch.context() as tz:
            tz.setenv("TZ", "America/New_York")
            time.tzset()
            try:
                status = cli_runner.invoke(app, ["data", "status"])
                listing = cli_runner.invoke(app, ["data", "history"])
                shown = cli_runner.invoke(app, ["data", "history", "show", "load-tz"])
            finally:
                tz.undo()
                time.tzset()

        local = "2026-12-03 14:05 -0500"
        for result in (status, listing, shown):
            assert result.exit_code == 0, result.output
            assert local in result.output
            assert "19:05" not in result.output


class TestLocalTimestamp:
    @pytest.fixture
    def _new_york(self, monkeypatch):
        with monkeypatch.context() as tz:
            tz.setenv("TZ", "America/New_York")
            time.tzset()
            yield
        time.tzset()

    def test_none_is_a_dash(self):
        from tycoon.utils.timefmt import local_timestamp

        assert local_timestamp(None) == "—"

    @needs_tzset
    @pytest.mark.usefixtures("_new_york")
    def test_aware_value_is_converted_to_local_time(self):
        from tycoon.utils.timefmt import local_timestamp

        assert local_timestamp(datetime(2026, 12, 3, 19, 5, tzinfo=UTC)) == "2026-12-03 14:05 -0500"

    @needs_tzset
    @pytest.mark.usefixtures("_new_york")
    def test_naive_value_is_treated_as_utc(self):
        from tycoon.utils.timefmt import local_timestamp

        assert local_timestamp(datetime(2026, 12, 3, 19, 5)) == "2026-12-03 14:05 -0500"


# ---------------------------------------------------------------------------
# Upgrading from a v0.2.6 store
# ---------------------------------------------------------------------------


class TestHistoryOnAV0_2_6Store:
    """A project whose run history was written by v0.2.6 reads the same through the backend."""

    @pytest.fixture
    def v0_2_6_project(self, history_project):
        from tests.fixtures.metadata_stores import v0_2_6_store, write_v0_2_6_events, write_v0_2_6_run_rows

        store = v0_2_6_store(history_project / ".tycoon" / "metadata.duckdb")
        write_v0_2_6_events(store)
        write_v0_2_6_run_rows(store)
        return history_project

    def test_lists_the_run(self, v0_2_6_project, cli_runner):
        result = cli_runner.invoke(app, ["data", "history"])
        assert result.exit_code == 0, result.stdout
        assert "chess/" in result.stdout
        assert "12 rows" in result.stdout

    def test_shows_the_run(self, v0_2_6_project, cli_runner):
        result = cli_runner.invoke(app, ["data", "history", "show", "00000000"])
        assert result.exit_code == 0, result.stdout
        assert "dlt load" in result.stdout
        assert "chess" in result.stdout
        assert "games" in result.stdout

    def test_missing_store_names_the_same_path_for_list_and_show(self, history_project, cli_runner):
        """Adds to the missing-store test above: `show` too, the path printed, and that nothing is created."""
        for args in (["data", "history"], ["data", "history", "show", "abc"]):
            result = cli_runner.invoke(app, args)
            assert result.exit_code == 0, result.stdout
            assert "No run history yet" in result.stdout
            assert Path(".tycoon", "metadata.duckdb").as_posix() in result.stdout.replace("\n", "").replace("\\", "/")
        assert not (history_project / ".tycoon" / "metadata.duckdb").exists()

    def test_flag_typo_fails_even_with_no_store_yet(self, history_project, cli_runner):
        """A bad flag is reported as such, not hidden behind the "No run history yet" exit 0."""
        result = cli_runner.invoke(app, ["data", "history", "--layer", "nonsense"])
        assert result.exit_code == 1
        assert "Invalid --layer" in result.output
        assert "No run history yet" not in result.output

    @pytest.mark.parametrize(
        ("args", "warning", "exit_code"),
        [
            (["data", "history"], "could not read run history", 0),
            (["data", "history", "show", "abc"], "could not read run detail", 1),
        ],
    )
    def test_unreadable_store_warns_instead_of_crashing(self, history_project, cli_runner, args, warning, exit_code):
        """A store that exists but isn't a database is reported as a warning, not a traceback."""
        store = history_project / ".tycoon" / "metadata.duckdb"
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_bytes(b"this is not a duckdb file" * 100)
        result = cli_runner.invoke(app, args)
        assert result.exit_code == exit_code, result.output
        assert warning in result.output
        assert "No run history yet" not in result.output
