"""`data transform docs` generates the dbt docs, then serves them (#428).

Each test runs the real command in-process on a real tmp project. The dbt it
finds is a wrapper script that records each call. The wrapper answers
`docs serve` itself, since the real one blocks until Ctrl-C, and passes
everything else to a real dbt or to a stub that exits with a given code.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.cli import app
from tycoon.core.events import DbtRunCompleted
from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """A factory project with one dbt model and a profiles.yml in the dbt project directory."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("DBT_SEND_ANONYMOUS_USAGE_STATS", "false")
    for name in ("MOTHERDUCK_TOKEN", "motherduck_token", "DBT_PROFILES_DIR"):
        monkeypatch.delenv(name, raising=False)

    root = make_tycoon_project(tmp_path / "project")
    dbt_dir = root / "dbt"
    (dbt_dir / "dbt_project.yml").write_text(yaml.dump({"name": "fx", "profile": "fx", "version": "1.0.0"}))
    (dbt_dir / "models").mkdir(exist_ok=True)
    (dbt_dir / "models" / "orders.sql").write_text("select 1 as id\n")
    outputs = {name: {"type": "duckdb", "path": f"../data/fx_{name}.duckdb"} for name in ("dev", "prod")}
    (dbt_dir / "profiles.yml").write_text(yaml.dump({"fx": {"target": "dev", "outputs": outputs}}))
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def install_dbt(tmp_path: Path, monkeypatch) -> Callable[..., None]:
    """Put the wrapper dbt next to the running Python, where transform looks first."""

    def install(generate: str, *, serve_exit: int = 0) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        dbt = bin_dir / "dbt"
        dbt.write_text(
            f'#!/bin/sh\necho "$@" >> "{tmp_path / "dbt_calls"}"\n'
            f'if [ "$1 $2" = "docs serve" ]; then exit {serve_exit}; fi\n{generate}\n'
        )
        dbt.chmod(0o755)
        monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))

    return install


def _dbt_calls(project: Path) -> list[str]:
    return (project.parent / "dbt_calls").read_text().splitlines()


def test_docs_builds_the_site_with_a_profiles_yml_in_the_dbt_project(cli_runner, project, install_dbt):
    real_dbt = shutil.which("dbt", path=str(Path(sys.executable).parent))
    assert real_dbt is not None
    install_dbt(f'exec "{real_dbt}" "$@"')

    result = cli_runner.invoke(app, ["data", "transform", "docs", "--port", "9090"])

    assert result.exit_code == 0, result.output
    assert (project / "dbt" / "target" / "catalog.json").is_file()
    assert (project / "dbt" / "target" / "index.html").is_file()
    assert _dbt_calls(project)[-1].startswith("docs serve --port 9090 ")
    with DuckDBFileBackend(project / ".tycoon" / "metadata.duckdb") as backend:
        [run] = [e for e in backend.query_events() if isinstance(e, DbtRunCompleted)]
    assert (run.command, run.exit_code) == ("docs", 0)


def test_docs_puts_every_option_after_generate(cli_runner, project, install_dbt):
    install_dbt("exit 0")
    profiles_dir = project / "dbt"

    result = cli_runner.invoke(
        app,
        ["data", "transform", "docs", "--target", "prod", "--profile", "fx", "--profiles-dir", str(profiles_dir)],
    )

    assert result.exit_code == 0, result.output
    assert _dbt_calls(project) == [
        f"docs generate --target prod --profiles-dir {profiles_dir} --profile fx",
        f"docs serve --port 8080 --target prod --profiles-dir {profiles_dir} --profile fx",
    ]


def test_docs_does_not_serve_when_generate_fails(cli_runner, project, install_dbt):
    install_dbt("exit 2")

    result = cli_runner.invoke(app, ["data", "transform", "docs"])

    assert result.exit_code == 2, result.output
    assert "dbt docs generate failed with code 2." in result.output
    assert [call.split()[:2] for call in _dbt_calls(project)] == [["docs", "generate"]]


def test_docs_reports_a_server_that_does_not_start(cli_runner, project, install_dbt):
    install_dbt("exit 0", serve_exit=1)

    result = cli_runner.invoke(app, ["data", "transform", "docs"])

    assert result.exit_code == 1, result.output
    assert "dbt docs serve failed with code 1." in result.output
