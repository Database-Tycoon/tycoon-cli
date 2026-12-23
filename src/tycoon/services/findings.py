"""What is failing in a project's dbt runs: the rules behind ``tycoon fire`` and ``firehouse``.

The city's rule, kept exactly (see ``web/src/ui/legend.ts`` and the tour): a
failing test sets its building on fire. A model that failed to build is not a
fire; it is counted separately so the commands can point at run history.

The standing state folds every captured run down to each test's newest
result, as the city's run history does (``node_results`` in
``tycoon_city/catalog/run_history.py``): a ``dbt run`` that ran no tests
leaves the last test results standing. So does ``dbt docs generate``, which
marks every test it compiles ``success`` without running it. Nodes missing
from the compiled manifest (renamed or removed) drop out, as they have no
building in the city. When no build or test run is captured, or the store
can't be read, dbt's own ``run_results.json`` answers instead.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from tycoon.config import TycoonConfig
from tycoon.core.errors import MetadataStoreMissing, MetadataUnavailable
from tycoon.core.events import DBT_EXECUTING_COMMANDS, DbtRunCompleted
from tycoon.core.metadata import EventFilter, MetadataBackend, MetadataLocation
from tycoon.layers import load_manifest
from tycoon.metadata_backends import open_metadata_backend

FIRE_STATUSES = ("fail", "error")

# How far from its DbtRunCompleted event a run's dbt_runs row may have been
# captured. Both are written by one `tycoon data transform` call: the event
# first since v0.2.7, the capture first (then the Rill refresh) before it.
EVENT_CAPTURE_WINDOW = timedelta(minutes=10)


class Finding(BaseModel, frozen=True):
    """One failing test."""

    test: str  # dbt's short name, as fire prints it
    status: Literal["fail", "error"]


class Findings(BaseModel, frozen=True):
    """Failing tests, plus models that failed to build, for one view."""

    origin: Literal["metadata", "run_results"]
    fires: tuple[Finding, ...]
    models_errored: int
    invocation_id: str | None = None  # set for a single-run view
    command: str | None = None  # dbt command of that run, when captured


def standing_findings(cfg: TycoonConfig) -> Findings | None:
    """What is failing now, or None when nothing has run yet."""
    try:
        findings = _standing_findings_from_metadata(cfg)
    except (MetadataStoreMissing, MetadataUnavailable):
        findings = None
    if findings is not None:
        return findings
    return _findings_from_run_results(cfg.dbt_project_dir)


def resolve_run(cfg: TycoonConfig, ref: str) -> list[str]:
    """The invocation ids ``ref`` could name: none, one, or several when ambiguous.

    ``ref`` is a dbt invocation id prefix, or a prefix of the id ``tycoon data
    history`` prints for a dbt run. Invocation id matches come newest first;
    several history ids come in event order, oldest first. Raises ``MetadataStoreMissing`` when no run
    history has been captured; a store that can't be read matches nothing.
    """
    try:
        with _open_store(cfg) as store:
            matches = [summary.invocation_id for summary in store.dbt_invocations(id_prefix=ref)]
            return matches or _invocation_for_history_id(store, ref)
    except MetadataUnavailable:
        return []


def run_findings(cfg: TycoonConfig, invocation_id: str) -> Findings:
    """Failing tests and model errors in one captured run."""
    try:
        with _open_store(cfg) as store:
            results = store.dbt_node_results(invocation_id)
            runs = [run for run in store.dbt_invocations(id_prefix=invocation_id) if run.invocation_id == invocation_id]
    except (MetadataStoreMissing, MetadataUnavailable):
        return Findings(origin="metadata", fires=(), models_errored=0, invocation_id=invocation_id)
    fires = tuple(
        Finding(test=_short_name(result.unique_id), status=result.status)
        for result in results
        if result.resource_type == "test" and result.status in FIRE_STATUSES
    )
    run = runs[0] if runs else None
    return Findings(
        origin="metadata",
        fires=fires,
        models_errored=run.models_errored if run else 0,
        invocation_id=invocation_id,
        command=run.command if run else None,
    )


def _open_store(cfg: TycoonConfig) -> MetadataBackend:
    return open_metadata_backend(MetadataLocation.default(cfg.root), read_only=True)


def _short_name(unique_id: str) -> str:
    """The name dbt gives a node, without its project prefix or a test's hash suffix.

    dbt ids read ``<type>.<project>.<name>`` for models and
    ``test.<project>.<name>.<hash>`` for tests, so the name is always the third
    segment when there is one.
    """
    parts = unique_id.split(".")
    return parts[2] if len(parts) > 2 else parts[-1]


def _current_node_ids(dbt_dir: Path) -> set[str] | None:
    """Unique ids of the nodes in the compiled project, or None without a manifest."""
    manifest = load_manifest(dbt_dir)
    if manifest is None:
        return None
    return set(manifest.get("nodes", {}))


def _standing_findings_from_metadata(cfg: TycoonConfig) -> Findings | None:
    """Each node's newest captured result, or None when no captured run built a model or ran a test."""
    with _open_store(cfg) as store:
        tests = store.dbt_node_standings(resource_type="test", commands=DBT_EXECUTING_COMMANDS)
        models = store.dbt_node_standings(resource_type="model", commands=DBT_EXECUTING_COMMANDS)
    if not tests and not models:
        return None

    current = _current_node_ids(cfg.dbt_project_dir)

    def kept(unique_id: str) -> bool:
        return current is None or unique_id in current

    fires = tuple(
        Finding(test=_short_name(unique_id), status=standing.latest_status)
        for unique_id, standing in sorted(tests.items())
        if standing.latest_status in FIRE_STATUSES and kept(unique_id)
    )
    models_errored = sum(
        1 for unique_id, standing in models.items() if standing.latest_status == "error" and kept(unique_id)
    )
    return Findings(origin="metadata", fires=fires, models_errored=models_errored)


def _findings_from_run_results(dbt_dir: Path) -> Findings | None:
    """Failing tests from dbt's own ``run_results.json``, or None when no build or test run wrote it.

    Statuses live in ``run_results.json``; ``manifest.json`` describes the
    project and never carries them (the same distinction the city's loader
    makes).
    """
    results_path = dbt_dir / "target" / "run_results.json"
    if not results_path.exists():
        return None
    try:
        data = json.loads(results_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None

    command = (data.get("args") or {}).get("which")
    if command is not None and command not in DBT_EXECUTING_COMMANDS:
        return None  # `docs generate` writes this file too, with every node `success`

    fires: list[Finding] = []
    models_errored = 0
    for result in data.get("results", []):
        unique_id = str(result.get("unique_id", ""))
        status = str(result.get("status", "")).lower()
        if unique_id.startswith("test.") and status in FIRE_STATUSES:
            fires.append(Finding(test=_short_name(unique_id), status=status))
        elif unique_id.startswith("model.") and status == "error":
            models_errored += 1
    ordered = tuple(sorted(fires, key=lambda finding: (finding.test, finding.status)))
    return Findings(origin="run_results", fires=ordered, models_errored=models_errored)


def _invocation_for_history_id(store: MetadataBackend, prefix: str) -> list[str]:
    """Map the id `tycoon data history` prints for a dbt run to its invocation id.

    History lists the ``DbtRunCompleted`` event, whose id is not dbt's
    invocation id. The same transform call captures the run into ``dbt_runs``
    moments after it writes the event (moments before, up to v0.2.6), so the
    match is the capture with the same command that belongs to this event (see
    ``_capture_owner``). Returns a list so an ambiguous history prefix can be
    reported as such.
    """
    events = [
        event
        for event in store.query_events(EventFilter(event_type="dbt_run_completed"))
        if isinstance(event, DbtRunCompleted)
    ]
    matches = [event for event in events if event.event_id.startswith(prefix)]
    if len(matches) != 1:
        return [event.event_id for event in matches]
    event = matches[0]
    window = (event.timestamp - EVENT_CAPTURE_WINDOW, event.timestamp + EVENT_CAPTURE_WINDOW)
    same_command = [other for other in events if other.command == event.command]
    owned = [
        (abs(run.captured_at - event.timestamp), run.invocation_id)
        for run in store.dbt_invocations(command=event.command, captured_between=window)
        if run.captured_at is not None
        and _capture_owner(run.captured_at, run.elapsed_seconds, same_command) == event.event_id
    ]
    return [min(owned)[1]] if owned else []


def _capture_owner(captured_at: datetime, elapsed: float | None, events: list[DbtRunCompleted]) -> str | None:
    """The id of the ``DbtRunCompleted`` event a ``dbt_runs`` row was captured with.

    It is one of the two events next to the capture in time, since a transform
    writes its event right after the capture (up to v0.2.6) or right before it
    (from v0.2.7). An event further away has another event in between, so it
    belongs to another transform; that also keeps a transform that skipped the
    capture (stale run_results.json) from borrowing a neighbour's run. Of the two,
    the one whose duration is the capture's elapsed time wins, as both come from
    the same run_results.json; then the nearer one.
    """
    before = max((e for e in events if e.timestamp <= captured_at), key=lambda e: e.timestamp, default=None)
    after = min((e for e in events if e.timestamp >= captured_at), key=lambda e: e.timestamp, default=None)
    near = [e for e in (before, after) if e is not None and abs(e.timestamp - captured_at) <= EVENT_CAPTURE_WINDOW]
    if not near:
        return None
    owner = min(near, key=lambda e: (e.duration_seconds != elapsed, abs(e.timestamp - captured_at)))
    return owner.event_id
