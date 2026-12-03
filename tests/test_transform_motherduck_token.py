"""`data transform` and `data run-all` refuse a MotherDuck dbt target with no token (#492).

dbt-duckdb opens the MotherDuck connection itself, so with no token it starts a
browser sign-in and waits. Every test runs a real tmp project with a real
profiles.yml, an empty HOME and both token variables cleared. dbt is a stub
script that records each call, so nothing here reaches MotherDuck, and a test
can tell whether dbt was started at all.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

from tycoon.cli import app

pytestmark = pytest.mark.usefixtures("fake_venv")

MD_PATH = {"type": "duckdb", "path": "md:analytics"}
MD_ATTACH = {
    "type": "duckdb",
    "path": "../data/marketing_dev.duckdb",
    "attach": [{"path": "md:marketing_dlt_prod", "alias": "dlt_source"}],
}
LOCAL = {"type": "duckdb", "path": "../data/warehouse.duckdb"}


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    """A tycoon project with a dbt project, an empty HOME, no token and a stub dbt."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("MOTHERDUCK_TOKEN", "motherduck_token", "DBT_PROFILES_DIR"):
        monkeypatch.delenv(name, raising=False)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dbt = bin_dir / "dbt"
    dbt.write_text(f'#!/bin/sh\necho "$@" >> "{tmp_path / "dbt_calls"}"\nexit 0\n')
    dbt.chmod(0o755)
    # transform and run-all prefer the dbt next to the running Python.
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")

    root = tmp_path / "project"
    dbt_dir = root / "dbt_project"
    dbt_dir.mkdir(parents=True)
    (root / "tycoon.yml").write_text("name: test\nsources: {}\n")
    (dbt_dir / "dbt_project.yml").write_text(yaml.dump({"name": "p", "profile": "p", "version": "1"}))
    monkeypatch.chdir(root)
    _point_config_at(monkeypatch, root)
    return root


def _point_config_at(monkeypatch, root: Path) -> None:
    """transform still reads the cwd-bound config singleton, built when tycoon was first imported.

    Same as ``_rebind_config`` in test_run_all.py and test_templates_e2e.py; all
    three go once transform takes its config explicitly (#175).
    """
    import tycoon.config as cfg_mod
    from tycoon.commands import transform as transform_mod
    from tycoon.config import TycoonConfig

    cfg = TycoonConfig(project_root=root)
    monkeypatch.setattr(transform_mod, "config", cfg)
    monkeypatch.setattr(cfg_mod, "config", cfg)


def _write_profile(project: Path, target: dict) -> None:
    profiles = {"p": {"target": "dev", "outputs": {"dev": target}}}
    (project / "dbt_project" / "profiles.yml").write_text(yaml.dump(profiles))


def _dbt_calls(project: Path) -> list[str]:
    calls = project.parent / "dbt_calls"
    return calls.read_text().splitlines() if calls.exists() else []


def _flat(output: str) -> str:
    return " ".join(output.split())


@pytest.mark.parametrize("subcommand", ["run", "test", "build", "docs"])
def test_transform_refuses_motherduck_path_without_token(cli_runner, project, subcommand):
    _write_profile(project, MD_PATH)

    result = cli_runner.invoke(app, ["data", "transform", subcommand])

    assert result.exit_code == 1, result.output
    assert "No MotherDuck token for md:analytics: export MOTHERDUCK_TOKEN and run again." in _flat(result.output)
    assert _dbt_calls(project) == []


def test_transform_refuses_motherduck_prefix(cli_runner, project):
    _write_profile(project, {"type": "duckdb", "path": "motherduck:analytics?attach_mode=single"})

    result = cli_runner.invoke(app, ["data", "transform", "build"])

    assert result.exit_code == 1, result.output
    assert "No MotherDuck token for motherduck:analytics:" in _flat(result.output)
    assert _dbt_calls(project) == []


def test_transform_refuses_motherduck_attach_on_a_local_path(cli_runner, project):
    _write_profile(project, MD_ATTACH)

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 1, result.output
    assert "No MotherDuck token for md:marketing_dlt_prod:" in _flat(result.output)
    assert _dbt_calls(project) == []


def test_transform_runs_with_token_in_profile_settings(cli_runner, project):
    _write_profile(project, {**MD_ATTACH, "settings": {"motherduck_token": "profile-token"}})

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert [call.split()[0] for call in _dbt_calls(project)] == ["run"]


def test_transform_runs_with_token_in_motherduck_plugin_config(cli_runner, project):
    _write_profile(project, {**MD_PATH, "plugins": [{"module": "motherduck", "config": {"token": "plugin-token"}}]})

    result = cli_runner.invoke(app, ["data", "transform", "build"])

    assert result.exit_code == 0, result.output
    assert [call.split()[0] for call in _dbt_calls(project)] == ["build"]


def test_transform_runs_md_path_with_token_in_settings(cli_runner, project):
    _write_profile(project, {**MD_PATH, "settings": {"motherduck_token": "profile-token"}})

    result = cli_runner.invoke(app, ["data", "transform", "build"])

    assert result.exit_code == 0, result.output
    assert [call.split()[0] for call in _dbt_calls(project)] == ["build"]


def test_transform_refuses_md_path_with_settings_token_and_md_attach(cli_runner, project):
    # With a MotherDuck attachment, dbt-duckdb applies settings only after connecting to the md: path.
    target = {**MD_PATH, "attach": [{"path": "md:raw"}], "settings": {"motherduck_token": "profile-token"}}
    _write_profile(project, target)

    result = cli_runner.invoke(app, ["data", "transform", "build"])

    assert result.exit_code == 1, result.output
    assert "No MotherDuck token for md:analytics:" in _flat(result.output)
    assert _dbt_calls(project) == []


def test_transform_runs_with_token_in_environment(cli_runner, project, monkeypatch):
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "env-token")
    _write_profile(project, MD_PATH)

    result = cli_runner.invoke(app, ["data", "transform", "build"])

    assert result.exit_code == 0, result.output
    assert [call.split()[0] for call in _dbt_calls(project)] == ["build"]


def test_transform_runs_local_target_without_token(cli_runner, project):
    _write_profile(project, LOCAL)

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "MotherDuck" not in result.output
    assert [call.split()[0] for call in _dbt_calls(project)] == ["run"]


def test_run_all_refuses_motherduck_target_without_token(cli_runner, project):
    _write_profile(project, MD_ATTACH)

    result = cli_runner.invoke(app, ["data", "run-all", "--skip-ingest"])

    assert result.exit_code == 1, result.output
    assert "No MotherDuck token for md:marketing_dlt_prod: export MOTHERDUCK_TOKEN and run again." in _flat(
        result.output
    )
    assert _dbt_calls(project) == []


def test_run_all_builds_with_token_in_environment(cli_runner, project, monkeypatch):
    monkeypatch.setenv("motherduck_token", "env-token")
    _write_profile(project, MD_ATTACH)

    result = cli_runner.invoke(app, ["data", "run-all", "--skip-ingest"])

    assert result.exit_code == 0, result.output
    assert [call.split()[0] for call in _dbt_calls(project)] == ["build"]


def test_run_all_ignores_a_profile_dbt_would_not_read(cli_runner, project):
    # run-all passes --profiles-dir <dbt project>; a ~/.dbt profile is never read.
    home_dbt = Path.home() / ".dbt"
    home_dbt.mkdir()
    (home_dbt / "profiles.yml").write_text(yaml.dump({"p": {"target": "dev", "outputs": {"dev": MD_PATH}}}))

    result = cli_runner.invoke(app, ["data", "run-all", "--skip-ingest"])

    assert "MotherDuck" not in result.output
    assert [call.split()[0] for call in _dbt_calls(project)] == ["build"]
