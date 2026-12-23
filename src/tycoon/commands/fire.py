"""tycoon fire / firehouse: CLI views of the city's fire-and-response system.

These commands show the same failures the 3D city renders, as text, so a user
can check what is failing without opening the browser. What counts as a fire,
and where the answer comes from, is decided in ``tycoon.services.findings``;
this module parses flags and prints.

A truck restates a measured, unresolved fact: a problem is awaiting response,
never that a fix is running. A model that failed to build is not a fire, so
these commands point at ``tycoon data history`` for those instead of
reporting the build as healthy.

Three views:

* ``tycoon fire``:            failing tests now (each test's newest result)
* ``tycoon fire --run <id>``: failing tests in one run (replay)
* ``tycoon firehouse``:       dispatch stats: trucks on duty
"""

from __future__ import annotations

import typer
from rich.markup import escape
from rich.table import Table

from tycoon.config import TycoonConfig, load_config
from tycoon.core.errors import MetadataStoreMissing
from tycoon.services.findings import Finding, resolve_run, run_findings, standing_findings
from tycoon.utils.console import console, error, header, info, warn


def _require_project() -> TycoonConfig:
    # load_config() is still the only place that checks tycoon.yml's
    # schema_version (warns when older, exits when newer). #638 moves that
    # check into the CLI's project guard; until then fire keeps calling it.
    cfg = load_config()
    if not cfg.has_project_file:
        error("No tycoon.yml found. Run [bold]tycoon init[/bold] first.")
        raise typer.Exit(1)
    return cfg


def _print_fires(fires: tuple[Finding, ...]) -> None:
    table = Table(show_header=True, header_style="bold red")
    table.add_column("Test", style="bold")
    table.add_column("Status")
    for finding in fires:
        table.add_row(finding.test, f"[red]{finding.status}[/red]")
    console.print(table)
    console.print()


def _report_model_errors(models_errored: int, scope: str) -> None:
    """Point at run history when models failed: the fire view never shows them."""
    if models_errored:
        warn(
            f"{models_errored} model(s) failed to build {scope}. "
            "Model failures are not fires; see [bold]tycoon data history[/bold]."
        )


def fire(
    run: str | None = typer.Option(
        None,
        "--run",
        "-r",
        help="Show failing tests in one run. Takes a run id (or prefix) from tycoon data history or from this command.",
    ),
) -> None:
    """Show failing tests, the fires in the 3D city.

    Without --run, each test counts by its newest result across all captured
    runs, so a later run that ran no tests (dbt run) leaves earlier failures
    standing. This matches the city.

    Models that failed to build are not fires; when there are any, the output
    says so and points at tycoon data history.
    """
    cfg = _require_project()
    header("Fires")

    if run:
        try:
            matches = resolve_run(cfg, run)
        except MetadataStoreMissing:
            info("No metadata database found. Run [bold]tycoon data transform run[/bold] to capture run history.")
            return
        if len(matches) > 1:
            shown = ", ".join(m[:12] for m in matches[:5])
            error(f"'{escape(run)}' matches {len(matches)} runs ({shown}). Use a longer prefix.")
            raise typer.Exit(1)
        if not matches:
            info(f"No run found matching '{escape(run)}'. List runs with [bold]tycoon data history[/bold].")
            return
        invocation_id = matches[0]
        findings = run_findings(cfg, invocation_id)
        info(f"Run: dbt {escape(findings.command or 'dbt')} ({invocation_id[:8]})")
        if findings.fires:
            _print_fires(findings.fires)
            info(f"[red]{len(findings.fires)}[/red] failing test(s) in this run.")
            info("The run replay in the 3D city shows these same buildings burning.")
        else:
            info("No failing tests in this run.")
        _report_model_errors(findings.models_errored, "in this run")
        return

    findings = standing_findings(cfg)
    if findings is None or not findings.fires:
        info("No failing tests.")
    else:
        _print_fires(findings.fires)
        info(f"[red]{len(findings.fires)}[/red] failing test(s).")
        info("Each is a building on fire in the 3D city, with a truck awaiting response, not being fixed.")
    if findings is not None:
        _report_model_errors(findings.models_errored, "in their latest run")


def firehouse() -> None:
    """Count fire trucks on duty: one per failing test.

    Counts the same failing tests as tycoon fire (each test's newest result).
    In the 3D city each one sends a fire truck from the firehouse; a truck
    means a problem awaits a response, never that a fix is running.
    """
    cfg = _require_project()
    header("Firehouse")

    findings = standing_findings(cfg)
    if findings is None:
        info("No data available. Run [bold]tycoon data transform run[/bold] to capture a run.")
        return

    table = Table(show_header=True, header_style="bold cyan")
    table.add_column("Metric")
    table.add_column("Count", justify="right")
    table.add_row("Fire trucks on duty (one per failing test)", str(len(findings.fires)))
    console.print(table)
    console.print()
    info("A vehicle on the street means a problem is awaiting response, never that a fix is running.")
    _report_model_errors(findings.models_errored, "in their latest run")
