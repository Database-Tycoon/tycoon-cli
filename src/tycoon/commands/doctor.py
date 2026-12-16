"""tycoon doctor — check the environment for potential issues."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel

from tycoon.config import config
from tycoon.constants import MAX_PYTHON_EXCLUSIVE as _MAX_PYTHON_EXCLUSIVE
from tycoon.constants import MIN_PYTHON as _MIN_PYTHON
from tycoon.dbt_profiles import resolve_profile
from tycoon.motherduck import TOKEN_ENV, has_motherduck_token
from tycoon.project import BITool, IngestionTool, TransformationTool, WarehouseType, is_motherduck
from tycoon.utils.console import error, header, info, success, warn

console = Console()


def _fmt_ver(ver: tuple[int, int]) -> str:
    return f"{ver[0]}.{ver[1]}"


def _check_python_version(version_info: tuple[int, int] | None = None) -> bool:
    """Verify the running interpreter is within tycoon's supported range.

    tycoon imports ``dlt``/``duckdb`` in-process and shells out to the ``dbt``
    that sits next to ``sys.executable``, so the interpreter running tycoon is
    *also* the one running dbt. An out-of-range interpreter (notably 3.14, which
    has no dbt wheels) fails far from its cause — at ``transform run`` — which is
    why #55 stayed invisible. Surfacing it here, at the top of doctor, makes the
    Python mismatch the first thing a user sees.

    Returns True if the interpreter is in range — ``doctor --fix`` keys off this
    to decide whether to offer to build a corrected ``.venv``.
    """
    current = version_info if version_info is not None else sys.version_info[:2]
    cur = (current[0], current[1])
    label = _fmt_ver(cur)

    if cur < _MIN_PYTHON:
        error(
            f"Python {label} is too old. tycoon needs "
            f">={_fmt_ver(_MIN_PYTHON)},<{_fmt_ver(_MAX_PYTHON_EXCLUSIVE)}. "
            f"Recreate the environment on a supported interpreter: "
            f"`tycoon setup --python {_fmt_ver(_MIN_PYTHON)}`."
        )
        return False

    if cur >= _MAX_PYTHON_EXCLUSIVE:
        error(
            f"Python {label} is too new for tycoon's dbt stack "
            f"(dbt-core / dbt-duckdb have no {label} wheels yet). "
            f"Supported range is >={_fmt_ver(_MIN_PYTHON)},<{_fmt_ver(_MAX_PYTHON_EXCLUSIVE)}. "
            f"Recreate the environment on 3.13: `tycoon setup --python 3.13` "
            f"(uv fetches it if needed)."
        )
        return False

    success(f"Python {label} is in the supported range (>={_fmt_ver(_MIN_PYTHON)},<{_fmt_ver(_MAX_PYTHON_EXCLUSIVE)}).")
    return True


def _check_project_venv() -> None:
    """Report plainly whether this project has its own `.venv` (gh-262+) and
    whether tycoon is actually running from it.

    #265's detection is meant to be "the running tycoon is executing from
    this project's `.venv`", not just that a `.venv` directory happens to
    exist beside `tycoon.yml`. A failed/partial `uv venv`, or `tycoon
    setup` run against a project that already had its own `pyproject.toml`
    (gh-262 review), can leave an empty or foreign `.venv` there. An
    exists-only check reports OK in both cases while tycoon keeps running
    from the ambient interpreter, and the next catalog-source run then
    fails with "not installed" (gh-263) with no warning ever having fired.
    Purely informational either way: doesn't affect doctor's overall
    pass/fail.
    """
    from tycoon.constants import DEFAULT_SETUP_PYTHON
    from tycoon.venv import is_supported_version, venv_path, venv_python_version

    target = venv_path(config.root)
    if not target.exists():
        warn(
            "Project environment: this project doesn't have its own .venv yet, "
            "it's on tycoon's older shared/ambient environment model. "
            "Run `tycoon setup` to build one."
        )
        return

    running_prefix = Path(sys.prefix).resolve()
    if running_prefix == target.resolve():
        success(f"Project environment: using its own .venv at {target}.")
    elif (venv_tycoon := _venv_tycoon(target)) is not None:
        if venv_tycoon.suffix == ".exe":
            activate = str(target / "Scripts" / "activate")
        else:
            activate = f"source {target}/bin/activate"
        warn(
            f"Project environment: {target} exists, but tycoon is running from "
            f"{running_prefix} instead. Activate it with `{activate}`, "
            f"or run it directly with `{venv_tycoon}`."
        )
    elif _venv_runs_python(target):
        venv_python = venv_python_version(target)
        if venv_python is not None and not is_supported_version(venv_python):
            supported = f">={_fmt_ver(_MIN_PYTHON)},<{_fmt_ver(_MAX_PYTHON_EXCLUSIVE)}"
            warn(
                f"Project environment: {target} is on Python {_fmt_ver(venv_python)}, outside tycoon's "
                f"supported range ({supported}), so tycoon can't be installed into it and runs from "
                f"{running_prefix}. Built-in sources and dbt keep working this way, but catalog sources "
                f"need tycoon in this .venv. Run `tycoon setup --python {DEFAULT_SETUP_PYTHON} --force` to "
                f"rebuild it on Python {DEFAULT_SETUP_PYTHON}, which re-resolves this project's dependencies."
            )
            return
        if (config.root / "pyproject.toml").is_file():
            next_step = "run `uv add database-tycoon` here"
        else:
            next_step = f"run `uv pip install --python {target} database-tycoon`"
        warn(
            f"Project environment: {target} works but has no tycoon in it, so tycoon runs "
            f"from {running_prefix}. Built-in sources and dbt keep working this way, but "
            "catalog sources need tycoon in this .venv: their dependencies install into it "
            f"while tycoon imports them from its own environment. To fix that, {next_step}. "
            "tycoon's exact dbt, dlt and duckdb pins then apply to this project's packages."
        )
    else:
        warn(
            f"Project environment: {target} exists, but tycoon is running from "
            f"{running_prefix} instead, and {target} has no tycoon installed in it "
            "(empty or broken). Run `tycoon setup --force` to rebuild it."
        )


def _venv_tycoon(target: Path) -> Path | None:
    """The tycoon entry point installed in ``target``, if any.

    Checks the Windows layout (``Scripts/tycoon.exe``) as well as the POSIX
    one, the same way ``_venv_runs_python`` looks for the interpreter.
    """
    for candidate in (target / "bin" / "tycoon", target / "Scripts" / "tycoon.exe"):
        if candidate.exists():
            return candidate
    return None


def _venv_runs_python(target: Path) -> bool:
    """True if ``target`` is a venv whose interpreter is still there.

    ``exists()`` follows the interpreter symlink, so a venv whose base
    Python was removed (a uv-managed interpreter that got cleaned up, say)
    counts as broken.
    """
    if not (target / "pyvenv.cfg").is_file():
        return False
    return (target / "bin" / "python").exists() or (target / "Scripts" / "python.exe").exists()


def _fix_python_env() -> None:
    """Build a project-local `.venv` on a supported interpreter (`--fix`).

    The running interpreter can't be swapped under our own feet, so the repair
    is to create the correct environment beside `tycoon.yml` and tell the user
    to activate it. Delegates to the same core as `tycoon setup`.
    """
    from tycoon.constants import DEFAULT_SETUP_PYTHON
    from tycoon.venv import create_venv, find_uv

    if config.load_error is not None:
        warn("Can't auto-fix: tycoon.yml is invalid. Correct the validation error above and retry.")
        return
    if not config.has_project_file:
        warn("Can't auto-fix: no tycoon.yml found here. Run `tycoon init` first.")
        return

    if find_uv() is None:
        warn(
            "Can't auto-fix: uv isn't installed. Install it with "
            "`curl -LsSf https://astral.sh/uv/install.sh | sh`, then re-run."
        )
        return

    info(f"--fix: building a project-local .venv on Python {DEFAULT_SETUP_PYTHON} via uv...")
    with console.status("Building the project's own environment via uv..."):
        result = create_venv(config.root, DEFAULT_SETUP_PYTHON)
    if result.ok:
        success(result.message)
        info("Activate it with `source .venv/bin/activate`, then re-run `tycoon doctor`.")
    else:
        error(result.message)


def _check_tycoon_yml():
    """Check if tycoon.yml exists."""
    if config.load_error:
        error(f"`tycoon.yml` failed validation:\n{escape(config.format_load_error())}")
    elif config.has_project_file:
        success("`tycoon.yml` found.")
    else:
        error("`tycoon.yml` not found. Run `tycoon init` to create a new project.")


def _check_dbt_project():
    """Check if the dbt project exists, or report intentional skip."""
    project = config.project
    if project and project.stack.transformation == TransformationTool.none:
        info("dbt: skipped by choice (stack.transformation = none).")
        return

    if config.dbt_project_dir.exists() and (config.dbt_project_dir / "dbt_project.yml").exists():
        success("dbt project found.")
    else:
        warn(
            "dbt project not found. Run `tycoon init` to scaffold one, "
            "or point `dbt_project_dir` in tycoon.yml at an existing project."
        )


def _check_rill_project():
    """Check if the rill project exists, or report intentional skip."""
    project = config.project
    if project and project.stack.bi != BITool.rill:
        if project.stack.bi == BITool.none:
            info("Rill/BI: skipped by choice (stack.bi = none).")
        else:
            info(f"BI is {project.stack.bi.value} (not Rill); skipping Rill checks.")
        return

    if config.rill_dir.exists():
        success("Rill project found.")
    else:
        warn("Rill project not found. `tycoon data analyze --rill` will create it.")


def _motherduck_sign_in_files(home: Path) -> list[Path]:
    """Non-empty files under ``home`` where a MotherDuck sign-in may have been cached.

    DuckDB 1.5.4 opens a browser sign-in for ``md:`` even when one of these holds
    a valid token, so they never count as auth (#490). Doctor names them only to
    explain why a user who signed in once still has no token.
    """
    candidates = (
        home / ".duckdb" / "stored_tokens",
        home / ".duckdb" / "motherduck_token",
        home / ".config" / "motherduck" / "token",
        home / "Library" / "Application Support" / "motherduck" / "token",
    )
    found = []
    for candidate in candidates:
        try:
            if candidate.stat().st_size > 0:
                found.append(candidate)
        except OSError:
            continue
    return found


def _check_motherduck_auth(target: str, home: Path) -> None:
    """Report whether ``target`` has a token by the rule every MotherDuck command applies."""
    if has_motherduck_token(target):
        # An empty target carries no token, so this asks the environment alone.
        source = "env" if has_motherduck_token("") else "connection string"
        success(f"MotherDuck auth: token ({source}).")
        return
    sign_in_files = _motherduck_sign_in_files(home)
    if sign_in_files:
        cached = "~/" + sign_in_files[0].relative_to(home).as_posix()
        error(
            f"MotherDuck auth: no token. The sign-in cached at {cached} is not enough: "
            "DuckDB still opens a browser sign-in, and tycoon commands that open MotherDuck exit instead. "
            f"Export {TOKEN_ENV} and run again."
        )
        return
    error(f"MotherDuck auth: not configured. Export {TOKEN_ENV} (get one at https://app.motherduck.com/token).")


def _check_stack_config() -> None:
    """Stack-aware checks based on tycoon.yml stack configuration."""
    project = config.project
    if project is None:
        return

    stack = project.stack

    if stack.warehouse == WarehouseType.motherduck:
        _check_motherduck_auth(project.database.warehouse, Path.home())

    if stack.warehouse == WarehouseType.snowflake:
        missing = [v for v in ["SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD"] if not os.environ.get(v)]
        if missing:
            warn(f"Snowflake env vars not set: {', '.join(missing)}")
        else:
            success("Snowflake credentials found.")

    if stack.warehouse == WarehouseType.bigquery:
        if not os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") and not os.environ.get("BIGQUERY_PROJECT"):
            warn("No BigQuery credentials detected (GOOGLE_APPLICATION_CREDENTIALS or BIGQUERY_PROJECT).")
        else:
            success("BigQuery credentials found.")

    if stack.ingestion == IngestionTool.none:
        info("Ingestion: skipped by choice (stack.ingestion = none).")
    elif stack.ingestion == IngestionTool.fivetran:
        _check_fivetran_credentials(stack)
    elif not stack.ingestion_managed:
        info(f"Ingestion is managed externally by {stack.ingestion.value}. Skipping ingestion checks.")
    elif stack.ingestion == IngestionTool.dlt:
        try:
            import dlt  # noqa: F401

            success("dlt is installed.")
        except ImportError:
            error("dlt not found. Run: pip install 'dlt[duckdb]'")

    if stack.bi == BITool.rill and stack.bi_managed:
        if not config.rill_dir.exists():
            warn("Rill project not found. Run `tycoon data analyze` to scaffold dashboards.")
        else:
            success("Rill project found.")
    elif not stack.bi_managed and stack.bi != BITool.none:
        info(f"BI is managed externally by {stack.bi.value}. Skipping Rill checks.")

    if stack.transformation == TransformationTool.dbt and not stack.transformation_managed:
        dbt_dir = Path(project.dbt_project_dir)
        if not dbt_dir.is_absolute():
            dbt_dir = config.root / dbt_dir
        if dbt_dir.exists() and (dbt_dir / "dbt_project.yml").exists():
            success(f"External dbt project found at {project.dbt_project_dir}.")
        else:
            error(f"External dbt project not found at {project.dbt_project_dir}.")


def _check_dlt_state() -> None:
    """Report where dlt keeps each source's state, and what its next run carries over (gh-394)."""
    from tycoon.ingestion import pipeline_state as ps

    project = config.project
    if project is None or project.stack.ingestion != IngestionTool.dlt or not project.stack.ingestion_managed:
        return
    if not config.sources:
        info("dlt state: no sources registered yet.")
        return
    project_dir = ps.project_pipelines_dir(config.root)
    user_dir = ps.user_dlt_data_dir()
    if user_dir is not None:
        warn(
            f"dlt state: DLT_DATA_DIR is set to {user_dir}, so pipelines keep their state there instead of in "
            f"{project_dir}. Projects that share that directory share incremental state for same-named sources."
        )
        return
    write_error = ps.project_pipelines_write_error(config.root)
    if write_error is not None:
        warn(
            f"dlt state: couldn't write {ps.project_dlt_data_dir(config.root)} "
            f"({write_error.strerror or write_error}), so runs keep their dlt state in "
            f"{ps.shared_pipelines_dir()} as before. Projects that share that directory share incremental "
            "state for same-named sources. Set DLT_DATA_DIR to a writable directory to keep it per project."
        )
        return

    CarryOver = ps.CarryOver
    next_run = {
        CarryOver.COPY: "copy its state from",
        CarryOver.COPY_UNVERIFIED: "copy its state, unverified, from",
        CarryOver.RESTORE_FROM_DESTINATION: "restore its state from the raw database instead of copying",
        CarryOver.FRESH: "start fresh instead of copying",
    }
    shared = ps.shared_pipelines_dir()
    pending = False
    for name, source_config in config.sources.items():
        pipeline_name, dataset_name = ps.pipeline_identity(name, source_config.schema_name)
        try:
            if config.raw_is_motherduck:
                # Never connects: the plan rests on dlt's restore setting alone.
                plan = ps.plan_motherduck_carry_over(pipeline_name, project_dir, shared)
            else:
                plan = ps.plan_carry_over(pipeline_name, dataset_name, config.raw_db, project_dir, shared)
        except ps.StateCarryOverError as exc:
            pending = True
            warn(f"dlt state for '{name}': {exc}")
            continue
        if plan.action is CarryOver.NOT_NEEDED:
            continue
        pending = True
        report = warn if plan.action is CarryOver.COPY_UNVERIFIED else info
        report(
            f"dlt state for '{name}': the next run will {next_run[plan.action]} {plan.shared_dir}, because {plan.reason}."
        )
    if not pending:
        success(f"dlt state: kept per project in {project_dir}.")


def _check_fivetran_credentials(stack) -> None:
    """Validate Fivetran API creds + group_id can reach the API.

    Fires only when ``stack.ingestion = fivetran``. Doesn't pull
    connectors — just probes the group endpoint so we don't spam the
    API on every doctor run.
    """
    meta = stack.ingestion_metadata
    if meta is None:
        error("stack.ingestion is fivetran but stack.ingestion_metadata is missing. Add api_key, api_secret, group_id.")
        return

    if not (meta.api_key and meta.api_secret and meta.group_id):
        error("Fivetran credentials incomplete: need api_key, api_secret, group_id.")
        return

    try:
        from tycoon.ingestion.fivetran_client import build_client_from_config
    except ImportError as exc:  # pragma: no cover — defensive
        warn(f"Fivetran client not importable: {exc}")
        return

    try:
        with build_client_from_config(meta) as client:
            if client.verify_credentials():
                success(f"Fivetran auth OK (group_id={meta.group_id}).")
            else:
                error(
                    f"Fivetran auth failed for group_id={meta.group_id}. "
                    "Check api_key/api_secret and that the group exists."
                )
    except Exception as exc:
        warn(f"Fivetran probe raised unexpectedly: {exc}")


def _check_dbt_profile() -> None:
    """Resolve + validate the active dbt profile, non-fatal."""
    project = config.project
    if project is None:
        return
    if project.stack.transformation == TransformationTool.none:
        info("dbt profile: skipped (stack.transformation = none).")
        return
    if not config.dbt_project_dir.exists():
        info("dbt profile: skipped (dbt project directory missing).")
        return

    from tycoon.commands.profiles import run_profile_checks

    # run_profile_checks returns 0/1 but emits its own success/warn/error
    # rows — we don't bubble the rc since doctor stays non-fatal overall.
    try:
        run_profile_checks()
    except Exception as exc:  # defensive: bad YAML shouldn't kill doctor
        warn(f"dbt profile check raised unexpectedly: {exc}")

    try:
        _check_warehouse_directory(project)
    except (
        OSError,
        ValueError,
        TypeError,
        RuntimeError,
    ) as exc:  # unreadable or oddly shaped profiles.yml, unknown ~user
        warn(f"Warehouse directory check could not run: {escape(str(exc))}")


def _local_duckdb_file(raw_target: dict) -> Path | None:
    """The local DuckDB file a dbt-duckdb target's ``path`` opens, or ``None``.

    A relative ``path`` resolves against the dbt project directory, where dbt runs.
    MotherDuck, ``:memory:``, URL schemes, unrendered Jinja and targets with no
    ``path`` have no local file.
    """
    if raw_target.get("type") != "duckdb":
        return None
    path = raw_target.get("path")
    if not isinstance(path, str) or not path.strip():
        return None
    if is_motherduck(path) or path.startswith(":memory:") or "://" in path or "{{" in path or "{%" in path:
        return None
    resolved = Path(path).expanduser()
    return resolved if resolved.is_absolute() else config.dbt_project_dir / resolved


def _check_warehouse_directory(project) -> None:
    """Warn when the directory of the profile target's local DuckDB file is missing.

    DuckDB does not create it, so dbt fails to open the file on a fresh clone.
    """
    resolved = resolve_profile(
        project_root=config.root,
        dbt_project_dir=config.dbt_project_dir,
        project_dbt_profiles_dir=project.dbt_profiles_dir,
        project_dbt_profile=project.dbt_profile,
        project_dbt_target=project.dbt_target,
    )
    if resolved is None:
        return
    db_file = _local_duckdb_file(resolved.raw_target)
    if db_file is None or db_file.parent.exists():
        return
    directory = escape(os.path.normpath(db_file.parent))
    warn(
        f"Warehouse directory: {directory} does not exist, so dbt can't open "
        f"{escape(db_file.name)}. `tycoon data transform run` creates it; or run mkdir -p {directory}."
    )


def _check_osi() -> None:
    """Validate generated OSI YAML if present. Skips silently when absent."""
    project = config.project
    if project is None:
        return
    if project.stack.transformation == TransformationTool.none:
        return

    from tycoon.commands.semantics import run_osi_check

    try:
        run_osi_check()
    except Exception as exc:
        warn(f"OSI check raised unexpectedly: {exc}")


def _check_layer_coverage() -> None:
    """Every registered source should have at least one staging model.

    Non-fatal: emits ``success`` for healthy projects and ``warn`` listing
    any uncovered sources. Skips silently when ``transformation: none``
    or when the dbt manifest hasn't been compiled yet (the user gets a
    clearer signal from the dbt-project / observability checks).
    """
    project = config.project
    if project is None:
        return
    if project.stack.transformation == TransformationTool.none:
        return
    if not project.sources:
        return

    from tycoon.layers import load_manifest, sources_without_staging

    manifest = load_manifest(config.dbt_project_dir)
    if manifest is None:
        # Don't double-report — the dbt-project / observability rows
        # already nudge the user toward `tycoon data transform run`.
        return

    uncovered = sources_without_staging(project.sources, manifest)
    if not uncovered:
        success(f"Layer coverage: every source ({len(project.sources)}) has at least one staging model.")
        return

    warn(
        "Layer coverage: no staging model found for source(s): "
        + ", ".join(uncovered)
        + ". Scaffold with `tycoon data analyze <source>` or write "
        "models under `<dbt_project>/models/staging/`."
    )


def _check_observability() -> None:
    """Report whether run-history capture has fired at least once.

    Useful first-time diagnosis of "why are my dashboards empty?" — if
    the metadata DB doesn't exist or is empty, dlt/dbt have not yet
    triggered the capture hooks.
    """
    from tycoon.observability import has_any_observability_data, metadata_db_path

    meta = metadata_db_path(config.root)
    if not meta.exists():
        info(
            "Observability: metadata DB not yet created — "
            "run `tycoon data sources run` or `tycoon data transform run` to "
            "start capturing history."
        )
        return

    try:
        has_dlt, has_dbt = has_any_observability_data(meta)
    except Exception as exc:
        warn(f"Observability: metadata DB present but unreadable ({exc}).")
        return

    if not (has_dlt or has_dbt):
        info(
            "Observability: metadata DB exists but no runs captured yet — "
            "run `tycoon data sources run` or `tycoon data transform run`."
        )
        return

    import duckdb

    con = duckdb.connect(str(meta), read_only=True)
    try:
        dlt_count = 0
        dbt_count = 0
        if has_dlt:
            row = con.execute("SELECT count(*) FROM dlt_runs").fetchone()
            dlt_count = row[0] if row else 0
        if has_dbt:
            row = con.execute("SELECT count(*) FROM dbt_runs").fetchone()
            dbt_count = row[0] if row else 0
    finally:
        con.close()

    success(
        f"Observability: {dlt_count} dlt load(s), {dbt_count} dbt run(s) captured. View with `tycoon data history`."
    )


def _check_schedules() -> None:
    """Report installed tycoon schedules (#48). Environment-level, per-user."""
    from tycoon import schedule as sched

    try:
        names = sched.list_schedules()
    except OSError as exc:
        warn(f"Schedules: could not enumerate ({type(exc).__name__}: {escape(str(exc))}).")
        return
    if not names:
        info("Schedules: none installed.")
        return
    success(
        f"Schedules: {len(names)} installed ({', '.join(names)}). Inspect a run with `tycoon schedule status <name>`."
    )


def doctor_cmd(
    fix: bool = typer.Option(
        False,
        "--fix",
        help=(
            "Attempt to repair fixable problems. Currently: when the Python "
            "interpreter is out of range, build a project-local `.venv` on a "
            "supported interpreter (via uv) for you to activate."
        ),
    ),
) -> None:
    """Check the environment for potential issues."""
    header("Tycoon Doctor")

    with console.status("[bold green]Running checks...[/bold green]"):
        console.print(Panel("Checking Python interpreter...", expand=False))
        python_ok = _check_python_version()

        if config.has_project_file:
            console.print(Panel("Checking project environment...", expand=False))
            _check_project_venv()

        console.print(Panel("Checking scheduled runs...", expand=False))
        _check_schedules()

        console.print(Panel("Checking for tycoon.yml...", expand=False))
        _check_tycoon_yml()

        if config.load_error is None:
            console.print(Panel("Checking for dbt project...", expand=False))
            _check_dbt_project()

            console.print(Panel("Checking for Rill project...", expand=False))
            _check_rill_project()
        else:
            info("dbt and Rill project checks skipped until tycoon.yml is valid.")

        if config.has_project_file:
            console.print(Panel("Checking stack configuration...", expand=False))
            _check_stack_config()

            console.print(Panel("Checking dlt state...", expand=False))
            _check_dlt_state()

            console.print(Panel("Checking dbt profile...", expand=False))
            _check_dbt_profile()

            console.print(Panel("Checking OSI semantic layer...", expand=False))
            _check_osi()

            console.print(Panel("Checking layer coverage...", expand=False))
            _check_layer_coverage()

            console.print(Panel("Checking observability...", expand=False))
            _check_observability()

    info("All checks complete.")

    if fix and (not python_ok or config.load_error is not None):
        _fix_python_env()
