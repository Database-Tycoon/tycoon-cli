"""`tycoon data status` says why it can't show run history (gh-692).

Each test builds a real project and a real `.tycoon/metadata.duckdb`; the
corrupt case is a file of garbage bytes, which is what DuckDB sees after a
truncated copy or a bad sync.
"""

from __future__ import annotations

import json
import select
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tycoon.cli import app
from tycoon.core.events import RunCompleted
from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend
from tycoon.observability import ensure_schema, metadata_db_path

_YML = (
    "name: test\nversion: 0.1.0\nschema_version: 2\n"
    "database:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\n"
    "sources:\n  shop:\n    type: rest_api\n    schema: raw_shop\n"
)
_MODEL = {
    "resource_type": "model",
    "name": "stg_orders",
    "schema": "main",
    "original_file_path": "models/staging/stg_orders.sql",
    "config": {"meta": {}},
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "tycoon.yml").write_text(_YML)
    target = tmp_path / "dbt_project" / "target"
    target.mkdir(parents=True)
    (target / "manifest.json").write_text(json.dumps({"nodes": {"model.p.stg_orders": _MODEL}}))
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _warn_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith("WARN ")]


def test_corrupt_metadata_warns_and_the_view_still_renders(project: Path, cli_runner) -> None:
    meta = metadata_db_path(project)
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_bytes(b"not a duckdb file" * 256)

    result = cli_runner.invoke(app, ["data", "status"])

    assert result.exit_code == 0, result.output
    warns = _warn_lines(result.stderr)
    assert len(warns) == 1, warns
    assert warns[0].startswith("WARN Run history could not be read: IOException")
    assert "not a valid DuckDB database file" in warns[0]
    assert "Showing sources without run history." in warns[0]
    assert warns[0].count(str(metadata_db_path(project))) <= 1
    assert "shop" in result.stdout
    assert "last build never" in result.stdout


def test_events_without_dbt_tables_is_not_an_error(project: Path, cli_runner) -> None:
    """A project where only dlt has run: the dbt tables are absent, which is normal."""
    with DuckDBFileBackend(metadata_db_path(project)) as backend:
        backend.append_event(
            RunCompleted(
                source_id="shop",
                runtime_id="dlt-managed",
                timestamp=datetime.now(tz=UTC),
                rows_loaded={"orders": 3},
            )
        )

    result = cli_runner.invoke(app, ["data", "status"])

    assert result.exit_code == 0, result.output
    assert _warn_lines(result.stderr) == []
    assert "last build never" in result.stdout


def test_metadata_from_before_the_events_table_is_not_an_error(project: Path, cli_runner) -> None:
    """A 0.1.x project: observability tables exist, the events table does not."""
    ensure_schema(metadata_db_path(project))

    result = cli_runner.invoke(app, ["data", "status"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""


def test_a_project_with_no_run_history_shows_none_and_creates_no_store(project: Path, cli_runner) -> None:
    result = cli_runner.invoke(app, ["data", "status"])

    assert result.exit_code == 0, result.output
    assert result.stderr == ""
    assert "last build never" in result.stdout
    assert not metadata_db_path(project).parent.exists()


def test_a_store_locked_by_another_process_warns_once(project: Path, cli_runner) -> None:
    meta = metadata_db_path(project)
    ensure_schema(meta)
    hold_lock = "import sys, duckdb\ncon = duckdb.connect(sys.argv[1])\nprint('locked', flush=True)\nsys.stdin.read()\n"
    holder = subprocess.Popen(
        [sys.executable, "-c", hold_lock, str(meta)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout is not None
        ready, _, _ = select.select([holder.stdout], [], [], 30)
        if not ready:
            pytest.fail("the process holding the store's lock did not start within 30s")
        assert holder.stdout.readline().strip() == "locked"
        result = cli_runner.invoke(app, ["data", "status"])
    finally:
        holder.kill()
        holder.communicate()

    assert result.exit_code == 0, result.output
    warns = _warn_lines(result.stderr)
    assert len(warns) == 1, warns
    assert warns[0].startswith("WARN Run history could not be read: IOException")
    assert "lock" in warns[0]
    assert "shop" in result.stdout
    assert "last build never" in result.stdout
