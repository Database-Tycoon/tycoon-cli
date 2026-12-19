"""Regression tests for the per-layer "last build" line in `tycoon data status` (gh-390)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import duckdb
import pytest

from tycoon.cli import app
from tycoon.config import TycoonConfig
from tycoon.observability import capture_dbt, metadata_db_path
from tycoon.utils.timefmt import freshness_label


def _model_node(name: str, folder: str) -> dict:
    return {
        "resource_type": "model",
        "name": name,
        "schema": "main",
        "original_file_path": f"models/{folder}/{name}.sql",
        "config": {"meta": {}},
    }


def _write_run_results(dbt_dir: Path, unique_ids: list[str], started_at: datetime) -> None:
    """Write a run_results.json shaped like dbt's, which has no top-level ``success`` key."""
    stamp = started_at.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    results = [
        {
            "unique_id": uid,
            "status": "success",
            "execution_time": 0.5,
            "timing": [{"name": "execute", "started_at": stamp, "completed_at": stamp}],
            "adapter_response": {"rows_affected": 1},
            "message": "OK",
        }
        for uid in unique_ids
    ]
    payload = {
        "metadata": {"invocation_id": "inv-390", "dbt_version": "1.12.0", "generated_at": stamp},
        "args": {"which": "build", "target": "dev"},
        "results": results,
        "elapsed_time": 1.0,
    }
    (dbt_dir / "target" / "run_results.json").write_text(json.dumps(payload))


@pytest.fixture
def status_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TycoonConfig:
    (tmp_path / "tycoon.yml").write_text(
        "name: test\nversion: 0.1.0\ndatabase:\n  raw: data/raw.duckdb\n"
        "  warehouse: data/warehouse.duckdb\nsources: {}\n"
    )

    cfg = TycoonConfig(project_root=tmp_path)
    monkeypatch.chdir(tmp_path)

    target = cfg.dbt_project_dir / "target"
    target.mkdir(parents=True)
    nodes = {
        "model.p.stg_orders": _model_node("stg_orders", "staging"),
        "model.p.int_orders": _model_node("int_orders", "intermediate"),
        "model.p.fct_orders": _model_node("fct_orders", "marts"),
    }
    (target / "manifest.json").write_text(json.dumps({"nodes": nodes}))
    return cfg


def _summary_lines(stdout: str) -> list[str]:
    return [line.strip() for line in stdout.splitlines() if "last build" in line]


class TestLayerLastBuild:
    def test_layers_built_by_a_captured_run_show_its_age(self, status_project: TycoonConfig, cli_runner) -> None:
        started = datetime.now(tz=UTC) - timedelta(hours=2)
        _write_run_results(status_project.dbt_project_dir, ["model.p.stg_orders", "model.p.fct_orders"], started)
        assert capture_dbt(metadata_db_path(status_project.root), status_project.dbt_project_dir) == "inv-390"

        result = cli_runner.invoke(app, ["data", "status"])

        assert result.exit_code == 0, result.stdout
        assert _summary_lines(result.stdout) == [
            "1 model(s) — last build 2h ago",
            "1 model(s) — last build never",
            "1 model(s) — last build 2h ago",
        ]

    def test_ledger_with_null_success_still_counts_successful_nodes(
        self, status_project: TycoonConfig, cli_runner
    ) -> None:
        started = datetime.now(tz=UTC) - timedelta(hours=2)
        _write_run_results(status_project.dbt_project_dir, ["model.p.stg_orders"], started)
        meta = metadata_db_path(status_project.root)
        capture_dbt(meta, status_project.dbt_project_dir)
        with duckdb.connect(str(meta)) as con:
            con.execute("UPDATE dbt_runs SET success = NULL")
            assert con.execute("SELECT count(*), count(success) FROM dbt_runs").fetchone() == (1, 0)

        result = cli_runner.invoke(app, ["data", "status"])

        assert result.exit_code == 0, result.output
        assert _summary_lines(result.stdout) == [
            "1 model(s) — last build 2h ago",
            "1 model(s) — last build never",
            "1 model(s) — last build never",
        ]

    @pytest.mark.parametrize("tz", ["UTC", "America/New_York", "Asia/Tokyo"])
    def test_build_age_does_not_depend_on_local_time_zone(self, status_project: TycoonConfig, tz: str) -> None:
        started = datetime.now(tz=UTC) - timedelta(hours=2)
        _write_run_results(status_project.dbt_project_dir, ["model.p.stg_orders"], started)
        capture = (
            "import sys\n"
            "from pathlib import Path\n"
            "from tycoon.observability import capture_dbt\n"
            "capture_dbt(Path(sys.argv[1]), Path(sys.argv[2]))\n"
        )
        # DuckDB fixes its session time zone when the process starts, so a
        # non-UTC zone can only be exercised from a fresh interpreter. Capture
        # and status run in separate processes, as they do for a user.
        env = {**os.environ, "TZ": tz, "COLUMNS": "200"}
        meta = metadata_db_path(status_project.root)
        subprocess.run(
            [sys.executable, "-c", capture, str(meta), str(status_project.dbt_project_dir)],
            env=env,
            check=True,
        )

        out = _status_in_subprocess(status_project.root, env)

        assert _summary_lines(out)[0] == "1 model(s) — last build 2h ago"


def _status_in_subprocess(root: Path, env: dict[str, str]) -> str:
    result = subprocess.run(
        [sys.executable, "-m", "tycoon", "data", "status"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


# What `tycoon init` wrote in 0.1.9: no schema_version, the Dagster `orchestrator` keys that
# StackConfig defaulted, and the nao `ask` block that 0.1.10 retired.
_YML_0_1_9 = """\
name: legacy-shop
version: 0.1.0
description: A project created by tycoon 0.1.9
database:
  raw: data/raw.duckdb
  warehouse: data/warehouse.duckdb
sources:
  orders:
    type: filesystem
    schema: raw_orders
    config:
      path: data/input
stack:
  ingestion: dlt
  ingestion_managed: true
  warehouse: duckdb
  transformation: dbt
  transformation_managed: true
  bi: rill
  bi_managed: true
  orchestrator: dagster
  orchestrator_managed: true
ask:
  port: 5005
  include_schemas: []
  exclude_schemas: []
"""


class TestUpgradedProject:
    def test_a_0_1_9_project_runs_data_status_cleanly(self, tmp_path: Path, monkeypatch, cli_runner) -> None:
        (tmp_path / "tycoon.yml").write_text(_YML_0_1_9)
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(app, ["data", "status"])

        assert result.exit_code == 0, result.output
        assert "Traceback" not in result.output
        assert "Invalid tycoon.yml" not in result.output
        assert "orders" in result.stdout
        assert "No dbt manifest yet" in result.stdout

    @pytest.mark.parametrize("tz", ["America/New_York", "Asia/Tokyo"])
    def test_a_v0_2_6_store_shows_the_same_sources_and_builds(self, tmp_path: Path, tz: str) -> None:
        (tmp_path / "tycoon.yml").write_text(
            "name: shop\nversion: 0.1.0\ndatabase:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\n"
            "sources:\n  chess:\n    type: rest_api\n    schema: raw_chess\n"
        )
        target = tmp_path / "dbt_project" / "target"
        target.mkdir(parents=True)
        nodes = {
            "model.shop.orders": _model_node("orders", "staging"),
            "model.shop.customers": _model_node("customers", "marts"),
        }
        (target / "manifest.json").write_text(json.dumps({"nodes": nodes}))
        # v0.2.6 wrote its naive TIMESTAMP columns in the user's time zone, so the
        # store is built in the same zone the status command later runs in.
        repo_root = Path(__file__).resolve().parents[1]
        env = {
            **os.environ,
            "TZ": tz,
            "COLUMNS": "200",
            "PYTHONPATH": os.pathsep.join(filter(None, [str(repo_root), os.environ.get("PYTHONPATH")])),
        }
        build_store = (
            "import sys\n"
            "from pathlib import Path\n"
            "from tests.fixtures.metadata_stores import v0_2_6_store, write_v0_2_6_events, write_v0_2_6_run_rows\n"
            "meta = v0_2_6_store(Path(sys.argv[1]))\n"
            "write_v0_2_6_events(meta)\n"
            "write_v0_2_6_run_rows(meta)\n"
        )
        subprocess.run([sys.executable, "-c", build_store, str(metadata_db_path(tmp_path))], env=env, check=True)

        out = _status_in_subprocess(tmp_path, env)

        synced = datetime(2026, 12, 1, 9, 5, tzinfo=UTC)
        built = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
        chess_row = next(line for line in out.splitlines() if "chess" in line)
        assert [cell.strip() for cell in chess_row.split("│") if cell.strip()] == [
            "chess",
            "dlt",
            "raw_chess",
            synced.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M %z"),
            freshness_label(synced)[0],
            "1",
            "1",
            "12",
        ]
        assert _summary_lines(out) == [
            f"1 model(s) — last build {freshness_label(built)[0]}",
            f"1 model(s) — last build {freshness_label(built)[0]}",
        ]
