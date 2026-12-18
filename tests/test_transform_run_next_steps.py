"""`data transform run` suggests only follow-ups that apply to the project's stack.

Each test builds a real tmp project with the shared factory, adjusts its
`tycoon.yml` through YAML, and runs the real command in-process. dbt is a stub
script that exits 0. Nothing in tycoon is patched.
"""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.cli import app

_SOURCE = {"type": "filesystem", "schema": "raw_files", "config": {"path": "data/in"}}


def _project(
    tmp_path: Path,
    monkeypatch,
    *,
    stack: dict | None = None,
    drop_stack_keys: tuple[str, ...] = (),
    sources: dict | None = None,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("MOTHERDUCK_TOKEN", "motherduck_token", "DBT_PROFILES_DIR"):
        monkeypatch.delenv(name, raising=False)

    root = make_tycoon_project(tmp_path / "project")
    dbt_dir = root / "dbt"
    (dbt_dir / "dbt_project.yml").write_text(yaml.dump({"name": "fx", "profile": "fx", "version": "1"}))
    profiles = {"fx": {"target": "dev", "outputs": {"dev": {"type": "duckdb", "path": "../data/fx.duckdb"}}}}
    (dbt_dir / "profiles.yml").write_text(yaml.dump(profiles))

    manifest = yaml.safe_load((root / "tycoon.yml").read_text())
    manifest["stack"].update(stack or {})
    for key in drop_stack_keys:
        manifest["stack"].pop(key, None)
    manifest["sources"] = sources or {}
    (root / "tycoon.yml").write_text(yaml.dump(manifest))

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dbt = bin_dir / "dbt"
    dbt.write_text("#!/bin/sh\nexit 0\n")
    dbt.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.chdir(root)


def _hints(cli_runner) -> str:
    result = cli_runner.invoke(app, ["data", "transform", "run"])
    assert result.exit_code == 0, result.output
    assert "What's next?" in result.output
    return result.output.split("What's next?", 1)[1]


def test_rill_managed_project_with_sources_gets_both_hints(cli_runner, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, stack={"bi": "rill", "bi_managed": True}, sources={"files": _SOURCE})

    hints = _hints(cli_runner)

    assert "tycoon start --only rill" in hints
    assert "tycoon data status" in hints


def test_project_that_predates_the_bi_keys_keeps_the_rill_hint(cli_runner, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, drop_stack_keys=("bi", "bi_managed"), sources={"files": _SOURCE})

    hints = _hints(cli_runner)

    assert "tycoon start --only rill" in hints


def test_other_bi_without_sources_is_pointed_at_history(cli_runner, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, stack={"bi": "other", "bi_managed": False})

    hints = _hints(cli_runner)

    assert "rill" not in hints
    assert "tycoon data status" not in hints
    assert "tycoon data history" in hints


def test_other_bi_with_sources_keeps_only_the_freshness_hint(cli_runner, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, stack={"bi": "other", "bi_managed": False}, sources={"files": _SOURCE})

    hints = _hints(cli_runner)

    assert "rill" not in hints
    assert "tycoon data status" in hints
    assert "tycoon data history" not in hints


def test_unmanaged_rill_is_not_suggested(cli_runner, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, stack={"bi": "rill", "bi_managed": False}, sources={"files": _SOURCE})

    assert "tycoon start --only rill" not in _hints(cli_runner)


def test_fivetran_project_without_sources_keeps_the_status_hint(cli_runner, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, stack={"ingestion": "fivetran", "bi": "other", "bi_managed": False})

    hints = _hints(cli_runner)

    assert "rill" not in hints
    assert "tycoon data status" in hints


def test_directory_without_tycoon_yml_keeps_both_hints(cli_runner, tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch)
    Path("tycoon.yml").unlink()
    Path("dbt").rename("dbt_project")

    hints = _hints(cli_runner)

    assert "tycoon start --only rill" in hints
    assert "tycoon data status" in hints
