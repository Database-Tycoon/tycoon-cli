"""Read dbt's ``source freshness`` artifacts and build a SourceFreshnessChecked event.

dbt 1.12 leaves a source that hit a runtime error out of
``target/sources.json``: ``FreshnessExecutionResultArtifact.from_result``
keeps only completed results. Its JSON file log (``--log-format-file json``)
still names the source and carries the error text, so the two are merged.
Rows from ``sources.json`` win; the log only adds runtime errors the
artifact is missing. When a later dbt writes those rows again, the merge
adds nothing.

dbt rotates its file log (10 MB by default), so the newest backup,
``dbt.log.1``, is read too: a rollover in the middle of a run would
otherwise split a source's status line from its error text.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from typing import Any

from pydantic import BaseModel, Field, ValidationError

from tycoon.core.events import SourceFreshnessChecked, SourceFreshnessResult

FRESHNESS_LOG_DIR = Path(".tycoon") / "logs" / "dbt-freshness"

_RUNTIME_ERROR = "runtime error"


@dataclass(frozen=True)
class FreshnessArtifacts:
    invocation_id: str | None
    elapsed_seconds: float | None
    results: tuple[SourceFreshnessResult, ...]
    problem: str | None


class _ArtifactRow(BaseModel):
    unique_id: str
    status: str
    max_loaded_at: datetime | None = None
    snapshotted_at: datetime | None = None
    max_loaded_at_time_ago_in_s: float | None = None
    error: str | None = None


class _ArtifactMetadata(BaseModel):
    invocation_id: str | None = None


class _SourcesArtifact(BaseModel):
    metadata: _ArtifactMetadata = Field(default_factory=_ArtifactMetadata)
    elapsed_time: float | None = None
    # Rows are validated one at a time, so a row a later dbt writes in a
    # shape this reader doesn't know costs that row, not the whole file.
    results: list[Any] = Field(default_factory=list)


def _result_from_row(row: _ArtifactRow) -> SourceFreshnessResult:
    max_loaded_at = row.max_loaded_at
    age_seconds = row.max_loaded_at_time_ago_in_s
    # dbt 1.12 writes year 1 in UTC and an age of about 2,000 years for a
    # source whose loaded_at_field holds only NULLs. Neither is a last-load time.
    if (
        max_loaded_at is not None
        and max_loaded_at.replace(tzinfo=None) == datetime.min
        and not max_loaded_at.utcoffset()
    ):
        max_loaded_at = None
        age_seconds = None
    return SourceFreshnessResult(
        unique_id=row.unique_id,
        status=row.status,
        max_loaded_at=max_loaded_at,
        snapshotted_at=row.snapshotted_at,
        age_seconds=age_seconds,
        error=row.error,
    )


def _read_sources_json(path: Path, started_at: float) -> tuple[_SourcesArtifact | None, str | None]:
    try:
        if path.stat().st_mtime < started_at:
            return None, f"{path} was not written by this dbt run"
        return _SourcesArtifact.model_validate_json(path.read_bytes()), None
    except FileNotFoundError:
        return None, f"{path} was not written by this dbt run"
    except (OSError, ValidationError) as exc:
        return None, f"could not read {path}: {exc}"


def _valid_rows(artifact: _SourcesArtifact, path: Path) -> tuple[list[SourceFreshnessResult], str | None]:
    results: list[SourceFreshnessResult] = []
    skipped: list[str] = []
    for index, raw in enumerate(artifact.results):
        try:
            results.append(_result_from_row(_ArtifactRow.model_validate(raw)))
        except ValidationError as exc:
            unique_id = raw.get("unique_id") if isinstance(raw, dict) else None
            label = unique_id if isinstance(unique_id, str) else f"row {index}"
            skipped.append(f"{label}: {exc.errors()[0]['msg']}")
    if not skipped:
        return results, None
    return results, f"skipped {len(skipped)} unreadable row(s) in {path}: " + "; ".join(skipped)


def _read_log_lines(log_dir: Path) -> tuple[list[dict], str | None]:
    rotated, rotated_problem = _read_log_file(log_dir / "dbt.log.1")
    current, current_problem = _read_log_file(log_dir / "dbt.log")
    return rotated + current, current_problem or rotated_problem


def _read_log_file(path: Path) -> tuple[list[dict], str | None]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return [], None
    except OSError as exc:
        return [], f"could not read {path}: {exc}"
    lines: list[dict] = []
    for raw in text.splitlines():
        # A line cut short by a crash, or a plain-text line from a run made
        # without --log-format-file json, says nothing about this invocation.
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and isinstance(parsed.get("info"), dict):
            lines.append(parsed)
    return lines, None


def _parse_log_ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _invocation_started_since(lines: list[dict], started_at: float) -> str | None:
    since = datetime.fromtimestamp(started_at, tz=UTC)
    invocation_id: str | None = None
    for line in lines:
        info = line["info"]
        if info.get("name") != "MainReportVersion":
            continue
        ts = _parse_log_ts(info.get("ts"))
        if ts is not None and ts >= since:
            invocation_id = info.get("invocation_id")
    return invocation_id


def _node_id(line: dict) -> str | None:
    data = line.get("data")
    node = data.get("node_info") if isinstance(data, dict) else None
    unique_id = node.get("unique_id") if isinstance(node, dict) else None
    return unique_id if isinstance(unique_id, str) and unique_id else None


def _runtime_errors_from_log(lines: list[dict], invocation_id: str) -> list[SourceFreshnessResult]:
    errored: list[str] = []
    messages: dict[str, str] = {}
    for line in lines:
        info = line["info"]
        if info.get("invocation_id") != invocation_id:
            continue
        unique_id = _node_id(line)
        if unique_id is None:
            continue
        name = info.get("name")
        if name == "LogFreshnessResult" and line["data"].get("status") == _RUNTIME_ERROR:
            if unique_id not in errored:
                errored.append(unique_id)
        elif name == "RunResultError" and isinstance(line["data"].get("msg"), str):
            messages[unique_id] = line["data"]["msg"]
    return [SourceFreshnessResult(unique_id=u, status=_RUNTIME_ERROR, error=messages.get(u)) for u in errored]


def read_freshness_artifacts(sources_json: Path, log_dir: Path, *, started_at: float) -> FreshnessArtifacts:
    """Read what one ``dbt source freshness`` run left behind.

    ``started_at`` is the epoch time just before dbt started. A
    ``sources.json`` older than that, and log lines from any other
    invocation, belong to an earlier run and are ignored. Never raises for
    a missing or unreadable artifact; the reason is returned in ``problem``.
    """
    artifact, problem = _read_sources_json(sources_json, started_at)
    lines, log_problem = _read_log_lines(log_dir)

    results: list[SourceFreshnessResult] = []
    if artifact is not None:
        results, problem = _valid_rows(artifact, sources_json)
    invocation_id = artifact.metadata.invocation_id if artifact else None
    if invocation_id is None:
        invocation_id = _invocation_started_since(lines, started_at)

    if invocation_id is not None:
        recorded = {r.unique_id for r in results}
        results.extend(r for r in _runtime_errors_from_log(lines, invocation_id) if r.unique_id not in recorded)

    return FreshnessArtifacts(
        invocation_id=invocation_id,
        elapsed_seconds=artifact.elapsed_time if artifact else None,
        results=tuple(results),
        problem=problem or log_problem,
    )


def freshness_event(
    artifacts: FreshnessArtifacts,
    *,
    target: str,
    select: str | None,
    exit_code: int,
    started_at: float,
    finished_at: float,
    output_error: str | None,
) -> SourceFreshnessChecked:
    """Build the event for one run from its artifacts and dbt's exit code.

    ``output_error`` is dbt's own summary of a failure, used when dbt exited
    non-zero without any source in error (a crash or a usage error).
    """
    any_source_errored = any(r.errored for r in artifacts.results)
    if exit_code != 0 and not any_source_errored and output_error:
        error: str | None = output_error
    else:
        error = artifacts.problem
    duration = artifacts.elapsed_seconds if artifacts.elapsed_seconds is not None else finished_at - started_at
    return SourceFreshnessChecked(
        source_id="dbt",
        runtime_id="dbt",
        timestamp=datetime.fromtimestamp(started_at, tz=UTC),
        target=target,
        select=select,
        dbt_invocation_id=artifacts.invocation_id,
        duration_seconds=duration,
        exit_code=exit_code,
        error=error,
        sources=list(artifacts.results),
    )
