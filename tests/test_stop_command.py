"""`tycoon stop` only stops what it recorded or is told to (#517, #782)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time

import pytest
from typer.testing import CliRunner

from tycoon.cli import app
from tycoon.commands import stop
from tycoon.core.errors import TycoonError
from tycoon.utils import process

_YML = "name: t\nversion: 0.1.0\ndatabase:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\nsources: {}\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "tycoon.yml").write_text(_YML)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def killed(monkeypatch):
    calls: list[tuple[str, int]] = []
    monkeypatch.setattr(stop, "_kill_pid", lambda name, pid: calls.append((name, pid)))
    monkeypatch.setattr(stop, "_command_of", lambda pid: "[bold]rill start[/bold]")
    return calls


def test_lists_listeners_and_stops_nothing_without_force(project, killed, monkeypatch):
    monkeypatch.setattr(stop, "listening_pids", lambda port: [4242] if port == stop._SERVER_PORTS["rill"] else [])

    result = CliRunner().invoke(app, ["stop"])

    assert result.exit_code == 1, result.output
    assert killed == []
    assert "PID 4242" in result.output
    assert "[bold]rill start[/bold]" in result.output
    assert "--force" in result.output


def test_force_stops_the_listeners(project, killed, monkeypatch):
    monkeypatch.setattr(stop, "listening_pids", lambda port: [4242] if port == stop._SERVER_PORTS["rill"] else [])

    result = CliRunner().invoke(app, ["stop", "--force"])

    assert result.exit_code == 0, result.output
    assert killed == [("rill", 4242)]


def test_nothing_listening_is_not_an_error(project, killed, monkeypatch):
    monkeypatch.setattr(stop, "listening_pids", lambda port: [])

    result = CliRunner().invoke(app, ["stop"])

    assert result.exit_code == 0, result.output
    assert killed == []
    assert "Nothing to stop" in result.output


@pytest.mark.parametrize("args", [[], ["--force"]])
def test_failed_lookup_is_an_error(project, killed, monkeypatch, args):
    def no_lsof(*_a, **_kw):
        raise FileNotFoundError(2, "No such file or directory", "lsof")

    monkeypatch.setattr(process.subprocess, "run", no_lsof)

    result = CliRunner().invoke(app, ["stop", *args])

    assert result.exit_code == 1, result.output
    assert killed == []
    assert "could not check what is listening" in result.output
    assert "Nothing was stopped" in result.output
    assert "Install lsof" in result.output


def test_lsof_failure_does_not_ask_to_install_lsof(project, killed, monkeypatch):
    failed = subprocess.CompletedProcess(args=["lsof"], returncode=1, stdout="", stderr="lsof: bad option")
    monkeypatch.setattr(process.subprocess, "run", lambda *_a, **_kw: failed)

    result = CliRunner().invoke(app, ["stop"])

    assert result.exit_code == 1, result.output
    assert killed == []
    assert "Nothing was stopped" in result.output
    assert "Install lsof" not in result.output


@pytest.mark.parametrize("returncode", [1, 2])
def test_lsof_error_exit_is_a_failed_lookup(monkeypatch, returncode):
    failed = subprocess.CompletedProcess(args=["lsof"], returncode=returncode, stdout="", stderr="lsof: bad option")
    monkeypatch.setattr(process.subprocess, "run", lambda *_a, **_kw: failed)

    with pytest.raises(process.PortLookupError, match="bad option") as exc_info:
        process.listening_pids(9009)
    assert isinstance(exc_info.value, TycoonError)
    assert exc_info.value.code == "environment.port_lookup_failed"
    assert exc_info.value.fix is not None
    assert "Install lsof" not in exc_info.value.fix


def test_missing_lsof_error_suggests_installing_lsof(monkeypatch):
    def no_lsof(*_a, **_kw):
        raise FileNotFoundError(2, "No such file or directory", "lsof")

    monkeypatch.setattr(process.subprocess, "run", no_lsof)

    with pytest.raises(process.PortLookupError) as exc_info:
        process.listening_pids(9009)
    assert isinstance(exc_info.value, TycoonError)
    assert exc_info.value.code == "environment.port_lookup_failed"
    assert exc_info.value.fix is not None
    assert "Install lsof" in exc_info.value.fix


@pytest.mark.skipif(sys.platform == "win32", reason="ps is POSIX-only")
def test_command_of_handles_non_utf8_bytes():
    if not shutil.which("ps"):
        pytest.skip("ps is not installed")
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; print('up', flush=True); time.sleep(30)", b"caf\xe9"],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None and child.stdout.readline().strip() == "up"
        cmdline = stop._command_of(child.pid)
        assert "caf" in cmdline
    finally:
        child.kill()
        child.wait()


def test_lsof_exit_1_without_stderr_means_nothing_listens(monkeypatch):
    no_match = subprocess.CompletedProcess(args=["lsof"], returncode=1, stdout="", stderr="")
    monkeypatch.setattr(process.subprocess, "run", lambda *_a, **_kw: no_match)

    assert process.listening_pids(9009) == []


def test_pid_file_path_needs_no_force(project, killed):
    run_dir = project / ".tycoon" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "pids.json").write_text('{"rill": 4242}')

    result = CliRunner().invoke(app, ["stop", "rill"])

    assert result.exit_code == 0, result.output
    assert killed == [("rill", 4242)]


def test_stopping_one_server_keeps_the_others_pid(project, killed):
    pid_file = project / ".tycoon" / "run" / "pids.json"
    pid_file.parent.mkdir(parents=True)
    pid_file.write_text('{"rill": 4242, "quack": 4343}')

    first = CliRunner().invoke(app, ["stop", "rill"])
    assert first.exit_code == 0, first.output
    assert json.loads(pid_file.read_text()) == {"quack": 4343}

    second = CliRunner().invoke(app, ["stop", "quack"])
    assert second.exit_code == 0, second.output
    assert killed == [("rill", 4242), ("quack", 4343)]
    assert not pid_file.exists()


def _write_pid_file(project, pids: dict[str, int]):
    pid_file = project / ".tycoon" / "run" / "pids.json"
    pid_file.parent.mkdir(parents=True)
    pid_file.write_text(json.dumps(pids))
    return pid_file


def _rill_port_in_use(port: int) -> list[int]:
    return [4242] if port == stop._SERVER_PORTS["rill"] else []


def test_force_stops_a_named_server_missing_from_the_pid_file(project, killed, monkeypatch):
    pid_file = _write_pid_file(project, {"quack": 4343})
    monkeypatch.setattr(stop, "listening_pids", _rill_port_in_use)

    result = CliRunner().invoke(app, ["stop", "rill", "--force"])

    assert result.exit_code == 0, result.output
    assert killed == [("rill", 4242)]
    assert "PID 4242 [bold]rill start[/bold]" in result.output
    assert json.loads(pid_file.read_text()) == {"quack": 4343}


def test_named_server_missing_from_the_pid_file_needs_force(project, killed, monkeypatch):
    pid_file = _write_pid_file(project, {"quack": 4343})
    monkeypatch.setattr(stop, "listening_pids", _rill_port_in_use)

    result = CliRunner().invoke(app, ["stop", "rill"])

    assert result.exit_code == 1, result.output
    assert killed == []
    assert "rill: not in the PID file" in result.output
    assert "tycoon stop rill --force" in result.output
    assert "Nothing to stop" not in result.output
    assert json.loads(pid_file.read_text()) == {"quack": 4343}


@pytest.mark.parametrize("args", [[], ["--force"]])
def test_unnamed_server_missing_from_the_pid_file_is_only_reported(project, killed, monkeypatch, args):
    pid_file = _write_pid_file(project, {"quack": 4343})
    monkeypatch.setattr(stop, "listening_pids", _rill_port_in_use)

    result = CliRunner().invoke(app, ["stop", *args])

    assert result.exit_code == 0, result.output
    assert killed == [("quack", 4343)]
    assert "PID 4242" in result.output
    assert "tycoon stop rill --force" in result.output
    assert not pid_file.exists()


def test_unnamed_missing_server_is_not_mentioned_when_its_port_is_free(project, killed, monkeypatch):
    _write_pid_file(project, {"quack": 4343})
    monkeypatch.setattr(stop, "listening_pids", lambda port: [])

    result = CliRunner().invoke(app, ["stop"])

    assert result.exit_code == 0, result.output
    assert killed == [("quack", 4343)]
    assert "rill" not in result.output


def test_recorded_server_stops_when_another_named_one_is_not_running(project, killed, monkeypatch):
    _write_pid_file(project, {"quack": 4343})
    monkeypatch.setattr(stop, "listening_pids", lambda port: [])

    result = CliRunner().invoke(app, ["stop", "rill", "quack"])

    assert result.exit_code == 0, result.output
    assert killed == [("quack", 4343)]
    assert "rill: nothing listening" in result.output
    assert "Nothing to stop" not in result.output


@pytest.mark.parametrize(
    ("args", "exit_code", "expected_kills"),
    [(["rill"], 1, []), (["rill", "--force"], 1, []), ([], 0, [("quack", 4343)])],
)
def test_failed_lookup_with_a_partial_pid_file(project, killed, monkeypatch, args, exit_code, expected_kills):
    def failed_lookup(port: int) -> list[int]:
        raise process.PortLookupError("lsof failed", fix="Stop the servers by hand.")

    _write_pid_file(project, {"quack": 4343})
    monkeypatch.setattr(stop, "listening_pids", failed_lookup)

    result = CliRunner().invoke(app, ["stop", *args])

    assert result.exit_code == exit_code, result.output
    assert killed == expected_kills
    assert "could not check what is listening" in result.output


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.subprocess_e2e
@pytest.mark.parametrize("recorded", [None, {"quack": 99999999}], ids=["no-pid-file", "partial-pid-file"])
def test_real_listener_survives_without_force_and_stops_with_it(tmp_path, recorded):
    binary = shutil.which("tycoon")
    if not binary:
        pytest.skip("`tycoon` binary not on PATH. Run via `uv run pytest` so the venv's bin dir is active.")
    if not shutil.which("lsof"):
        pytest.skip("lsof is not installed")
    port = _free_port()
    listener = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import socket, sys, time\n"
            "s = socket.socket(); s.bind(('127.0.0.1', int(sys.argv[1]))); s.listen()\n"
            "print('up', flush=True); time.sleep(60)\n",
            str(port),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert listener.stdout.readline().strip() == "up"
        (tmp_path / "project").mkdir()
        (tmp_path / "project" / "tycoon.yml").write_text(_YML)
        if recorded is not None:
            _write_pid_file(tmp_path / "project", recorded)
        # Point `rill` at the test's port, so the real 9009 is never touched.
        hooks = tmp_path / "hooks"
        hooks.mkdir()
        (hooks / "sitecustomize.py").write_text(
            f"import tycoon.commands.stop as s\ns._SERVER_PORTS = {{'rill': {port}, 'quack': {port}}}\n"
        )
        env = {**os.environ, "PYTHONPATH": str(hooks), "HOME": str(tmp_path / "home")}

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [binary, "stop", "rill", *args],
                cwd=tmp_path / "project",
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
            )

        refused = run()
        assert refused.returncode == 1, refused.stdout + refused.stderr
        assert f"PID {listener.pid}" in refused.stdout + refused.stderr
        assert listener.poll() is None

        forced = run("--force")
        assert forced.returncode == 0, forced.stdout + forced.stderr
        for _ in range(50):
            if listener.poll() is not None:
                break
            time.sleep(0.1)
        assert listener.poll() is not None
    finally:
        if listener.poll() is None:
            listener.kill()
