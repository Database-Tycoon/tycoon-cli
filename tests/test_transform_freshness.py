"""`tycoon data transform freshness` and `run`, driven through the installed `tycoon` binary.

Every test copies one csv-import project that was initialised, ingested and
built once per module, then runs the real command against real dbt and real
DuckDB files. Nothing in tycoon is patched. HOME is a temp dir, the MotherDuck
token variables and every DBT_* setting are cleared, so no test can reach
MotherDuck or pick up a developer's dbt configuration.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tycoon.core.events import DbtRunCompleted, SourceFreshnessChecked
from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

pytestmark = pytest.mark.subprocess_e2e

# The csv-import template loads every CSV into raw_files.files. Each freshness
# table below points at that one table and differs only in loaded_at_field.
PASSING = """
      - name: loaded
        identifier: files
        loaded_at_field: "to_timestamp(_dlt_load_id::double)"
        freshness:
          warn_after: {count: 1, period: day}
          error_after: {count: 2, period: day}"""
WARNING = """
      - name: stale
        identifier: files
        loaded_at_field: "'2000-01-01 00:00:00'::timestamp"
        freshness:
          warn_after: {count: 1, period: day}"""
CAST_FAILURE = """
      - name: bad
        identifier: files
        loaded_at_field: "_dlt_load_id::timestamp"
        freshness:
          warn_after: {count: 1, period: day}"""

DETAILS_HINT = re.compile(r"tycoon data history show ([0-9a-f]{8})")


def _tycoon_bin() -> str:
    binary = shutil.which("tycoon")
    if not binary:
        pytest.skip("`tycoon` binary not on PATH. Run via `uv run pytest` so the venv's bin dir is active.")
    return binary


def _env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("DBT_")}
    for name in ("MOTHERDUCK_TOKEN", "motherduck_token"):
        env.pop(name, None)
    env["HOME"] = str(home)
    env["TYCOON_DISABLE_LLM_PROBE"] = "1"
    env["TYCOON_INIT_NO_VENV"] = "1"
    env["DBT_SEND_ANONYMOUS_USAGE_STATS"] = "false"
    # Wide enough that Rich never wraps a table row or a message mid-phrase.
    env["COLUMNS"] = "250"
    return env


class Project:
    def __init__(self, root: Path, env: dict[str, str]) -> None:
        self.root = root
        self.env = env

    def tycoon(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [_tycoon_bin(), *args],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

    def write_freshness_sources(self, *tables: str) -> None:
        (self.root / "dbt_project" / "models" / "staging" / "freshness_sources.yml").write_text(
            "version: 2\n\nsources:\n  - name: fresh\n    database: raw\n    schema: raw_files\n    tables:"
            + "".join(tables)
            + "\n"
        )

    def events(self) -> list[SourceFreshnessChecked]:
        with DuckDBFileBackend(self.root / ".tycoon" / "metadata.duckdb", read_only=True) as backend:
            return [e for e in backend.query_events() if isinstance(e, SourceFreshnessChecked)]

    def dbt_runs(self) -> list[DbtRunCompleted]:
        with DuckDBFileBackend(self.root / ".tycoon" / "metadata.duckdb", read_only=True) as backend:
            return [e for e in backend.query_events() if isinstance(e, DbtRunCompleted)]

    @property
    def freshness_log_dir(self) -> Path:
        return self.root / ".tycoon" / "logs" / "dbt-freshness"


def _ok(label: str, result: subprocess.CompletedProcess[str]) -> None:
    if result.returncode != 0:
        pytest.fail(f"{label} exited {result.returncode}\n{result.stdout}\n{result.stderr}")


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _history_row(history: str, ref: str) -> str:
    return next(line for line in history.splitlines() if ref in line)


def _run_id(result: subprocess.CompletedProcess[str]) -> str:
    match = DETAILS_HINT.search(result.stdout)
    assert match, result.stdout
    return match.group(1)


@pytest.fixture(scope="module")
def built_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A csv-import project after init, ingest and `transform run`."""
    home = tmp_path_factory.mktemp("home")
    # One level below the temp dir: `tycoon init` tests detect a dbt project in
    # any sibling of their own temp dir, and would offer this one.
    root = tmp_path_factory.mktemp("freshness-base") / "project"
    root.mkdir()
    project = Project(root, _env(home))
    _ok("tycoon init", project.tycoon("init", "--template", "csv-import", "--name", "demo"))
    _ok("tycoon data sources run files", project.tycoon("data", "sources", "run", "files"))
    _ok("tycoon data transform run", project.tycoon("data", "transform", "run"))
    return root


@pytest.fixture
def project(built_project: Path, tmp_path: Path) -> Project:
    root = tmp_path / "project"
    shutil.copytree(built_project, root)
    home = tmp_path / "home"
    home.mkdir()
    return Project(root, _env(home))


def test_runtime_error_fails_and_history_shows_its_cause(project: Project) -> None:
    project.write_freshness_sources(PASSING, WARNING, CAST_FAILURE)

    result = project.tycoon("data", "transform", "freshness")

    assert result.returncode == 1, _output(result)
    assert "3 sources checked: 1 pass, 1 warn, 1 runtime error." in _output(result)
    assert "dbt source freshness exited with code 1." in _output(result)

    history = project.tycoon("data", "history")
    _ok("data history", history)
    run_id = _run_id(result)
    row = _history_row(history.stdout, f"source freshness ({run_id})")
    assert "✗" in row
    assert "3 sources · 1 warn · 1 error" in row
    assert "run (" in history.stdout, "the earlier `transform run` must still be listed"

    show = project.tycoon("data", "history", "show", run_id)
    _ok("data history show", show)
    shown = _output(show)
    assert "dbt source freshness:" in shown
    assert "Status: failed" in shown
    assert "dbt exited with code 1: 1 source in error" in shown
    assert re.search(r"fresh\.loaded\s*│\s*pass", show.stdout)
    assert re.search(r"fresh\.stale\s*│\s*warn", show.stdout)
    assert re.search(r"fresh\.bad\s*│\s*runtime error", show.stdout)
    assert "Error: fresh.bad: Runtime Error in source bad" in shown
    assert "Conversion Error" in shown


def test_warning_exits_zero_and_is_marked(project: Project) -> None:
    project.write_freshness_sources(PASSING, WARNING)

    result = project.tycoon("data", "transform", "freshness")

    assert result.returncode == 0, _output(result)
    assert "2 sources checked: 1 pass, 1 warn." in _output(result)
    run_id = _run_id(result)

    history = project.tycoon("data", "history", "--tool", "dbt")
    row = _history_row(history.stdout, f"source freshness ({run_id})")
    assert "!" in row
    assert "2 sources · 1 warn" in row
    assert "error" not in row

    show = project.tycoon("data", "history", "show", run_id)
    assert "Status: success, with 1 warning" in _output(show)
    assert "Error:" not in show.stdout


def test_selector_matching_nothing_records_an_empty_check(project: Project) -> None:
    project.write_freshness_sources(PASSING)

    result = project.tycoon("data", "transform", "freshness", "--select", "source:nothing_here")

    assert result.returncode == 0, _output(result)
    assert "No sources checked." in _output(result)
    [event] = project.events()
    assert event.sources == []
    assert event.select == "source:nothing_here"
    assert event.exit_code == 0

    history = project.tycoon("data", "history")
    assert "no sources recorded" in _history_row(history.stdout, f"source freshness ({_run_id(result)})")
    show = project.tycoon("data", "history", "show", _run_id(result))
    assert "Status: success, but no sources checked" in _output(show)


def test_unreadable_results_are_reported_not_blamed_on_the_project(project: Project) -> None:
    project.write_freshness_sources(PASSING)
    # dbt honours DBT_TARGET_PATH, so sources.json lands outside dbt_project/target/.
    project.env["DBT_TARGET_PATH"] = str(project.root / "elsewhere")

    result = project.tycoon("data", "transform", "freshness")

    assert result.returncode == 0, _output(result)
    assert (project.root / "elsewhere" / "sources.json").exists()
    assert "dbt exited 0, but tycoon could not read all of its results:" in _output(result)
    assert "was not written by this dbt run" in _output(result)
    assert "No sources checked" not in _output(result)
    [event] = project.events()
    assert event.sources == []
    assert event.error is not None

    show = project.tycoon("data", "history", "show", _run_id(result))
    assert "Status: success, but its results could not be read" in _output(show)
    assert "was not written by this dbt run" in _output(show)


def test_dbt_usage_error_is_recorded_with_dbt_exit_code(project: Project) -> None:
    project.write_freshness_sources(PASSING)

    result = project.tycoon("data", "transform", "freshness", "--target", "nosuchtarget")

    assert result.returncode == 2, _output(result)
    [event] = project.events()
    assert event.exit_code == 2
    assert event.sources == []
    assert event.target == "nosuchtarget"
    show = project.tycoon("data", "history", "show", _run_id(result))
    assert "does not have a target named 'nosuchtarget'" in _output(show)


def test_motherduck_target_without_token_is_refused_before_dbt(project: Project) -> None:
    project.write_freshness_sources(PASSING)
    (project.root / "dbt_project" / "profiles.yml").write_text(
        "csv_import:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: md:analytics\n"
    )

    result = project.tycoon("data", "transform", "freshness")

    assert result.returncode == 1, _output(result)
    assert "No MotherDuck token for md:analytics: export MOTHERDUCK_TOKEN and run again." in _output(result)
    assert "Running:" not in result.stdout
    assert not project.freshness_log_dir.exists()
    assert project.events() == []


def _seed_025_metadata(meta: Path) -> None:
    """Rows as tycoon 0.2.5 wrote them: no exit_code on dbt, no zero_rows on dlt."""
    dlt_ts = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    dbt_ts = datetime(2026, 11, 20, 9, 5, tzinfo=UTC)
    rows = [
        {
            "event_id": "11111111-0000-0000-0000-000000000000",
            "event_type": "run_completed",
            "source_id": "files",
            "runtime_id": "dlt-managed",
            "timestamp": dlt_ts.isoformat(),
            "load_id": "1763629200.0",
            "duration_seconds": 4.2,
            "rows_loaded": {"files": 10},
            "tables_created": ["files"],
            "tables_updated": [],
        },
        {
            "event_id": "22222222-0000-0000-0000-000000000000",
            "event_type": "dbt_run_completed",
            "source_id": "dbt",
            "runtime_id": "dbt",
            "timestamp": dbt_ts.isoformat(),
            "command": "build",
            "target": "dev",
            "models_run": 3,
            "models_passed": 3,
            "models_errored": 0,
            "duration_seconds": 2.0,
            "error": None,
        },
    ]
    with DuckDBFileBackend(meta) as backend:
        for row in rows:
            backend.connection.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)",
                [
                    row["event_id"],
                    row["event_type"],
                    row["source_id"],
                    row["runtime_id"],
                    row["timestamp"],
                    json.dumps(row),
                ],
            )


def test_upgraded_project_keeps_its_history_and_its_dbt_log(project: Project) -> None:
    meta = project.root / ".tycoon" / "metadata.duckdb"
    meta.unlink()
    _seed_025_metadata(meta)
    shutil.rmtree(project.root / ".tycoon" / "logs", ignore_errors=True)
    dbt_log = project.root / "dbt_project" / "logs" / "dbt.log"
    dbt_log.parent.mkdir(exist_ok=True)
    dbt_log.write_text("12:00:00  Running with dbt=1.12.0\n12:00:01  Done.\n")
    before = dbt_log.read_bytes()
    project.write_freshness_sources(PASSING)

    result = project.tycoon("data", "transform", "freshness")

    assert result.returncode == 0, _output(result)
    assert "1 source checked: 1 pass." in _output(result)

    history = project.tycoon("data", "history")
    _ok("data history", history)
    assert "✓" in _history_row(history.stdout, f"source freshness ({_run_id(result)})")
    assert "✓" in _history_row(history.stdout, "build (22222222)")
    assert "files/17636292" in history.stdout
    old = project.tycoon("data", "history", "show", "22222222")
    assert "dbt build: 22222222" in _output(old)
    assert "Status: success" in _output(old)

    assert dbt_log.read_bytes() == before
    log_lines = (project.freshness_log_dir / "dbt.log").read_text().splitlines()
    assert log_lines
    assert all(isinstance(json.loads(line), dict) for line in log_lines)


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a read-only file")
def test_unwritable_metadata_warns_and_keeps_dbt_exit_code(project: Project) -> None:
    project.write_freshness_sources(PASSING)
    meta = project.root / ".tycoon" / "metadata.duckdb"
    meta.chmod(0o444)

    result = project.tycoon("data", "transform", "freshness")

    assert result.returncode == 0, _output(result)
    assert f"this run was not recorded in {meta}" in " ".join(result.stderr.split())
    assert "Details:" not in result.stdout
    meta.chmod(0o644)
    assert project.events() == []


def test_transform_run_on_a_corrupt_store_warns_once_and_keeps_dbt_exit_code(project: Project) -> None:
    """Both steps after dbt fail on a file that isn't DuckDB; the cause is reported on one line.

    The csv-import profile attaches the store, so dbt fails on it too and exits 2; tycoon keeps
    that exit code instead of replacing it with its own failure.
    """
    meta = project.root / ".tycoon" / "metadata.duckdb"
    meta.write_bytes(b"not a duckdb file" * 256)

    result = project.tycoon("data", "transform", "run")

    assert result.returncode == 2, _output(result)
    stderr = " ".join(result.stderr.split())
    assert f"Warning: this run was not recorded in {meta}: IO Error:" in stderr
    assert stderr.count("not recorded") == 1
    assert "Could not record" not in stderr
    assert "Could not refresh the Rill usage dashboards" not in stderr
    assert "dbt run exited with code 2" in _output(result)


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root can write a read-only file")
@pytest.mark.parametrize(("args", "dbt_exit_code"), [((), 0), (("--target", "nosuchtarget"), 2)])
def test_unrecorded_transform_run_says_why_and_keeps_dbt_exit_code(
    project: Project, args: tuple[str, ...], dbt_exit_code: int
) -> None:
    runs_before = project.dbt_runs()
    meta = project.root / ".tycoon" / "metadata.duckdb"
    meta.chmod(0o444)

    result = project.tycoon("data", "transform", "run", *args)

    assert result.returncode == dbt_exit_code, _output(result)
    stderr = " ".join(result.stderr.split())
    assert f"Warning: this run was not recorded in {meta}:" in stderr
    # The dashboard refresh fails on the same read-only file; that cause is reported once.
    assert stderr.count("not recorded") == 1
    assert "Could not refresh the Rill usage dashboards" not in stderr
    meta.chmod(0o644)
    assert project.dbt_runs() == runs_before


def test_osi_scaffold_that_cannot_write_reports_the_cause(project: Project) -> None:
    tycoon_yml = project.root / "tycoon.yml"
    tycoon_yml.write_text(tycoon_yml.read_text() + "\ntransform:\n  auto_osi_scaffold: true\n")
    (project.root / "dbt_project" / "semantic").write_text("a file where the OSI directory should be\n")

    result = project.tycoon("data", "transform", "run")

    assert result.returncode == 0, _output(result)
    output = _output(result)
    assert "OSI auto-scaffold failed for" in output
    assert "FileExistsError: [Errno 17] File exists:" in output
    assert project.dbt_runs()[-1].exit_code == 0
