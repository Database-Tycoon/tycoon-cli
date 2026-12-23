"""Tests for webhook notifications (#46) — transport, command, run-all wiring."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import MagicMock, patch

import pytest

from tycoon import notify
from tycoon.cli import app

# ---------------------------------------------------------------------------
# Payload + URL helpers
# ---------------------------------------------------------------------------


class TestPayload:
    def test_slack_shape_has_coloured_attachment(self):
        p = notify.build_payload("error", "boom", {"rows": "5"}, label="proj", slack=True)
        att = p["attachments"][0]
        assert att["color"] == "#d00000"
        assert att["text"] == "boom"
        assert att["fields"] == [{"title": "rows", "value": "5", "short": True}]
        assert att["footer"] == "proj"

    def test_generic_shape_is_flat_envelope(self):
        p = notify.build_payload("success", "ok", {"n": "1"}, label="proj")
        assert p["source"] == "tycoon"
        assert p["severity"] == "success"
        assert p["color"] == "#36a64f"
        assert p["fields"] == {"n": "1"}
        assert p["label"] == "proj"
        assert "attachments" not in p

    def test_is_slack_url(self):
        assert notify.is_slack_url("https://hooks.slack.com/services/T/B/x")
        assert not notify.is_slack_url("https://example.com/webhook")


class TestWebhookUrl:
    def test_explicit_arg_wins(self, monkeypatch):
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, "https://env.example/h")
        assert notify.webhook_url("https://arg.example/h") == "https://arg.example/h"

    def test_falls_back_to_env(self, monkeypatch):
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, "https://env.example/h")
        assert notify.webhook_url() == "https://env.example/h"

    def test_none_when_unset(self, monkeypatch):
        monkeypatch.delenv(notify.WEBHOOK_ENV_VAR, raising=False)
        assert notify.webhook_url() is None


class TestSend:
    def test_returns_false_when_not_configured(self, monkeypatch):
        monkeypatch.delenv(notify.WEBHOOK_ENV_VAR, raising=False)
        assert notify.send("info", "hi") is False

    def test_posts_and_returns_true_on_2xx(self):
        resp = MagicMock(is_success=True)
        with patch("tycoon.notify.httpx.post", return_value=resp) as post:
            ok = notify.send("success", "done", {"rows": "9"}, url="https://example.com/h")
        assert ok is True
        # Generic payload posted as JSON to the given URL.
        _, kwargs = post.call_args
        assert kwargs["json"]["severity"] == "success"

    def test_slack_url_gets_attachment_payload(self):
        resp = MagicMock(is_success=True)
        url = "https://hooks.slack.com/services/T/B/x"
        with patch("tycoon.notify.httpx.post", return_value=resp) as post:
            notify.send("error", "boom", url=url)
        assert "attachments" in post.call_args.kwargs["json"]

    def test_returns_false_on_http_error(self):
        import httpx

        with patch("tycoon.notify.httpx.post", side_effect=httpx.ConnectError("nope")):
            assert notify.send("info", "x", url="https://example.com/h") is False

    def test_returns_false_on_non_2xx(self):
        resp = MagicMock(is_success=False)
        with patch("tycoon.notify.httpx.post", return_value=resp):
            assert notify.send("info", "x", url="https://example.com/h") is False

    def test_returns_false_on_invalid_url(self):
        # A malformed webhook makes httpx raise InvalidURL, which is NOT an
        # HTTPError subclass — send() must still swallow it (never raises by
        # contract) without resorting to a blanket `except Exception`.
        import httpx

        with patch("tycoon.notify.httpx.post", side_effect=httpx.InvalidURL("bad")):
            assert notify.send("info", "x", url="https://example.com/h") is False


# ---------------------------------------------------------------------------
# `tycoon notify` command
# ---------------------------------------------------------------------------


class TestNotifyCommand:
    def test_bad_severity_exits_2(self, cli_runner, monkeypatch):
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, "https://example.com/h")
        result = cli_runner.invoke(app, ["notify", "bogus", "msg"])
        assert result.exit_code == 2
        assert "Unknown severity" in (result.stderr or result.output)

    def test_missing_webhook_exits_1(self, cli_runner, monkeypatch):
        monkeypatch.delenv(notify.WEBHOOK_ENV_VAR, raising=False)
        result = cli_runner.invoke(app, ["notify", "info", "hello"])
        assert result.exit_code == 1
        assert notify.WEBHOOK_ENV_VAR in (result.stderr or result.output)

    def test_invalid_field_exits_2(self, cli_runner, monkeypatch):
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, "https://example.com/h")
        result = cli_runner.invoke(app, ["notify", "info", "hello", "--field", "noequals"])
        assert result.exit_code == 2
        assert "Invalid --field" in (result.stderr or result.output)

    def test_empty_field_key_exits_2(self, cli_runner, monkeypatch):
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, "https://example.com/h")
        result = cli_runner.invoke(app, ["notify", "info", "hello", "--field", "=value"])
        assert result.exit_code == 2
        assert "key cannot be empty" in (result.stderr or result.output)

    def test_success_path_sends(self, cli_runner, monkeypatch):
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, "https://example.com/h")
        with patch("tycoon.notify.send", return_value=True) as send:
            result = cli_runner.invoke(app, ["notify", "success", "done", "-f", "rows=10"])
        assert result.exit_code == 0, result.output
        send.assert_called_once()
        # Fields parsed into a dict.
        assert send.call_args.args[2] == {"rows": "10"}

    def test_send_failure_exits_1(self, cli_runner, monkeypatch):
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, "https://example.com/h")
        with patch("tycoon.notify.send", return_value=False):
            result = cli_runner.invoke(app, ["notify", "error", "broke"])
        assert result.exit_code == 1


@pytest.fixture
def webhook_server():
    """A real localhost HTTP server that records the JSON bodies POSTed to it."""
    received: list[dict] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            received.append(json.loads(self.rfile.read(length)))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/hook", received
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class TestNotifyLabelFromProject:
    def _project(self, tmp_path, monkeypatch, yml: str):
        (tmp_path / "tycoon.yml").write_text(yml)
        monkeypatch.chdir(tmp_path)

    def test_label_falls_back_to_notify_label(self, cli_runner, tmp_path, monkeypatch, webhook_server):
        url, received = webhook_server
        self._project(
            tmp_path, monkeypatch, "name: t\nversion: 0.1.0\nschema_version: 2\nnotify:\n  label: acme-prod\n"
        )
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, url)
        result = cli_runner.invoke(app, ["notify", "info", "hello"])
        assert result.exit_code == 0, result.output
        assert received[0]["label"] == "acme-prod"

    def test_label_flag_wins_over_project(self, cli_runner, tmp_path, monkeypatch, webhook_server):
        url, received = webhook_server
        self._project(tmp_path, monkeypatch, "name: t\nversion: 0.1.0\nnotify:\n  label: acme-prod\n")
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, url)
        result = cli_runner.invoke(app, ["notify", "info", "hello", "--label", "override"])
        assert result.exit_code == 0, result.output
        assert received[0]["label"] == "override"

    def test_older_project_without_schema_version_still_labels(self, cli_runner, tmp_path, monkeypatch, webhook_server):
        """A tycoon.yml written before schema_version existed keeps working."""
        url, received = webhook_server
        self._project(
            tmp_path,
            monkeypatch,
            "name: t\nversion: 0.1.0\ndatabase:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\n"
            "sources: {}\nnotify:\n  label: legacy\n",
        )
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, url)
        result = cli_runner.invoke(app, ["notify", "info", "hello"])
        assert result.exit_code == 0, result.output
        assert received[0]["label"] == "legacy"

    def test_no_project_sends_without_label(self, cli_runner, tmp_path, monkeypatch, webhook_server):
        url, received = webhook_server
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, url)
        result = cli_runner.invoke(app, ["notify", "info", "hello"])
        assert result.exit_code == 0, result.output
        assert "label" not in received[0]


# ---------------------------------------------------------------------------
# `tycoon data run-all --notify`
# ---------------------------------------------------------------------------


class TestRunAllNotify:
    def _bind(self, tmp_path, monkeypatch):
        (tmp_path / "tycoon.yml").write_text(
            "name: t\nversion: 0.1.0\n"
            "database:\n  raw: data/raw.duckdb\n  warehouse: data/warehouse.duckdb\n"
            "sources: {}\n"
        )
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "t"\n')
        monkeypatch.chdir(tmp_path)

    def test_success_emits_notification(self, cli_runner, tmp_path, monkeypatch):
        self._bind(tmp_path, monkeypatch)
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, "https://example.com/h")
        with patch("tycoon.notify.send", return_value=True) as send:
            result = cli_runner.invoke(
                app,
                ["data", "run-all", "--skip-ingest", "--skip-transform", "--notify"],
            )
        assert result.exit_code == 0, result.output
        send.assert_called_once()
        assert send.call_args.args[0] == "success"

    def test_no_notify_flag_sends_nothing(self, cli_runner, tmp_path, monkeypatch):
        self._bind(tmp_path, monkeypatch)
        monkeypatch.setenv(notify.WEBHOOK_ENV_VAR, "https://example.com/h")
        with patch("tycoon.notify.send", return_value=True) as send:
            cli_runner.invoke(app, ["data", "run-all", "--skip-ingest", "--skip-transform"])
        send.assert_not_called()

    def test_notify_without_webhook_warns_not_crashes(self, cli_runner, tmp_path, monkeypatch):
        self._bind(tmp_path, monkeypatch)
        monkeypatch.delenv(notify.WEBHOOK_ENV_VAR, raising=False)
        result = cli_runner.invoke(app, ["data", "run-all", "--skip-ingest", "--skip-transform", "--notify"])
        # Pipeline still succeeds; just warns about the missing webhook.
        assert result.exit_code == 0, result.output
        assert notify.WEBHOOK_ENV_VAR in result.output
