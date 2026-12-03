from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from tycoon.core.events import (
    BaseEvent,
    DbtRunCompleted,
    RunCompleted,
    RunFailed,
    SourceFreshnessChecked,
    SourceFreshnessResult,
)
from tycoon.core.metadata import MetadataBackend


@dataclass(frozen=True)
class RunSummary:
    run_id: str
    source_id: str
    runtime_id: str
    status: str
    started_at: datetime
    duration_seconds: float
    rows_total: int
    command: str | None = None
    zero_rows: bool = False
    warned: bool = False
    # Freshness runs only: how many sources warned and how many were in error.
    sources_warned: int = 0
    sources_errored: int = 0


@dataclass(frozen=True)
class RunDetail:
    summary: RunSummary
    rows_by_table: dict[str, int]
    tables_created: list[str]
    error: str | None
    warnings: list[str] = field(default_factory=list)
    freshness: tuple[SourceFreshnessResult, ...] = ()


def _summarize_completed(e: RunCompleted) -> RunSummary:
    return RunSummary(
        run_id=e.load_id or e.event_id,
        source_id=e.source_id,
        runtime_id=e.runtime_id,
        status="success",
        started_at=e.timestamp,
        duration_seconds=e.duration_seconds,
        rows_total=sum((e.rows_loaded or {}).values()),
        zero_rows=e.zero_rows,
    )


def _summarize_dbt(e: DbtRunCompleted) -> RunSummary:
    return RunSummary(
        run_id=e.event_id,
        source_id=e.source_id,
        runtime_id=e.runtime_id,
        status="failed" if e.failed else "success",
        started_at=e.timestamp,
        duration_seconds=e.duration_seconds,
        rows_total=e.models_run,
        command=e.command,
        # For dbt, "zero rows" means zero nodes: a selector that matched
        # nothing exits 0, which shouldn't read as a healthy run (gh-377).
        zero_rows=not e.failed and e.models_run == 0,
    )


def _dbt_error(e: DbtRunCompleted) -> str | None:
    if e.exit_code in (None, 0):
        return e.error
    exited = f"dbt exited with code {e.exit_code}"
    return f"{exited}: {e.error}" if e.error else exited


def _summarize_freshness(e: SourceFreshnessChecked) -> RunSummary:
    return RunSummary(
        run_id=e.event_id,
        source_id=e.source_id,
        runtime_id=e.runtime_id,
        status="failed" if e.failed else "success",
        started_at=e.timestamp,
        duration_seconds=e.duration_seconds,
        rows_total=len(e.sources),
        command="source freshness",
        zero_rows=not e.failed and not e.sources,
        warned=e.warned,
        sources_warned=sum(1 for s in e.sources if s.warned),
        sources_errored=sum(1 for s in e.sources if s.errored),
    )


def _freshness_error(e: SourceFreshnessChecked) -> str | None:
    if e.error or e.exit_code == 0:
        return e.error
    exited = f"dbt exited with code {e.exit_code}"
    errored = sum(1 for s in e.sources if s.errored)
    if not errored:
        return exited
    noun = "source" if errored == 1 else "sources"
    return f"{exited}: {errored} {noun} in error"


def _summarize_failed(e: RunFailed) -> RunSummary:
    return RunSummary(
        run_id=e.event_id,
        source_id=e.source_id,
        runtime_id=e.runtime_id,
        status="failed",
        started_at=e.timestamp,
        duration_seconds=0.0,
        rows_total=0,
    )


def _summarize(e: BaseEvent) -> RunSummary | None:
    if isinstance(e, RunCompleted):
        return _summarize_completed(e)
    if isinstance(e, RunFailed):
        return _summarize_failed(e)
    if isinstance(e, DbtRunCompleted):
        return _summarize_dbt(e)
    if isinstance(e, SourceFreshnessChecked):
        return _summarize_freshness(e)
    return None


def _detail(summary: RunSummary, e: BaseEvent) -> RunDetail | None:
    if isinstance(e, RunCompleted):
        return RunDetail(
            summary=summary,
            rows_by_table=e.rows_loaded or {},
            tables_created=e.tables_created or [],
            error=None,
            warnings=list(e.warnings),
        )
    if isinstance(e, RunFailed):
        return RunDetail(summary=summary, rows_by_table={}, tables_created=[], error=e.error)
    if isinstance(e, DbtRunCompleted):
        return RunDetail(summary=summary, rows_by_table={}, tables_created=[], error=_dbt_error(e))
    if isinstance(e, SourceFreshnessChecked):
        return RunDetail(
            summary=summary,
            rows_by_table={},
            tables_created=[],
            error=_freshness_error(e),
            freshness=tuple(e.sources),
        )
    return None


class HistoryRepository:
    def __init__(self, backend: MetadataBackend) -> None:
        self._backend = backend

    def list_runs(self, limit: int | None = 20) -> list[RunSummary]:
        summaries = [s for e in self._backend.query_events() if (s := _summarize(e)) is not None]
        summaries.sort(key=lambda s: s.started_at, reverse=True)
        if limit is not None:
            return summaries[:limit]
        return summaries

    def get_run(self, run_id_prefix: str) -> RunDetail | None:
        if not run_id_prefix:
            return None
        matches: list[tuple[RunSummary, BaseEvent]] = []
        for e in self._backend.query_events():
            summary = _summarize(e)
            if summary is not None and summary.run_id.startswith(run_id_prefix):
                matches.append((summary, e))

        if len(matches) == 0:
            return None
        if len(matches) > 1:
            ids = ", ".join(s.run_id for s, _ in matches)
            raise ValueError(f"Ambiguous prefix '{run_id_prefix}' matches {len(matches)} runs: {ids}")

        summary, event = matches[0]
        return _detail(summary, event)
