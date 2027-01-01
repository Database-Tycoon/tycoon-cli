"""`data run-all` prepares the dbt target as `data transform` does (#772).

Each test builds a real tmp project shaped like a fresh clone and runs the real
command in-process. dbt is a stub script that records, when it starts, whether
the warehouse directory and the metadata store existed. Nothing in tycoon is
patched.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
import yaml

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.cli import app

_COMMANDS = {
    "run-all": ["data", "run-all", "--skip-ingest"],
    "transform": ["data", "transform", "build"],
}


@pytest.fixture
def fresh_clone(tmp_path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("MOTHERDUCK_TOKEN", "motherduck_token", "DBT_PROFILES_DIR"):
        monkeypatch.delenv(name, raising=False)

    root = make_tycoon_project(tmp_path / "project")
    shutil.rmtree(root / "data")
    (root / ".tycoon" / "metadata.duckdb").unlink()
    (root / "dbt" / "dbt_project.yml").write_text(yaml.dump({"name": "fx", "profile": "fx", "version": "1"}))
    _write_profiles(root / "dbt")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dbt = bin_dir / "dbt"
    dbt.write_text(
        "#!/bin/sh\n"
        f'touch "{root / "dbt_started"}"\n'
        f'if [ -d "{root / "data"}" ]; then touch "{root / "dir_at_start"}"; fi\n'
        f'if [ -f "{root / ".tycoon" / "metadata.duckdb"}" ]; then touch "{root / "store_at_start"}"; fi\n'
    )
    dbt.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.chdir(root)
    return root


def _write_profiles(directory: Path) -> None:
    dev = {
        "type": "duckdb",
        "path": "../data/fx.duckdb",
        "attach": [{"path": "../.tycoon/metadata.duckdb", "alias": "tycoon_meta", "read_only": True}],
    }
    directory.mkdir(exist_ok=True)
    (directory / "profiles.yml").write_text(yaml.dump({"fx": {"target": "dev", "outputs": {"dev": dev}}}))


@pytest.mark.parametrize("args", _COMMANDS.values(), ids=_COMMANDS.keys())
def test_fresh_clone_has_the_directory_and_store_before_dbt_starts(cli_runner, fresh_clone, args):
    result = cli_runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    assert (fresh_clone / "dir_at_start").exists()
    assert (fresh_clone / "store_at_start").exists()
    assert not (fresh_clone / "data" / "fx.duckdb").exists()
    assert "Created the metadata store" in " ".join(result.output.split())


@pytest.mark.parametrize("args", _COMMANDS.values(), ids=_COMMANDS.keys())
def test_setup_failures_warn_and_dbt_still_runs(cli_runner, fresh_clone, args):
    shutil.rmtree(fresh_clone / ".tycoon")
    for name in ("data", ".tycoon"):
        (fresh_clone / name).write_text("a file where the directory should be")

    result = cli_runner.invoke(app, args)

    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert output.count("Could not create") == 2
    assert "Could not create the metadata store" in output
    assert (fresh_clone / "dbt_started").exists()


def test_run_all_ignores_a_profile_dbt_will_not_read(cli_runner, fresh_clone):
    (fresh_clone / "dbt" / "profiles.yml").unlink()
    _write_profiles(fresh_clone.parent / "home" / ".dbt")

    result = cli_runner.invoke(app, _COMMANDS["run-all"])

    assert result.exit_code == 0, result.output
    assert (fresh_clone / "dbt_started").exists()
    assert not (fresh_clone / "dir_at_start").exists()
    assert not (fresh_clone / "store_at_start").exists()
