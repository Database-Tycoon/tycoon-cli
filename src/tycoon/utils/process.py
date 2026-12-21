"""Port checking and PID management utilities."""

from __future__ import annotations

import shutil
import socket
import subprocess


from tycoon.core.errors import TycoonError


def is_port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    """Return True if something is listening on the given port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


class PortLookupError(TycoonError):
    """Raised when tycoon can't find out which processes listen on a port."""

    code = "environment.port_lookup_failed"


def listening_pids(port: int) -> list[int]:
    """PIDs with a TCP socket listening on *port*, not clients connected to it.

    Raises PortLookupError when ``lsof`` is missing or fails, so callers never
    mistake a failed lookup for "nothing is listening".
    """
    try:
        result = subprocess.run(
            ["lsof", "-w", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise PortLookupError(
            f"could not run lsof: {exc}",
            fix="Install lsof, or stop the servers by hand.",
        ) from exc
    except OSError as exc:
        raise PortLookupError(
            f"could not run lsof: {exc}",
            fix="Stop the servers by hand.",
        ) from exc
    # lsof exits 1 both when no process matches and when it fails, so exit 1
    # with something on stderr is a failure. ``-w`` keeps warnings off stderr.
    stderr = result.stderr.strip()
    if result.returncode not in (0, 1) or (result.returncode == 1 and stderr):
        detail = stderr or f"exit code {result.returncode}"
        raise PortLookupError(
            f"lsof failed: {detail}",
            fix="Stop the servers by hand.",
        )
    pids: list[int] = []
    for line in result.stdout.split():
        if line.isdigit() and int(line) not in pids:
            pids.append(int(line))
    return pids


def command_exists(name: str) -> bool:
    """Check if a command is available on PATH."""
    return shutil.which(name) is not None
