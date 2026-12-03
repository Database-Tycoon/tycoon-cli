"""The shared error base and the destination/runner import cycle."""

from __future__ import annotations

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
    assert exc.code == "ingestion_failed"
    assert isinstance(exc, errors.TycoonError)
    assert isinstance(exc, RuntimeError)


def test_fix_is_optional():
    assert errors.IngestionError("boom").fix is None
    assert errors.TycoonError("boom").code == "tycoon_error"


def test_destination_imports_without_the_runner():
    probe = "import sys\nimport tycoon.ingestion.destination\nassert 'tycoon.ingestion.runner' not in sys.modules\n"

    result = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True)

    assert result.returncode == 0, result.stderr
