"""A malformed dbt profiles.yml (#771) or dbt_project.yml (#790) gets a one-line error, not a traceback.

Each test runs the real command on a factory project with one of those files
broken. dbt is a stub that records each call, so a test can tell whether it
was started.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from tests.fixtures.tycoon_factory import make_tycoon_project
from tycoon.cli import app

LOCAL = "../data/fx.duckdb"
PYTHON = sys.executable  # the project fixture replaces sys.executable


def _profile(target: str = "dev", path: str = LOCAL, extra: str = "") -> bytes:
    return f"fx:\n  target: {target}\n  outputs:\n    dev: {{type: duckdb, path: {path}{extra}}}\n".encode()


BROKEN = {
    "not utf-8": (b"# caf\xe9\n" + _profile(), "is not UTF-8 text. Save it as UTF-8 and run again."),
    "target is a list": (_profile(target="[dev]"), "`target` in profile 'fx' must be a single name"),
    "target is a mapping": (_profile(target="{a: b}"), "`target` in profile 'fx' must be a single name"),
    "path with a NUL": (_profile(path='"a\\0b.duckdb"'), "target 'dev', `path` contains a NUL character."),
    "absolute path with a NUL": (_profile(path='"/a\\0b/c.duckdb"'), "`path` contains a NUL character."),
    "path is a list": (_profile(path="[a]"), "target 'dev', `path` must be text."),
    "impossible date": (_profile() + b"since: 2026-02-30\n", "is not valid YAML: day is out of range for month."),
    "yaml syntax": (b"fx:\n  target: [dev\n", "is not valid YAML: did not find expected ',' or ']' (line 3)."),
    "not a mapping": (b"- fx\n", "must be a YAML mapping of profile names to profiles."),
}


DBT_PROJECT = b"name: fx\nprofile: fx\nversion: 1.0.0\n"
BROKEN_DBT_PROJECT = {
    "not utf-8": (b"# caf\xe9\n" + DBT_PROJECT, "is not UTF-8 text. Save it as UTF-8 and run again."),
    "impossible date": (
        DBT_PROJECT + b"vars: {since: 2026-02-30}\n",
        "is not valid YAML: day is out of range for month.",
    ),
    "yaml syntax": (DBT_PROJECT + b"vars: [\n", "is not valid YAML: did not find expected node content (line 5)."),
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("MOTHERDUCK_TOKEN", "motherduck_token", "DBT_PROFILES_DIR"):
        monkeypatch.delenv(name, raising=False)

    root = make_tycoon_project(tmp_path / "project")
    (root / "dbt" / "dbt_project.yml").write_text(yaml.dump({"name": "fx", "profile": "fx", "version": "1.0.0"}))

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dbt = bin_dir / "dbt"
    dbt.write_text(f'#!/bin/sh\necho "$@" >> "{tmp_path / "dbt_calls"}"\n')
    dbt.chmod(0o755)
    # transform and run-all prefer the dbt next to the running Python.
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.chdir(root)
    return root


def _write_profiles(project: Path, content: bytes) -> Path:
    path = project / "dbt" / "profiles.yml"
    path.write_bytes(content)
    return path


def _dbt_calls(project: Path) -> list[str]:
    calls = project.parent / "dbt_calls"
    return calls.read_text().splitlines() if calls.exists() else []


def _run(cli_runner, *args: str, answer: str | None = None) -> tuple[int, str]:
    """Invoke tycoon; an exception other than an exit is the traceback a user would see."""
    result = cli_runner.invoke(app, list(args), input=answer)
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    # The terminal wraps long paths anywhere, so compare without whitespace.
    return result.exit_code, "".join(result.output.split())


def _squash(text: str) -> str:
    return "".join(text.split())


@pytest.mark.parametrize("content, problem", BROKEN.values(), ids=BROKEN.keys())
def test_transform_run_names_the_file_and_the_problem(cli_runner, project, content, problem):
    path = _write_profiles(project, content)

    code, output = _run(cli_runner, "data", "transform", "run")

    assert code == 1, output
    assert _squash(f"ERROR {path}") in output
    assert _squash(problem) in output
    assert _dbt_calls(project) == []


@pytest.mark.parametrize(
    "command",
    [
        ["data", "transform", "freshness"],
        ["data", "run-all", "--skip-ingest"],
        ["profiles", "list"],
        ["profiles", "show"],
        ["profiles", "doctor"],
    ],
    ids=" ".join,
)
@pytest.mark.parametrize("kind", ["not utf-8", "path with a NUL", "yaml syntax"])
def test_every_command_that_reads_the_profile_reports_it(cli_runner, project, command, kind):
    content, problem = BROKEN[kind]
    _write_profiles(project, content)

    code, output = _run(cli_runner, *command)

    assert code == 1, output
    assert _squash(problem) in output
    assert _dbt_calls(project) == []


def test_doctor_reports_it_once_and_finishes(cli_runner, project):
    _write_profiles(project, BROKEN["not utf-8"][0])

    code, output = _run(cli_runner, "doctor")

    assert code == 0, output
    assert output.count(_squash("is not UTF-8 text")) == 1
    assert "Allcheckscomplete." in output


@pytest.mark.parametrize(
    "line",
    ["  target:\tdev\n", "  target: dev\t# the default\n"],
    ids=["tab after a colon", "tab before a comment"],
)
def test_a_tab_dbt_accepts_is_not_an_error(cli_runner, project, line):
    """dbt's YAML parser takes these tabs, but PyYAML's own parser doesn't."""
    path = _write_profiles(project, _profile().replace(b"  target: dev\n", line.encode()))

    code, output = _run(cli_runner, "data", "transform", "run")

    assert code == 0, output
    (call,) = _dbt_calls(project)
    assert call.split() == ["run", "--target", "dev", "--profiles-dir", str(path.parent), "--profile", "fx"]
    for command in ("list", "show"):
        code, output = _run(cli_runner, "profiles", command)
        assert code == 0, output
        assert _squash(str(path)) in output


@pytest.mark.parametrize("value", ["!hunter2", "!hunter2's", "*hunter2", "!!int hunter2"])
@pytest.mark.parametrize(
    "command", [["data", "transform", "run"], ["data", "run-all", "--skip-ingest"], ["profiles", "list"], ["doctor"]]
)
def test_the_error_never_shows_a_password(cli_runner, project, command, value):
    """YAML reads an unquoted password that starts with ! or * as a tag or an alias."""
    _write_profiles(project, _profile().replace(b"}\n", f"}}\n    prod:\n      password: {value}\n".encode()))

    _, output = _run(cli_runner, *command)

    assert "isnotvalidYAML" in output
    assert "hunter2" not in output


def test_a_target_option_works_around_a_malformed_default(cli_runner, project):
    _write_profiles(project, _profile(target="[dev]"))

    code, output = _run(cli_runner, "data", "transform", "run", "--target", "dev")

    assert code == 0, output
    assert [call.split()[:3] for call in _dbt_calls(project)] == [["run", "--target", "dev"]]


def test_an_unreadable_file_says_why(cli_runner, project):
    # A directory in its place can't be read by any user, root included.
    (project / "dbt" / "profiles.yml").mkdir()

    code, output = _run(cli_runner, "data", "transform", "run")

    assert code == 1, output
    assert _squash("Could not read") in output
    assert _squash("Is a directory.") in output


def test_a_nul_in_an_attach_path_is_left_to_dbt(cli_runner, project):
    _write_profiles(project, _profile(extra=', attach: [{path: "a\\0b.duckdb"}]'))

    code, output = _run(cli_runner, "data", "transform", "run")

    assert code == 0, output
    assert len(_dbt_calls(project)) == 1


def test_a_broken_project_profile_is_not_skipped_for_the_next_location(cli_runner, project, monkeypatch):
    path = _write_profiles(project, BROKEN["yaml syntax"][0])
    elsewhere = project.parent / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "profiles.yml").write_bytes(_profile())
    monkeypatch.setenv("DBT_PROFILES_DIR", str(elsewhere))

    code, output = _run(cli_runner, "data", "transform", "run")

    assert code == 1, output
    assert _squash(f"ERROR {path}") in output
    assert _dbt_calls(project) == []


def test_run_all_ignores_a_broken_profile_dbt_will_not_read(cli_runner, project):
    """run-all points dbt at the dbt project directory, so ~/.dbt is never read."""
    (project / "dbt" / "profiles.yml").unlink(missing_ok=True)
    home_profiles = project.parent / "home" / ".dbt"
    home_profiles.mkdir()
    (home_profiles / "profiles.yml").write_bytes(BROKEN["not utf-8"][0])

    code, output = _run(cli_runner, "data", "run-all", "--skip-ingest")

    assert code == 0, output
    assert "UTF-8" not in output
    assert len(_dbt_calls(project)) == 1


def test_register_dbt_still_registers_a_project_with_a_broken_profile(cli_runner, project):
    other = project.parent / "other_dbt"
    other.mkdir()
    (other / "dbt_project.yml").write_text(yaml.dump({"name": "o", "profile": "fx", "version": "1.0.0"}))
    (other / "profiles.yml").write_bytes(BROKEN["not utf-8"][0])

    code, output = _run(cli_runner, "register", "dbt", str(other), answer="y\n")

    assert code == 0, output
    assert "other_dbt" in (project / "tycoon.yml").read_text()


@pytest.mark.parametrize(
    "command",
    [
        ["data", "transform", "run"],
        ["data", "transform", "freshness"],
        ["data", "run-all", "--skip-ingest"],
        ["profiles", "list"],
        ["profiles", "show"],
        ["profiles", "doctor"],
    ],
    ids=" ".join,
)
@pytest.mark.parametrize("content, problem", BROKEN_DBT_PROJECT.values(), ids=BROKEN_DBT_PROJECT.keys())
def test_a_broken_dbt_project_yml_is_reported(cli_runner, project, command, content, problem):
    _write_profiles(project, _profile())
    path = project / "dbt" / "dbt_project.yml"
    path.write_bytes(content)

    code, output = _run(cli_runner, *command)

    assert code == 1, output
    assert _squash(f"ERROR {path}") in output
    assert _squash(problem) in output
    assert _dbt_calls(project) == []


def test_a_tab_dbt_accepts_in_dbt_project_yml_is_not_an_error(cli_runner, project):
    path = _write_profiles(project, _profile())
    (project / "dbt" / "dbt_project.yml").write_bytes(
        DBT_PROJECT.replace(b"profile: fx", b"profile:\tfx\t# the profile")
    )

    code, output = _run(cli_runner, "data", "transform", "run")

    assert code == 0, output
    (call,) = _dbt_calls(project)
    assert call.split() == ["run", "--target", "dev", "--profiles-dir", str(path.parent), "--profile", "fx"]


def test_doctor_reports_a_broken_dbt_project_yml_once(cli_runner, project):
    _write_profiles(project, _profile())
    (project / "dbt" / "dbt_project.yml").write_bytes(BROKEN_DBT_PROJECT["not utf-8"][0])

    code, output = _run(cli_runner, "doctor")

    assert code == 0, output
    assert output.count(_squash("is not UTF-8 text")) == 1
    assert "Allcheckscomplete." in output


def test_register_dbt_still_registers_a_project_with_a_broken_dbt_project_yml(cli_runner, project):
    other = project.parent / "other_dbt"
    other.mkdir()
    (other / "dbt_project.yml").write_bytes(BROKEN_DBT_PROJECT["not utf-8"][0])
    (other / "profiles.yml").write_bytes(_profile())

    code, output = _run(cli_runner, "register", "dbt", str(other), answer="y\n")

    assert code == 0, output
    assert "other_dbt" in (project / "tycoon.yml").read_text()


def test_dbt_files_are_read_as_utf8_whatever_the_system_encoding(project):
    """On Windows, Python's default is a legacy encoding that can't decode a closing curly quote."""
    quote = "# the “core” models\n".encode()
    path = _write_profiles(project, quote + _profile())
    (project / "dbt" / "dbt_project.yml").write_bytes(quote + DBT_PROJECT)
    # The C locale with Python's UTF-8 fallbacks off makes the default ASCII, on any Unix.
    env = {**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "PYTHONIOENCODING": "utf-8"}

    result = subprocess.run(
        [PYTHON, "-m", "tycoon", "profiles", "list"], cwd=project, env=env, capture_output=True, encoding="utf-8"
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert _squash(str(path)) in _squash(result.stdout)
