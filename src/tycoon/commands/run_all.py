"""tycoon data run-all — ingest all sources then build dbt models."""

from __future__ import annotations

import time
from typing import Annotated

import typer
from rich.markup import escape

from tycoon.config import load_config, redact_secrets
from tycoon.core.errors import DbtProfileInvalid
from tycoon.core.metadata import MetadataLocation
from tycoon.dbt_profiles import ProfileOverrides, motherduck_locations_without_token, resolve_profile
from tycoon.motherduck import missing_token_message
from tycoon.services.dbt_target import prepare_dbt_target
from tycoon.utils.console import console, error, header, info, next_steps, success, warn


def run_all_cmd(
    max_records: Annotated[
        int | None,
        typer.Option(
            "--max-records",
            "-n",
            min=0,
            help="Cap records fetched per resource (useful for testing).",
            show_default=False,
        ),
    ] = None,
    skip_ingest: Annotated[
        bool,
        typer.Option("--skip-ingest", help="Skip ingestion and only run dbt build."),
    ] = False,
    skip_transform: Annotated[
        bool,
        typer.Option("--skip-transform", help="Skip dbt build and only run ingestion."),
    ] = False,
    target: Annotated[
        str,
        typer.Option("--target", "-t", help="dbt target profile."),
    ] = "dev",
    notify: Annotated[
        bool,
        typer.Option(
            "--notify",
            help=(
                "Send a webhook notification on completion (success/failure). "
                "Requires $TYCOON_NOTIFY_WEBHOOK_URL; see `tycoon notify`."
            ),
        ),
    ] = False,
    fail_on_empty: Annotated[
        bool,
        typer.Option(
            "--fail-on-empty",
            help=(
                "Exit non-zero, and record the run as failed, when a local glob "
                "matches no files or a replace load brings in zero rows."
            ),
        ),
    ] = False,
) -> None:
    """Ingest all registered sources then run dbt build."""
    cfg = load_config()
    if not cfg.has_project_file:
        error("No tycoon.yml found. Run [bold]tycoon init[/bold] first.")
        raise typer.Exit(1)

    start = time.time()
    header("Run All")

    def _emit(severity: str, message: str, **fields: str) -> None:
        """Best-effort webhook notification, gated by --notify and notify.severities."""
        if not notify:
            return
        from tycoon import notify as notify_mod

        project = cfg.project
        prefs = project.notify if project is not None else None
        allowed = prefs.severities if prefs is not None else ["success", "error"]
        if severity not in allowed:
            return
        label = prefs.label if prefs is not None else None
        if notify_mod.webhook_url() is None:
            warn(f"--notify set but ${notify_mod.WEBHOOK_ENV_VAR} is not configured — skipping notification.")
            return
        if not notify_mod.send(severity, message, fields or None, label=label):
            warn("Notification failed to send (continuing).")

    # 1. Ingest
    if not skip_ingest:
        from tycoon.ingestion.runner import run_source as _run_source

        sources = cfg.sources
        if not sources:
            error("No sources registered. Run [bold]tycoon data sources add[/bold] first.")
            raise typer.Exit(1)

        cfg.ensure_data_dir()
        total = len(sources)
        info(f"Ingesting {total} source{'s' if total != 1 else ''}...")
        if max_records is not None:
            info(f"Record cap: {max_records:,} per resource")

        for i, (name, source_config) in enumerate(sources.items(), 1):
            console.rule(f"[bold cyan]{i}/{total} — {name}")
            try:
                _pipeline, load_info = _run_source(
                    name=name,
                    source_config=source_config,
                    raw_db_path=cfg.raw_target,
                    max_records=max_records,
                    fail_on_empty=fail_on_empty,
                )
                if load_info is None:
                    info(f"{name}: nothing to load. No tables were changed.")
                else:
                    success(f"{name}: {load_info}")
            except Exception as exc:
                message = redact_secrets(str(exc))
                error(f"{name} failed: {escape(message)}")
                _emit("error", f"run-all failed during ingest of '{name}'", stage="ingest", error=message[:300])
                raise typer.Exit(1) from exc
    else:
        info("Skipping ingestion (--skip-ingest)")

    # 2. Transform
    if not skip_transform:
        from tycoon.commands.transform import _capture_dbt_and_refresh_safe, _dbt_executable

        try:
            dbt = _dbt_executable()
        except typer.Exit:
            _emit("error", "run-all failed: dbt not found", stage="transform")
            raise

        project_dir = cfg.dbt_project_dir
        if not project_dir.exists():
            warn(f"dbt project not found at {project_dir} — skipping transform.")
        else:
            import subprocess

            # dbt runs with --profiles-dir <dbt project>, so a profile found anywhere else is not the one it reads.
            try:
                resolved = resolve_profile(
                    project_root=cfg.root,
                    dbt_project_dir=project_dir,
                    overrides=ProfileOverrides(profiles_dir=project_dir, target=target),
                )
            except DbtProfileInvalid as exc:
                if (project_dir / "profiles.yml").exists():
                    error(escape(f"{exc} {exc.fix}" if exc.fix else str(exc)))
                    _emit("error", "run-all failed: the dbt profile is invalid", stage="transform")
                    raise typer.Exit(1) from None
                resolved = None
            raw_target = (
                resolved.raw_target
                if resolved is not None and resolved.profiles_yml.parent.resolve() == project_dir.resolve()
                else {}
            )
            missing = motherduck_locations_without_token(raw_target)
            if missing:
                error(missing_token_message(missing[0]))
                _emit("error", "run-all failed: no MotherDuck token for dbt", stage="transform")
                raise typer.Exit(1)
            setup = prepare_dbt_target(
                raw_target, dbt_project_dir=project_dir, metadata=MetadataLocation.default(cfg.root)
            )
            for problem in setup.problems:
                warn(escape(problem))
            for created in setup.created:
                info(escape(created))

            console.rule("[bold cyan]dbt build")
            cmd = [dbt, "build", "--target", target, "--profiles-dir", str(project_dir)]
            console.print(f"[dim]Running: {' '.join(cmd)}[/dim]")
            started_at = time.time()
            result = subprocess.run(cmd, cwd=project_dir)
            _capture_dbt_and_refresh_safe("build", started_at=started_at, exit_code=result.returncode, target=target)
            if result.returncode != 0:
                error(f"dbt build failed (exit {result.returncode}).")
                _emit("error", "run-all failed during dbt build", stage="transform", exit_code=str(result.returncode))
                raise typer.Exit(result.returncode)
            success("dbt build complete.")
    else:
        info("Skipping transform (--skip-transform)")

    elapsed = time.time() - start
    console.rule("[bold green]Done")
    success(f"Finished in {elapsed:.1f}s")
    _emit("success", "run-all complete", elapsed=f"{elapsed:.1f}s", sources=str(len(cfg.sources)))
    next_steps(
        ("tycoon data status", "check source freshness and row counts"),
        ("tycoon start --only rill", "explore results in Rill"),
    )
