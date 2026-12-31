"""tycoon transform — run dbt commands against the local DuckDB warehouse."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
import warnings
from collections import Counter, deque
from collections.abc import Iterable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import typer
from rich.markup import escape

from tycoon.config import config, redact_secrets
from tycoon.core.errors import MetadataError, MetadataUnavailable, failure_summary
from tycoon.core.events import DBT_ERROR_STATUSES, DbtRunCompleted, SourceFreshnessChecked
from tycoon.core.metadata import MetadataBackend, MetadataLocation
from tycoon.dbt_profiles import (
    ProfileOverrides,
    attached_duckdb_files,
    local_duckdb_file,
    motherduck_locations_without_token,
    resolve_profile,
)
from tycoon.deprecation import TycoonWarning
from tycoon.metadata_backends import open_metadata_backend
from tycoon.motherduck import has_motherduck_token, missing_token_message
from tycoon.observability import (
    FRESHNESS_LOG_DIR,
    capture_dbt_manifest_safe,
    capture_dbt_safe,
    freshness_event,
    is_metadata_store_failure,
    read_freshness_artifacts,
)
from tycoon.observability.store import create_store_if_missing
from tycoon.project import BITool, IngestionTool, TycoonProject
from tycoon.scaffolding.osi_generator import scaffold_osi
from tycoon.utils.console import console, err_console, error, header, info, next_steps, success, warn

app = typer.Typer(
    help="Run dbt transformations against the local DuckDB warehouse.",
    no_args_is_help=True,
)

_TARGET_OPTION = typer.Option(
    None,
    "--target",
    "-t",
    help="dbt target name (dev / prod / ...). Default: tycoon.yml's `dbt_target`, then the profile's own `target`, then 'dev'.",
)
_PROFILE_OPTION = typer.Option(
    None,
    "--profile",
    help="Profile name within profiles.yml. Default: tycoon.yml's `dbt_profile`, then dbt_project.yml's `profile:` field.",
)
_PROFILES_DIR_OPTION = typer.Option(
    None,
    "--profiles-dir",
    help="Directory containing profiles.yml. Default: tycoon.yml's `dbt_profiles_dir`, then <dbt_project_dir>, then $DBT_PROFILES_DIR, then ~/.dbt.",
)
_SELECT_OPTION = typer.Option(None, "--select", "-s", help="dbt model selection syntax (e.g. 'staging+').")
_SOURCE_SELECT_OPTION = typer.Option(
    None, "--select", "-s", help="dbt source selection syntax (e.g. 'source:raw' or 'source:raw.orders')."
)
_FULL_REFRESH_FLAG = typer.Option(False, "--full-refresh", help="Drop and recreate incremental models.")


def _dbt_executable() -> str:
    """Find the dbt binary, preferring the one co-located with this Python."""
    venv_dbt = Path(sys.executable).parent / "dbt"
    if venv_dbt.exists():
        return str(venv_dbt)
    dbt = shutil.which("dbt")
    if not dbt:
        error("`dbt` not found. Install it with: uv add dbt-duckdb")
        raise typer.Exit(1)
    return dbt


_OUTPUT_TAIL_LINES = 20
_ERROR_SUMMARY_CHARS = 300
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_DBT_LOG_TIMESTAMP = re.compile(r"^\d{2}:\d{2}:\d{2}\s+")


def _stream_dbt(cmd: list[str], cwd: Path) -> tuple[int, list[str]]:
    """Run dbt, echoing its stdout as it arrives, and keep the last lines.

    The kept lines are the only record of an error dbt hits before it writes
    run_results.json, such as an unknown target or a locked DuckDB file.
    """
    tail: deque[str] = deque(maxlen=_OUTPUT_TAIL_LINES)
    with subprocess.Popen(
        cmd, cwd=cwd, stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", bufsize=1
    ) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            tail.append(line)
    return proc.returncode, list(tail)


def _clip(text: str) -> str:
    text = " ".join(text.split())
    if len(text) <= _ERROR_SUMMARY_CHARS:
        return text
    return text[: _ERROR_SUMMARY_CHARS - 3] + "..."


def _dbt_error_summary(results: list[dict], output_tail: Iterable[str]) -> str | None:
    """One line on why a dbt run failed: the first failed node, else dbt's own error text."""
    from tycoon.core.events import DBT_ERROR_STATUSES

    failed = [r for r in results if (r.get("status") or "").lower() in DBT_ERROR_STATUSES]
    if failed:
        first = failed[0]
        text = f"{first.get('unique_id')}: {first.get('message') or first.get('status')}"
        if len(failed) > 1:
            text += f" (and {len(failed) - 1} more)"
        return _clip(text)

    lines = [_DBT_LOG_TIMESTAMP.sub("", _ANSI_ESCAPE.sub("", line)).strip() for line in output_tail]
    lines = [line for line in lines if line]
    if not lines:
        return None
    marker = max((i for i, line in enumerate(lines) if "Encountered an error" in line), default=None)
    if marker is not None and marker + 1 < len(lines):
        kind, *detail = lines[marker + 1 :]
        return _clip(f"{kind}: {' '.join(detail)}" if detail else kind)
    return _clip(lines[-1])


@dataclass(frozen=True)
class _RunResults:
    elapsed_seconds: float
    target: str | None
    node_results: list[dict[str, Any]]


def _read_run_results(path: Path) -> _RunResults:
    """Read dbt's run_results.json, skipping entries that are not node results.

    Raises ``ValueError`` when the file is not JSON or its top level is not shaped like dbt's.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    args = data.get("args") or {}
    if not isinstance(args, dict):
        raise ValueError(f"{path.name}: `args` is not an object")
    results = data.get("results") or []
    if not isinstance(results, list):
        raise ValueError(f"{path.name}: `results` is not a list")
    try:
        elapsed = float(data.get("elapsed_time") or 0.0)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path.name}: `elapsed_time` is not a number") from exc
    target = args.get("target")
    return _RunResults(
        elapsed_seconds=elapsed,
        target=target if isinstance(target, str) else None,
        node_results=[r for r in results if isinstance(r, dict) and isinstance(r.get("status"), str)],
    )


def _capture_dbt_and_refresh_safe(
    dbt_cmd: str,
    *,
    started_at: float,
    exit_code: int | None = None,
    target: str | None = None,
    output_tail: Iterable[str] = (),
) -> None:
    """Record this dbt invocation and refresh the Rill usage dashboards.

    DuckDB, file and run-history (``MetadataError``) errors, and a run_results.json that is
    unreadable or not shaped like dbt's, are reported on stderr and leave dbt's exit code alone;
    anything else propagates. A metadata store that cannot be opened or written is reported
    once: by the run-history line when there is a run to record, otherwise by the manifest
    capture. The dbt captures and the dashboard refresh that follow do not report it again.

    ``exit_code`` is dbt's own; ``None`` means the caller doesn't know it, and
    the run's outcome is then read from the node statuses alone. A failed run
    is recorded even when dbt stopped before writing run_results.json, with
    ``output_tail`` (dbt's last lines of output) as its error summary.
    """
    run_results_path = config.dbt_project_dir / "target" / "run_results.json"
    try:
        fresh = run_results_path.stat().st_mtime >= started_at
    except OSError:
        fresh = False

    location = MetadataLocation.default(config.root)
    meta = location.file  # names the store in every warning below
    assert meta is not None  # the default store is a local file
    store_error: duckdb.Error | OSError | MetadataError | ValueError | None = None
    try:
        event = _dbt_run_event(
            dbt_cmd,
            run_results_path=run_results_path if fresh else None,
            started_at=started_at,
            exit_code=exit_code,
            target=target,
            output_tail=output_tail,
        )
    except (OSError, ValueError) as exc:
        _warn_not_recorded(meta, exc)
        event, store_error = None, exc

    with ExitStack() as stack:
        backend: MetadataBackend | None
        try:
            backend = stack.enter_context(open_metadata_backend(location))
        except (OSError, MetadataError) as exc:
            # Each capture below then opens the store itself and fails the same way, so the
            # warning a user sees when there is no run to record is the capture's, as before.
            backend = None
            if event is not None:
                _warn_not_recorded(meta, exc)
                store_error = exc
        else:
            if event is not None:
                store_error = _append_dbt_run(backend, event, meta)
        # The first step to report a metadata store it cannot open or write is the only one to
        # say so. The run-history line goes first; when dbt exited 0 without writing
        # run_results.json there is no run to record, and a capture reports it instead.
        store_failure_reported = is_metadata_store_failure(store_error)

        # A stale run_results.json belongs to an earlier invocation, which may
        # never have gone through tycoon; recording it here would file it as
        # this command's run, with this run's outcome lost.
        if fresh:
            capture_error = capture_dbt_safe(
                meta,
                config.dbt_project_dir,
                command=dbt_cmd,
                exit_code=exit_code,
                store_failure_reported=store_failure_reported,
                backend=backend,
            )
            store_failure_reported = store_failure_reported or is_metadata_store_failure(capture_error)
        capture_error = capture_dbt_manifest_safe(
            meta, config.dbt_project_dir, store_failure_reported=store_failure_reported, backend=backend
        )
        store_failure_reported = store_failure_reported or is_metadata_store_failure(capture_error)

    # The refresh opens the store read-only, and DuckDB refuses that while this process has it open for writing.
    refresh_error: duckdb.Error | OSError | MetadataError | None = None
    try:
        from tycoon.scaffolding.rill_generator import refresh_usage_dashboards

        refresh_usage_dashboards(project_root=config.root, rill_dir=config.rill_dir)
    except (duckdb.Error, OSError, MetadataError) as exc:
        refresh_error = exc

    if exit_code in (None, 0) and dbt_cmd in _DBT_COMMANDS_THAT_BUILD:
        _refresh_mart_exports_safe()

    same_cause = isinstance(refresh_error, (duckdb.IOException, MetadataUnavailable)) and store_failure_reported
    if refresh_error is not None and not same_cause:
        warnings.warn(
            f"Could not refresh the Rill usage dashboards ({failure_summary(refresh_error)}).",
            TycoonWarning,
            stacklevel=2,
        )


_DBT_COMMANDS_THAT_BUILD = frozenset({"run", "build"})


def _refresh_mart_exports_safe() -> None:
    """Give the Rill dashboards on dbt models the data dbt just built; a failure only warns."""
    from tycoon.scaffolding.mart_dashboards import refresh_mart_exports

    raw = None if config.raw_is_motherduck else config.raw_db
    try:
        problems = refresh_mart_exports(config.local_db, config.rill_dir, raw=raw)
    except (duckdb.Error, OSError) as exc:
        problems = [failure_summary(exc)]
    if problems:
        warnings.warn(
            f"Could not refresh the Rill export of {len(problems)} dbt model(s), so their dashboards show old data. "
            + "; ".join(problems),
            TycoonWarning,
            stacklevel=2,
        )


def _dbt_run_event(
    dbt_cmd: str,
    *,
    run_results_path: Path | None,
    started_at: float,
    exit_code: int | None,
    target: str | None,
    output_tail: Iterable[str],
) -> DbtRunCompleted | None:
    """The ``DbtRunCompleted`` event for this invocation, from its run_results.json.

    ``run_results_path`` is None when dbt wrote no run_results.json for this invocation; a run
    that also exited 0 has no event. Raises ``OSError`` or ``ValueError`` when the file can't
    be read or isn't shaped like dbt's.
    """
    if run_results_path is not None:
        run_results = _read_run_results(run_results_path)
        elapsed = run_results.elapsed_seconds
        target = run_results.target or target
        results = run_results.node_results
    elif exit_code not in (None, 0):
        elapsed = time.time() - started_at
        results = []
    else:
        return None

    models_run = len(results)
    models_errored = sum(1 for r in results if r["status"].lower() in DBT_ERROR_STATUSES)
    failed = models_errored > 0 or exit_code not in (None, 0)

    return DbtRunCompleted(
        source_id="dbt",
        runtime_id="dbt",
        command=dbt_cmd,
        target=target or "dev",
        models_run=models_run,
        models_passed=models_run - models_errored,
        models_errored=models_errored,
        duration_seconds=elapsed,
        exit_code=exit_code,
        error=_dbt_error_summary(results, output_tail) if failed else None,
    )


def _append_dbt_run(
    backend: MetadataBackend, event: DbtRunCompleted, metadata_path: Path
) -> duckdb.Error | MetadataError | None:
    """Append the event, or print why the run was not recorded and return the cause."""
    try:
        backend.append_event(event)
    except (duckdb.Error, MetadataError) as exc:
        _warn_not_recorded(metadata_path, exc)
        return exc
    return None


def _auto_osi_scaffold_safe() -> None:
    """Re-emit dbt_project/semantic/osi.yaml after a successful dbt run.

    Opt-in via ``transform.auto_osi_scaffold: true`` in tycoon.yml. A failed
    scaffold and the scaffold's warnings are reported as warnings on stderr and
    leave dbt's exit code alone; errors other than DuckDB, file and value
    errors propagate.
    """
    project = config.project
    if project is None or not project.transform.auto_osi_scaffold:
        return
    target = config.local_db or config.warehouse_target
    if isinstance(target, str) and not has_motherduck_token(target):
        # Without a token DuckDB starts a browser sign-in and blocks the command.
        info(
            "Skipped the OSI auto-scaffold: no MotherDuck token found. "
            "Export MOTHERDUCK_TOKEN, then run `tycoon semantics scaffold`."
        )
        return
    out_path = config.dbt_project_dir / "semantic" / "osi.yaml"
    try:
        result = scaffold_osi(
            warehouse_db=target,
            out_path=out_path,
            project_name=project.name,
            dbt_project_dir=config.dbt_project_dir,
        )
    except (duckdb.Error, OSError, ValueError) as exc:
        warnings.warn(
            f"OSI auto-scaffold failed for {out_path} ({type(exc).__name__}: {redact_secrets(str(exc))})",
            TycoonWarning,
            stacklevel=2,
        )
        return
    if result.error:
        warnings.warn(f"OSI auto-scaffold failed: {result.error}", TycoonWarning, stacklevel=2)
    for message in result.warnings:
        warnings.warn(message, TycoonWarning, stacklevel=2)


def _resolve_for_run(
    profile: str | None,
    profiles_dir: Path | None,
    target: str | None,
) -> tuple[Path | None, str | None, str, dict[str, Any]]:
    """Resolve profile/profiles_dir/target via the central resolver.

    Returns ``(profiles_dir, profile_name, target, raw_target)``, the first
    three ready to splice into a dbt CLI invocation. Any of the first two may
    be ``None`` if the user is happy with dbt's own discovery; ``target`` is
    always set. ``raw_target`` is the resolved output's own settings, empty
    when no profile was found.
    """
    project = config.project
    project_root = config.root
    dbt_dir = config.dbt_project_dir

    overrides = ProfileOverrides(
        profiles_dir=profiles_dir,
        profile=profile,
        target=target,
    )

    resolved = resolve_profile(
        project_root=project_root,
        dbt_project_dir=dbt_dir,
        project_dbt_profiles_dir=project.dbt_profiles_dir if project else None,
        project_dbt_profile=project.dbt_profile if project else None,
        project_dbt_target=project.dbt_target if project else None,
        overrides=overrides,
    )

    if resolved is not None:
        return resolved.profiles_yml.parent, resolved.profile, resolved.target, resolved.raw_target

    # Resolver couldn't find a profile; fall back to whatever the user
    # passed on the CLI / had in tycoon.yml so dbt's own discovery still
    # has a chance.
    fallback_target = target or (project.dbt_target if project else None) or "dev"
    return profiles_dir, profile, fallback_target, {}


def _refuse_motherduck_without_token(raw_target: dict[str, Any]) -> None:
    """Exit 1 before dbt starts when the target opens MotherDuck with no token (#492).

    dbt-duckdb would otherwise open a browser sign-in and wait for it.
    """
    missing = motherduck_locations_without_token(raw_target)
    if missing:
        error(missing_token_message(missing[0]))
        raise typer.Exit(1)


@dataclass(frozen=True)
class _DbtInvocation:
    exit_code: int
    output_tail: list[str]
    target: str
    started_at: float
    finished_at: float


def _create_warehouse_dir(raw_target: dict[str, Any]) -> None:
    """Create the directory of the target's local DuckDB file; DuckDB won't, and dbt's error doesn't say so.

    Only the directory: the database file is dbt's to open, so an unloaded raw
    database still gets dbt's own error.
    """
    db_file = local_duckdb_file(raw_target, config.dbt_project_dir)
    if db_file is None:
        return
    try:
        db_file.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        warn(f"Could not create {escape(str(db_file.parent))}: {escape(str(exc))}")


def _create_metadata_store(raw_target: dict[str, Any], *, dbt_project_dir: Path, location: MetadataLocation) -> None:
    """Create tycoon's metadata store when the target attaches it and it is missing.

    Scaffolded projects git-ignore the store, so a fresh clone has none, and a
    read-only attach of a missing file fails in dbt. Only the store is created:
    any other attached database keeps dbt's own error until it is loaded. The
    store is matched by path, not by the attach's alias.
    """
    store = location.file
    if store is None:
        return
    attached = {file.resolve() for file in attached_duckdb_files(raw_target, dbt_project_dir)}
    if store.resolve() not in attached:
        return
    try:
        created = create_store_if_missing(location)
    except (OSError, duckdb.Error) as exc:
        warn(f"Could not create the metadata store {escape(location.display())}: {escape(str(exc))}")
        return
    if created:
        info(f"Created the metadata store {escape(location.display())}, which the dbt profile attaches.")


def _invoke_dbt(
    subcommand: Sequence[str],
    *,
    profile: str | None,
    profiles_dir: Path | None,
    target: str | None,
    select: str | None,
    full_refresh: bool,
    extra: list[str] | None = None,
) -> _DbtInvocation:
    """Resolve the profile, refuse a MotherDuck target with no token, create the warehouse directory and
    the metadata store the profile attaches, and stream dbt.

    ``subcommand`` is one or more words (``["run"]``, ``["source", "freshness"]``);
    the resolved options follow it, and ``extra`` comes last.
    """
    dbt = _dbt_executable()

    resolved_dir, resolved_profile, resolved_target, raw_target = _resolve_for_run(
        profile=profile, profiles_dir=profiles_dir, target=target
    )
    _refuse_motherduck_without_token(raw_target)
    _create_warehouse_dir(raw_target)
    _create_metadata_store(
        raw_target,
        dbt_project_dir=config.dbt_project_dir,
        location=MetadataLocation.default(config.root),
    )

    cmd = [dbt, *subcommand, "--target", resolved_target]
    if resolved_dir is not None:
        cmd += ["--profiles-dir", str(resolved_dir)]
    if resolved_profile:
        cmd += ["--profile", resolved_profile]
    if select:
        cmd += ["--select", select]
    if full_refresh:
        cmd.append("--full-refresh")
    if extra:
        cmd.extend(extra)

    console.print(f"[dim]Running: {' '.join(cmd)}[/dim]")

    started_at = time.time()
    returncode, output_tail = _stream_dbt(cmd, config.dbt_project_dir)
    return _DbtInvocation(
        exit_code=returncode,
        output_tail=output_tail,
        target=resolved_target,
        started_at=started_at,
        finished_at=time.time(),
    )


def _run_dbt(
    dbt_cmd: str,
    profile: str | None,
    profiles_dir: Path | None,
    target: str | None,
    select: str | None,
    full_refresh: bool,
    extra: list[str] | None = None,
) -> int:
    """Invoke dbt as a subprocess from the configured dbt project directory."""
    invocation = _invoke_dbt(
        [dbt_cmd],
        profile=profile,
        profiles_dir=profiles_dir,
        target=target,
        select=select,
        full_refresh=full_refresh,
        extra=extra,
    )
    _capture_dbt_and_refresh_safe(
        dbt_cmd,
        started_at=invocation.started_at,
        exit_code=invocation.exit_code,
        target=invocation.target,
        output_tail=invocation.output_tail,
    )
    if invocation.exit_code == 0 and dbt_cmd in {"run", "build"}:
        _auto_osi_scaffold_safe()
    return invocation.exit_code


def _require_dbt_project() -> Path:
    """Return the dbt project directory, or exit 1 when it does not exist."""
    if not config.dbt_project_dir.exists():
        error(f"dbt project directory not found: {config.dbt_project_dir}")
        raise typer.Exit(1)
    return config.dbt_project_dir


def _run_next_steps(project: TycoonProject | None) -> list[tuple[str, str]]:
    """Suggest follow-ups that apply to this project's stack after a dbt run."""
    rill_managed = project is None or (project.stack.bi == BITool.rill and project.stack.bi_managed)
    has_sources = project is None or bool(project.sources) or project.stack.ingestion == IngestionTool.fivetran

    steps: list[tuple[str, str]] = []
    if rill_managed:
        steps.append(("tycoon start --only rill", "explore data in the Rill dashboard"))
    if has_sources:
        steps.append(("tycoon data status", "check source freshness and row counts"))
    if not steps:
        steps.append(("tycoon data history", "review recent dbt runs"))
    return steps


@app.command()
def run(
    target: str | None = _TARGET_OPTION,
    profile: str | None = _PROFILE_OPTION,
    profiles_dir: Path | None = _PROFILES_DIR_OPTION,
    select: str | None = _SELECT_OPTION,
    full_refresh: bool = _FULL_REFRESH_FLAG,
) -> None:
    """Execute dbt run — build all models (or a selection) in the warehouse."""
    header("dbt run")

    _require_dbt_project()

    rc = _run_dbt(
        "run",
        profile=profile,
        profiles_dir=profiles_dir,
        target=target,
        select=select,
        full_refresh=full_refresh,
    )

    if rc == 0:
        success("dbt run completed successfully.")
        next_steps(*_run_next_steps(config.project))
    else:
        error(f"dbt run exited with code {rc}.")
        raise typer.Exit(rc)


@app.command()
def test(
    target: str | None = _TARGET_OPTION,
    profile: str | None = _PROFILE_OPTION,
    profiles_dir: Path | None = _PROFILES_DIR_OPTION,
    select: str | None = _SELECT_OPTION,
) -> None:
    """Execute dbt test — run data quality tests against built models."""
    header("dbt test")

    _require_dbt_project()

    rc = _run_dbt(
        "test",
        profile=profile,
        profiles_dir=profiles_dir,
        target=target,
        select=select,
        full_refresh=False,
    )

    if rc == 0:
        success("dbt test completed successfully.")
    else:
        error(f"dbt test exited with code {rc}.")
        raise typer.Exit(rc)


@app.command()
def build(
    target: str | None = _TARGET_OPTION,
    profile: str | None = _PROFILE_OPTION,
    profiles_dir: Path | None = _PROFILES_DIR_OPTION,
    select: str | None = _SELECT_OPTION,
    full_refresh: bool = _FULL_REFRESH_FLAG,
) -> None:
    """Execute dbt build — run + test all models (or a selection)."""
    header("dbt build")

    _require_dbt_project()

    rc = _run_dbt(
        "build",
        profile=profile,
        profiles_dir=profiles_dir,
        target=target,
        select=select,
        full_refresh=full_refresh,
    )

    if rc == 0:
        success("dbt build completed successfully.")
    else:
        error(f"dbt build exited with code {rc}.")
        raise typer.Exit(rc)


_FRESHNESS_STATUS_ORDER = ("pass", "warn", "error", "runtime error")


def _freshness_tally(event: SourceFreshnessChecked) -> str:
    """``3 sources checked: 1 pass, 1 warn, 1 runtime error``, mildest status first."""
    counts = Counter(source.status.lower() for source in event.sources)
    ordered = [s for s in _FRESHNESS_STATUS_ORDER if s in counts] + [
        s for s in counts if s not in _FRESHNESS_STATUS_ORDER
    ]
    noun = "source" if len(event.sources) == 1 else "sources"
    breakdown = ", ".join(f"{counts[status]} {status}" for status in ordered)
    return f"{len(event.sources)} {noun} checked: {breakdown}"


def _warn_not_recorded(metadata_path: Path, exc: Exception) -> None:
    err_console.print(
        f"[dim]Warning: this run was not recorded in {escape(str(metadata_path))}: {escape(str(exc))}[/dim]"
    )


def _record_freshness(event: SourceFreshnessChecked, project_root: Path) -> bool:
    """Append the event to run history. A failed write warns and leaves dbt's exit code alone."""
    location = MetadataLocation.default(project_root)
    store = location.file  # names the store in the warning
    assert store is not None  # the default store is a local file
    try:
        with open_metadata_backend(location) as backend:
            backend.append_event(event)
    except (duckdb.Error, OSError, MetadataError) as exc:
        _warn_not_recorded(store, exc)
        return False
    return True


@app.command()
def freshness(
    target: str | None = _TARGET_OPTION,
    profile: str | None = _PROFILE_OPTION,
    profiles_dir: Path | None = _PROFILES_DIR_OPTION,
    select: str | None = _SOURCE_SELECT_OPTION,
) -> None:
    """Execute dbt source freshness: check how recently each source was loaded."""
    header("dbt source freshness")

    project_dir = _require_dbt_project()
    root = config.root
    log_dir = root / FRESHNESS_LOG_DIR

    invocation = _invoke_dbt(
        ["source", "freshness"],
        profile=profile,
        profiles_dir=profiles_dir,
        target=target,
        select=select,
        full_refresh=False,
        extra=["--log-format-file", "json", "--log-path", str(log_dir)],
    )
    artifacts = read_freshness_artifacts(
        project_dir / "target" / "sources.json", log_dir, started_at=invocation.started_at
    )
    event = freshness_event(
        artifacts,
        target=invocation.target,
        select=select,
        exit_code=invocation.exit_code,
        started_at=invocation.started_at,
        finished_at=invocation.finished_at,
        output_error=_dbt_error_summary([], invocation.output_tail),
    )
    recorded = _record_freshness(event, root)

    if invocation.exit_code != 0:
        if event.sources:
            error(f"{_freshness_tally(event)}.")
        error(f"dbt source freshness exited with code {invocation.exit_code}.")
    elif event.error:
        # dbt checked the sources, but its results could not be read, so a
        # missing count here says nothing about the project's freshness blocks.
        warn(f"dbt exited 0, but tycoon could not read all of its results: {escape(event.error)}")
    elif not event.sources:
        warn("No sources checked. Give a source a `loaded_at_field` and a `freshness` block, or widen --select.")
    elif event.warned:
        warn(f"{_freshness_tally(event)}.")
    else:
        success(f"{_freshness_tally(event)}.")
    if recorded:
        info(f"Details: [bold]tycoon data history show {event.event_id[:8]}[/bold]")
    if invocation.exit_code != 0:
        raise typer.Exit(invocation.exit_code)


@app.command()
def docs(
    target: str | None = _TARGET_OPTION,
    profile: str | None = _PROFILE_OPTION,
    profiles_dir: Path | None = _PROFILES_DIR_OPTION,
    port: int = typer.Option(8080, "--port", "-p", help="Port for dbt docs serve."),
) -> None:
    """Generate and serve dbt documentation in the browser."""
    header("dbt docs")

    _require_dbt_project()

    console.print("[bold]Generating dbt docs...[/bold]")
    gen_rc = _run_dbt(
        "docs",
        profile=profile,
        profiles_dir=profiles_dir,
        target=target,
        select=None,
        full_refresh=False,
        extra=["generate"],
    )
    if gen_rc != 0:
        error(f"dbt docs generate failed with code {gen_rc}.")
        raise typer.Exit(gen_rc)

    success("Docs generated. Starting server...")

    dbt = _dbt_executable()
    project_dir = config.dbt_project_dir
    cmd = [dbt, "docs", "serve", "--port", str(port)]
    resolved_dir, resolved_profile, _, _ = _resolve_for_run(profile=profile, profiles_dir=profiles_dir, target=target)
    if resolved_dir is not None:
        cmd += ["--profiles-dir", str(resolved_dir)]
    if resolved_profile:
        cmd += ["--profile", resolved_profile]

    console.print(f"[dim]Running: {' '.join(cmd)}[/dim]")
    console.print(f"[bold green]dbt docs available at http://localhost:{port}[/bold green]")
    console.print("[dim]Press Ctrl+C to stop.[/dim]")

    try:
        subprocess.run(cmd, cwd=project_dir)
    except KeyboardInterrupt:
        console.print("\n[dim]dbt docs server stopped.[/dim]")
