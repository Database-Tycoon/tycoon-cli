"""The shared error base and the destination/runner import cycle."""

from __future__ import annotations

import os
import subprocess
import sys

import duckdb
import pytest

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


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("MetadataError", "metadata.error"),
        ("MetadataStoreMissing", "metadata.missing"),
        ("MetadataUnavailable", "metadata.unavailable"),
    ],
)
def test_metadata_errors_are_tycoon_errors(name, code):
    cls = getattr(errors, name)
    exc = cls("boom", fix="do this")

    assert cls.code == code
    assert isinstance(exc, errors.MetadataError)
    assert isinstance(exc, errors.TycoonError)
    assert isinstance(exc, RuntimeError)
    assert (str(exc), exc.fix) == ("boom", "do this")


def test_failure_summary_names_the_duckdb_error_a_metadata_error_wraps(tmp_path):
    not_duckdb = tmp_path / "metadata.duckdb"
    not_duckdb.write_bytes(b"not a duckdb file")
    with pytest.raises(errors.MetadataUnavailable) as raised:
        try:
            duckdb.connect(str(not_duckdb))
        except duckdb.Error as cause:
            raise errors.MetadataUnavailable(str(cause)) from cause

    assert errors.failure_summary(raised.value) == f"IOException: {raised.value}"


def test_failure_summary_names_any_other_error_itself():
    assert errors.failure_summary(OSError("disk full")) == "OSError: disk full"
    assert errors.failure_summary(errors.MetadataStoreMissing("no store")) == "MetadataStoreMissing: no store"
