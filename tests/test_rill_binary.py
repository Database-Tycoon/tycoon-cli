"""tycoon finds the Rill binary on PATH or where Rill's installer leaves it (gh-810)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tycoon.cli import app
from tycoon.commands import start as start_mod
from tycoon.config import TycoonConfig
from tycoon.rill_binary import find_rill


def _fake_rill(directory: Path) -> Path:
    """A stand-in `rill` that records its arguments, so the real launch can be asserted."""
    directory.mkdir(parents=True)
    binary = directory / "rill"
    binary.write_text('#!/bin/sh\necho "$0 $@" > "$RILL_CALLED"\n')
    binary.chmod(0o755)
    return binary


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty home directory, and a PATH with no Rill on it."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    return home


def test_falls_back_to_the_install_directory(home: Path) -> None:
    installed = _fake_rill(home / ".rill")

    assert find_rill() == str(installed)


def test_path_wins_over_the_install_directory(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_rill(home / ".rill")
    on_path = _fake_rill(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{on_path.parent}:/usr/bin:/bin")

    assert find_rill() == str(on_path)


def test_ignores_a_directory_or_a_file_it_cannot_run(home: Path) -> None:
    (home / ".rill" / "rill").mkdir(parents=True)
    assert find_rill() is None

    (home / ".rill" / "rill").rmdir()
    (home / ".rill" / "rill").write_text("half a download")
    assert find_rill() is None


def test_start_runs_the_binary_from_the_install_directory(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = _fake_rill(home / ".rill")
    called = tmp_path / "called"
    monkeypatch.setenv("RILL_CALLED", str(called))
    cfg = TycoonConfig(project_root=tmp_path)
    monkeypatch.setattr(start_mod, "config", cfg)
    targets = ["rill"]

    start_mod._preflight_checks(targets)
    process = start_mod._start_server("rill")

    assert targets == ["rill"]
    assert process is not None and process.wait(timeout=10) == 0
    assert called.read_text().strip() == f"{installed} start {cfg.rill_dir}"


def test_start_without_rill_says_where_it_looked_and_how_to_install(home: Path, cli_runner) -> None:
    result = cli_runner.invoke(app, ["start", "--only", "rill"])

    assert result.exit_code == 1
    # The path can wrap anywhere, so compare with the whitespace removed.
    output = "".join(result.output.split())
    assert f"at{home}/.rill/rill" in output
    assert "curlhttps://rill.sh|sh" in output


@pytest.mark.parametrize("installed", [True, False])
def test_doctor_reports_the_binary(
    home: Path, cli_runner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, installed: bool
) -> None:
    if installed:
        _fake_rill(home / ".rill")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    assert cli_runner.invoke(app, ["init", "--template", "csv-import", "--no-venv"]).exit_code == 0

    result = cli_runner.invoke(app, ["doctor"])

    output = "".join(result.output.split())
    assert (f"Rillbinaryfoundat{home}/.rill/rill" in output) == installed
    assert ("curlhttps://rill.sh|sh" in output) != installed
