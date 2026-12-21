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

    def test_invalid_yaml_is_not_overwritten(self, tmp_path):
        # Reading treats it as "no token", so `tycoon data query` keeps working
        # in file mode, but writing a token would discard the file's contents.
        content = b"other: [unclosed\n"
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
    def test_serve_command_shape(self, tmp_path):
        cmd = quack.serve_command(tmp_path / "wh.duckdb", "SEKRIT")
        assert cmd[0] == "duckdb"
        assert "INSTALL quack FROM core_nightly" in cmd[2]
        assert "quack_serve('quack:localhost', token => 'SEKRIT')" in cmd[2]
        assert cmd[-1].endswith("wh.duckdb")

    def test_is_server_running_delegates_to_port_check(self):
        with patch("tycoon.quack.is_port_in_use", return_value=True) as p:
            assert quack.is_server_running() is True
            p.assert_called_once_with(quack.QUACK_PORT)

    def test_extension_available_false_without_binary(self):
        with patch("shutil.which", return_value=None):
            assert quack.extension_available() is False

    def test_extension_available_true_on_clean_load(self):
        ok = MagicMock(returncode=0)
        with patch("shutil.which", return_value="/usr/bin/duckdb"), patch("subprocess.run", return_value=ok):
            assert quack.extension_available() is True

    def test_extension_available_false_on_load_failure(self):
        bad = MagicMock(returncode=1)
        with patch("shutil.which", return_value="/usr/bin/duckdb"), patch("subprocess.run", return_value=bad):
            assert quack.extension_available() is False


# ---------------------------------------------------------------------------
# `tycoon start` preflight folding
# ---------------------------------------------------------------------------


class TestStartPreflight:
    def _bind(self, tmp_path, monkeypatch):
        from tycoon.commands import start as start_mod
        from tycoon.config import TycoonConfig

        monkeypatch.setattr(start_mod, "config", TycoonConfig(project_root=tmp_path))

    def test_quack_dropped_when_extension_unavailable(self, tmp_path, monkeypatch):
        self._bind(tmp_path, monkeypatch)
        from tycoon.commands.start import _preflight_checks

        targets = ["quack"]
        with patch("tycoon.quack.extension_available", return_value=False):
            _preflight_checks(targets)
        assert "quack" not in targets
        # No token written when we bailed.
        assert quack.load_token(tmp_path) is None

    def test_quack_kept_and_token_ensured_when_available(self, tmp_path, monkeypatch):
        self._bind(tmp_path, monkeypatch)
        from tycoon.commands.start import _preflight_checks

        targets = ["quack"]
        with patch("tycoon.quack.extension_available", return_value=True):
            _preflight_checks(targets)
        assert "quack" in targets
        assert quack.load_token(tmp_path) is not None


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
