"""DuckDB Quack protocol integration (#42) — multi-client local DuckDB.

Quack (announced 2026-05-12, currently shipping in DuckDB's ``core_nightly``)
turns a DuckDB file into a multi-client server over a local RPC protocol. Today
every consumer of tycoon's warehouse opens the ``.duckdb`` file in-process,
which takes an exclusive lock — only one process at a time. Quack removes that
constraint while staying entirely on ``localhost``, which fits tycoon's
local-first ethos.

This module holds the protocol glue: token lifecycle (persisted once in the
gitignored ``.tycoon/secrets.yml``), the server process ``tycoon start`` runs,
and a client helper that opens a Quack-backed connection. The server runs on
the same Python and ``duckdb`` package as tycoon, because a Quack client can
only talk to a server built from the same DuckDB version.

Quack is **opt-in** and ``core_nightly``-only for now; the default warehouse
path stays in-process until the extension reaches ``core``.
"""

from __future__ import annotations

import re
import secrets
import shlex
import socket
import stat
import sys
from pathlib import Path

import yaml

from tycoon.constants import PORTS
from tycoon.core.errors import TycoonError
from tycoon.utils.process import is_port_in_use

# The server binds this URI; Quack's default port is 9494.
QUACK_HOST = "localhost"
QUACK_URI = f"quack:{QUACK_HOST}"
QUACK_PORT = PORTS["quack"]

# Token lives here, beside the rest of tycoon's per-project state. Gitignored
# via the existing ``.tycoon/`` ignore (ensured by `ensure_token`).
_SECRETS_REL = Path(".tycoon") / "secrets.yml"

# Quack ships in core_nightly only (verified on duckdb 1.5.2); pin the source so
# the install instruction is correct everywhere.
_LOAD_QUACK = "INSTALL quack FROM core_nightly; LOAD quack;"

# `secrets.token_urlsafe` only ever emits these characters. The token is
# interpolated into SQL string literals (the server script / `connect`), so a
# token carrying a quote char is never legitimate — it's a tampered
# secrets.yml attempting SQL injection. Validate on load (#66).
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class QuackTokenError(RuntimeError):
    """Raised when ``.tycoon/secrets.yml`` can't be read or written, or holds an invalid Quack token."""


class QuackStartError(TycoonError):
    """Raised when the Quack server process doesn't report that it is serving."""

    code = "quack.start_failed"


def secrets_path(project_root: Path) -> Path:
    return project_root / _SECRETS_REL


def _tighten_permissions(path: Path) -> None:
    """Clamp the secrets file to owner-only (0600).

    Fixes files created before the permission hardening (#66): any group/other
    bit lets another local user read the token and connect to the warehouse.
    """
    try:
        if stat.S_IMODE(path.stat().st_mode) != 0o600:
            path.chmod(0o600)
    except OSError:
        pass  # Best-effort on filesystems without POSIX modes.


def _read_secrets(path: Path) -> dict | None:
    """Parse ``secrets.yml`` into a dict, empty if there is no file, or None if it isn't valid YAML.

    Raises QuackTokenError when the file can't be read, isn't UTF-8 text, or
    its top level isn't a mapping, so `tycoon start` reports it instead of a
    traceback.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except UnicodeDecodeError:
        raise QuackTokenError(f"{path} is not UTF-8 text. Fix or delete that file and rerun `tycoon start`.") from None
    except OSError as exc:
        raise QuackTokenError(
            f"Could not read {path}: {exc}. Fix permissions or delete that file and rerun `tycoon start`."
        ) from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise QuackTokenError(
            f"{path} should hold a YAML mapping such as 'quack: {{token: ...}}', but it holds "
            f"a {type(data).__name__}. Fix or delete that file and rerun `tycoon start`."
        )
    return data


def load_token(project_root: Path) -> str | None:
    """Return the persisted Quack token, or None if not set up yet.

    Raises QuackTokenError if a token is present but malformed — it would be
    interpolated into SQL string literals, so it must never be used. Also
    raises it when the file can't be read, isn't UTF-8 text or doesn't hold a
    YAML mapping.
    """
    path = secrets_path(project_root)
    _tighten_permissions(path)
    data = _read_secrets(path)
    if data is None:
        return None
    quack = data.get("quack")
    if not isinstance(quack, dict):
        return None
    token = quack.get("token")
    if not isinstance(token, str):
        return None
    if not _TOKEN_RE.match(token):
        raise QuackTokenError(
            f"Malformed Quack token in {path}: expected URL-safe characters only "
            "([A-Za-z0-9_-]). Delete the 'quack' entry from that file and rerun "
            "`tycoon start` to generate a fresh token."
        )
    return token


def generate_token() -> str:
    """A fresh URL-safe token (no quoting hazards in SQL string literals)."""
    return secrets.token_urlsafe(32)


def ensure_token(project_root: Path) -> str:
    """Return the project's Quack token, generating + persisting one if absent.

    Idempotent: an existing token is returned untouched. The first call writes
    ``.tycoon/secrets.yml`` (preserving any other keys already there) and makes
    sure ``.tycoon/`` is gitignored so the token never lands in version control.

    Raises QuackTokenError when the file can't be read or written.
    """
    existing = load_token(project_root)
    if existing:
        return existing

    token = generate_token()
    path = secrets_path(project_root)
    data = _read_secrets(path)
    if data is None:
        # Rewriting would drop everything else in the file, so stop here.
        raise QuackTokenError(
            f"{path} is not valid YAML, so tycoon can't add a Quack token to it "
            "without losing its contents. Fix or delete that file and rerun `tycoon start`."
        )
    if not isinstance(data.get("quack"), dict):
        # A bare `quack:` line (None) or any other non-mapping value.
        data["quack"] = {}
    data["quack"]["token"] = token
    try:
        _write_secrets(path, data)
    except PermissionError as exc:
        folder = path.parent if path.parent.is_dir() else project_root
        raise QuackTokenError(
            f"Could not write {path}: {exc.strerror}. Give your user write access, for example with "
            f'`sudo chown -R "$USER" {shlex.quote(str(folder))}`, and rerun `tycoon start`.'
        ) from exc
    except OSError as exc:
        raise QuackTokenError(
            f"Could not write {path}: {exc.strerror or exc}. Fix that and rerun `tycoon start`."
        ) from exc

    _ensure_gitignored(project_root)
    return token


def _write_secrets(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Owner-only *before* the token lands on disk: with default modes (0644)
    # any other local user could read it and connect to the served warehouse.
    try:
        path.touch(mode=0o600)
        path.chmod(0o600)  # touch() leaves the mode of a pre-existing file alone
    except OSError:
        # Restricted mounts can refuse chmod; keep the same best-effort
        # semantics as _tighten_permissions rather than failing startup.
        pass
    path.write_text(yaml.safe_dump(data, default_flow_style=False, sort_keys=False))


def _ensure_gitignored(project_root: Path) -> None:
    """Make sure ``.tycoon/`` is in the project's .gitignore (best-effort)."""
    gitignore = project_root / ".gitignore"
    entry = ".tycoon/"
    try:
        lines = gitignore.read_text().splitlines() if gitignore.exists() else []
        if any(line.strip().rstrip("/") == ".tycoon" for line in lines):
            return
        with gitignore.open("a") as fh:
            if lines and lines[-1].strip():
                fh.write("\n")
            fh.write(f"{entry}\n")
    except OSError:
        pass  # Never block on .gitignore hygiene.


def is_server_running(port: int = QUACK_PORT) -> bool:
    """True if something is listening on the Quack port.

    Quack can listen on the IPv6 loopback only (``[::1]:9494``), which an IPv4
    check never sees, so both are tried. A host with IPv6 disabled refuses to
    create the socket at all, which means nothing can listen there either.
    """
    if is_port_in_use(port):
        return True
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            return s.connect_ex(("::1", port)) == 0
    except OSError:
        return False


def _duckdb_runs(sql: str, timeout: float) -> bool:
    """True if this Python's ``duckdb`` runs *sql* in a fresh process.

    A timeout or a failure to launch the process propagates, so the caller can
    tell a hanging ``duckdb`` from one that answered with an error.
    """
    import subprocess

    result = subprocess.run(
        [sys.executable, "-c", "import sys, duckdb; duckdb.connect().execute(sys.argv[1])", sql],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return result.returncode == 0


def extension_available() -> bool:
    """True if tycoon's own ``duckdb`` can load the Quack extension.

    Quack is ``core_nightly``-only, so this gates folding the warehouse server
    into ``tycoon start``. It checks the ``duckdb`` Python package tycoon runs
    on, not a ``duckdb`` CLI, because the server and every client must share
    one DuckDB version. Run once per start; the install is cached afterwards.
    """
    import subprocess

    # A plain LOAD succeeds offline when the extension is already cached, and
    # skips the network round trip that INSTALL ... FROM core_nightly makes.
    # Only a LOAD that exits with an error moves on to INSTALL: a timeout means
    # duckdb is hanging, and the INSTALL would hang too.
    try:
        return _duckdb_runs("LOAD quack;", timeout=10) or _duckdb_runs(_LOAD_QUACK, timeout=60)
    except (subprocess.TimeoutExpired, OSError):
        return False


# Runs in its own process. The token arrives on stdin, not argv, so it never
# shows in `ps`. The process serves until its stdin closes, which happens when
# `tycoon start` exits for any reason, so a crashed parent leaves no server.
_SERVER_SCRIPT = """
import sys
import duckdb

db_path, uri = sys.argv[1], sys.argv[2]
token = sys.stdin.readline().strip()
con = duckdb.connect(db_path)
try:
    con.execute("LOAD quack;")
    con.execute(f"CALL quack_serve('{uri}', token => '{token}');")
    print("ready", flush=True)
    try:
        sys.stdin.read()
    except KeyboardInterrupt:
        pass
finally:
    con.close()
"""


def _read_ready_line(stream, timeout: float) -> str:
    """Read one line from *stream* within *timeout* seconds, portable to Windows.

    ``select.select`` rejects pipes on native Windows, so reading on a daemon
    thread avoids platform-specific pipe handling.
    """
    import threading

    lines: list[str] = []

    def _reader() -> None:
        try:
            lines.append(stream.readline())
        except OSError:
            pass

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    thread.join(timeout)
    return lines[0].strip() if lines else ""


def start_server(db_path: Path, token: str, log_path: Path, *, timeout: float = 30.0):
    """Serve *db_path* over Quack in a background process and return it.

    Returns once the server reports it is serving. Raises ``QuackStartError``
    if it exits or stays silent for *timeout* seconds, or if the log file or
    the process can't be created; its stderr is kept in *log_path*.
    """
    import subprocess

    if not _TOKEN_RE.match(token):
        raise QuackTokenError("The Quack token holds characters other than [A-Za-z0-9_-].")
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("w") as log:
            proc = subprocess.Popen(
                [sys.executable, "-c", _SERVER_SCRIPT, str(db_path), QUACK_URI],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
                text=True,
                # Ctrl-C in the terminal goes to `tycoon start`, which stops the
                # server itself, so the server's own traceback never prints.
                start_new_session=True,
            )
    except OSError as exc:
        raise QuackStartError(f"The Quack server didn't start: {exc}") from exc
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(token + "\n")
        proc.stdin.flush()
    except OSError:
        pass  # The server already exited; its log says why.
    if _read_ready_line(proc.stdout, timeout) == "ready":
        return proc

    proc.kill()
    proc.wait()
    try:
        lines = [line for line in log_path.read_text().splitlines() if line.strip()]
    except OSError:
        lines = []
    cause = lines[-1] if lines else f"no response in {timeout:.0f} seconds"
    raise QuackStartError(
        f"The Quack server didn't start: {cause}",
        fix=f"Check {log_path} for the full log.",
    )


def connect(token: str, alias: str = "warehouse"):
    """Open an in-process DuckDB connection attached read-only to the Quack server.

    The remote database is attached read-only as ``alias`` and made the default
    catalog (``USE``) so a caller's unqualified SQL resolves against it —
    letting ``tycoon data query`` transparently route through Quack when the
    server is up without allowing writes to the local warehouse.
    """
    import duckdb

    con = duckdb.connect()
    con.execute(_LOAD_QUACK)
    con.execute(f"CREATE SECRET (TYPE quack, TOKEN '{token}');")
    con.execute(f"ATTACH '{QUACK_URI}' AS {alias} (READ_ONLY);")
    con.execute(f"USE {alias};")
    return con
