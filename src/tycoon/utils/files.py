"""File writes that never leave a partly written file in place of a good one."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path


def replace_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` so that a failure leaves an existing file whole.

    The text goes to a temporary file in the same directory, which replaces
    ``path`` only once it is fully written and keeps ``path``'s permissions.
    A ``path`` that does not exist yet is written directly.
    """
    if not path.exists():
        path.write_text(text, encoding="utf-8")
        return
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
