"""Path and configuration resolution.

Reads from tycoon.yml if present, otherwise falls back to v0.1 defaults
for backwards compatibility.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError
from rich.markup import escape
from yaml import YAMLError

from tycoon.core.motherduck import (
    MOTHERDUCK_PREFIX as MOTHERDUCK_PREFIX,
    display_target as display_target,
    is_motherduck as is_motherduck,
    redact_secrets as redact_secrets,
)
from tycoon.project import (
    PROJECT_FILENAME,
    SCHEMA_VERSION,
    TycoonProject,
    load_project,
)
from tycoon.utils.console import error as _error_console, warn as _warn_console

# v0.1 defaults (used when no tycoon.yml exists)
_DEFAULT_RAW_DB = "data/raw.duckdb"
_DEFAULT_LOCAL_DB = "data/warehouse.duckdb"
_DEFAULT_DBT_DIR = "dbt_project"
_DEFAULT_RILL_DIR = "rill"


def containment_boundary(root: Path) -> Path:
    """The directory `resolve_contained_path` enforces containment against.

    `root`'s parent, except for a project sitting in a top-level dir
    (`/app`, `/workspace`), where the parent is the filesystem root itself
    and would contain every path -- falls back to `root` there (PR #153
    review). Exposed so a caller computing a *default* path (not just
    validating one, e.g. the `tycoon init` wizard's clone destination) can
    use the same boundary the check itself will apply, instead of always
    assuming `root`'s parent and having the default rejected by its own
    check on a top-level root (gh-259 review).
    """
    boundary = root.resolve().parent
    if boundary == boundary.parent:
        boundary = root.resolve()
    return boundary


def default_sibling_dest(root: Path, name: str, suffix: str) -> Path | None:
    """Default location for a component cloned beside the project: `<parent>/<name>-<suffix>`.

    `None` for a project at a top-level directory (`/app`, `/workspace`).
    The boundary there is the project itself, so any location beside it
    fails `resolve_contained_path`, and a default inside it would nest the
    clone's own git repo in the tycoon repo. Callers ask for a location
    outright instead. Shared by `tycoon init` and `tycoon register` so the
    two offer the same default.
    """
    boundary = containment_boundary(root)
    if boundary == root.resolve():
        return None
    return boundary / f"{name}-{suffix}"


def resolve_contained_path(value: str, root: Path, field: str) -> Path:
    """Resolve a path field, rejecting escapes from the project area.

    Containment is enforced against `root`'s *parent*, not `root` itself: an
    existing dbt or Rill project can legitimately live beside the tycoon
    project rather than inside it, so a root-scoped check would reject a
    normal "point at my existing sibling project" setup. Parent scoping
    still rejects a malicious tycoon.yml pointing at system locations like
    `/etc/cron.d` or traversing out via `../../..` (#65).

    Used at runtime by `TycoonConfig` (reading an existing tycoon.yml) and
    when a path is entered, by the `tycoon init` wizard and by `tycoon
    register`, so a path outside the boundary is rejected then rather than
    only the first time a command tries to use it.

    The raised message states only the fact (what is outside, and the
    boundary). `field` names the caller's input; it does not say what the
    fix is, and the fix differs by caller: a tycoon.yml can be edited, a
    wizard answer cannot. Callers append their own remediation (see
    `TycoonConfig._resolve_contained_path`, the wizard's
    `_prompt_register_project` and `register._resolve_register_path`).

    The boundary exists so a shared tycoon.yml cannot be used to reach
    unrelated locations on the machine; that rationale lives here, not in
    the message, because the wizard's user typed the path themselves.
    """
    p = Path(value)
    resolved = p.resolve() if p.is_absolute() else (root / p).resolve()
    boundary = containment_boundary(root)
    if not resolved.is_relative_to(boundary):
        # For a top-level root (/app, /workspace) the boundary is the project
        # directory itself, not its parent; naming it "parent" would point the
        # reader at the project they are already in.
        label = "the project directory" if boundary == root.resolve() else "the project's parent directory"
        raise ValueError(f"{field} ({value!r}) resolves to {resolved}, outside {label} {boundary}.")
    return resolved


def _find_project_root() -> Path:
    """Walk up from CWD to find the directory containing tycoon.yml or pyproject.toml."""
    current = Path.cwd()
    for parent in [current, *current.parents]:
        if (parent / PROJECT_FILENAME).exists():
            return parent
        if (parent / "pyproject.toml").exists():
            return parent
    return current


class TycoonConfig:
    """Centralised path / config resolution.

    If tycoon.yml exists, all paths and source definitions come from it.
    Otherwise, falls back to hardcoded v0.1 defaults.
    """

    def __init__(self, project_root: Path | None = None) -> None:
        self.root = project_root or _find_project_root()
        self._load_error: YAMLError | ValidationError | None = None
        self._project: TycoonProject | None = None
        self.reload()

    @property
    def load_error(self) -> YAMLError | ValidationError | None:
        return self._load_error

    def format_load_error(self) -> str:
        """Format the load or validation error for console display."""
        if not self._load_error:
            return ""
        if isinstance(self._load_error, ValidationError):
            lines = []
            for err in self._load_error.errors():
                loc = ".".join(str(p) for p in err.get("loc", []))
                msg = err.get("msg", "")
                if loc:
                    lines.append(f"  {loc}: {msg}")
                else:
                    lines.append(f"  {msg}")
            return "\n".join(lines)
        return str(self._load_error).strip()

    def ensure_valid(self) -> None:
        """If tycoon.yml failed to load or validate, print error and exit 1."""
        if self._load_error is not None:
            _error_console(f"Invalid {PROJECT_FILENAME}:\n{escape(self.format_load_error())}")
            raise SystemExit(1)

    # -- Project access --

    @property
    def project(self) -> TycoonProject | None:
        return self._project

    @property
    def has_project_file(self) -> bool:
        return self._project is not None

    def reload(self) -> None:
        """Re-read tycoon.yml from disk."""
        self._load_error = None
        self._project = None
        try:
            self._project = load_project(self.root)
        except (YAMLError, ValidationError) as exc:
            self._load_error = exc

    # -- Paths --

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def _raw_setting(self) -> str:
        if self._project:
            return self._project.database.raw
        return _DEFAULT_RAW_DB

    @property
    def raw_is_motherduck(self) -> bool:
        return is_motherduck(self._raw_setting)

    @property
    def raw_target(self) -> str:
        """What ``duckdb.connect`` opens for the raw database, resolved like ``warehouse_target``."""
        if self.raw_is_motherduck:
            return self._raw_setting
        return str(self.root / self._raw_setting)

    @property
    def raw_db(self) -> Path:
        """The raw database's local DuckDB file.

        Ingestion and scaffolding only write local files so far, so an ``md:``
        raw database exits with a clear error instead of becoming a local
        file named after the connection string. Check ``raw_is_motherduck``
        first to handle MotherDuck without exiting.
        """
        if self.raw_is_motherduck:
            _error_console(
                f"database.raw is MotherDuck ({display_target(self._raw_setting)}), and this command only "
                "works with a local raw DuckDB file so far. Set database.raw to a local path such as "
                f"{_DEFAULT_RAW_DB} in tycoon.yml."
            )
            raise SystemExit(1)
        return self.root / self._raw_setting

    @property
    def _warehouse_setting(self) -> str:
        if self._project:
            return self._project.database.warehouse
        return _DEFAULT_LOCAL_DB

    @property
    def warehouse_is_motherduck(self) -> bool:
        return is_motherduck(self._warehouse_setting)

    @property
    def warehouse_target(self) -> str:
        """What ``duckdb.connect`` opens for the warehouse.

        A MotherDuck ``md:`` or ``motherduck:`` connection string passes through verbatim; a
        local path resolves under the project root.
        """
        if self.warehouse_is_motherduck:
            return self._warehouse_setting
        return str(self.root / self._warehouse_setting)

    @property
    def local_db(self) -> Path | None:
        """The warehouse's local DuckDB file, or None when it lives in MotherDuck."""
        if self.warehouse_is_motherduck:
            return None
        return self.root / self._warehouse_setting

    @property
    def dbt_project_dir(self) -> Path:
        if self._project:
            return self._resolve_contained_path(self._project.dbt_project_dir, "dbt_project_dir")
        return self.root / _DEFAULT_DBT_DIR

    @property
    def rill_dir(self) -> Path:
        if self._project:
            return self._resolve_contained_path(self._project.rill_dir, "rill_dir")
        return self.root / _DEFAULT_RILL_DIR

    def _resolve_contained_path(self, value: str, field: str) -> Path:
        """Resolve a tycoon.yml path field via `resolve_contained_path`.

        Appends the runtime-specific fix to the shared fact-only message: a
        tycoon.yml already exists here, so pointing it elsewhere is a real
        option, unlike at wizard prompt time before one is written.
        """
        try:
            return resolve_contained_path(value, self.root, f"tycoon.yml {field}")
        except ValueError as exc:
            raise ValueError(
                # "that directory", not "the project or its parent": for a
                # top-level root the boundary is the project itself.
                f"{exc} tycoon keeps these paths inside that directory as a security "
                "boundary, so a shared tycoon.yml can't be used to reach unrelated locations on your machine. "
                "Move the project there, or point tycoon.yml at a path within it."
            ) from exc

    # -- Sources --

    @property
    def sources(self) -> dict:
        if self._project:
            return self._project.sources
        return {}

    def ensure_data_dir(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)


def load_config() -> TycoonConfig:
    """Return a TycoonConfig rooted at the nearest project directory.

    Prefer this over importing _find_project_root across module boundaries.
    Emits a console warning when tycoon.yml is at an older schema version.
    """
    cfg = TycoonConfig(project_root=_find_project_root())
    cfg.ensure_valid()
    if cfg.project is not None:
        sv = cfg.project.schema_version
        if sv is not None and sv > SCHEMA_VERSION:
            _error_console(
                f"tycoon.yml schema_version {sv} is newer than this tycoon supports "
                f"({SCHEMA_VERSION}). Upgrade tycoon-cli to use this project."
            )
            raise SystemExit(1)
        if sv is None or sv < SCHEMA_VERSION:
            current = sv if sv is not None else "none"
            _warn_console(
                f"tycoon.yml is at schema version {current}, current is {SCHEMA_VERSION}. "
                "Run 'tycoon init --upgrade' to migrate."
            )
    return cfg


_ACTIVE: ContextVar[TycoonConfig | None] = ContextVar("tycoon_active_config", default=None)
_fallback: TycoonConfig | None = None


@contextmanager
def activated(cfg: TycoonConfig) -> Iterator[TycoonConfig]:
    """Make cfg the config that modules still reading `config` see for the duration of the block."""
    token = _ACTIVE.set(cfg)
    try:
        yield cfg
    finally:
        _ACTIVE.reset(token)


def current_config() -> TycoonConfig:
    """The activated config, else one built from the working directory on first use and kept."""
    active = _ACTIVE.get()
    if active is not None:
        return active
    global _fallback
    if _fallback is None:
        _fallback = TycoonConfig()
    return _fallback


class _LegacyConfig:
    """Stand-in for the old import-time singleton, resolving every attribute through current_config().

    Inside a CLI invocation that is the TycoonConfig the root callback built, so modules not yet
    passed a config explicitly agree with the ones that are. Removed once no module imports
    `config` (#578).
    """

    def __getattr__(self, name: str) -> Any:
        return getattr(current_config(), name)


config: TycoonConfig = cast(TycoonConfig, _LegacyConfig())
