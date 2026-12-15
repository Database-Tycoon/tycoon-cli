"""The shared error base and the destination/runner import cycle."""

from __future__ import annotations

import os
import subprocess
import sys

from tycoon.core import errors
from tycoon.ingestion import runner


def test_runner_exports_the_core_ingestion_error():
    assert runner.IngestionError is errors.IngestionError


def test_ingestion_error_keeps_its_message_and_exception_types():
    exc = errors.IngestionError("boom", fix="export the token")

    assert str(exc) == "boom"
    assert exc.message == "boom"
    assert exc.fix == "export the token"
    assert exc.code == "ingestion.failed"
    assert isinstance(exc, errors.TycoonError)
    assert isinstance(exc, RuntimeError)


def test_fix_is_optional():
    assert errors.IngestionError("boom").fix is None
    assert errors.TycoonError("boom").code == "tycoon.error"


def test_constructor_accepts_whatever_runtime_error_accepted():
    assert str(errors.IngestionError()) == ""
    two = errors.IngestionError("a", "b")
    assert two.args == ("a", "b")
    assert str(two) == str(RuntimeError("a", "b"))
    assert two.fix is None


def test_raising_a_destination_error_does_not_import_the_runner():
    probe = (
        "import sys\n"
        "from tycoon.core.errors import IngestionError\n"
        "from tycoon.ingestion.destination import raw_destination\n"
        "try:\n"
        "    raw_destination('md:x')\n"
        "except RuntimeError as exc:\n"
        "    assert isinstance(exc, IngestionError), type(exc)\n"
        "else:\n"
        "    raise SystemExit('expected IngestionError')\n"
        "assert 'tycoon.ingestion.runner' not in sys.modules\n"
    )
    env = {k: v for k, v in os.environ.items() if k.lower() != "motherduck_token"}

    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, env=env)

    assert result.returncode == 0, result.stderr
