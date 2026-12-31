"""tycoon data analyze — auto-scaffold dbt staging models."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import click
import typer
from rich.markup import escape

from tycoon.config import TycoonConfig, load_config
from tycoon.core.destination import Destination
from tycoon.core.errors import DestinationError, DestinationUnavailable
from tycoon.core.motherduck import display_target
from tycoon.destinations import build_destination
from tycoon.motherduck import require_motherduck_token
from tycoon.utils.console import error, header, info, success, warn


def analyze_cmd(
    source_name: Annotated[
        str | None,
        typer.Argument(help="Name of the registered source to analyze. With --rill, a dbt model also works."),
    ] = None,
    no_dbt: Annotated[
        bool,
        typer.Option(
            "--no-dbt",
            help="Skip dbt staging model generation.",
        ),
    ] = False,
    build: Annotated[
        bool,
        typer.Option(
            "--build",
            help="Run dbt build on the generated staging models after scaffolding.",
        ),
    ] = False,
    rill: Annotated[
        bool,
        typer.Option(
            "--rill",
            help=(
                "Generate Rill sources, metrics views, and explore dashboards "
                "for the source, or for one dbt model when you name a model instead "
                "(exports to Parquet, uses local_file connector)."
            ),
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help=(
                "Overwrite hand-edited staging files (those whose tycoon "
                "sentinel has been removed), or a dbt model's existing Rill "
                "files. Without --force, such files are skipped with a warning."
            ),
        ),
    ] = False,
    all_sources: Annotated[
        bool,
        typer.Option(
            "--all",
            help=(
                "Analyze every registered source. A local raw database "
                "file that doesn't exist yet is skipped with a warning "
                "rather than failing the run. Mutually exclusive with the "
                "source-name argument."
            ),
        ),
    ] = False,
) -> None:
    """Auto-scaffold dbt staging models for a registered source.

    Introspects the raw database (a local DuckDB file or MotherDuck) for the
    given source, generates dbt staging models, then optionally builds the
    staging layer with dbt.
    """
    from tycoon.scaffolding.dbt_generator import generate_staging_models

    # 1. Verify tycoon.yml exists
    cfg = load_config()
    if not cfg.has_project_file:
        error("No tycoon.yml found. Run 'tycoon init' first.")
        raise typer.Exit(1)

    raw = build_destination(cfg.raw_target)
    if rill and raw.kind == "motherduck":
        error(
            "data analyze --rill exports the raw tables from a local DuckDB file, and database.raw is MotherDuck. "
            "Run it without --rill to scaffold the dbt staging models."
        )
        raise typer.Exit(1)
    require_motherduck_token(raw.target)

    # 2. Resolve which source(s) we're analyzing.
    sources = cfg.sources
    if all_sources:
        if source_name:
            error("Pass either a source name or --all, not both.")
            raise typer.Exit(1)
        if not sources:
            error("No sources registered in tycoon.yml. Run 'tycoon data sources add' first.")
            raise typer.Exit(1)
        _analyze_all(cfg=cfg, raw=raw, force=force, no_dbt=no_dbt, rill=rill, build=build)
        return

    if not source_name:
        if not sources:
            error("No sources found in tycoon.yml. Run 'tycoon sources add' first.")
            raise typer.Exit(1)
        source_name = typer.prompt(
            "Choose a source to analyze",
            type=click.Choice(list(sources.keys())),
            show_choices=True,
        )

    if source_name not in sources and rill:
        if build:
            warn("--build has no effect on a dbt model: this only writes Rill files.")
        _analyze_mart(cfg, source_name, force=force)
        return

    if source_name not in sources:
        error(f"Source '{source_name}' not found in tycoon.yml. Available: {', '.join(sources.keys()) or '(none)'}")
        raise typer.Exit(1)

    source_cfg = sources[source_name]
    schema_name = source_cfg.schema_name

    header(f"Analyzing: {source_name}")
    info(f"Schema: {schema_name}")

    # 3. Verify raw database exists and has data for this schema
    raw_location = display_target(raw.target)
    try:
        schema_tables = raw.list_tables(schema_name)
    except DestinationUnavailable as exc:
        error(f"Raw database not found at {raw_location}. Run 'tycoon data sources run {source_name}' first.")
        raise typer.Exit(1) from exc
    except DestinationError as exc:
        _report_destination_error(exc)
        raise typer.Exit(1) from exc
    if not schema_tables:
        error(
            f"No tables found for schema '{schema_name}' in {raw_location}. "
            f"Run 'tycoon data sources run {source_name}' first."
        )
        raise typer.Exit(1)

    info(f"Found {len(schema_tables)} table(s) in schema '{schema_name}'")

    already_referenced = False
    if not force and cfg.dbt_project_dir.exists():
        from tycoon.commands.sources import _source_already_referenced

        already_referenced = _source_already_referenced(cfg.dbt_project_dir, source_name)

    all_generated: list[str] = []

    # 4. Generate dbt staging models
    #
    # The already-referenced check only skips this step, not the whole
    # command: --rill (step 5) and --build must still run on a source that
    # already has staging models, otherwise "analyze <source> --rill" on an
    # already-scaffolded source silently generates no dashboards, and the
    # only escape (--force) would also overwrite the existing dbt files.
    if not no_dbt and already_referenced:
        info(f"'{source_name}' is already referenced by an existing dbt model. Skipping dbt scaffolding.")
        info("Pass --force to scaffold anyway.")
    elif not no_dbt:
        info("Generating dbt staging models...")
        staging_dir = cfg.dbt_project_dir / "models" / "staging" / source_name
        try:
            result = generate_staging_models(
                raw_db_path=raw,
                schema_name=schema_name,
                source_name=source_name,
                output_dir=staging_dir,
                force=force,
            )
            all_generated.extend(result.generated)
            if result.generated:
                success(f"Generated {len(result.generated)} dbt file(s) in {staging_dir}")
                for f in result.generated:
                    info(f"  {Path(f).name}")
            elif not result.skipped:
                warn("No dbt staging models generated (no eligible tables found).")
            if result.skipped:
                warn(
                    f"Skipped {len(result.skipped)} hand-edited file(s) "
                    f"(sentinel removed). Re-run with --force to overwrite:"
                )
                for f in result.skipped:
                    warn(f"  {Path(f).name}")
        except Exception as exc:
            error(f"dbt generation failed: {exc}")
            raise typer.Exit(1) from exc
    else:
        info("Skipping dbt staging model generation (--no-dbt)")

    # 5. Generate Rill dashboards (opt-in via --rill)
    if rill:
        from tycoon.scaffolding.rill_generator import generate_rill_config
        from tycoon.scaffolding.templates import scaffold_rill_dir

        rill_dir = cfg.rill_dir
        if not rill_dir.exists():
            info(f"Rill project not found; scaffolding at {rill_dir}")
            scaffold_rill_dir(rill_dir)

        info("Generating Rill sources, metrics views, and dashboards...")
        try:
            rill_files = generate_rill_config(
                raw_db_path=cfg.raw_db,
                schema_name=schema_name,
                source_name=source_name,
                output_dir=rill_dir,
            )
            all_generated.extend(rill_files)
            if rill_files:
                success(f"Generated {len(rill_files)} Rill file(s) in {rill_dir}")
                for f in rill_files:
                    info(f"  {f}")
            else:
                warn("No Rill files generated (no eligible tables found).")
        except Exception as exc:
            error(f"Rill generation failed: {exc}")
            raise typer.Exit(1) from exc
    else:
        info("Skipping Rill dashboard generation (pass --rill to enable)")

    # 6. Print summary
    from tycoon.utils.console import console

    console.print()
    success(f"Explore scaffolding complete — {len(all_generated)} file(s) generated for source '{source_name}'")
    # 7. Optionally run dbt build — route through transform's _run_dbt so
    # profile resolution honors tycoon.yml + $DBT_PROFILES_DIR + ~/.dbt
    # exactly like a standalone `tycoon data transform build`.
    if build:
        if no_dbt:
            warn("--build has no effect when --no-dbt is set.")
        else:
            from tycoon.commands.transform import _run_dbt

            info("Running dbt build --select staging...")
            rc = _run_dbt(
                "build",
                profile=None,
                profiles_dir=None,
                target=None,
                select="staging",
                full_refresh=False,
            )
            if rc != 0:
                error("dbt build failed. Check the dbt logs above for details.")
                raise typer.Exit(rc)
            success("dbt build completed successfully.")


def _analyze_all(*, cfg: TycoonConfig, raw: Destination, force: bool, no_dbt: bool, rill: bool, build: bool) -> None:
    """Iterate every registered source and analyze each.

    Soft-skips sources whose raw DB doesn't exist yet. ``--rill`` and
    ``--build`` apply per-source. Single summary at the end.
    """
    from tycoon.scaffolding.dbt_generator import generate_staging_models

    sources = cfg.sources
    header(f"Analyzing all sources ({len(sources)})")
    try:
        raw.list_tables()
        raw_found = True
    except DestinationUnavailable:
        raw_found = False
    except DestinationError as exc:
        _report_destination_error(exc)
        raise typer.Exit(1) from exc

    total_generated: list[str] = []
    total_skipped: list[str] = []
    skipped_sources: list[str] = []

    for src_name, src_cfg in sources.items():
        info(f"  → {src_name} (schema: {src_cfg.schema_name})")
        if not raw_found:
            warn(
                f"    Skipping {src_name} — raw DB not found at {display_target(raw.target)}. "
                f"(run `tycoon data sources run {src_name}` first)"
            )
            skipped_sources.append(src_name)
            continue

        if no_dbt:
            continue

        staging_dir = cfg.dbt_project_dir / "models" / "staging" / src_name
        try:
            result = generate_staging_models(
                raw_db_path=raw,
                schema_name=src_cfg.schema_name,
                source_name=src_name,
                output_dir=staging_dir,
                force=force,
            )
        except Exception as exc:
            warn(f"    {src_name}: generation failed — {exc}")
            skipped_sources.append(src_name)
            continue

        total_generated.extend(result.generated)
        total_skipped.extend(result.skipped)
        if result.generated:
            success(f"    Generated {len(result.generated)} dbt file(s)")
        elif not result.skipped:
            warn(f"    No staging models generated for {src_name} (no eligible tables).")

    success(
        f"Analyzed {len(sources) - len(skipped_sources)} of {len(sources)} sources, "
        f"generated {len(total_generated)} dbt file(s) total"
    )
    if total_skipped:
        warn(f"Skipped {len(total_skipped)} hand-edited file(s) (sentinel removed). Re-run with --force to overwrite.")

    # Note: --rill and --build aren't yet wired for --all to keep the
    # initial surface small. File a follow-up issue if needed.
    if rill or build:
        warn("--rill and --build are not yet supported with --all; skipped.")


def _analyze_mart(cfg: TycoonConfig, name: str, *, force: bool) -> None:
    """Generate a Rill dashboard for one model in the local warehouse."""
    import duckdb

    from tycoon.scaffolding.mart_dashboards import MartNotFound, RillNameTaken, generate_mart_dashboard
    from tycoon.scaffolding.templates import scaffold_rill_dir

    header(f"Analyzing: {name}")
    warehouse = cfg.local_db
    if warehouse is None:
        error(
            f"'{name}' isn't a registered source, and dashboards for dbt models need a local DuckDB warehouse. "
            "This project's warehouse is MotherDuck."
        )
        raise typer.Exit(1)
    if not warehouse.exists():
        error(
            f"'{escape(name)}' isn't a registered source, and there is no warehouse at {escape(str(warehouse))} to look "
            "for a dbt model in. Run `tycoon data transform run` first."
        )
        raise typer.Exit(1)

    scaffold_rill_dir(cfg.rill_dir)
    raw = None if cfg.raw_is_motherduck else cfg.raw_db
    try:
        result = generate_mart_dashboard(warehouse, name, cfg.rill_dir, raw=raw, force=force)
    except MartNotFound as exc:
        error(escape(exc.message))
        info(f"Registered sources: {', '.join(cfg.sources) or '(none)'}. `tycoon data schema` lists the dbt models.")
        raise typer.Exit(1) from exc
    except RillNameTaken as exc:
        error(escape(exc.message))
        raise typer.Exit(1) from exc
    except (duckdb.Error, OSError) as exc:
        error(f"Could not export '{escape(name)}' for Rill: {escape(str(exc))}")
        raise typer.Exit(1) from exc

    for path in result.written:
        info(f"  {path.relative_to(cfg.rill_dir)}")
    if result.kept:
        kept = ", ".join(str(path.relative_to(cfg.rill_dir)) for path in result.kept)
        warn(f"Kept {len(result.kept)} existing file(s): {kept}. Re-run with --force to overwrite.")
    success(f"Dashboard ready for '{name}'. `tycoon data transform run` and `tycoon data run-all` refresh its data.")


def _report_destination_error(exc: DestinationError) -> None:
    error(escape(exc.message))
    if exc.fix:
        info(escape(exc.fix))
