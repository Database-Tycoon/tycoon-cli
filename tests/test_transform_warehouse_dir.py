"""`data transform run` creates the warehouse directory before dbt starts.

Each test builds a real tmp project with the shared factory and a real
`profiles.yml`, and runs the real command in-process. dbt is a stub script that
records whether the profile's directory existed when it started. Nothing in
tycoon is patched.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
import yaml

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.cli import app
from tycoon.dbt_profiles import local_duckdb_file


def _project(tmp_path: Path, monkeypatch, path: str) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("MOTHERDUCK_TOKEN", "motherduck_token", "DBT_PROFILES_DIR"):
        monkeypatch.delenv(name, raising=False)

    root = make_tycoon_project(tmp_path / "project")
    shutil.rmtree(root / "data")
    dbt_dir = root / "dbt"
    (dbt_dir / "dbt_project.yml").write_text(yaml.dump({"name": "fx", "profile": "fx", "version": "1"}))
    profiles = {"fx": {"target": "dev", "outputs": {"dev": {"type": "duckdb", "path": path}}}}
    (dbt_dir / "profiles.yml").write_text(yaml.dump(profiles))

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dbt = bin_dir / "dbt"
    dbt.write_text(f'#!/bin/sh\nif [ -d "{root / "data"}" ]; then touch "{root / "dir_existed"}"; fi\nexit 0\n')
    dbt.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.chdir(root)
    return root


def test_missing_warehouse_directory_is_created_before_dbt_starts(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch, "../data/fx.duckdb")
    assert not (root / "data").exists()

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert (root / "dir_existed").exists()
    assert (root / "data").is_dir()
    assert not (root / "data" / "fx.duckdb").exists()


def test_existing_warehouse_directory_and_file_are_untouched(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch, "../data/fx.duckdb")
    (root / "data").mkdir()
    (root / "data" / "fx.duckdb").write_bytes(b"keep")

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert (root / "data" / "fx.duckdb").read_bytes() == b"keep"


@pytest.mark.parametrize(
    "path", [":memory:", "s3://bucket/fx.duckdb", "{{ env_var('FX_DB') }}", "{% if true %}a{% endif %}.duckdb"]
)
def test_non_local_targets_create_nothing(cli_runner, tmp_path, monkeypatch, path):
    root = _project(tmp_path, monkeypatch, path)
    before = {p.name for p in root.parent.iterdir()} | {p.name for p in (root / "dbt").iterdir()}

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    after = {p.name for p in root.parent.iterdir()} | {p.name for p in (root / "dbt").iterdir()}
    assert after - before <= {"target"}
    assert not (root / "data").exists()


def test_motherduck_target_is_refused_without_creating_anything(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch, "md:fx")

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code != 0
    assert not (root / "data").exists()
    assert not (root / "dir_existed").exists()


def test_uncreatable_directory_is_reported_and_dbt_still_runs(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch, "../data/fx.duckdb")
    (root / "data").write_text("a file where the directory should be")

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "Could not create" in " ".join(result.output.split())
    assert (root / "data").is_file()


def test_uncreatable_directory_message_keeps_bracketed_path_segments(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch, "../[x]data/fx.duckdb")
    (root / "[x]data").write_text("a file where the directory should be")

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert "[x]data" in "".join(result.output.split())


def _assert_dbt_still_runs_quietly(result, root):
    assert result.exit_code == 0, result.output
    assert (root / "dbt_ran").exists()
    assert "Traceback" not in result.output
    assert "RuntimeError" not in result.output
    assert len([line for line in result.output.splitlines() if "Could not" in line]) <= 1


def test_unresolvable_home_in_path_skips_the_step_and_dbt_still_runs(cli_runner, tmp_path, monkeypatch):
    root = _project(tmp_path, monkeypatch, "~nosuchuser_tycoon/a.duckdb")
    (tmp_path / "bin" / "dbt").write_text(f'#!/bin/sh\ntouch "{root / "dbt_ran"}"\nexit 0\n')

    result = cli_runner.invoke(app, ["data", "transform", "run"])

    assert result.exit_code == 0, result.output
    assert (root / "dbt_ran").exists()
    assert "Traceback" not in result.output
    assert "Could not" not in result.output
    assert not (root / "data").exists()


def test_local_duckdb_file_resolves_against_the_dbt_project_dir(tmp_path):
    dbt_dir = tmp_path / "dbt"
    assert local_duckdb_file({"type": "duckdb", "path": "../data/a.duckdb"}, dbt_dir) == dbt_dir / "../data/a.duckdb"
    absolute = tmp_path / "x" / "a.duckdb"
    assert local_duckdb_file({"type": "duckdb", "path": str(absolute)}, dbt_dir) == absolute
    assert local_duckdb_file({"type": "snowflake", "path": "a.duckdb"}, dbt_dir) is None
    assert local_duckdb_file({"type": "duckdb"}, dbt_dir) is None
    assert local_duckdb_file({"type": "duckdb", "path": "motherduck:fx"}, dbt_dir) is None
    assert local_duckdb_file({"type": "duckdb", "path": "~nosuchuser_tycoon/a.duckdb"}, dbt_dir) is None
