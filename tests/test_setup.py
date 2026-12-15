"""Tests for `tycoon setup` / managed project-local `.venv` (#57).

Most of this module never creates a real environment: the ``fake_uv``
fixture puts a stand-in ``uv`` executable first on ``PATH`` that records its
arguments and creates ``.venv`` the way a successful ``uv sync`` would.
``TestCreateVenvRealUv`` is the deliberate exception, see its docstring.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from tycoon import venv as venv_mod
from tycoon.cli import app

# Runs as `uv`. `create_venv` always calls `uv --project <root> <subcommand> ...`.
_FAKE_UV_SCRIPT = """\
import json
import sys
from pathlib import Path

state = Path(sys.argv[1])
argv = sys.argv[2:]
with (state / "calls.jsonl").open("a") as log:
    log.write(json.dumps(argv) + "\\n")
project_root, subcommand = Path(argv[1]), argv[2]
reply = json.loads((state / "replies.json").read_text()).get(subcommand, {})
returncode = reply.get("returncode", 0)
sys.stderr.write(reply.get("stderr", ""))
if subcommand == "sync" and returncode == 0 and reply.get("creates_venv", True):
    (project_root / ".venv").mkdir(exist_ok=True)
sys.exit(returncode)
"""


class FakeUv:
    """A `uv` on PATH that records each call and answers from canned replies."""

    def __init__(self, bin_dir: Path) -> None:
        self._state = bin_dir
        self._replies: dict[str, dict] = {}
        self._save_replies()
        script = bin_dir / "fake_uv.py"
        script.write_text(_FAKE_UV_SCRIPT)
        command = " ".join(shlex.quote(part) for part in (sys.executable, str(script), str(bin_dir)))
        launcher = bin_dir / "uv"
        launcher.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
        launcher.chmod(0o755)

    def reply(self, subcommand: str, *, returncode: int = 0, stderr: str = "", creates_venv: bool = True) -> None:
        self._replies[subcommand] = {"returncode": returncode, "stderr": stderr, "creates_venv": creates_venv}
        self._save_replies()

    @property
    def calls(self) -> list[list[str]]:
        log = self._state / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def _save_replies(self) -> None:
        (self._state / "replies.json").write_text(json.dumps(self._replies))


@pytest.fixture
def fake_uv(tmp_path_factory, monkeypatch) -> FakeUv:
    bin_dir = tmp_path_factory.mktemp("fake-uv-bin")
    uv = FakeUv(bin_dir)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return uv


@pytest.fixture
def no_uv(tmp_path_factory, monkeypatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path_factory.mktemp("empty-bin")))


# ---------------------------------------------------------------------------
# Version parsing / range
# ---------------------------------------------------------------------------


class TestVersionHelpers:
    def test_parse_major_minor(self):
        assert venv_mod.parse_python_version("3.13") == (3, 13)

    def test_parse_ignores_patch(self):
        assert venv_mod.parse_python_version("3.13.2") == (3, 13)

    def test_parse_rejects_garbage(self):
        with pytest.raises(ValueError):
            venv_mod.parse_python_version("python3")

    def test_parse_rejects_single_component(self):
        with pytest.raises(ValueError):
            venv_mod.parse_python_version("3")

    @pytest.mark.parametrize(
        "ver,supported",
        [((3, 12), True), ((3, 13), True), ((3, 11), False), ((3, 14), False)],
    )
    def test_is_supported_version(self, ver, supported):
        assert venv_mod.is_supported_version(ver) is supported


# ---------------------------------------------------------------------------
# create_venv against a stand-in uv
# ---------------------------------------------------------------------------


class TestCreateVenv:
    def test_rejects_unsupported_version_without_shelling_out(self, tmp_path, fake_uv):
        result = venv_mod.create_venv(tmp_path, "3.14")
        assert result.ok is False
        assert "supported range" in result.message
        assert fake_uv.calls == []

    def test_errors_when_uv_missing(self, tmp_path, no_uv):
        result = venv_mod.create_venv(tmp_path, "3.13")
        assert result.ok is False
        assert "uv is not installed" in result.message
        assert not (tmp_path / "pyproject.toml").exists()

    def test_refuses_to_clobber_existing_venv(self, tmp_path, fake_uv):
        (tmp_path / ".venv").mkdir()
        result = venv_mod.create_venv(tmp_path, "3.13")
        assert result.ok is False
        assert "--force" in result.message
        assert fake_uv.calls == []

    def test_happy_path_creates_pins_syncs_and_adds(self, tmp_path, fake_uv):
        result = venv_mod.create_venv(tmp_path, "3.13")

        assert result.ok is True, result.message
        assert result.venv_path == tmp_path / ".venv"
        # .python-version pinned in the project dir.
        assert (tmp_path / ".python-version").read_text() == "3.13\n"
        # pyproject.toml seeded with no dependencies, install_spec is
        # always applied afterward via `uv add`, default included.
        pyproject = (tmp_path / "pyproject.toml").read_text()
        assert 'name = "' in pyproject
        assert "database-tycoon" not in pyproject
        assert fake_uv.calls == [
            ["--project", str(tmp_path), "sync", "--python", "3.13"],
            ["--project", str(tmp_path), "add", "--python", "3.13", "database-tycoon"],
        ]

    def test_existing_pyproject_is_left_alone_but_still_gets_the_dependency(self, tmp_path, fake_uv):
        """Regression: an existing pyproject.toml used to make the default
        install a silent no-op that still reported success (gh-270 review).
        The file's other content is untouched, but the dependency now lands
        via `uv add` regardless."""
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "hand-written"\ndependencies = []\n')
        result = venv_mod.create_venv(tmp_path, "3.13")
        assert result.ok is True
        assert len(fake_uv.calls) == 2
        assert "database-tycoon" in fake_uv.calls[1]
        # name = "hand-written" is preserved, seeding never ran.
        assert 'name = "hand-written"' in (tmp_path / "pyproject.toml").read_text()

    def test_no_install_skips_add_entirely(self, tmp_path, fake_uv):
        result = venv_mod.create_venv(tmp_path, "3.13", install_spec=None)
        assert result.ok is True
        assert [call[2] for call in fake_uv.calls] == ["sync"]
        assert "database-tycoon" not in (tmp_path / "pyproject.toml").read_text()

    def test_custom_install_spec_via_uv_add_editable(self, tmp_path, fake_uv):
        result = venv_mod.create_venv(tmp_path, "3.13", install_spec="-e /repo/tycoon-cli")
        assert result.ok is True
        assert len(fake_uv.calls) == 2
        assert fake_uv.calls[1] == [
            "--project",
            str(tmp_path),
            "add",
            "--python",
            "3.13",
            "--editable",
            "/repo/tycoon-cli",
        ]

    def test_editable_spec_expands_user_home(self, tmp_path, fake_uv, monkeypatch):
        home = tmp_path / "home"
        monkeypatch.setenv("HOME", str(home))
        venv_mod.create_venv(tmp_path, "3.13", install_spec="-e ~/Projects/tycoon-cli")
        assert fake_uv.calls[1][-1] == str(home / "Projects" / "tycoon-cli")

    def test_bare_local_path_is_not_forced_editable(self, tmp_path, fake_uv):
        """Regression: a wheel/sdist path (or any bare local path without an
        explicit `-e`) used to be force-classified `--editable`, which uv
        rejects for a non-source-tree path. uv classifies it itself now."""
        venv_mod.create_venv(tmp_path, "3.13", install_spec="./dist/x.whl")
        add_cmd = fake_uv.calls[1]
        assert "--editable" not in add_cmd
        assert add_cmd[-1] == "./dist/x.whl"

    def test_extras_spec_reaches_uv_add_unchanged(self, tmp_path, fake_uv):
        venv_mod.create_venv(tmp_path, "3.13", install_spec="database-tycoon[motherduck]")
        assert fake_uv.calls[1][-1] == "database-tycoon[motherduck]"

    def test_pinned_version_spec_uses_plain_uv_add(self, tmp_path, fake_uv):
        venv_mod.create_venv(tmp_path, "3.13", install_spec="database-tycoon==0.2.2")
        assert fake_uv.calls[1] == [
            "--project",
            str(tmp_path),
            "add",
            "--python",
            "3.13",
            "database-tycoon==0.2.2",
        ]

    def test_uv_sync_failure_surfaces_stderr(self, tmp_path, fake_uv):
        fake_uv.reply("sync", returncode=1, stderr="no such python")
        result = venv_mod.create_venv(tmp_path, "3.13")
        assert result.ok is False
        assert "no such python" in result.message
        # The pin and pyproject.toml are prerequisites `uv sync` reads, so
        # they're written before the call, and left in place on failure.
        assert (tmp_path / ".python-version").exists()
        assert (tmp_path / "pyproject.toml").exists()

    def test_sync_success_but_venv_missing_is_not_claimed_as_success(self, tmp_path, fake_uv):
        """Regression: UV_PROJECT_ENVIRONMENT or a [tool.uv.workspace] root
        can redirect where uv actually builds the environment. A successful
        `uv sync` used to be trusted blindly (gh-270 review)."""
        fake_uv.reply("sync", creates_venv=False)
        result = venv_mod.create_venv(tmp_path, "3.13", install_spec=None)
        assert result.ok is False
        assert "doesn't exist" in result.message

    def test_install_failure_keeps_venv_but_reports(self, tmp_path, fake_uv):
        fake_uv.reply("add", returncode=1, stderr="resolution impossible")
        result = venv_mod.create_venv(tmp_path, "3.13", install_spec="-e /repo/tycoon-cli")
        assert result.ok is False
        assert "installing" in result.message
        assert "resolution impossible" in result.message
        # The env + pin were still created before the `uv add` step failed.
        assert (tmp_path / ".python-version").exists()

    def test_force_passes_upgrade_instead_of_deleting(self, tmp_path, fake_uv):
        """Regression: `--force` used to `shutil.rmtree` `.venv` and unlink
        `uv.lock` directly, which crashed on a symlinked or plain-file
        `.venv` and deleted the lockfile before confirming the rebuild would
        succeed (gh-270 review). `uv sync --upgrade` reconciles in place."""
        (tmp_path / ".venv").mkdir()
        (tmp_path / "uv.lock").write_text("existing lock")
        result = venv_mod.create_venv(tmp_path, "3.13", force=True)
        assert result.ok is True
        assert "--upgrade" in fake_uv.calls[0]
        # Nothing was deleted up front.
        assert (tmp_path / "uv.lock").read_text() == "existing lock"

    def test_force_on_non_directory_venv_fails_gracefully(self, tmp_path, fake_uv):
        """A symlink or plain file named `.venv` used to crash `shutil.rmtree`
        with an unhandled OSError. Now it's uv's own (handled) failure."""
        (tmp_path / ".venv").write_text("not a directory")
        fake_uv.reply("sync", returncode=1, stderr="expected directory but found a file")
        result = venv_mod.create_venv(tmp_path, "3.13", force=True)
        assert result.ok is False
        assert "expected directory but found a file" in result.message


# ---------------------------------------------------------------------------
# create_venv, real, unmocked uv (CONTRIBUTING.md: "Testing for upgrade
# safety", at least one real integration test per subprocess entry point,
# not just mocked command-shape assertions)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(venv_mod.find_uv() is None, reason="uv not on PATH")
class TestCreateVenvRealUv:
    def test_plain_file_venv_is_a_graceful_failure(self, tmp_path):
        (tmp_path / ".venv").write_text("not a directory")
        result = venv_mod.create_venv(tmp_path, "3.13", force=True, install_spec=None)
        assert result.ok is False
        assert "directory" in result.message.lower()

    def test_existing_pyproject_with_unrelated_dep_still_gets_the_spec(self, tmp_path):
        """The gh-270 regression this whole layer of tests exists for: an
        existing pyproject.toml used to make the default install silently
        no-op. Uses a light install_spec, not the real database-tycoon, to
        keep this fast."""
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "existing"\nversion = "0.1.0"\n'
            'requires-python = ">=3.12,<3.14"\ndependencies = ["iniconfig"]\n'
        )
        result = venv_mod.create_venv(tmp_path, "3.13", install_spec="packaging")
        assert result.ok is True, result.message
        pyproject = (tmp_path / "pyproject.toml").read_text()
        assert "packaging" in pyproject
        assert "iniconfig" in pyproject  # pre-existing dependency untouched
        venv_python = tmp_path / ".venv" / "bin" / "python"
        assert subprocess.run([str(venv_python), "-c", "import packaging"], check=False).returncode == 0

    def test_explicit_python_flag_outranks_uv_python_env_var(self, tmp_path, monkeypatch):
        monkeypatch.setenv("UV_PYTHON", "3.12")
        result = venv_mod.create_venv(tmp_path, "3.13", install_spec=None)
        assert result.ok is True, result.message
        venv_python = tmp_path / ".venv" / "bin" / "python"
        version_out = subprocess.run(
            [str(venv_python), "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        assert version_out == "3.13"


# ---------------------------------------------------------------------------
# `tycoon setup` command
# ---------------------------------------------------------------------------

# What `tycoon init` wrote in 0.1.9: no schema_version, and the Dagster
# `orchestrator` keys that StackConfig defaulted.
_YML_0_1_9 = """\
name: legacy-shop
version: 0.1.0
description: A project created by tycoon 0.1.9
database:
  raw: data/raw.duckdb
  warehouse: data/warehouse.duckdb
sources: {}
stack:
  ingestion: dlt
  ingestion_managed: true
  warehouse: duckdb
  transformation: dbt
  transformation_managed: true
  bi: rill
  bi_managed: true
  orchestrator: dagster
  orchestrator_managed: true
"""


class TestSetupCommand:
    def _bind(self, tmp_path: Path, monkeypatch, *, with_project: bool = True) -> None:
        if with_project:
            (tmp_path / "tycoon.yml").write_text(
                "name: test\nversion: 0.1.0\n"
                "database:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\n"
                "sources: {}\n"
            )
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "test"\n')
        monkeypatch.chdir(tmp_path)

    def test_errors_without_project(self, cli_runner, tmp_path, monkeypatch):
        self._bind(tmp_path, monkeypatch, with_project=False)
        result = cli_runner.invoke(app, ["setup", "--no-prompt"])
        assert result.exit_code == 1
        assert "tycoon init" in (result.stderr or result.output)

    def test_errors_when_uv_missing(self, cli_runner, tmp_path, monkeypatch, no_uv):
        self._bind(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["setup", "--no-prompt"])
        assert result.exit_code == 1
        assert "uv is not installed" in (result.stderr or result.output)

    def test_happy_path_builds_the_project_venv(self, cli_runner, tmp_path, monkeypatch, fake_uv):
        self._bind(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["setup", "--no-prompt", "--python", "3.12"])
        assert result.exit_code == 0, result.output
        # The project root and the chosen interpreter are threaded through.
        assert fake_uv.calls[0] == ["--project", str(tmp_path), "sync", "--python", "3.12"]
        assert (tmp_path / ".venv").is_dir()
        assert "source .venv/bin/activate" in result.output

    def test_no_install_threads_through(self, cli_runner, tmp_path, monkeypatch, fake_uv):
        self._bind(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["setup", "--no-prompt", "--no-install"])
        assert result.exit_code == 0, result.output
        assert [call[2] for call in fake_uv.calls] == ["sync"]

    def test_from_option_passes_the_spec_verbatim(self, cli_runner, tmp_path, monkeypatch, fake_uv):
        self._bind(tmp_path, monkeypatch)
        result = cli_runner.invoke(app, ["setup", "--no-prompt", "--from", "database-tycoon[motherduck]"])
        assert result.exit_code == 0, result.output
        assert fake_uv.calls[-1][2] == "add"
        assert fake_uv.calls[-1][-1] == "database-tycoon[motherduck]"

    def test_failure_exits_nonzero(self, cli_runner, tmp_path, monkeypatch, fake_uv):
        self._bind(tmp_path, monkeypatch)
        fake_uv.reply("sync", returncode=1, stderr="uv venv failed")
        result = cli_runner.invoke(app, ["setup", "--no-prompt"])
        assert result.exit_code == 1
        assert "uv venv failed" in (result.stderr or result.output)

    def test_a_0_1_9_project_gets_a_venv_and_keeps_its_tycoon_yml(self, cli_runner, tmp_path, monkeypatch, fake_uv):
        (tmp_path / "tycoon.yml").write_text(_YML_0_1_9)
        monkeypatch.chdir(tmp_path)

        result = cli_runner.invoke(app, ["setup", "--no-prompt"])

        assert result.exit_code == 0, result.output
        assert "Traceback" not in result.output
        assert "Invalid tycoon.yml" not in result.output
        assert [call[2] for call in fake_uv.calls] == ["sync", "add"]
        assert (tmp_path / ".venv").is_dir()
        assert (tmp_path / "tycoon.yml").read_text() == _YML_0_1_9


# ---------------------------------------------------------------------------
# `tycoon doctor --fix`
# ---------------------------------------------------------------------------


class TestDoctorFix:
    def _bind_project(self, tmp_path, monkeypatch):
        from tycoon.commands import doctor as doctor_mod
        from tycoon.config import TycoonConfig

        (tmp_path / "tycoon.yml").write_text("name: test\nversion: 0.1.0\nsources: {}\n")
        monkeypatch.setattr(doctor_mod, "config", TycoonConfig(project_root=tmp_path))

    def test_fix_warns_without_a_project(self, capsys):
        """Regression: `doctor --fix` used to call create_venv with whatever
        `_find_project_root` returned with no guard, unlike `setup`, which
        refuses outside a project. Outside one, it should refuse too, not
        seed a pyproject.toml/.venv into some unrelated directory (gh-270
        review)."""
        from tycoon.commands import doctor

        with patch("tycoon.venv.create_venv") as cv:
            doctor._fix_python_env()
        cv.assert_not_called()
        combined = capsys.readouterr()
        assert "no tycoon.yml" in (combined.out + combined.err).lower()

    def test_fix_warns_when_uv_missing(self, tmp_path, monkeypatch, capsys):
        from tycoon.commands import doctor

        self._bind_project(tmp_path, monkeypatch)
        with patch("tycoon.venv.find_uv", return_value=None):
            doctor._fix_python_env()
        combined = capsys.readouterr()
        assert "uv isn't installed" in (combined.out + combined.err)

    def test_fix_builds_venv_when_uv_present(self, tmp_path, monkeypatch, capsys):
        from tycoon.commands import doctor

        self._bind_project(tmp_path, monkeypatch)
        fake = venv_mod.VenvResult(ok=True, message="Created /x/.venv on Python 3.13.")
        with (
            patch("tycoon.venv.find_uv", return_value="/usr/bin/uv"),
            patch("tycoon.venv.create_venv", return_value=fake) as cv,
        ):
            doctor._fix_python_env()
        cv.assert_called_once()
        out = capsys.readouterr().out
        assert "Created" in out
        assert "activate" in out.lower()

    def test_in_range_interpreter_makes_fix_a_noop(self, cli_runner, tmp_path, monkeypatch):
        """The test suite runs on a supported interpreter, so even with --fix
        the repair path must not fire (no uv lookups, no env build)."""
        from tycoon.commands import doctor as doctor_mod
        from tycoon.config import TycoonConfig

        monkeypatch.setattr(doctor_mod, "config", TycoonConfig(project_root=tmp_path))
        with patch("tycoon.commands.doctor._fix_python_env") as fix:
            result = cli_runner.invoke(app, ["doctor", "--fix"])
        assert result.exit_code == 0, result.output
        fix.assert_not_called()
