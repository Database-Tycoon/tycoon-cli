"""The root CLI callback builds one TycoonConfig per invocation, from the working directory (gh-175)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import click
import pytest

from tycoon.cli import app
from tycoon.commands.context import project_config


def _write_project(root: Path, source: str) -> Path:
    root.mkdir(parents=True)
    (root / "tycoon.yml").write_text(
        f"name: {root.name}\n"
        "schema_version: 2\n"
        "sources:\n"
        f"  {source}:\n"
        "    type: filesystem\n"
        f"    schema: {source}\n"
        "    config:\n"
        "      path: data/in\n"
    )
    return root


class TestConfigFollowsTheWorkingDirectory:
    def test_each_invocation_reads_the_project_it_runs_in(self, cli_runner, tmp_path, monkeypatch):
        """`data status` still reads the module-level `config`, so this also shows that
        not-yet-migrated modules see the project the root callback loaded."""
        alpha = _write_project(tmp_path / "alpha", "ants")
        beta = _write_project(tmp_path / "beta", "bees")

        monkeypatch.chdir(alpha)
        first = cli_runner.invoke(app, ["data", "status"])
        monkeypatch.chdir(beta)
        second = cli_runner.invoke(app, ["data", "status"])

        assert first.exit_code == 0, first.output
        assert "ants" in first.output
        assert "bees" not in first.output
        assert second.exit_code == 0, second.output
        assert "bees" in second.output
        assert "ants" not in second.output

    def test_a_subdirectory_resolves_to_the_enclosing_project(self, cli_runner, tmp_path, monkeypatch):
        alpha = _write_project(tmp_path / "alpha", "ants")
        (alpha / "models" / "staging").mkdir(parents=True)

        monkeypatch.chdir(alpha / "models" / "staging")
        result = cli_runner.invoke(app, ["data", "status"])

        assert result.exit_code == 0, result.output
        assert "ants" in result.output


_INVALID_SCHEMA = "name: bad\nstack:\n  warehouse: snowflakey\n"


class TestInvalidProjectFile:
    """gh-378: an invalid tycoon.yml stops project commands with a message, and nothing else."""

    @pytest.mark.parametrize("yml", ["name: [unclosed\n", _INVALID_SCHEMA], ids=["yaml-error", "schema-error"])
    def test_project_command_exits_with_the_load_error(self, cli_runner, tmp_path, monkeypatch, yml):
        (tmp_path / "tycoon.yml").write_text(yml)
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(app, ["data", "status"])

        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        assert "Invalid tycoon.yml" in result.output

    @pytest.mark.parametrize(
        "args",
        [["--version"], ["--help"], ["init", "--help"], ["city", "--help"], ["docs", "--help"], ["data", "--help"]],
        ids=lambda args: " ".join(args),
    )
    def test_unguarded_entry_points_still_run(self, cli_runner, tmp_path, monkeypatch, args):
        (tmp_path / "tycoon.yml").write_text(_INVALID_SCHEMA)
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(app, args)

        assert result.exit_code == 0, result.output
        assert "Invalid tycoon.yml" not in result.output

    def test_doctor_reports_instead_of_exiting(self, cli_runner, tmp_path, monkeypatch):
        (tmp_path / "tycoon.yml").write_text(_INVALID_SCHEMA)
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(app, ["doctor"])

        assert result.exit_code == 0, result.output
        assert "failed validation" in result.output


class TestOutsideAProject:
    @pytest.mark.parametrize(
        "args",
        [["--version"], ["--help"], ["init", "--help"], ["city", "--help"], ["docs", "--help"]],
        ids=lambda args: " ".join(args),
    )
    def test_project_free_commands_run(self, cli_runner, tmp_path, monkeypatch, args):
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(app, args)

        assert result.exit_code == 0, result.output

    def test_project_command_says_there_is_no_project(self, cli_runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(app, ["data", "status"])

        assert result.exit_code == 1
        assert "No tycoon.yml found" in result.output

    @pytest.mark.parametrize("yml", [None, _INVALID_SCHEMA], ids=["no-project", "invalid-project"])
    def test_run_passes_through_from_the_installed_binary(self, tmp_path, yml):
        binary = shutil.which("tycoon")
        echo = shutil.which("echo")
        if not binary or not echo:
            pytest.skip("needs the `tycoon` binary (run via `uv run pytest`) and `echo` on PATH")
        if yml is not None:
            (tmp_path / "tycoon.yml").write_text(yml)

        result = subprocess.run(
            [binary, "run", "echo", "passed-through"],
            cwd=tmp_path,
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip() == "passed-through"
        assert "Traceback" not in result.stderr


def test_project_config_outside_the_cli_raises():
    with pytest.raises(RuntimeError, match="tycoon.cli.app"):
        project_config(click.Context(click.Command("standalone")))
