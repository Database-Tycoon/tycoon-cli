"""Template discovery and project scaffolding.

Discovers bundled templates from the ``src/tycoon/templates/`` directory and
provides helpers to scaffold new tycoon projects -- either blank or from a
named template.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
from pathlib import Path

import typer
import yaml
from rich.markup import escape

from tycoon.project import (
    SCHEMA_VERSION,
    StackConfig,
    WarehouseType,
    load_project,
    migrate_project,
    set_project_name,
)
from tycoon.utils.console import info, success, warn


def _project_relative(tycoon_root: Path, path: Path) -> str:
    """Return a path relative to tycoon_root if possible, else absolute string."""
    try:
        return os.path.relpath(path, start=tycoon_root)
    except ValueError:
        # Different drives on Windows
        return str(path)


# ---------------------------------------------------------------------------
# Template directory resolution
# ---------------------------------------------------------------------------

_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

# Templates kept on disk (so `--template <name>` still works for anyone who
# depends on them) but hidden from `--list-templates` and the docs landing
# pages. Demoted in v0.1.5 to focus the demo surface on csv-import +
# nyc-transit.
_DEMOTED_TEMPLATES: frozenset[str] = frozenset({"github-analytics", "weather-station"})


def list_templates(*, include_demoted: bool = False) -> list[str]:
    """Return names of available templates.

    Each subdirectory under ``src/tycoon/templates/`` that contains a
    ``tycoon.yml`` file is considered a template. Demoted templates are
    excluded by default; pass ``include_demoted=True`` to surface them
    (used by tests that exercise template-loading machinery).
    """
    if not _TEMPLATES_DIR.is_dir():
        return []
    names = (d.name for d in _TEMPLATES_DIR.iterdir() if d.is_dir() and (d / "tycoon.yml").exists())
    if not include_demoted:
        names = (n for n in names if n not in _DEMOTED_TEMPLATES)
    return sorted(names)


def get_template_path(name: str) -> Path:
    """Return the path to a template directory.

    Raises ``FileNotFoundError`` if the template does not exist or has no
    ``tycoon.yml``.
    """
    path = _TEMPLATES_DIR / name
    if not path.is_dir() or not (path / "tycoon.yml").exists():
        available = list_templates()
        raise FileNotFoundError(f"Template '{name}' not found. Available templates: {', '.join(available) or '(none)'}")
    return path


def template_project_name(name: str) -> str:
    """Return the project name a template's ``tycoon.yml`` declares.

    This is the name ``tycoon init -t <name>`` writes when ``--name`` is
    not passed. Falls back to the template name if the file has none.
    Reads the name before parameter substitution; bundled templates do
    not currently use parameter placeholders in their project names.
    Raises ``FileNotFoundError`` like :func:`get_template_path`.
    """
    data = yaml.safe_load((get_template_path(name) / "tycoon.yml").read_text()) or {}
    declared = data.get("name") if isinstance(data, dict) else None
    return str(declared) if declared else name


# ---------------------------------------------------------------------------
# Blank project scaffolding
# ---------------------------------------------------------------------------

_RILL_YAML_CONTENT = """\
compiler: rillv1
olap_connector: duckdb
"""

_GITIGNORE_CONTENT = """\
# Secrets — never commit these. tycoon.yml itself is a committable,
# shareable template; keep credentials OUT of it via ${ENV} refs and in
# these files instead.
.env
.dlt/secrets.toml
**/profiles.yml
_DBT_PROFILE_EXCEPTION_SLOT

# Tycoon
data/*.duckdb
data/*.duckdb.wal
*.duckdb.wal

# Your source files. Delete these two lines to commit them.
data/input/*
!data/input/widgets.csv

# Copies of your data: Parquet exports and Rill's cache
data/parquet/
rill/tmp/

# Python
__pycache__/
*.pyc
.venv/

# dbt
dbt_project/target/
dbt_project/dbt_packages/
dbt_project/logs/

# Tycoon AI memory logs
.tycoon/*.log

# Tycoon observability — dlt + dbt run-history metadata DB (disposable)
.tycoon/metadata.duckdb*

# Tycoon per-project dlt state: incremental cursors and load packages
.tycoon/dlt/

# OS
.DS_Store
"""

# Written into .gitignore only when tycoon itself scaffolded the inline
# dbt project: its profiles.yml holds relative DuckDB paths and no secrets,
# and a fresh clone needs it to run `tycoon data transform` at all. A dbt
# project tycoon did not create (detected or registered) may hold real
# credentials in its profiles.yml, so that file stays ignored (gh-259).
_GITIGNORE_DBT_PROFILE_EXCEPTION = """\
# ...except the profiles.yml tycoon wrote for the dbt project it scaffolded
# here: relative DuckDB paths only, no secrets, and a fresh clone needs it.
!dbt_project/profiles.yml
"""

# The secret rules from _GITIGNORE_CONTENT, appended to a user's existing
# .gitignore when any are missing (gh-494). Keep in sync with the block above.
_GITIGNORE_SECRET_RULES = (".env", ".dlt/secrets.toml", "**/profiles.yml")
_GITIGNORE_DBT_PROFILE_RULE = "!dbt_project/profiles.yml"
_GITIGNORE_SECRET_MARKER = "# Added by tycoon: keep secrets out of commits"

# The generated-data rules from _GITIGNORE_CONTENT, appended the same way.
# data/input/ is left out: files there are the user's own, and an existing
# project may be committing them on purpose.
_GITIGNORE_DATA_RULES = ("data/parquet/", "rill/tmp/")
_GITIGNORE_DATA_MARKER = "# Added by tycoon: keep generated copies of your data out of commits"


def scaffold_blank_project(
    target: Path,
    name: str,
    stack: StackConfig | None = None,
    existing_dbt_path: str | None = None,
    existing_warehouse_path: str | None = None,
    existing_rill_path: str | None = None,
) -> None:
    """Create a minimal tycoon project with a ``tycoon.yml`` and supporting dirs.

    Behavior flexes by ``stack`` settings:
    - ``stack.transformation == none`` → don't scaffold or record dbt at all.
    - ``stack.transformation == dbt`` + ``transformation_managed`` → scaffold
      dbt project at ``existing_dbt_path`` (or target/dbt_project).
    - ``stack.transformation == dbt`` + not managed → just record the path.
    - ``stack.bi == rill`` + ``bi_managed`` → scaffold Rill dir.
    - ``stack.bi == rill`` + not managed → record the path only.
    - ``stack.bi == none`` → don't scaffold or record Rill.
    """
    from tycoon.project import BITool, TransformationTool, WarehouseType

    transformation = stack.transformation if stack else TransformationTool.dbt
    bi = stack.bi if stack else BITool.rill

    # ---- Warehouse resolution ----
    if stack and stack.warehouse == WarehouseType.motherduck:
        safe_name = name.replace("-", "_")
        raw_db_path = f"md:{safe_name}_raw"
        warehouse_db_path = f"md:{safe_name}"
    elif existing_warehouse_path:
        warehouse_db_path = existing_warehouse_path
        # Keep raw distinct from warehouse: dbt-duckdb's profile attaches the
        # raw DB read-only alongside the warehouse, and duckdb rejects a
        # same-file double-attach with a "Unique file handle conflict" error.
        warehouse_path_obj = Path(warehouse_db_path)
        if warehouse_path_obj.name == "raw.duckdb":
            raw_db_path = str(warehouse_path_obj.with_name("raw_source.duckdb"))
        else:
            raw_db_path = str(warehouse_path_obj.with_name("raw.duckdb"))
    else:
        raw_db_path = "data/raw.duckdb"
        warehouse_db_path = "data/warehouse.duckdb"

    # ---- tycoon.yml data ----
    project_data: dict = {
        "name": name,
        "version": "0.1.0",
        "schema_version": SCHEMA_VERSION,
        "database": {
            "raw": raw_db_path,
            "warehouse": warehouse_db_path,
        },
        "sources": {},
    }

    # dbt path — only record if dbt is active
    if transformation == TransformationTool.dbt and existing_dbt_path:
        dbt_abs = Path(existing_dbt_path).resolve()
        project_data["dbt_project_dir"] = _project_relative(target, dbt_abs)
    elif transformation == TransformationTool.dbt:
        project_data["dbt_project_dir"] = "dbt_project"

    # rill path — only record if Rill is active
    if bi == BITool.rill and existing_rill_path:
        rill_abs = Path(existing_rill_path).resolve()
        project_data["rill_dir"] = _project_relative(target, rill_abs)
    elif bi == BITool.rill:
        project_data["rill_dir"] = "rill"

    if stack:
        project_data["stack"] = {
            "ingestion": stack.ingestion.value,
            "ingestion_managed": stack.ingestion_managed,
            "warehouse": stack.warehouse.value,
            "transformation": stack.transformation.value,
            "transformation_managed": stack.transformation_managed,
            "bi": stack.bi.value,
            "bi_managed": stack.bi_managed,
        }

    yml_path = target / "tycoon.yml"
    yml_path.write_text(yaml.dump(project_data, default_flow_style=False, sort_keys=False))
    success(f"Created {yml_path.relative_to(target)}")

    # ---- data/ ----
    (target / "data").mkdir(parents=True, exist_ok=True)
    info("Created data/")

    # ---- dbt scaffold (if active, managed, and project doesn't already exist) ----
    # Only a profiles.yml tycoon wrote itself, at the default inline location,
    # is safe to leave trackable; see _write_gitignore.
    scaffolded_inline_dbt = False
    if transformation == TransformationTool.dbt:
        dbt_abs = Path(existing_dbt_path).resolve() if existing_dbt_path else (target / "dbt_project")
        dbt_already_exists = dbt_abs.exists() and (dbt_abs / "dbt_project.yml").exists()

        if dbt_already_exists:
            info(f"Using existing dbt project at {dbt_abs}")
        elif stack is None or stack.transformation_managed:
            _scaffold_dbt_project(
                dbt_dir=dbt_abs,
                name=name,
                warehouse=stack.warehouse if stack else WarehouseType.duckdb,
                warehouse_db_path=warehouse_db_path,
                raw_db_path=raw_db_path,
                target=target,
            )
            # Resolve both sides: with no existing_dbt_path, dbt_abs is built
            # from `target` as given, which may be relative or a symlink.
            scaffolded_inline_dbt = dbt_abs.resolve() == (target / "dbt_project").resolve()

    # ---- Rill scaffold (if active and managed) ----
    if bi == BITool.rill:
        rill_abs = Path(existing_rill_path).resolve() if existing_rill_path else (target / "rill")
        rill_already_exists = rill_abs.exists() and (rill_abs / "rill.yaml").exists()
        if rill_already_exists:
            info(f"Using existing Rill project at {rill_abs}")
        elif stack is None or stack.bi_managed:
            scaffold_rill_dir(rill_abs)

    # ---- .gitignore ----
    _write_gitignore(target, track_dbt_profile=scaffolded_inline_dbt)


def _sanitize_dbt_name(name: str) -> str:
    """Return a dbt identifier that avoids reserved and bundled package names."""
    # dbt internal API: tests import this constant too, so a dbt upgrade
    # that moves it fails test collection instead of silently skipping scaffolding.
    from dbt.contracts.project import BANNED_PROJECT_NAMES

    # dbt identifiers allow word characters, cannot start with a digit,
    # and must not shadow dbt's reserved context names.
    # Keep the original project name in tycoon.yml; normalize only for dbt.
    profile_name = re.sub(r"\W", "_", name) or "_"
    if re.match(r"\d", profile_name):
        profile_name = f"_{profile_name}"
    # The generated profiles use DuckDB (also for MotherDuck), whose bundled
    # packages must have distinct names from the user's project.
    if profile_name in BANNED_PROJECT_NAMES or profile_name in {"dbt", "dbt_duckdb"}:
        profile_name = f"_{profile_name}"
    return profile_name


def _scaffold_dbt_project(
    dbt_dir: Path,
    name: str,
    warehouse,
    warehouse_db_path: str,
    raw_db_path: str,
    target: Path,
    ensure_metadata: bool = True,
) -> None:
    """Write dbt_project.yml + profiles.yml into ``dbt_dir``.

    ``ensure_metadata=False`` skips creating the metadata DB, for a caller
    that has already done it and would otherwise repeat its warning.
    """
    dbt_dir.mkdir(parents=True, exist_ok=True)
    profile_name = _sanitize_dbt_name(name)
    if profile_name != name:
        # dbt rejects the Tycoon name as written; say so instead of
        # letting tycoon.yml and dbt_project.yml disagree silently (#676).
        info(
            f"Using '{escape(profile_name)}' as the dbt project name "
            "(dbt allows only letters, digits and underscores, with no leading digit "
            f"or reserved name). Your Tycoon project name stays '{escape(name)}'."
        )

    (dbt_dir / "dbt_project.yml").write_text(
        yaml.dump(
            {
                "name": profile_name,
                "version": "1.0.0",
                "config-version": 2,
                "profile": profile_name,
            },
            default_flow_style=False,
            sort_keys=False,
        )
    )

    # Compute the metadata DB path relative to the dbt project — same shape
    # as the raw / warehouse paths. Pre-create the metadata DB with the
    # empty observability schema so the first `dbt run` doesn't fail on
    # ATTACH.
    metadata_abs = (target / ".tycoon" / "metadata.duckdb").resolve()
    metadata_rel_for_dbt = _project_relative(dbt_dir, metadata_abs)
    if ensure_metadata:
        _ensure_metadata_db(metadata_abs)

    metadata_attach = {
        "path": metadata_rel_for_dbt,
        "alias": "tycoon_meta",
        "read_only": True,
    }

    if warehouse == WarehouseType.motherduck:
        profiles_data = {
            profile_name: {
                "target": "dev",
                "outputs": {
                    "dev": {
                        "type": "duckdb",
                        "path": warehouse_db_path,
                        "attach": [
                            {"path": raw_db_path, "alias": "raw", "read_only": True},
                            metadata_attach,
                        ],
                    }
                },
            }
        }
    else:
        warehouse_abs = (target / warehouse_db_path).resolve()
        raw_abs = (target / raw_db_path).resolve()
        warehouse_rel = _project_relative(dbt_dir, warehouse_abs)
        raw_rel = _project_relative(dbt_dir, raw_abs)

        # The profile ATTACHes raw_abs read-only, which fails if the
        # file doesn't exist yet (i.e. user ran `register dbt --create`
        # before any `data sources run`). Pre-create an empty DuckDB
        # file so the first `tycoon data transform run` succeeds even
        # without ingestion. Same pattern as the metadata DB above.
        if not raw_abs.exists():
            import duckdb

            try:
                raw_abs.parent.mkdir(parents=True, exist_ok=True)
                duckdb.connect(str(raw_abs)).close()
            except (OSError, duckdb.Error) as exc:
                warn(
                    f"Could not create the raw database at {escape(str(raw_abs))} ({escape(str(exc))}). "
                    "The dbt profile attaches it read-only, so `tycoon data transform run` "
                    "fails until a source run creates it."
                )
        profiles_data = {
            profile_name: {
                "target": "dev",
                "outputs": {
                    "dev": {
                        "type": "duckdb",
                        "path": warehouse_rel,
                        "attach": [
                            {"path": raw_rel, "alias": "raw", "read_only": True},
                            metadata_attach,
                        ],
                    }
                },
            }
        }

    (dbt_dir / "profiles.yml").write_text(yaml.dump(profiles_data, default_flow_style=False, sort_keys=False))
    info(f"Created dbt project at {dbt_dir} with dbt_project.yml and profiles.yml")

    # Generate the _tycoon staging models so users have a working dbt
    # surface over the metadata from the very first run.
    _scaffold_tycoon_models(dbt_dir)


def _ensure_metadata_db(metadata_db: Path) -> None:
    """Create the metadata DB with its empty schema, warning instead of failing.

    Scaffolding still succeeds without it; the cost is that a dbt profile
    which ATTACHes the file fails until something creates it.
    """
    import duckdb

    from tycoon.observability import ensure_schema

    try:
        ensure_schema(metadata_db)
    except (OSError, duckdb.Error) as exc:
        warn(
            f"Could not create or open the metadata database at {escape(str(metadata_db))} "
            f"({escape(str(exc))}). dbt cannot attach it until that is fixed; then run "
            "`tycoon data observability scaffold` to create it."
        )


def _scaffold_tycoon_models(dbt_dir: Path) -> None:
    """Write the _tycoon staging models, warning instead of failing."""
    from tycoon.scaffolding.observability_dbt import scaffold_observability_models

    try:
        scaffold_observability_models(dbt_dir)
    except OSError as exc:
        warn(
            f"Could not write the _tycoon staging models under {escape(str(dbt_dir / 'models' / '_tycoon'))} "
            f"({escape(str(exc))}). "
            "Run `tycoon data observability scaffold` once the cause is fixed."
        )


# ---------------------------------------------------------------------------
# Template parameterization
# ---------------------------------------------------------------------------

# Metadata file sibling to tycoon.yml inside each template directory.
# Declares parameters the template exposes for scaffold-time substitution.
# Format:
#
#   parameters:
#     - name: owner
#       description: GitHub username or organization
#       example: octocat
#       required: true
#     - name: repo
#       description: Repository name
#       example: hello-world
#       required: true
#
# Placeholders in any template file are written as ``{{ name }}`` (with
# optional whitespace). Substitution happens at scaffold time — once the
# project is written, the values are fixed and the declaration is gone.
_TEMPLATE_METADATA_FILENAME = "template.yml"

# Files (relative to the template root) whose contents get parameter
# substitution applied. Kept small and explicit rather than "everything"
# so scaffolding can't accidentally mangle binary or unrelated files.
_SUBSTITUTABLE_SUFFIXES = {".yml", ".yaml", ".sql", ".md", ".txt"}


def load_template_parameters(template_name: str) -> list[dict]:
    """Return the parameter declarations for a template, or [] if none.

    Parameters are declared in the template's ``template.yml`` metadata
    file. Each entry is a dict with keys: ``name``, ``description``,
    ``example`` (optional), ``required`` (optional, default True).
    """
    template_path = get_template_path(template_name)
    meta_path = template_path / _TEMPLATE_METADATA_FILENAME
    if not meta_path.exists():
        return []

    try:
        data = yaml.safe_load(meta_path.read_text()) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in {meta_path}: {exc}") from exc

    params = data.get("parameters", []) or []
    if not isinstance(params, list):
        raise ValueError(f"{meta_path}: 'parameters' must be a list, got {type(params).__name__}")

    normalized: list[dict] = []
    for i, entry in enumerate(params):
        if not isinstance(entry, dict) or "name" not in entry:
            raise ValueError(f"{meta_path}: parameters[{i}] must be a dict with a 'name' key")
        normalized.append(
            {
                "name": entry["name"],
                "description": entry.get("description", ""),
                "example": entry.get("example", ""),
                "required": entry.get("required", True),
            }
        )
    return normalized


def _substitute_params(text: str, params: dict[str, str]) -> str:
    """Replace every ``{{ name }}`` occurrence (with optional whitespace)
    with the corresponding value from ``params``.

    Unknown placeholders are left untouched — templates may intentionally
    contain literal ``{{ ... }}`` (e.g. dbt Jinja references inside SQL).
    Callers should validate that all declared parameters were supplied
    before invoking this function.
    """
    import re

    def replace(match: re.Match) -> str:
        key = match.group(1).strip()
        return params.get(key, match.group(0))

    return re.sub(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", replace, text)


def _substitute_tree(target: Path, params: dict[str, str]) -> None:
    """Walk ``target`` and substitute ``{{ name }}`` placeholders in every
    text file with an allowlisted suffix. Files without those suffixes
    (binary images, data blobs, etc.) are skipped."""
    if not params:
        return
    for path in target.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in _SUBSTITUTABLE_SUFFIXES:
            continue
        try:
            original = path.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        rewritten = _substitute_params(original, params)
        if rewritten != original:
            path.write_text(rewritten)


def _resolve_template_parameters(
    template_name: str,
    supplied: dict[str, str] | None,
) -> dict[str, str]:
    """Return the concrete parameter values for a template.

    For each declared parameter:
    * If the name appears in ``supplied`` — use it verbatim.
    * Otherwise — prompt the user interactively with the example as
      the default hint (typer.prompt). Required params block; optional
      params allow an empty answer that's skipped in substitution.

    Extra keys in ``supplied`` that don't match any declared parameter
    are ignored (with a warning) — users typo things.
    """
    declared = load_template_parameters(template_name)
    if not declared:
        if supplied:
            warn(f"Template '{template_name}' does not declare any parameters; ignoring --param: {', '.join(supplied)}")
        return {}

    supplied = dict(supplied or {})
    resolved: dict[str, str] = {}

    declared_names = {d["name"] for d in declared}
    for key in list(supplied):
        if key not in declared_names:
            warn(f"Ignoring unknown parameter '{key}' (not declared by template)")
            supplied.pop(key)

    for spec in declared:
        name = spec["name"]
        if name in supplied:
            resolved[name] = supplied[name]
            continue

        prompt_label = spec["name"]
        if spec["description"]:
            prompt_label = f"{spec['description']} ({name})"
        default = spec["example"] if not spec["required"] else None

        if default is None:
            value = typer.prompt(prompt_label)
        else:
            value = typer.prompt(prompt_label, default=default, show_default=True)

        if spec["required"] and not value:
            raise ValueError(f"Required parameter '{name}' was not supplied")

        resolved[name] = str(value)

    return resolved


# ---------------------------------------------------------------------------
# Template-based scaffolding
# ---------------------------------------------------------------------------


def scaffold_from_template(
    target: Path,
    template_name: str,
    parameters: dict[str, str] | None = None,
    project_name: str | None = None,
) -> None:
    """Copy a template into the target directory.

    Copies ``tycoon.yml`` from the template. For directories like
    ``dbt_project/`` and ``rill/``, checks whether they already exist in the
    target (e.g. when running inside the localhost-stack repo) and skips if so.

    Also creates ``data/`` and ``.gitignore`` if not present.

    If the template declares parameters in ``template.yml`` (see
    :func:`load_template_parameters`), missing values are prompted for
    interactively. ``{{ name }}`` placeholders in text files with
    allowlisted suffixes (``.yml/.yaml/.sql/.md/.txt``) are then replaced
    with the resolved values.

    ``project_name``, when given, replaces the template's ``name:`` in the
    copied ``tycoon.yml``. When omitted, the template's own name is kept.
    """
    template_path = get_template_path(template_name)

    # Resolve parameter values before copying anything so a prompt
    # failure doesn't leave a half-scaffolded project behind.
    resolved_params = _resolve_template_parameters(template_name, parameters)

    # Copy tycoon.yml
    src_yml = template_path / "tycoon.yml"
    dst_yml = target / "tycoon.yml"
    created_yml = False
    if dst_yml.exists():
        warn("tycoon.yml already exists, skipping")
    else:
        shutil.copy2(src_yml, dst_yml)
        created_yml = True
        # Stamp schema_version (and metadata: defaults) via migrate_project,
        # which round-trips through ruamel.yaml — the template's comments and
        # blank-line separators survive, unlike a yaml.safe_load/dump pass.
        migrate_project(target)
        success(f"Created tycoon.yml from template '{template_name}'")

    # Copy any subdirectories from the template (e.g. dbt_project/, rill/)
    # The template.yml metadata file itself is not copied into the target —
    # it's build-time metadata, not runtime config.
    for item in template_path.iterdir():
        if item.name in ("tycoon.yml", "README", _TEMPLATE_METADATA_FILENAME):
            continue
        dst = target / item.name
        if item.is_dir():
            if dst.exists():
                warn(f"{item.name}/ already exists, skipping")
            else:
                shutil.copytree(item, dst)
                success(f"Created {item.name}/ from template")
        elif item.is_file():
            if dst.exists():
                warn(f"{item.name} already exists, skipping")
            else:
                shutil.copy2(item, dst)
                success(f"Created {item.name} from template")

    # Substitute parameters across everything we just copied.
    _substitute_tree(target, resolved_params)

    # --name overrides the template's own name (#441); without it the
    # template's name stands. Applied after substitution so the user's
    # name is written literally, never expanded as a {{ placeholder }}.
    if created_yml and project_name:
        set_project_name(target, project_name)

    # data/
    (target / "data").mkdir(parents=True, exist_ok=True)
    info("Ensured data/ directory exists")

    # rill/ — scaffold if the template didn't include one
    if not (target / "rill").exists():
        scaffold_rill_dir(target / "rill")

    # .gitignore
    _write_gitignore(target)

    # Ensure .tycoon/metadata.duckdb exists with the empty observability
    # schema so any dbt profile that ATTACHes it (csv-import does, by
    # default) doesn't fail on the very first `dbt run`.
    _ensure_metadata_db(target / ".tycoon" / "metadata.duckdb")

    # If the template declares dbt_project_dir but doesn't ship one
    # (e.g. nyc-transit), scaffold a fresh blank dbt project so the
    # auto-scaffold flow has a place to write staging models. Templates
    # that ship their own dbt_project/ (csv-import) hit the if-branch
    # below directly.
    try:
        proj = load_project(target)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        warn(
            f"Could not read {escape(str(target / 'tycoon.yml'))} ({escape(str(exc))}), "
            "so no dbt project was scaffolded."
        )
        proj = None
    if proj is not None:
        dbt_rel = Path(proj.dbt_project_dir)
        dbt_abs = dbt_rel if dbt_rel.is_absolute() else target / dbt_rel
        if not (dbt_abs / "dbt_project.yml").exists():
            try:
                _scaffold_dbt_project(
                    dbt_dir=dbt_abs,
                    name=proj.name,
                    warehouse=WarehouseType.duckdb,
                    warehouse_db_path=proj.database.warehouse,
                    raw_db_path=proj.database.raw,
                    target=target,
                    ensure_metadata=False,
                )
            except OSError as exc:
                dbt_dir = escape(str(dbt_abs))
                create_cmd = escape(f"tycoon register dbt --create {shlex.quote(str(dbt_abs))}")
                # `register dbt --create` refuses a directory that already has a dbt_project.yml.
                dbt_yml = dbt_abs / "dbt_project.yml"
                if dbt_yml.exists():
                    recovery = f"Remove {escape(str(dbt_yml))}, then run `{create_cmd}`."
                else:
                    recovery = f"Run `{create_cmd}` once the cause is fixed."
                warn(f"Could not scaffold the dbt project at {dbt_dir} ({escape(str(exc))}). {recovery}")

    # Generate _tycoon staging models if the template ships a dbt project
    # but didn't pre-include them. Idempotent — overwrites the
    # auto-generated files only.
    template_dbt = target / "dbt_project"
    if template_dbt.exists() and (template_dbt / "dbt_project.yml").exists():
        _scaffold_tycoon_models(template_dbt)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_gitignore(target: Path, *, track_dbt_profile: bool = False) -> None:
    """Write ``.gitignore``, or add tycoon's secret and generated-data rules to an existing one.

    ``track_dbt_profile`` un-ignores ``dbt_project/profiles.yml``. Pass it
    only when tycoon itself scaffolded that dbt project; any other
    ``profiles.yml`` may hold credentials and stays ignored.
    """
    gitignore = target / ".gitignore"
    if gitignore.exists():
        added = ensure_gitignore_secret_rules(target, track_dbt_profile=track_dbt_profile)
        added += ensure_gitignore_data_rules(target)
        if added:
            info(f"Added {', '.join(added)} to the existing .gitignore")
        else:
            info(".gitignore already ignores tycoon's secret and generated data files")
    else:
        exception = _GITIGNORE_DBT_PROFILE_EXCEPTION if track_dbt_profile else ""
        gitignore.write_text(_GITIGNORE_CONTENT.replace("_DBT_PROFILE_EXCEPTION_SLOT\n", exception))
        info("Created .gitignore")


def ensure_gitignore_secret_rules(target: Path, *, track_dbt_profile: bool = False) -> list[str]:
    """Append any of tycoon's secret rules missing from ``target/.gitignore``.

    The user's own lines are left alone, and nothing they ignore is
    un-ignored: ``track_dbt_profile`` adds the ``dbt_project/profiles.yml``
    exception only when this call also adds ``**/profiles.yml``. Missing rules go at the end under
    a marked comment, so a second run finds them and adds nothing. A rule
    counts as present only when the file has that exact line; an
    equivalent pattern spelled differently gets a redundant (harmless)
    copy. Returns the rules that were added, in file order.
    """
    gitignore = target / ".gitignore"
    existing = gitignore.read_text() if gitignore.exists() else ""
    present = {line.strip() for line in existing.splitlines()}

    missing = [rule for rule in _GITIGNORE_SECRET_RULES if rule not in present]
    if track_dbt_profile and "**/profiles.yml" in missing and _GITIGNORE_DBT_PROFILE_RULE not in present:
        # Only alongside a **/profiles.yml this call adds: a blanket rule the
        # user wrote themselves is never undercut by a negation from tycoon.
        missing.append(_GITIGNORE_DBT_PROFILE_RULE)
    _append_gitignore_rules(gitignore, existing, _GITIGNORE_SECRET_MARKER, missing)
    return missing


def ensure_gitignore_data_rules(target: Path) -> list[str]:
    """Append any of tycoon's generated-data rules missing from ``target/.gitignore``.

    Same contract as :func:`ensure_gitignore_secret_rules`: user lines are
    left alone, a rule counts as present only as that exact line, and the
    rules that were added are returned. A rule is also skipped when the user
    has an exception under that folder (``!data/parquet/reference.parquet``),
    because git can't re-include a file whose folder is ignored.
    """
    gitignore = target / ".gitignore"
    existing = gitignore.read_text() if gitignore.exists() else ""
    present = {line.strip() for line in existing.splitlines()}
    exceptions = tuple(line[1:].lstrip("/") for line in present if line.startswith("!"))
    missing = [
        rule
        for rule in _GITIGNORE_DATA_RULES
        if rule not in present and not any(path.startswith(rule) for path in exceptions)
    ]
    _append_gitignore_rules(gitignore, existing, _GITIGNORE_DATA_MARKER, missing)
    return missing


def _append_gitignore_rules(gitignore: Path, existing: str, marker: str, rules: list[str]) -> None:
    if not rules:
        return
    prefix = existing
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix:
        prefix += "\n"
    gitignore.write_text(prefix + marker + "\n" + "\n".join(rules) + "\n")


def scaffold_rill_dir(rill_dir: Path) -> None:
    """Create a minimal Rill project directory with rill.yaml."""
    rill_dir.mkdir(parents=True, exist_ok=True)
    rill_yaml = rill_dir / "rill.yaml"
    if not rill_yaml.exists():
        rill_yaml.write_text(_RILL_YAML_CONTENT)
        info(f"Created {rill_dir}/ with rill.yaml")
