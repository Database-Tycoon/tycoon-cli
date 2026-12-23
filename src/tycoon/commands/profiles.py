"""tycoon profiles — discover, inspect, and validate dbt profiles.

Sits alongside ``tycoon doctor`` and ``tycoon register`` — profiles are
a configuration concern, not a pipeline one. Three subcommands:

* ``list``   — every profile in the active ``profiles.yml``, with targets
  + adapter types. Shows which one tycoon will use by default.
* ``show``   — pretty-print one profile, with secrets redacted.
* ``doctor`` — verify the active profile resolves and its adapter
  matches ``stack.warehouse``.
"""

from __future__ import annotations

from pathlib import Path

import typer
import yaml
from rich.markup import escape
from rich.table import Table

from tycoon.commands.context import project_config
from tycoon.config import TycoonConfig, config
from tycoon.core.errors import DbtProfileInvalid
from tycoon.dbt_profiles import (
    ProfileOverrides,
    ResolvedProfile,
    discover_profiles,
    redact_secrets,
    resolve_profile,
)
from tycoon.utils.console import console, error, header, info, success, warn

app = typer.Typer(
    help="Discover, inspect, and validate dbt profiles.",
    no_args_is_help=True,
)


_PROFILE_OPTION = typer.Option(
    None,
    "--profile",
    help="Profile name override (default: tycoon.yml's `dbt_profile` or dbt_project.yml's `profile:`).",
)
_PROFILES_DIR_OPTION = typer.Option(
    None,
    "--profiles-dir",
    help="profiles.yml directory override (default: tycoon.yml → <dbt_project_dir> → $DBT_PROFILES_DIR → ~/.dbt).",
)
_TARGET_OPTION = typer.Option(
    None,
    "--target",
    "-t",
    help="Target name override (default: tycoon.yml's `dbt_target`, then the profile's own).",
)


def _require_project(cfg: TycoonConfig) -> None:
    """Bail when there's no tycoon.yml — every subcommand needs one."""
    if not cfg.has_project_file:
        error("No tycoon.yml found. Run [bold]tycoon init[/bold] first, or cd into an existing tycoon project.")
        raise typer.Exit(1)


def _resolve_for_cli(
    cfg: TycoonConfig,
    profile: str | None,
    profiles_dir: Path | None,
    target: str | None,
) -> ResolvedProfile | None:
    """Centralized resolve_profile call; raises ``DbtProfileInvalid`` as it does."""
    project = cfg.project
    return resolve_profile(
        project_root=cfg.root,
        dbt_project_dir=cfg.dbt_project_dir,
        project_dbt_profiles_dir=project.dbt_profiles_dir if project else None,
        project_dbt_profile=project.dbt_profile if project else None,
        project_dbt_target=project.dbt_target if project else None,
        overrides=ProfileOverrides(
            profiles_dir=profiles_dir,
            profile=profile,
            target=target,
        ),
    )


def _report_invalid(exc: DbtProfileInvalid) -> None:
    error(escape(f"{exc} {exc.fix}" if exc.fix else str(exc)))


@app.command(name="list")
def list_cmd(
    ctx: typer.Context,
    profiles_dir: Path | None = _PROFILES_DIR_OPTION,
) -> None:
    """List every profile in the active profiles.yml + targets + adapters."""
    cfg = project_config(ctx)
    _require_project(cfg)
    header("Available dbt profiles")

    try:
        resolved = _resolve_for_cli(cfg, profile=None, profiles_dir=profiles_dir, target=None)
    except DbtProfileInvalid as exc:
        _report_invalid(exc)
        raise typer.Exit(1) from None
    if resolved is None:
        warn(
            "No profiles.yml found in any of: --profiles-dir, tycoon.yml's "
            "dbt_profiles_dir, <dbt_project_dir>, $DBT_PROFILES_DIR, or "
            "~/.dbt. Run `tycoon register dbt` or create one manually."
        )
        return

    info(f"Reading [bold]{resolved.profiles_yml}[/bold] (via {resolved.source})")

    profiles = discover_profiles(resolved.profiles_yml)
    if not profiles:
        warn("profiles.yml is empty or unparseable.")
        return

    table = Table(show_header=True, header_style="bold cyan")
    table.add_column("Profile")
    table.add_column("Targets")
    table.add_column("Default")
    table.add_column("Adapter(s)")
    table.add_column("Active")

    for p in profiles:
        adapters = ", ".join(sorted(set(p.adapter_types.values()))) or "—"
        is_active = p.name == resolved.profile
        marker = "✓" if is_active else ""
        active_target = resolved.target if is_active else ""
        targets_display = ", ".join(p.targets) if p.targets else "—"
        if active_target:
            targets_display = ", ".join(f"[bold]{t}[/bold]" if t == active_target else t for t in p.targets)
        table.add_row(
            f"[bold]{p.name}[/bold]" if is_active else p.name,
            targets_display,
            p.default_target or "—",
            adapters,
            marker,
        )

    console.print(table)
    console.print(
        f"\n[dim]Tycoon will use:[/dim] [bold]{resolved.profile}[/bold] (target: [bold]{resolved.target}[/bold])"
    )


@app.command()
def show(
    ctx: typer.Context,
    name: str | None = typer.Argument(
        None,
        help="Profile name. Defaults to the active profile (per tycoon.yml + dbt_project.yml).",
    ),
    profiles_dir: Path | None = _PROFILES_DIR_OPTION,
) -> None:
    """Pretty-print one profile, with secrets redacted."""
    cfg = project_config(ctx)
    _require_project(cfg)

    try:
        resolved = _resolve_for_cli(cfg, profile=name, profiles_dir=profiles_dir, target=None)
    except DbtProfileInvalid as exc:
        _report_invalid(exc)
        raise typer.Exit(1) from None
    if resolved is None:
        error(
            "No profiles.yml found, or the requested profile doesn't exist. "
            "Run `tycoon profiles list` to see what's available."
        )
        raise typer.Exit(1)

    header(f"Profile: {resolved.profile}")
    info(f"From [bold]{resolved.profiles_yml}[/bold] (via {resolved.source})")

    raw = yaml.safe_load(resolved.profiles_yml.read_text(encoding="utf-8")) or {}
    body = raw.get(resolved.profile, {})
    if not isinstance(body, dict):
        error("Profile is not a YAML mapping.")
        raise typer.Exit(1)

    redacted = redact_secrets(body)
    console.print()
    console.print(yaml.dump({resolved.profile: redacted}, default_flow_style=False, sort_keys=False))


@app.command()
def doctor(
    ctx: typer.Context,
    profile: str | None = _PROFILE_OPTION,
    profiles_dir: Path | None = _PROFILES_DIR_OPTION,
    target: str | None = _TARGET_OPTION,
) -> None:
    """Validate the active profile + cross-check against tycoon.yml."""
    cfg = project_config(ctx)
    _require_project(cfg)
    header("Profile doctor")

    rc = run_profile_checks(profile=profile, profiles_dir=profiles_dir, target=target, cfg=cfg)
    raise typer.Exit(rc)


def run_profile_checks(
    profile: str | None = None,
    profiles_dir: Path | None = None,
    target: str | None = None,
    *,
    cfg: TycoonConfig | None = None,
) -> int:
    """Shared check logic — also called by ``tycoon doctor``.

    Returns 0 if every check passes (or only emits informational rows),
    1 if at least one error was emitted. Warnings count as soft.
    """
    if cfg is None:
        # `tycoon doctor` still calls this without a config; #592 passes it and removes this fallback.
        cfg = config
    project = cfg.project
    try:
        resolved = _resolve_for_cli(cfg, profile=profile, profiles_dir=profiles_dir, target=target)
    except DbtProfileInvalid as exc:
        _report_invalid(exc)
        return 1

    if resolved is None:
        error(
            "No profiles.yml resolved. Tried CLI flags, tycoon.yml's "
            "dbt_profiles_dir, <dbt_project_dir>, $DBT_PROFILES_DIR, ~/.dbt."
        )
        return 1

    success(f"Found profiles.yml: {resolved.profiles_yml} (via {resolved.source})")
    success(f"Active profile: {resolved.profile} (target: {resolved.target})")

    if resolved.warehouse is None:
        warn(
            f"Target [bold]{resolved.target}[/bold] is not defined under "
            f"profile [bold]{resolved.profile}[/bold]'s outputs. "
            "Available targets: "
            + ", ".join(
                discover_profiles(resolved.profiles_yml)[0].targets if discover_profiles(resolved.profiles_yml) else []
            )
        )
        return 1

    success(f"Adapter: {resolved.warehouse.adapter_type}")
    if resolved.warehouse.display:
        info(f"  → {resolved.warehouse.display}")

    # Cross-check against tycoon.yml's stack.warehouse, if both are known.
    if project is None:
        return 0

    declared = project.stack.warehouse.value if project.stack.warehouse else None
    actual = resolved.warehouse.tycoon_warehouse_type
    if declared and actual and declared != actual:
        error(
            f"Adapter mismatch: tycoon.yml stack.warehouse = "
            f"[bold]{declared}[/bold] but profile is [bold]{actual}[/bold]. "
            "Either edit tycoon.yml or pick a different profile/target."
        )
        return 1
    if declared and actual:
        success(f"Adapter matches stack.warehouse ({declared}).")
    elif not declared:
        info("stack.warehouse not declared in tycoon.yml — skipping mismatch check.")
    return 0
