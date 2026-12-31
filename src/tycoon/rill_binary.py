"""Find the Rill binary that ``tycoon start`` runs and ``tycoon doctor`` reports on."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

RILL_INSTALL_HINT = "curl https://rill.sh | sh"


def rill_install_path() -> Path:
    """Where Rill's install script puts the binary when it can't, or isn't asked to, add it to ``PATH``."""
    return Path.home() / ".rill" / "rill"


def find_rill() -> str | None:
    """Return the Rill binary to run: the one on ``PATH``, else ``~/.rill/rill``, else ``None``."""
    on_path = shutil.which("rill")
    if on_path:
        return on_path
    installed = rill_install_path()
    if installed.is_file() and os.access(installed, os.X_OK):
        return str(installed)
    return None


def rill_missing_message() -> str:
    return f"Rill isn't on PATH or at {rill_install_path()}. Install it with: {RILL_INSTALL_HINT}"
