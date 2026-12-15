"""tycoon stop — kill running tycoon servers."""

from __future__ import annotations

import os
import signal

import typer
from rich.markup import escape

from tycoon.constants import PORTS
from tycoon.utils.console import error, info, success, warn

_SERVER_NAMES = ["rill", "quack"]
_SERVER_PORTS = {name: PORTS[name] for name in _SERVER_NAMES}


def stop_cmd(
    services: list[str] = typer.Argument(
        default=None,
        help="Specific server(s) to stop. Defaults to all (rill, quack).",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="With no PID file, also stop whatever is listening on the servers' ports.",
    ),
) -> None:
    """Stop tycoon servers started by `tycoon start`."""
    from tycoon.commands.start import _pid_file, clear_pids

    targets = list(services) if services else _SERVER_NAMES

    pid_file = _pid_file()
    if pid_file.exists():
        _stop_via_pid_file(pid_file, targets)
    elif not _stop_via_ports(targets, force=force):
        raise typer.Exit(1)

    clear_pids()


def _stop_via_pid_file(pid_file, targets: list[str]) -> None:
    import json

    pids: dict[str, int] = json.loads(pid_file.read_text())
    stopped_any = False

    for name in targets:
        pid = pids.get(name)
        if pid is None:
            warn(f"{name}: not in PID file")
            continue
        stopped_any = True
        _kill_pid(name, pid)

    if not stopped_any:
        info("Nothing to stop.")


def _stop_via_ports(targets: list[str], *, force: bool) -> bool:
    """Stop what listens on the servers' ports when there is no PID file.

    Without a PID file, tycoon can't tell its own servers from another
    project's Rill or an unrelated program on the same port, so it lists them
    and stops them only with ``--force``. Returns False when it left a
    listener running for that reason.
    """
    found: list[tuple[str, int, int]] = []
    for name in targets:
        port = _SERVER_PORTS.get(name)
        if port is None:
            continue
        pids = _listening_pids(port)
        if not pids:
            info(f"{name}: nothing listening on port {port}")
        found.extend((name, port, pid) for pid in pids)

    if not found:
        info("Nothing to stop.")
        return True

    if force:
        for name, _port, pid in found:
            _kill_pid(name, pid)
        return True

    warn("No PID file, so these may not be servers tycoon started:")
    for name, port, pid in found:
        info(f"  {name} port {port}: PID {pid} {escape(_command_of(pid))}")
    error("Nothing was stopped. Rerun with --force to stop them.")
    return False


def _listening_pids(port: int) -> list[int]:
    """PIDs with a TCP socket listening on *port*, not clients connected to it."""
    import subprocess

    try:
        result = subprocess.run(
            ["lsof", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
        )
    except OSError:
        return []
    pids: list[int] = []
    for line in result.stdout.split():
        if line.isdigit() and int(line) not in pids:
            pids.append(int(line))
    return pids


def _command_of(pid: int) -> str:
    """The command line of *pid*, or an empty string if it can't be read."""
    import subprocess

    try:
        result = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True)
    except OSError:
        return ""
    return result.stdout.strip()


def _kill_pid(name: str, pid: int) -> None:
    """Kill *pid* and all of its descendants (SIGTERM, then SIGKILL stragglers)."""
    import time

    # Collect the full process tree (children first, then the root)
    all_pids = _collect_tree(pid)

    any_killed = False
    for p in all_pids:
        try:
            os.kill(p, signal.SIGTERM)
            any_killed = True
        except (ProcessLookupError, PermissionError):
            pass

    if not any_killed:
        warn(f"{name}: process {pid} not found (already stopped?)")
        return

    # Give processes a moment to exit, then SIGKILL survivors
    time.sleep(1)
    for p in all_pids:
        try:
            os.kill(p, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    success(f"Stopped {name} (PID {pid} + {len(all_pids) - 1} children)")


def _collect_tree(pid: int) -> list[int]:
    """Return all PIDs in the process tree rooted at *pid*, children first."""
    import subprocess

    children: list[int] = []
    try:
        result = subprocess.run(
            ["pgrep", "-P", str(pid)],
            capture_output=True,
            text=True,
        )
        for child in result.stdout.strip().splitlines():
            child_pid = int(child.strip())
            children.extend(_collect_tree(child_pid))
    except (ValueError, OSError):
        pass
    return children + [pid]
