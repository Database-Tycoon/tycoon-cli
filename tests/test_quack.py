"""Tests for DuckDB Quack integration (#42).

Most tests mock the protocol so they're deterministic and offline. One
real serve→attach round-trip runs when the (core_nightly) extension is
available, exercising the actual `quack.connect` SQL.
"""

from __future__ import annotations

import stat
import sys
from unittest.mock import MagicMock, patch

import pytest
import yaml

from tycoon import quack
from tycoon.cli import app
from tycoon.core.errors import TycoonError

_posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


# ---------------------------------------------------------------------------
# Token lifecycle
# ---------------------------------------------------------------------------


class TestTokenLifecycle:
    def test_load_returns_none_when_absent(self, tmp_path):
        assert quack.load_token(tmp_path) is None

    def test_ensure_creates_persists_and_is_idempotent(self, tmp_path):
        token = quack.ensure_token(tmp_path)
        assert token
        # Persisted and re-readable.
        assert quack.load_token(tmp_path) == token
        # Idempotent — second call returns the same token, no churn.
        assert quack.ensure_token(tmp_path) == token

    def test_ensure_adds_gitignore_entry(self, tmp_path):
        quack.ensure_token(tmp_path)
        gitignore = (tmp_path / ".gitignore").read_text()
        assert ".tycoon/" in gitignore

    def test_ensure_preserves_other_secret_keys(self, tmp_path):
        path = quack.secrets_path(tmp_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump({"other": {"k": "v"}}))
        quack.ensure_token(tmp_path)
        data = yaml.safe_load(path.read_text())
        assert data["other"] == {"k": "v"}
        assert data["quack"]["token"]

    @pytest.mark.parametrize("entry", ["quack:\n", "quack: oops\n", "quack: [a, b]\n"])
    def test_ensure_replaces_a_non_mapping_quack_entry(self, tmp_path, entry):
        path = quack.secrets_path(tmp_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("other: {k: v}\n" + entry)
        token = quack.ensure_token(tmp_path)
        assert quack.load_token(tmp_path) == token
        assert yaml.safe_load(path.read_text())["other"] == {"k": "v"}


# ---------------------------------------------------------------------------
# Unreadable secrets.yml shapes (#157): a clean QuackTokenError, no traceback
# ---------------------------------------------------------------------------


# A syntax error, and a date that can't exist (#783), which PyYAML reports with a plain ValueError.
_INVALID_YAML = [b"other: [unclosed\n", b"other: 2026-02-30\n"]


class TestUnreadableSecrets:
    def _write(self, tmp_path, content: bytes):
        path = quack.secrets_path(tmp_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    @pytest.mark.parametrize(
        ("content", "message"),
        [
            (b"- quack\n- token\n", "should hold a YAML mapping"),
            (b"just a string\n", "should hold a YAML mapping"),
            (b"quack:\n  token: \xff\xfe\n", "is not UTF-8 text"),
        ],
    )
    def test_load_and_ensure_raise(self, tmp_path, content, message):
        path = self._write(tmp_path, content)
        with pytest.raises(quack.QuackTokenError, match=message):
            quack.load_token(tmp_path)
        with pytest.raises(quack.QuackTokenError, match=message):
            quack.ensure_token(tmp_path)
        assert path.read_bytes() == content  # left for the user to fix

    def test_empty_file_gets_a_token(self, tmp_path):
        self._write(tmp_path, b"")
        assert quack.load_token(tmp_path) is None
        token = quack.ensure_token(tmp_path)
        assert quack.load_token(tmp_path) == token

    @pytest.mark.parametrize("content", _INVALID_YAML)
    def test_invalid_yaml_is_not_overwritten(self, tmp_path, content):
        # Reading treats it as "no token", so `tycoon data query` keeps working
        # in file mode, but writing a token would discard the file's contents.
        path = self._write(tmp_path, content)
        assert quack.load_token(tmp_path) is None
        with pytest.raises(quack.QuackTokenError, match="is not valid YAML"):
            quack.ensure_token(tmp_path)
        assert path.read_bytes() == content

    def test_unreadable_file_raises_quack_token_error(self, tmp_path):
        path = quack.secrets_path(tmp_path)
        path.mkdir(parents=True)
        with pytest.raises(quack.QuackTokenError, match="Could not read"):
            quack.load_token(tmp_path)


# ---------------------------------------------------------------------------
# secrets.yml hardening (#66): owner-only perms + token-shape validation
# ---------------------------------------------------------------------------


def _write_secrets(tmp_path, token):
    path = quack.secrets_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"quack": {"token": token}}))
    return path


class TestSecretsHardening:
    @_posix_only
    def test_secrets_file_created_owner_only(self, tmp_path):
        quack.ensure_token(tmp_path)
        mode = stat.S_IMODE(quack.secrets_path(tmp_path).stat().st_mode)
        assert mode == 0o600

    @_posix_only
    def test_loose_perms_tightened_on_load(self, tmp_path):
        # A secrets file from before the hardening (or a careless copy) sits at
        # 0644 — loading it must clamp back to owner-only.
        path = _write_secrets(tmp_path, "abc123")
        path.chmod(0o644)
        assert quack.load_token(tmp_path) == "abc123"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    @_posix_only
    def test_loose_perms_tightened_on_rewrite(self, tmp_path):
        # ensure_token on a pre-existing file (no token yet) fixes its mode too.
        path = quack.secrets_path(tmp_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump({"other": {"k": "v"}}))
        path.chmod(0o644)
        quack.ensure_token(tmp_path)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    @pytest.mark.parametrize(
        "bad",
        [
            "tok'en",  # single quote — the SQL string-literal breakout char
            'tok"en',  # double quote
            "tok\nen",  # newline
            "",  # empty — token_urlsafe never emits this
            "tok en",  # whitespace
        ],
    )
    def test_malformed_token_rejected_on_load(self, tmp_path, bad):
        _write_secrets(tmp_path, bad)
        with pytest.raises(quack.QuackTokenError, match="Malformed Quack token"):
            quack.load_token(tmp_path)

    def test_generated_tokens_pass_validation(self, tmp_path):
        token = quack.ensure_token(tmp_path)
        assert quack.load_token(tmp_path) == token  # no raise


# ---------------------------------------------------------------------------
# Command construction / probes
# ---------------------------------------------------------------------------


class TestServeAndProbes:
    def test_start_server_rejects_a_token_it_would_put_in_sql(self, tmp_path):
        with pytest.raises(quack.QuackTokenError):
            quack.start_server(tmp_path / "wh.duckdb", "x'; DROP", tmp_path / "quack.log")

    def test_start_server_reports_the_cause_when_the_server_exits(self, tmp_path):
        # A warehouse in a missing directory fails at connect, before Quack loads,
        # so this runs the same with or without the extension.
        log = tmp_path / "run" / "quack.log"
        with pytest.raises(quack.QuackStartError, match="didn't start:") as exc_info:
            quack.start_server(tmp_path / "missing" / "wh.duckdb", "SEKRIT", log, timeout=60)
        assert isinstance(exc_info.value, TycoonError)
        assert exc_info.value.code == "quack.start_failed"
        assert exc_info.value.fix is not None
        assert str(log) in exc_info.value.fix
        assert log.read_text().strip()

    @_posix_only
    def test_start_server_reports_an_unwritable_log_as_a_start_failure(self, tmp_path):
        log = tmp_path / "quack.log"
        log.touch(mode=0o400)
        log.chmod(0o400)
        try:
            with pytest.raises(quack.QuackStartError, match="didn't start: .*Permission denied") as exc_info:
                quack.start_server(tmp_path / "wh.duckdb", "SEKRIT", log)
            assert isinstance(exc_info.value, TycoonError)
            assert exc_info.value.code == "quack.start_failed"
            assert exc_info.value.fix is None
        finally:
            log.chmod(0o600)

    def test_start_server_reports_a_process_that_cannot_launch(self, tmp_path):
        with (
            patch("subprocess.Popen", side_effect=OSError("exec format error")),
            pytest.raises(quack.QuackStartError, match="exec format error") as exc_info,
        ):
            quack.start_server(tmp_path / "wh.duckdb", "SEKRIT", tmp_path / "quack.log")
        assert isinstance(exc_info.value, TycoonError)
        assert exc_info.value.code == "quack.start_failed"

    def test_is_server_running_delegates_to_port_check(self):
        with patch("tycoon.quack.is_port_in_use", return_value=True) as p:
            assert quack.is_server_running() is True
            p.assert_called_once_with(quack.QUACK_PORT)

    def test_is_server_running_sees_an_ipv6_only_listener(self):
        import socket

        try:
            listener = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            listener.bind(("::1", 0))
        except OSError:
            pytest.skip("no IPv6 loopback")
        with listener:
            listener.listen()
            port = listener.getsockname()[1]
            assert quack.is_server_running(port) is True

    def test_is_server_running_is_false_on_a_host_without_ipv6(self):
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            unused_port = probe.getsockname()[1]

        real_socket = socket.socket

        def no_ipv6(family=socket.AF_INET, *args, **kwargs):
            if family == socket.AF_INET6:
                raise OSError(97, "Address family not supported by protocol")
            return real_socket(family, *args, **kwargs)

        with patch("socket.socket", side_effect=no_ipv6):
            assert quack.is_server_running(unused_port) is False

    def test_extension_available_probes_tycoons_own_duckdb(self):
        ok = MagicMock(returncode=0)
        with patch("subprocess.run", return_value=ok) as run:
            assert quack.extension_available() is True
        assert run.call_args.args[0][0] == sys.executable

    def test_extension_available_false_on_load_failure(self):
        bad = MagicMock(returncode=1)
        with patch("subprocess.run", return_value=bad) as run:
            assert quack.extension_available() is False
        # LOAD failed with an error, so INSTALL was tried before giving up.
        assert run.call_count == 2

    def test_extension_available_skips_install_when_load_hangs(self):
        import subprocess

        hang = subprocess.TimeoutExpired(cmd="duckdb", timeout=10)
        with patch("subprocess.run", side_effect=hang) as run:
            assert quack.extension_available() is False
        run.assert_called_once()

    def test_extension_available_false_when_python_cannot_launch(self):
        with patch("subprocess.run", side_effect=OSError("exec format error")) as run:
            assert quack.extension_available() is False
        run.assert_called_once()


# ---------------------------------------------------------------------------
# `tycoon start` preflight folding
# ---------------------------------------------------------------------------


def _bind_start_config(tmp_path, monkeypatch):
    from tycoon.commands import start as start_mod
    from tycoon.config import TycoonConfig

    monkeypatch.setattr(start_mod, "config", TycoonConfig(project_root=tmp_path))


class TestStartPreflight:
    def test_quack_dropped_when_extension_unavailable(self, tmp_path, monkeypatch):
        _bind_start_config(tmp_path, monkeypatch)
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "warehouse.duckdb").touch()
        from tycoon.commands.start import _preflight_checks

        targets = ["quack"]
        with patch("subprocess.run", return_value=MagicMock(returncode=1)):
            _preflight_checks(targets)
        assert "quack" not in targets
        # No token written when we bailed.
        assert quack.load_token(tmp_path) is None

    def test_quack_kept_and_token_ensured_when_available(self, tmp_path, monkeypatch):
        _bind_start_config(tmp_path, monkeypatch)
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "warehouse.duckdb").touch()
        from tycoon.commands.start import _preflight_checks

        targets = ["quack"]
        with patch("subprocess.run", return_value=MagicMock(returncode=0)):
            _preflight_checks(targets)
        assert "quack" in targets
        assert quack.load_token(tmp_path) is not None

    def test_quack_skipped_before_the_probe_when_the_warehouse_is_on_motherduck(self, tmp_path, monkeypatch):
        (tmp_path / "tycoon.yml").write_text(
            "name: t\nversion: 0.1.0\ndatabase:\n  raw: data/raw.duckdb\n  warehouse: md:wh\nsources: {}\n"
        )
        _bind_start_config(tmp_path, monkeypatch)
        from tycoon.commands.start import _preflight_checks

        targets = ["quack"]
        with patch("subprocess.run") as run:
            _preflight_checks(targets)
        assert targets == []
        run.assert_not_called()

    def test_quack_skipped_when_the_warehouse_file_does_not_exist_yet(self, tmp_path, monkeypatch):
        _bind_start_config(tmp_path, monkeypatch)
        from tycoon.commands.start import _preflight_checks

        targets = ["quack"]
        with patch("subprocess.run") as run:
            _preflight_checks(targets)
        assert targets == []
        run.assert_not_called()

    def test_a_missing_warehouse_path_with_markup_is_printed_literally(self, tmp_path, monkeypatch):
        root = tmp_path / "data[/red]x"
        root.mkdir(parents=True)
        _bind_start_config(root, monkeypatch)
        from tycoon.commands.start import _preflight_checks
        from tycoon.utils import console as console_mod

        targets = ["quack"]
        with console_mod.console.capture() as captured, patch("subprocess.run") as run:
            _preflight_checks(targets)
        assert targets == []
        run.assert_not_called()
        assert "data[/red]x" in captured.get().replace("\n", "")


class TestStartServerStep:
    def test_a_server_that_fails_to_start_is_reported_and_skipped(self, tmp_path, monkeypatch):
        if quack.is_server_running():
            pytest.skip(f"port {quack.QUACK_PORT} already in use")
        # A warehouse in a missing directory makes the real server exit at
        # connect. The bracketed directory name lands in the reported cause.
        (tmp_path / "tycoon.yml").write_text(
            "name: t\nversion: 0.1.0\n"
            "database:\n  raw: data/raw.duckdb\n  warehouse: missing[boom]/wh.duckdb\n"
            "sources: {}\n"
        )
        _bind_start_config(tmp_path, monkeypatch)
        quack.ensure_token(tmp_path)
        from tycoon.commands.start import _start_server
        from tycoon.utils import console as console_mod

        with console_mod.err_console.capture() as captured:
            assert _start_server("quack") is None
        output = captured.get().replace("\n", "")
        assert "didn't start" in output
        assert "missing[boom]" in output

    def test_a_busy_port_is_reported_and_skipped(self, tmp_path, monkeypatch):
        import contextlib
        import socket

        _bind_start_config(tmp_path, monkeypatch)
        quack.ensure_token(tmp_path)
        from tycoon.commands.start import _start_server

        with contextlib.ExitStack() as stack:
            if not quack.is_server_running():
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(("127.0.0.1", quack.QUACK_PORT))
                listener.listen()
                stack.enter_context(listener)
            with patch("subprocess.Popen") as popen:
                assert _start_server("quack") is None
            popen.assert_not_called()

    def test_serves_the_warehouse_file_with_the_project_token(self, tmp_path, monkeypatch):
        import io

        if quack.is_server_running():
            pytest.skip(f"port {quack.QUACK_PORT} already in use")
        _bind_start_config(tmp_path, monkeypatch)
        token = quack.ensure_token(tmp_path)
        from tycoon.commands.start import _start_server

        fake_proc = MagicMock()
        fake_proc.stdin = io.StringIO()
        fake_proc.stdout = io.StringIO("ready\n")

        with patch("subprocess.Popen", return_value=fake_proc) as popen:
            assert _start_server("quack") is fake_proc
        cmd = popen.call_args.args[0]
        assert cmd[0] == sys.executable
        assert cmd[3] == str(tmp_path / "data" / "warehouse.duckdb")
        assert fake_proc.stdin.getvalue() == f"{token}\n"
        assert (tmp_path / ".tycoon" / "run" / "quack.log").exists()

    def test_print_urls_only_lists_started_servers(self):
        from tycoon.commands.start import _print_urls
        from tycoon.utils import console as console_mod

        with console_mod.console.capture() as captured:
            _print_urls(["rill"])
        output = captured.get()
        assert "Rill dashboards" in output
        assert "Quack warehouse" not in output


@pytest.mark.subprocess_e2e
def test_start_exits_1_with_no_pids_file_when_no_servers_start(tmp_path):
    """When every targeted server fails to start, `tycoon start` exits 1 and writes no PID file."""
    import os
    import shutil
    import subprocess

    binary = shutil.which("tycoon")
    if not binary:
        pytest.skip("`tycoon` binary not on PATH. Run via `uv run pytest` so the venv's bin dir is active.")
    if quack.is_server_running():
        pytest.skip(f"port {quack.QUACK_PORT} already in use")

    project = tmp_path / "project"
    (project / "data").mkdir(parents=True)
    # Exists so preflight keeps Quack, but isn't a valid DuckDB file so the real
    # server exits at connect before Quack even needs to load.
    (project / "data" / "warehouse.duckdb").write_text("not a duckdb database")
    (project / "tycoon.yml").write_text(
        "name: t\nversion: 0.1.0\ndatabase:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\nsources: {}\n"
    )
    # Preflight skips Quack unless the extension loads, which CI can't
    # guarantee, so report it available in the child to reach `_start_server`.
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text("import tycoon.quack\ntycoon.quack.extension_available = lambda: True\n")
    env = {**os.environ, "PYTHONPATH": str(hooks), "HOME": str(tmp_path / "home"), "COLUMNS": "1000"}

    result = subprocess.run(
        [binary, "start", "--only", "quack"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert output.count("The Quack server didn't start:") == 1
    assert output.count("No servers started.") == 1
    assert "Quack warehouse:" not in output
    assert not (project / ".tycoon" / "run" / "pids.json").exists()


@pytest.mark.subprocess_e2e
@pytest.mark.parametrize(
    "project_name",
    [
        "project",
        "a[/x]b",  # a closing tag Rich would reject with MarkupError
        "b[bold]c",  # a style tag Rich would swallow
    ],
)
def test_start_reports_a_malformed_token_without_a_traceback(tmp_path, project_name):
    """A tampered `.tycoon/secrets.yml` gives a clean error and exit 1 (#157).

    The message names the secrets file, so a project path holding Rich markup
    must print literally, not crash or vanish.
    """
    import os
    import shutil
    import subprocess

    binary = shutil.which("tycoon")
    if not binary:
        pytest.skip("`tycoon` binary not on PATH. Run via `uv run pytest` so the venv's bin dir is active.")
    project = tmp_path / project_name
    (project / ".tycoon").mkdir(parents=True)
    (project / "data").mkdir()
    (project / "data" / "warehouse.duckdb").touch()
    (project / "tycoon.yml").write_text(
        "name: t\nversion: 0.1.0\ndatabase:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\nsources: {}\n"
    )
    (project / ".tycoon" / "secrets.yml").write_text('quack:\n  token: "bad token\'; DROP"\n')
    # The check runs only once Quack is available, which CI can't guarantee, so
    # the child process reports it available.
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text("import tycoon.quack\ntycoon.quack.extension_available = lambda: True\n")
    # A wide terminal keeps the path on one line so it can be matched whole.
    env = {**os.environ, "PYTHONPATH": str(hooks), "HOME": str(tmp_path / "home"), "COLUMNS": "1000"}

    result = subprocess.run(
        [binary, "start", "--only", "quack"], cwd=project, env=env, capture_output=True, text=True, timeout=60
    )

    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "Malformed Quack token" in output
    assert "Traceback" not in output
    assert project_name in output
    assert "([A-Za-z0-9_-])" in output


# ---------------------------------------------------------------------------
# `tycoon data query` attaches via Quack when the server is up
# ---------------------------------------------------------------------------


class TestQueryViaQuack:
    def _bind(self, tmp_path, monkeypatch):
        (tmp_path / "tycoon.yml").write_text(
            "name: t\nversion: 0.1.0\n"
            "database:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\n"
            "sources: {}\n"
        )
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "t"\n')

        monkeypatch.chdir(tmp_path)

    def test_warehouse_query_routes_through_quack(self, cli_runner, tmp_path, monkeypatch):
        self._bind(tmp_path, monkeypatch)

        fake_con = MagicMock()
        fake_con.execute.return_value = fake_con
        fake_con.description = [("answer",)]
        fake_con.fetchall.return_value = [(42,)]

        with (
            patch("tycoon.quack.load_token", return_value="tok"),
            patch("tycoon.quack.is_server_running", return_value=True),
            patch("tycoon.quack.connect", return_value=fake_con) as connect,
        ):
            result = cli_runner.invoke(app, ["data", "query", "SELECT 42 AS answer"])

        assert result.exit_code == 0, result.output
        connect.assert_called_once_with("tok")
        assert "Quack" in result.output  # label flags the routing

    @pytest.mark.parametrize("secrets", _INVALID_YAML)
    def test_invalid_yaml_is_read_as_no_token(self, cli_runner, tmp_path, monkeypatch, secrets):
        import duckdb

        self._bind(tmp_path, monkeypatch)
        (tmp_path / "data").mkdir()
        duckdb.connect(str(tmp_path / "data" / "warehouse.duckdb")).close()
        (tmp_path / ".tycoon").mkdir()
        (tmp_path / ".tycoon" / "secrets.yml").write_bytes(secrets)

        result = cli_runner.invoke(app, ["data", "query", "SELECT 42 AS answer"])

        assert result.exit_code == 0, result.output
        assert "42" in result.stdout

    @pytest.mark.parametrize("secrets", ["[]\n", "false\n", 'quack: {token: "bad token;"}\n'])
    def test_an_unreadable_token_falls_back_to_the_warehouse_file(self, cli_runner, tmp_path, monkeypatch, secrets):
        import duckdb

        self._bind(tmp_path, monkeypatch)
        (tmp_path / "data").mkdir()
        duckdb.connect(str(tmp_path / "data" / "warehouse.duckdb")).close()
        (tmp_path / ".tycoon").mkdir()
        (tmp_path / ".tycoon" / "secrets.yml").write_text(secrets)

        result = cli_runner.invoke(app, ["data", "query", "SELECT 42 AS answer"])

        assert result.exit_code == 0, result.output
        assert result.exception is None
        assert "42" in result.stdout
        assert "(Quack)" not in result.stdout
        assert "Reading the warehouse file directly" in result.stderr
        assert str(quack.secrets_path(tmp_path)) in result.stderr

    def test_raw_query_never_uses_quack(self, cli_runner, tmp_path, monkeypatch):
        """--raw is file-based; the Quack server only holds the warehouse."""
        self._bind(tmp_path, monkeypatch)
        with patch("tycoon.quack.connect") as connect, patch("tycoon.quack.is_server_running", return_value=True):
            result = cli_runner.invoke(app, ["data", "query", "SELECT 1", "--raw"])
        # raw.duckdb doesn't exist in the tmp project → file-path error, and we
        # must never have tried to attach via Quack for a --raw query.
        connect.assert_not_called()
        assert result.exit_code == 1


# ---------------------------------------------------------------------------
# Real serve → attach round-trip (skipped if the extension can't load)
# ---------------------------------------------------------------------------


class TestRealRoundTrip:
    def test_connect_reads_live_warehouse(self):
        if not quack.extension_available():
            pytest.skip("quack extension not available (core_nightly)")
        if quack.is_server_running():
            pytest.skip(f"port {quack.QUACK_PORT} already in use")

        import duckdb

        token = "roundtrip_token"
        srv = duckdb.connect()
        srv.execute(quack._LOAD_QUACK)
        srv.execute("CREATE TABLE hello AS SELECT 42 AS answer, 'world' AS who;")
        srv.execute(f"CALL quack_serve('{quack.QUACK_URI}', token => '{token}');")
        try:
            con = quack.connect(token)
            # Unqualified table name resolves because connect() does `USE`.
            rows = con.execute("SELECT answer, who FROM hello;").fetchall()
            con.close()
            assert rows == [(42, "world")]
        finally:
            srv.execute(f"CALL quack_stop('{quack.QUACK_URI}');")
            srv.close()


class TestRealServer:
    def test_start_server_serves_the_warehouse_to_a_client(self, tmp_path):
        if not quack.extension_available():
            pytest.skip("quack extension not available (core_nightly)")
        if quack.is_server_running():
            pytest.skip(f"port {quack.QUACK_PORT} already in use")

        import duckdb

        db = tmp_path / "wh.duckdb"
        with duckdb.connect(str(db)) as con:
            con.execute("CREATE TABLE orders AS SELECT 42 AS id;")
        token = quack.generate_token()
        proc = quack.start_server(db, token, tmp_path / "quack.log")
        try:
            con = quack.connect(token)
            try:
                assert con.execute("SELECT id FROM orders;").fetchall() == [(42,)]
                with pytest.raises(duckdb.Error, match="read-only"):
                    con.execute("DROP TABLE orders;")
            finally:
                con.close()
            assert quack.is_server_running()
        finally:
            proc.stdin.close()
            proc.wait(timeout=10)
        assert proc.returncode == 0
        with duckdb.connect(str(db), read_only=True) as con:
            assert con.execute("SELECT id FROM orders;").fetchall() == [(42,)]
