"""tycoon data layers: CLI view of the layered architecture with vendor info.

This command mirrors the **same data** the 3D city renders (via city.json)
but presents it in text form. It shows every classified object with its
layer (source → staging → intermediate → marts) and its vendor (dlt,
fivetran, dbt), so a user can inspect the architecture without opening
the browser.

The existing ``tycoon data status`` command shows a **layered health view**
but does not distinguish vendors in the dbt-side panels. This command fills
that gap: every object is tagged with who created it, and sources are
grouped by vendor (dlt vs. fivetran) in the Sources panel.
"""

from __future__ import annotations

import datetime
import warnings
from pathlib import Path

import duckdb
import typer
from rich.panel import Panel
from rich.table import Table

from tycoon.config import load_config
from tycoon.deprecation import TycoonWarning
from tycoon.layers import (
    Layer,
    LayerClassification,
    Vendor,
    classify_dbt_models,
    classify_dlt_sources,
    classify_fivetran_sources,
    filter_by_layer,
    load_manifest,
)
from tycoon.observability import metadata_db_path
from tycoon.observability.dbt_builds import model_builds
from tycoon.project import TransformationTool
from tycoon.utils.console import console, error, header, info
from tycoon.utils.timefmt import freshness_label, local_timestamp

# ---------------------------------------------------------------------------
# Helpers: data loading
# ---------------------------------------------------------------------------


def _sources_from_backend(metadata_db: Path) -> dict[str, dict]:
    """Read per-source last-sync and row counts from the events backend.

    Returns ``{source_id: {"last_sync": datetime, "rows": {table: count}}}``.
    Returns an empty dict when there is no history to read: no file, or a
    legacy file without an events table. A file that exists but can't be read
    (corrupt, locked) also yields an empty dict, with a warning that names the
    cause.
    """
    if not metadata_db.exists():
        return {}
    from tycoon.core.events import RunCompleted
    from tycoon.core.metadata import EventFilter
    from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend

    try:
        with DuckDBFileBackend(metadata_db, read_only=True) as b:
            events = b.query_events(EventFilter(event_type="run_completed"))
    except duckdb.CatalogException:
        return {}
    except (duckdb.Error, OSError) as exc:
        warnings.warn(
            f"Could not read the run history in {metadata_db} ({type(exc).__name__}: {exc}); "
            "the Sources panel shows no syncs.",
            TycoonWarning,
            stacklevel=2,
        )
        return {}

    result: dict[str, dict] = {}
    for e in events:
        if not isinstance(e, RunCompleted):
            continue
        entry = result.setdefault(e.source_id, {"last_sync": None, "rows": {}, "runs": 0})
        entry["runs"] += 1
        if entry["last_sync"] is None or e.timestamp > entry["last_sync"]:
            entry["last_sync"] = e.timestamp
            entry["rows"] = dict(e.rows_loaded or {})
    return result


_STATUS_STYLES = {"success": "green", "error": "red", "skipped": "yellow"}


# ---------------------------------------------------------------------------
# Command
# ---------------------------------------------------------------------------


def layers() -> None:
    """Show the layered architecture with vendor info.

    Layers are the city's RINGS: marts build downtown against the civic
    core, intermediate and staging ring outward from it, and sources sit on
    the outskirts. (Districts are a different thing on the map: one plate
    per schema.) This command lists the same objects ring by ring and adds
    the vendor each one comes from: dlt sources, Fivetran connectors, and
    dbt models.

    This is the **same data** the 3D city renders; the CLI and the city
    show the same architecture, just in different formats.
    """
    cfg = load_config()
    if not cfg.has_project_file:
        error("No tycoon.yml found. Run [bold]tycoon init[/bold] first.")
        raise typer.Exit(1)

    project = cfg.project
    assert project is not None  # narrowed by has_project_file

    header("Layers")
    metadata_db = metadata_db_path(cfg.root)

    # ---- Sources panel (dlt + Fivetran unified with vendor) ----
    dlt_sources = classify_dlt_sources(project.sources)
    fivetran_sources: list[LayerClassification] = []
    if project.stack.ingestion.value == "fivetran":
        from tycoon.ingestion.fivetran_sync import latest_connector_snapshot

        try:
            fivetran_sources = classify_fivetran_sources(latest_connector_snapshot(metadata_db))
        except duckdb.CatalogException:
            fivetran_sources = []
        except (duckdb.Error, OSError) as exc:
            warnings.warn(
                f"Could not read the Fivetran connector snapshot in {metadata_db} ({type(exc).__name__}: {exc}); "
                "the Sources panel shows no Fivetran connectors.",
                TycoonWarning,
                stacklevel=2,
            )
            fivetran_sources = []

    _render_sources_panel([*dlt_sources, *fivetran_sources], metadata_db=metadata_db)

    # ---- dbt-side layers ----
    if project.stack.transformation == TransformationTool.none:
        console.print()
        info(
            "No dbt project; set up via [bold]tycoon register dbt[/bold] "
            "or [bold]tycoon register dbt --create[/bold] to surface the "
            "staging / intermediate / marts layers."
        )
        return

    manifest = load_manifest(cfg.dbt_project_dir)
    if manifest is None:
        console.print()
        info(
            "No dbt manifest yet; run [bold]tycoon data transform run[/bold] "
            "(or [bold]dbt compile[/bold]) to surface staging / intermediate / "
            "marts panels."
        )
        return

    models = classify_dbt_models(manifest)

    _render_layer_panel(
        "Staging",
        filter_by_layer(models, Layer.STAGING),
        metadata_db,
        empty_hint=("No staging models. Scaffold one with [bold]tycoon data analyze <source>[/bold]."),
    )
    _render_layer_panel(
        "Intermediate",
        filter_by_layer(models, Layer.INTERMEDIATE),
        metadata_db,
        empty_hint=("No intermediate models. Optional layer, typically used to combine staging models before marts."),
    )
    _render_layer_panel(
        "Marts",
        filter_by_layer(models, Layer.MART),
        metadata_db,
        empty_hint=(
            "No mart models. Write `fct_*` / `dim_*` / `obt_*` models under "
            "`models/marts/` (or override per-folder with "
            "`+meta.tycoon_layer: mart`)."
        ),
    )


# ---------------------------------------------------------------------------
# Panel renderers
# ---------------------------------------------------------------------------


def _render_sources_panel(
    sources: list[LayerClassification],
    *,
    metadata_db: Path,
) -> None:
    """The unified Sources panel: dlt + Fivetran rows side by side."""
    console.print()
    console.print(Panel("[bold]Sources[/bold]", expand=False))

    if not sources:
        info(
            "No sources registered. Run [bold]tycoon data sources add[/bold] "
            "or wire up Fivetran via `stack.ingestion: fivetran`."
        )
        return

    sources_data = _sources_from_backend(metadata_db)

    table = Table(show_lines=False)
    table.add_column("Source", style="bold cyan")
    table.add_column("Vendor", style="dim")
    table.add_column("Schema")
    table.add_column("Last Sync")
    table.add_column("Freshness")
    table.add_column("Runs", justify="right")
    table.add_column("Tables", justify="right")
    table.add_column("Last Sync Rows", justify="right")

    for src in sources:
        schema = src.schema or "—"

        if src.vendor is Vendor.DLT and src.schema:
            data = sources_data.get(src.name, {})
            last_sync = data.get("last_sync")
            row_counts = data.get("rows", {})
            runs = data.get("runs", 0)
            sync_str = local_timestamp(last_sync)
            fresh_label, fresh_style = freshness_label(last_sync)
            runs_str = f"{runs:,}" if runs else "—"
            tables_str = str(len(row_counts)) if row_counts else "—"
            total_rows = f"{sum(row_counts.values()):,}" if row_counts else "—"
        else:
            # Fivetran rows + un-materialised dlt rows: detail comes from the
            # Fivetran snapshot view below (or the source hasn't run yet).
            sync_str = "—"
            fresh_label, fresh_style = ("—", "dim")
            runs_str = "—"
            tables_str = "—"
            total_rows = "—"

        table.add_row(
            src.name,
            src.vendor.value,
            schema,
            sync_str,
            f"[{fresh_style}]{fresh_label}[/{fresh_style}]",
            runs_str,
            tables_str,
            total_rows,
        )

    console.print(table)


def _render_layer_panel(
    title: str,
    models: list[LayerClassification],
    metadata_db: Path,
    *,
    empty_hint: str,
) -> None:
    """One staging / intermediate / mart panel."""
    console.print()
    console.print(Panel(f"[bold]{title}[/bold]", expand=False))

    if not models:
        info(empty_hint)
        return

    builds = model_builds(metadata_db, [m.identifier.removeprefix("dbt:") for m in models])

    table = Table(show_header=True, header_style="cyan")
    table.add_column("Model", style="bold")
    table.add_column("Schema", style="dim")
    table.add_column("Vendor", style="dim")
    table.add_column("Latest run")
    table.add_column("Last successful build")

    failed = 0
    successes: list[datetime.datetime] = []
    for m in models:
        build = builds.get(m.identifier.removeprefix("dbt:"))
        if build is None:
            status_cell, built_cell = "[dim]not run[/dim]", "[red]never[/red]"
        else:
            style = _STATUS_STYLES.get(build.latest_status, "yellow")
            status_cell = f"[{style}]{build.latest_status or 'unknown'}[/{style}]"
            label, label_style = freshness_label(build.last_success)
            built_cell = f"[{label_style}]{label}[/{label_style}]"
            failed += build.latest_status == "error"
            if build.last_success is not None:
                successes.append(build.last_success)
        table.add_row(m.name, m.schema or "—", m.vendor.value, status_cell, built_cell)

    # The summary names what it measures: the newest success of ANY model in
    # the layer, so a failure next to it is counted out loud, not hidden.
    fresh_label, fresh_style = freshness_label(max(successes) if successes else None)
    summary = f"{len(models)} model(s), newest successful build [{fresh_style}]{fresh_label}[/{fresh_style}]"
    if failed:
        summary += f", [red]{failed} failed in their latest run[/red]"
    console.print(table)
    console.print(summary)
