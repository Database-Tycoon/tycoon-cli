"""tycoon init -- scaffold a new tycoon project."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

import typer

from tycoon.config import containment_boundary, resolve_contained_path
from tycoon.project import (
    BITool,
    IngestionTool,
    StackConfig,
    TransformationTool,
    WarehouseType,
    is_motherduck,
    migrate_project,
)
from tycoon.scaffolding.templates import (
    ensure_gitignore_secret_rules,
    list_templates,
    scaffold_blank_project,
    scaffold_from_template,
    template_project_name,
)
from tycoon.utils.console import console, error, header, info, next_steps, success, warn
from tycoon.venv import UV_INSTALL_HINT, create_venv, find_uv


def _prompt_choice(prompt: str, options: list[str]) -> int:
    """Print a numbered menu and return the 1-based choice as an int."""
    for i, opt in enumerate(options, 1):
        console.print(f"  {i}) {opt}")
    while True:
        raw = typer.prompt(prompt)
        try:
            choice = int(raw)
            if 1 <= choice <= len(options):
                return choice
        except ValueError:
            pass
        warn(f"Please enter a number between 1 and {len(options)}.")


@dataclass
class DetectedItem:
    """An auto-detected stack component on disk."""

    path: Path
    kind: str  # "inline" (inside target) | "sibling" (sibling of target)


@dataclass
class DetectionResults:
    """Structured output of `_detect_existing`."""

    dbt: list[DetectedItem] = field(default_factory=list)
    rill: list[DetectedItem] = field(default_factory=list)
    warehouse: list[DetectedItem] = field(default_factory=list)

    def has_any(self) -> bool:
        return bool(self.dbt or self.rill or self.warehouse)


# Canonical inline subdirs to probe
_DBT_INLINE_DIRS = ("dbt_project", "dbt", "transformation")
_RILL_INLINE_DIRS = ("rill", "dashboards")


def _detect_existing(target: Path) -> DetectionResults:
    """Scan the target directory (and its siblings) for existing stack components.

    Looks for:
      - dbt: ``<target>/<subdir>/dbt_project.yml`` for canonical subdirs, plus
        ``dbt_project.yml`` in the target root, and any sibling directory of
        ``target`` that contains a ``dbt_project.yml``.
      - rill: ``<target>/<subdir>/rill.yaml`` and sibling dirs.
      - warehouse: any ``<target>/data/*.duckdb`` that doesn't look like a raw
        ingestion DB (names starting with ``raw_`` or ending in ``_raw``).
    """
    results = DetectionResults()

    # dbt — target root (rare but possible)
    if (target / "dbt_project.yml").exists():
        results.dbt.append(DetectedItem(path=target, kind="inline"))

    # dbt — canonical inline subdirs
    for sub in _DBT_INLINE_DIRS:
        candidate = target / sub
        if (candidate / "dbt_project.yml").exists():
            results.dbt.append(DetectedItem(path=candidate, kind="inline"))

    # rill — canonical inline subdirs
    for sub in _RILL_INLINE_DIRS:
        candidate = target / sub
        if (candidate / "rill.yaml").exists():
            results.rill.append(DetectedItem(path=candidate, kind="inline"))

    # warehouse — data/*.duckdb (excluding files that look like raw ingestion DBs)
    data_dir = target / "data"
    if data_dir.exists():
        for db_file in sorted(data_dir.glob("*.duckdb")):
            name = db_file.stem
            if name.startswith("raw_") or name.endswith("_raw") or name == "raw":
                continue
            results.warehouse.append(DetectedItem(path=db_file, kind="inline"))

    # Siblings — walk one level up, check dirs that look relevant
    parent = target.parent
    if parent.exists() and parent != target:
        for sibling in sorted(parent.iterdir()):
            if not sibling.is_dir() or sibling == target or sibling.name.startswith("."):
                continue
            if (sibling / "dbt_project.yml").exists():
                results.dbt.append(DetectedItem(path=sibling, kind="sibling"))
            if (sibling / "rill.yaml").exists():
                results.rill.append(DetectedItem(path=sibling, kind="sibling"))

    return results


@dataclass
class WizardResult:
    """Output of the init wizard."""

    stack: StackConfig
    dbt_path: str | None = None  # where dbt project lives (None => skipped)
    rill_path: str | None = None  # where Rill project lives (None => skipped)
    warehouse_path: str | None = None  # DuckDB path or cloud conn string


def _print_section(title: str) -> None:
    console.print()
    console.print(f"[bold cyan]── {title} ──────────────────[/bold cyan]")


def _clone_repo(url: str, dest: Path) -> bool:
    """git clone <url> into <dest>. Returns True on success."""
    import subprocess

    if dest.exists():
        warn(f"{dest} already exists; leaving it alone.")
        return True
    try:
        subprocess.run(["git", "clone", url, str(dest)], check=True)
        success(f"Cloned into {dest}")
        return True
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        error(f"git clone failed: {exc}")
        return False


def _prompt_register_project(component: str, target: Path, project_name: str) -> str | None:
    """Shared sub-flow for "register existing": returns absolute path string or None on failure.

    `target` is the tycoon project root, used to reject a path outside its
    parent directory (#65) at prompt time rather than only the first time a
    command tries to use it.

    A cloned URL always defaults beside `target`, never inside it: cloning
    brings the source's own `.git`, and a clone landing inside `target`
    nests one git repo inside another -- the outer repo can't track it
    normally, and a fresh clone of the tycoon project won't bring the dbt
    or Rill project's files along without submodule wiring nobody set up.
    That's a different concern from where a freshly *scaffolded* (no
    `.git` of its own) project defaults to, which is inline (gh-259).

    `project_name` (not `target.name`) names the default clone, matching
    `register.py`'s own `default_clone` so the two don't disagree on where
    a component with the same name lands (gh-259 review) -- `tycoon init
    --name analytics` run from a directory called `repo` would otherwise
    offer `repo-dbt` here and `analytics-dbt` from `tycoon register` later.
    """
    raw = typer.prompt(
        f"Local path or GitHub URL for your {component} project",
        default="",
    ).strip()
    if not raw:
        warn("No path provided; treating this component as skipped.")
        return None

    is_url = raw.startswith(("http://", "https://", "git@"))

    if is_url:
        boundary = containment_boundary(target)
        if boundary == target.resolve():
            # Top-level project root (/app, /workspace): containment_boundary
            # falls back to root-scoped there, so any "beside the project"
            # default is guaranteed outside it. No default to offer; ask
            # outright instead of proposing one resolve_contained_path will
            # always reject.
            dest_input = typer.prompt(f"Where should the {component} project be cloned?")
        else:
            clone_default = target.parent / f"{project_name}-{component.lower()}"
            clone_here = typer.confirm(f"Clone into {clone_default}?", default=True)
            dest_input = (
                str(clone_default)
                if clone_here
                else typer.prompt(f"Where should the {component} project be cloned?", default=str(clone_default))
            )
    else:
        dest_input = raw

    # expanduser() before containment: resolve_contained_path's own
    # resolve() doesn't expand `~`, and the pre-gh-259-review code did this
    # for both branches before the check ran.
    dest_input = str(Path(dest_input).expanduser())

    try:
        resolved = resolve_contained_path(dest_input, target, f"{component} project path")
    except ValueError as exc:
        boundary = containment_boundary(target)
        register_cmd = f"`tycoon register {component.lower()}`"
        if is_url:
            # Nothing was cloned yet, so there is no project to move.
            fix = f"To add it later, run {register_cmd} and clone it under {boundary}."
        else:
            fix = f"Move the project under {boundary} and add it afterwards with {register_cmd}."
        warn(f"{exc} Treating this component as skipped. {fix}")
        return None

    if is_url:
        if not _clone_repo(raw, resolved):
            return None
        return str(resolved)

    if not resolved.exists():
        warn(f"Path {resolved} does not exist; treating this component as skipped.")
        return None
    return str(resolved)


def _prompt_ingestion() -> tuple[IngestionTool, bool]:
    _print_section("Ingestion")
    console.print("How do you load data into your warehouse?")
    choice = _prompt_choice(
        "Choice",
        [
            "dlt — tycoon manages it (scaffolds and runs dlt pipelines)",
            "External (Airbyte / Fivetran / Meltano / custom) — tycoon records only",
            "Skip — no ingestion configured",
        ],
    )
    if choice == 1:
        return IngestionTool.dlt, True
    if choice == 2:
        sub = _prompt_choice("Which external tool?", ["Airbyte", "Fivetran", "Meltano", "Custom"])
        tool = [IngestionTool.airbyte, IngestionTool.fivetran, IngestionTool.meltano, IngestionTool.none][sub - 1]
        # "Custom" falls through to IngestionTool.none since we don't have a generic 'external' enum value,
        # but managed=False still signals tycoon won't run it.
        return tool, False
    return IngestionTool.none, False


def _prompt_warehouse(project_name: str) -> tuple[WarehouseType, str]:
    _print_section("Warehouse")
    console.print("Where should your data live?")
    choice = _prompt_choice(
        "Choice",
        [
            "Local DuckDB at ./data/warehouse.duckdb  [recommended]",
            "Use an existing DuckDB file (provide path)",
            "Cloud — MotherDuck / Snowflake / BigQuery",
        ],
    )
    if choice == 1:
        return WarehouseType.duckdb, "data/warehouse.duckdb"
    if choice == 2:
        raw = typer.prompt("Path to your DuckDB file", default="data/warehouse.duckdb")
        return WarehouseType.duckdb, raw
    # Cloud
    cloud_sub = _prompt_choice("Cloud warehouse", ["MotherDuck", "Snowflake", "BigQuery"])
    if cloud_sub == 1:
        md_name = typer.prompt("MotherDuck database name", default=project_name.replace("-", "_"))
        return WarehouseType.motherduck, f"md:{md_name}"
    if cloud_sub == 2:
        info("Snowflake: tycoon will write your dbt profile; query/schema commands are DuckDB-only for now.")
        return WarehouseType.snowflake, ""
    info("BigQuery: tycoon will write your dbt profile; query/schema commands are DuckDB-only for now.")
    return WarehouseType.bigquery, ""


def _prompt_dbt(
    target: Path,
    project_name: str,
    detected: DetectionResults,
) -> tuple[TransformationTool, bool, str | None]:
    """Returns (tool, managed, path)."""
    _print_section("dbt (transformation)")
    console.print("How should tycoon handle dbt?")

    options: list[str] = []
    detected_paths: list[Path] = [d.path for d in detected.dbt]
    for item in detected.dbt:
        options.append(f"Use detected project at {item.path} ({item.kind})")

    default_new = target / "dbt_project"
    # A detected inline project already sitting at the same path "create
    # new" would scaffold to is the same option twice: picking "create new"
    # there calls scaffold_blank_project, which finds dbt_already_exists and
    # scaffolds nothing, but still returns managed=True for a project tycoon
    # never created (gh-259 review).
    offer_create_new = default_new not in detected_paths
    if offer_create_new:
        options.append(f"Create new inline at {default_new}")
    options.append("Register existing project (local path or GitHub URL)")
    options.append("Skip — `tycoon data transform` becomes a no-op")

    choice = _prompt_choice("Choice", options)

    # Detected
    if choice <= len(detected_paths):
        return TransformationTool.dbt, False, str(detected_paths[choice - 1])
    next_choice = len(detected_paths) + 1
    # Create new (inline)
    if offer_create_new:
        if choice == next_choice:
            return TransformationTool.dbt, True, str(default_new)
        next_choice += 1
    # Register existing
    if choice == next_choice:
        registered = _prompt_register_project("dbt", target, project_name)
        if registered:
            return TransformationTool.dbt, False, registered
        return TransformationTool.none, False, None
    # Skip
    return TransformationTool.none, False, None


def _prompt_rill(
    target: Path,
    project_name: str,
    detected: DetectionResults,
) -> tuple[BITool, bool, str | None]:
    """Returns (tool, managed, path)."""
    _print_section("Rill (BI)")
    console.print("How should tycoon handle Rill?")

    options: list[str] = []
    detected_paths: list[Path] = [d.path for d in detected.rill]
    for item in detected.rill:
        options.append(f"Use detected project at {item.path} ({item.kind})")

    default_new = target / "rill"
    # See _prompt_dbt: a detected project at the same path "create new"
    # would use is the same option twice.
    offer_create_new = default_new not in detected_paths
    if offer_create_new:
        options.append(f"Create new inline at {default_new}")
    options.append("Register existing project (local path)")
    options.append("Skip — `tycoon data analyze --rill` becomes a no-op")

    choice = _prompt_choice("Choice", options)

    # Detected
    if choice <= len(detected_paths):
        return BITool.rill, False, str(detected_paths[choice - 1])
    next_choice = len(detected_paths) + 1
    # Create new (inline)
    if offer_create_new:
        if choice == next_choice:
            return BITool.rill, True, str(default_new)
        next_choice += 1
    # Register
    if choice == next_choice:
        registered = _prompt_register_project("Rill", target, project_name)
        if registered:
            return BITool.rill, False, registered
        return BITool.none, False, None
    # Skip
    return BITool.none, False, None


# DbtWarehouseTarget and the profile-extraction helpers moved to
# tycoon.dbt_profiles in v0.1.6 so they can be reused by the CLI's data
# commands and the new `tycoon profiles` namespace. We re-export the old
# names here so any external importer (and the existing test suite) keeps
# working.
from tycoon.dbt_profiles import (
    DbtWarehouseTarget as DbtWarehouseTarget,  # re-exported for tests + register.py
)
from tycoon.dbt_profiles import (
    extract_dbt_warehouse_target as _extract_dbt_warehouse_target,
)


def _extract_dbt_duckdb_path(dbt_project_dir: Path) -> str | None:
    """Backwards-compat shim: DuckDB path string (incl. ``md:*``) or None.

    Existing callers that only care about the DuckDB/MotherDuck alignment
    use this; cross-adapter callers should use ``_extract_dbt_warehouse_target``.
    """
    target = _extract_dbt_warehouse_target(dbt_project_dir)
    if target is None or target.adapter_type != "duckdb":
        return None
    return target.identifier


def _normalize_warehouse_for_compare(value: str) -> str:
    """Canonicalize a warehouse value for equality check.

    ``md:*`` strings are returned verbatim; filesystem paths are resolved
    against CWD if relative and returned as absolute.
    """
    if is_motherduck(value):
        return value
    abs_path = Path(value).expanduser()
    if not abs_path.is_absolute():
        abs_path = (Path.cwd() / abs_path).resolve()
    else:
        abs_path = abs_path.resolve()
    return str(abs_path)


def _maybe_align_warehouse(wizard_warehouse_path: str, dbt_project_dir: Path) -> str:
    """Warn if the dbt project targets a different DuckDB/MotherDuck than the
    wizard's warehouse choice. Prompt to adopt the dbt target."""
    dbt_path = _extract_dbt_duckdb_path(dbt_project_dir)
    if not dbt_path:
        return wizard_warehouse_path

    if _normalize_warehouse_for_compare(wizard_warehouse_path) == _normalize_warehouse_for_compare(dbt_path):
        return wizard_warehouse_path

    console.print()
    warn(
        f"Your dbt project targets [bold]{dbt_path}[/bold], "
        f"but you chose [bold]{wizard_warehouse_path}[/bold] for the warehouse."
    )
    info("If these diverge, dbt writes to one place and `tycoon data query` reads from another.")
    adopt = typer.confirm(
        f"Use the dbt project's target ({dbt_path}) as tycoon's warehouse?",
        default=True,
    )
    if adopt:
        success(f"Adopted {dbt_path} as the warehouse.")
        return dbt_path
    return wizard_warehouse_path


def _run_wizard(target: Path, project_name: str) -> WizardResult:
    """Run the interactive setup questionnaire, per-component.

    Order follows the data flow: ingestion → warehouse → dbt → rill.
    """
    detected = _detect_existing(target)
    if detected.has_any():
        info("Detected existing components:")
        for item in detected.dbt:
            console.print(f"  [dim]dbt   [{item.kind}]:[/dim] {item.path}")
        for item in detected.rill:
            console.print(f"  [dim]rill  [{item.kind}]:[/dim] {item.path}")
        for item in detected.warehouse:
            console.print(f"  [dim]warehouse [{item.kind}]:[/dim] {item.path}")
        console.print()

    ingestion, ingestion_managed = _prompt_ingestion()
    warehouse, warehouse_path = _prompt_warehouse(project_name)
    transformation, transformation_managed, dbt_path = _prompt_dbt(target, project_name, detected)

    # Alignment check: if dbt project wasn't just scaffolded by us, see if it
    # targets a different warehouse than the user chose.
    if (
        transformation == TransformationTool.dbt
        and not transformation_managed
        and dbt_path
        and warehouse in (WarehouseType.duckdb, WarehouseType.motherduck)
    ):
        aligned = _maybe_align_warehouse(warehouse_path, Path(dbt_path))
        if aligned != warehouse_path:
            warehouse_path = aligned
            if is_motherduck(aligned):
                warehouse = WarehouseType.motherduck
            else:
                warehouse = WarehouseType.duckdb

    bi, bi_managed, rill_path = _prompt_rill(target, project_name, detected)

    stack = StackConfig(
        ingestion=ingestion,
        ingestion_managed=ingestion_managed,
        warehouse=warehouse,
        transformation=transformation,
        transformation_managed=transformation_managed,
        bi=bi,
        bi_managed=bi_managed,
    )
    return WizardResult(
        stack=stack,
        dbt_path=dbt_path,
        rill_path=rill_path,
        warehouse_path=warehouse_path,
    )


def _mode_next_steps(
    stack: StackConfig,
    existing_dbt_path: str | None,
) -> None:
    """Print next steps appropriate to the configured stack mode."""
    if not stack.ingestion_managed and existing_dbt_path:
        # BYO full pipeline
        next_steps(
            ("tycoon doctor", "verify your stack configuration"),
            ("tycoon data transform run", "run dbt transformations"),
        )
    elif not stack.ingestion_managed:
        # Warehouse-only
        next_steps(
            ("tycoon doctor", "verify your stack configuration"),
            ("tycoon data transform run", "scaffold and run dbt models"),
        )
    else:
        # Greenfield / dlt-managed
        next_steps(
            ("tycoon data sources catalog", "browse available data sources"),
            ("tycoon data sources add", "add your first data source"),
        )


_EXISTING_ENV_MARKERS = ("pyproject.toml", ".python-version", ".venv")


def _build_project_venv(target: Path) -> None:
    """Build the project's own ``.venv`` right after scaffolding (gh-262).

    Skipped when the directory already has its own ``pyproject.toml``,
    ``.python-version``, or ``.venv``: ``create_venv`` would otherwise treat
    it as the project to manage, rewriting ``.python-version`` to tycoon's
    default and syncing into whatever's already there, or refusing on an
    existing ``.venv`` with a ``--force`` hint ``init`` doesn't expose.
    ``tycoon setup`` is the explicit, opt-in way to do that instead.

    `find_uv()` was already checked before any scaffolding started, so uv
    itself being missing isn't a case handled here. A failure at this point
    (network, disk, an environmental subprocess failure) doesn't roll back
    the scaffold that already succeeded, it's reported and left for the
    user to retry via `tycoon setup`, the same command this delegates to.
    """
    console.print()
    existing = [marker for marker in _EXISTING_ENV_MARKERS if (target / marker).exists()]
    if existing:
        warn(
            f"This directory already has its own {', '.join(existing)}, leaving it alone. "
            "Run `tycoon setup` if you want tycoon to manage this project's environment."
        )
        return

    info("Building the project's own environment via uv...")
    with console.status("Building the project's own environment via uv..."):
        result = create_venv(target)
    if result.ok:
        success(result.message)
    else:
        warn(f"Project scaffolded, but building its environment failed: {result.message}")
        warn("Retry any time with: tycoon setup")


def _parse_param_pairs(raw: list[str]) -> dict[str, str]:
    """Parse repeated --param name=value options into a dict.

    Rejects entries without '=' or with empty names. Later occurrences of
    the same name silently overwrite earlier ones, matching how repeated
    CLI flags conventionally behave.
    """
    out: dict[str, str] = {}
    for entry in raw:
        if "=" not in entry:
            raise typer.BadParameter(f"--param must be in 'name=value' form; got '{entry}'")
        name, _, value = entry.partition("=")
        name = name.strip()
        if not name:
            raise typer.BadParameter(f"--param name must be non-empty; got '{entry}'")
        out[name] = value
    return out


def init_cmd(
    template: Annotated[
        str | None,
        typer.Option(
            "--template",
            "-t",
            help="Template name to scaffold from.",
        ),
    ] = None,
    name: Annotated[
        str | None,
        typer.Option(
            "--name",
            "-n",
            help="Project name (defaults to the template's name, or the current directory name without a template).",
        ),
    ] = None,
    list_templates_flag: Annotated[
        bool,
        typer.Option(
            "--list-templates",
            help="List available templates and exit.",
        ),
    ] = False,
    param: Annotated[
        list[str] | None,
        typer.Option(
            "--param",
            "-p",
            help=(
                "Template parameter in 'name=value' form. Repeat for multiple. "
                "Parameters declared by the template but not supplied here "
                "will be prompted for interactively."
            ),
        ),
    ] = None,
    upgrade: Annotated[
        bool,
        typer.Option(
            "--upgrade",
            help="Migrate tycoon.yml to the current schema version, add missing secret rules to .gitignore, and exit.",
        ),
    ] = False,
    no_venv: Annotated[
        bool,
        typer.Option(
            "--no-venv",
            help="Scaffold the project without building its own .venv. Run `tycoon setup` later to add one.",
        ),
    ] = False,
) -> None:
    """Initialize a new tycoon project in the current directory."""
    if upgrade:
        target = Path.cwd()
        if not (target / "tycoon.yml").exists():
            error("No tycoon.yml found in the current directory. Run 'tycoon init' to create one.")
            raise typer.Exit(1)
        try:
            changed = migrate_project(target)
        except ValueError as exc:
            error(str(exc))
            raise typer.Exit(1) from exc
        if changed:
            success("tycoon.yml migrated to the current schema version.")
        else:
            info("tycoon.yml is already up to date.")
        added = ensure_gitignore_secret_rules(target)
        if added:
            success(f"Added {', '.join(added)} to .gitignore.")
        raise typer.Exit(0)

    if list_templates_flag:
        templates = list_templates()
        if not templates:
            info("No templates available.")
        else:
            header("Available Templates")
            for t in templates:
                console.print(f"  - {t}")
        raise typer.Exit(0)

    target = Path.cwd()
    project_name = name or target.name

    if (target / "tycoon.yml").exists():
        warn("tycoon.yml already exists in this directory.")
        error("Use a different directory or remove the existing tycoon.yml first.")
        raise typer.Exit(1)

    # Test-only escape hatch: subprocess e2e tests exercise the real
    # installed binary against real recipe commands, and shouldn't pay for
    # a real `uv sync` + PyPI install on every run. Never documented to end
    # users; --no-venv is the real flag. Checked for the literal "1" rather
    # than any truthy string, so e.g. `TYCOON_INIT_NO_VENV=0` doesn't
    # unexpectedly skip the build too.
    no_venv = no_venv or os.environ.get("TYCOON_INIT_NO_VENV") == "1"

    if not no_venv:
        if find_uv() is None:
            error(
                "uv is not installed. tycoon builds every project its own environment via uv.\n"
                f"  Install it with:  {UV_INSTALL_HINT}\n"
                "  then re-run `tycoon init`, or pass --no-venv to scaffold without one."
            )
            raise typer.Exit(1)

    if template and not name:
        # A template keeps its own name unless --name is passed, so report
        # that name rather than the directory's (#676).
        try:
            project_name = template_project_name(template)
        except FileNotFoundError as exc:
            error(str(exc))
            raise typer.Exit(1)

    header(f"Initializing tycoon project: {project_name}")

    if template:
        parameters = _parse_param_pairs(param or [])
        try:
            scaffold_from_template(target, template, parameters=parameters, project_name=name)
        except FileNotFoundError as exc:
            error(str(exc))
            raise typer.Exit(1)
        except ValueError as exc:
            # Bad template.yml or missing required parameter
            error(str(exc))
            raise typer.Exit(1)
        console.print()
        success(f"Project '{project_name}' initialized from template '{template}'!")
        if not no_venv:
            _build_project_venv(target)
        next_steps(
            ("tycoon data sources catalog", "browse available data sources"),
            ("tycoon data sources add", "add your first data source"),
        )
    else:
        result = _run_wizard(target, project_name)
        console.print()
        scaffold_blank_project(
            target,
            project_name,
            stack=result.stack,
            existing_dbt_path=result.dbt_path,
            existing_warehouse_path=result.warehouse_path,
            existing_rill_path=result.rill_path,
        )
        console.print()
        success(f"Project '{project_name}' initialized successfully!")
        if not no_venv:
            _build_project_venv(target)
        _mode_next_steps(result.stack, result.dbt_path)
