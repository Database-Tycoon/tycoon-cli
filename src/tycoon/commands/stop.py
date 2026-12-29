"""tycoon stop — kill running tycoon servers."""

from __future__ import annotations

import os
import signal

import typer
from rich.markup import escape

from tycoon.constants import PORTS
from tycoon.utils.console import error, info, success, warn
from tycoon.utils.process import PortLookupError, listening_pids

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
        help="Also stop whatever is listening on the port of a server you name that isn't in the PID file, "
        "or on every server's port when there is no PID file.",
    ),
) -> None:
    """Stop tycoon servers started by `tycoon start`."""
    from tycoon.commands.start import _pid_file

    targets = list(services) if services else _SERVER_NAMES

    pid_file = _pid_file()
    if not pid_file.exists():
        if not _stop_via_ports(targets, force=force):
            raise typer.Exit(1)
        return

    unrecorded = _stop_via_pid_file(pid_file, targets)
    if not services:
        # Even with --force: someone stopping only Quack never asked to kill
        # whatever is on Rill's port.
        _report_unrecorded(unrecorded)
    elif unrecorded and not _stop_via_ports(unrecorded, force=force, has_pid_file=True):
        raise typer.Exit(1)


def _stop_via_pid_file(pid_file, targets: list[str]) -> list[str]:
    """Stop the targets recorded in the PID file and return the unrecorded ones.

    The other entries stay in the file: ``tycoon stop rill`` leaves Quack's in
    place, so a later ``tycoon stop quack`` still finds it.
    """
    import json

    from tycoon.commands.start import clear_pids, write_pids

    pids: dict[str, int] = json.loads(pid_file.read_text())
    for name in targets:
        if name in pids:
            _kill_pid(name, pids[name])

    remaining = {name: pid for name, pid in pids.items() if name not in targets}
    if remaining:
        write_pids(remaining)
    else:
        clear_pids()

    return [name for name in targets if name not in pids]


def _report_unrecorded(names: list[str]) -> None:
    """Show what listens on the ports of servers missing from the PID file.

    Says nothing about a free port, since a server that was never started is
    normally missing from the file.
    """
    for name in names:
        port = _SERVER_PORTS[name]
        try:
            pids = listening_pids(port)
        except PortLookupError as exc:
            info(
                f"{name}: not in the PID file, and could not check what is listening on port {port} ({escape(str(exc))})."
            )
            continue
        for pid in pids:
            _print_listener(name, port, pid)
        if pids:
            info(f"{name}: left running, since it is not in the PID file.")
            info(f"  To stop it: tycoon stop {name} --force")


def _stop_via_ports(targets: list[str], *, force: bool, has_pid_file: bool = False) -> bool:
    """Stop what listens on the ports of servers the PID file doesn't record.

    Without a recorded PID, tycoon can't tell its own servers from another
    project's Rill or an unrelated program on the same port, so it lists them
    and stops them only with ``--force``. Returns False when it left a
    listener running for that reason, or when it could not look up the
    listeners at all.
    """
    # With a PID file, recorded servers may already have been stopped.
    not_stopped = f"{', '.join(targets)}: not stopped." if has_pid_file else "Nothing was stopped."
    found: list[tuple[str, int, int]] = []
    for name in targets:
        port = _SERVER_PORTS.get(name)
        if port is None:
            warn(f"{escape(name)}: unknown server (choices: {', '.join(_SERVER_NAMES)})")
            continue
        if has_pid_file:
            warn(f"{name}: not in the PID file")
        try:
            pids = listening_pids(port)
        except PortLookupError as exc:
            error(f"{name}: could not check what is listening on port {port} ({escape(str(exc))}).")
            tail = f" {escape(exc.fix)}" if exc.fix else ""
            error(f"{escape(not_stopped)}{tail}")
            return False
        if not pids:
            info(f"{name}: nothing listening on port {port}")
        found.extend((name, port, pid) for pid in pids)

    if not found:
        if not has_pid_file:
            info("Nothing to stop.")
        return True

    if force:
        # Risk: the port is the only evidence that this is a tycoon server.
        # Nothing checks the program or its project, so this can kill another
        # project's Rill, or an unrelated program that uses the same port,
        # along with every child process, and then report it as "Stopped rill".
        # The PID could also be reused between the lookup and the kill. Print
        # each process first, so the user can see what was killed.
        for name, port, pid in found:
            _print_listener(name, port, pid)
            _kill_pid(name, pid)
        return True

    warn(
        "These may not be servers tycoon started:"
        if has_pid_file
        else "No PID file, so these may not be servers tycoon started:"
    )
    for name, port, pid in found:
        _print_listener(name, port, pid)
    if has_pid_file:
        names = " ".join(dict.fromkeys(name for name, _port, _pid in found))
        error(escape(not_stopped))
        info(f"  To stop what is listed: tycoon stop {names} --force")
    else:
        error("Nothing was stopped. Rerun with --force to stop them.")
    return False


def _print_listener(name: str, port: int, pid: int) -> None:
    info(f"  {name} port {port}: PID {pid} {escape(_command_of(pid))}")


def _command_of(pid: int) -> str:
    """The command line of *pid*, or an empty string if it can't be read."""
    import subprocess

    try:
        result = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            errors="replace",
        )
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
