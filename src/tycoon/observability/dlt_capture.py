"""Read dlt's load history and run traces, and record them in the metadata store."""

from __future__ import annotations

import os
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import duckdb

from tycoon.core.errors import MetadataError, failure_summary
from tycoon.core.ledger import DltTrace, DltTraceJob, DltTraceStep
from tycoon.core.metadata import MetadataBackend
from tycoon.deprecation import TycoonWarning
from tycoon.destinations.duckdb import DuckDBDestination
from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend


@contextmanager
def _opened(metadata_db: Path | MetadataBackend) -> Iterator[MetadataBackend]:
    """The backend to record into: a file path is opened (and closed) here, an open backend is used as given."""
    if isinstance(metadata_db, (str, os.PathLike)):
        with DuckDBFileBackend(Path(metadata_db)) as backend:
            yield backend
    else:
        yield metadata_db


# ---------------------------------------------------------------------------
# dlt capture
# ---------------------------------------------------------------------------


def capture_dlt(metadata_db: Path | MetadataBackend, raw_db: Path) -> int:
    """Mirror the dlt loads in the DuckDB file ``raw_db`` into run history.

    Every schema's ``_dlt_loads`` rows go to ``dlt_runs``, and each user
    table's row count per load to ``dlt_rows_by_table``. Loads captured
    before are left as they are, so calling it again adds nothing.

    ``metadata_db`` is the store's file, opened for this capture and closed
    after, or an open backend, which is used and left open.

    Returns how many loads ``raw_db`` holds, captured before or not, and 0
    when ``raw_db`` doesn't exist.
    """
    if not raw_db.exists():
        return 0
    with _opened(metadata_db) as backend:
        return backend.mirror_dlt_loads(DuckDBDestination(raw_db))


# ---------------------------------------------------------------------------
# dlt trace capture (trace.pickle → dlt_trace_runs / _steps / _jobs)
# ---------------------------------------------------------------------------


def _default_pipelines_dir() -> Path:
    """The directory dlt itself uses when a pipeline sets no ``pipelines_dir``.

    Asking dlt rather than assuming ``~/.dlt/pipelines`` keeps capture in step
    with ``DLT_DATA_DIR`` and dlt's other fallbacks (gh-394).
    """
    from dlt.common.pipeline import get_dlt_pipelines_dir

    return Path(get_dlt_pipelines_dir())


def _trace_pickle_path(pipeline_name: str, pipelines_dir: Path | None = None) -> Path:
    """Return the trace.pickle path for a dlt pipeline."""
    base = pipelines_dir if pipelines_dir is not None else _default_pipelines_dir()
    return base / pipeline_name / "trace.pickle"


def _load_trace_dict(pipeline_name: str, pipelines_dir: Path | None = None) -> dict | None:
    """Unpickle trace.pickle and normalize to the asdict() form.

    dlt serializes ``PipelineTrace`` objects to ``trace.pickle`` — we convert
    to a plain dict so the rest of the pipeline operates on simple types and
    tests can construct synthetic inputs without importing dlt internals.
    """
    import pickle

    path = _trace_pickle_path(pipeline_name, pipelines_dir)
    if not path.exists():
        return None
    try:
        with path.open("rb") as f:
            obj = pickle.load(f)
    except (OSError, pickle.UnpicklingError, EOFError, AttributeError):
        return None

    to_dict = getattr(obj, "asdict", None)
    if callable(to_dict):
        try:
            return to_dict()
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            # What PipelineTrace.asdict() raises on step data from another dlt version.
            warnings.warn(
                f"Could not read the dlt trace for pipeline '{pipeline_name}' ({type(exc).__name__}: {exc}); "
                "run history will lack this run's step and job details.",
                TycoonWarning,
                stacklevel=2,
            )
            return None
    return obj if isinstance(obj, dict) else None


def _coerce_ts(value) -> datetime | None:
    """Trace timestamps arrive as either datetime objects or ISO strings."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _duration_s(start, finish) -> float | None:
    s = _coerce_ts(start)
    f = _coerce_ts(finish)
    if s is None or f is None:
        return None
    return (f - s).total_seconds()


def _derive_success_and_exception(steps: list[dict]) -> tuple[bool, str | None]:
    """A trace is successful when no step raised. First exception wins."""
    first_exc: str | None = None
    for step in steps:
        exc = step.get("step_exception")
        if exc:
            # dlt stores exceptions as strings already; truncate defensively
            first_exc = str(exc)[:2000]
            break
    return (first_exc is None), first_exc


def _job_records(step_info: dict) -> tuple[DltTraceJob, ...]:
    """The jobs a load or run step reported, skipping any without a load id or job id."""
    jobs: list[DltTraceJob] = []
    for pkg in step_info.get("load_packages") or []:
        load_id = pkg.get("load_id")
        if not load_id:
            continue
        for job in pkg.get("jobs") or []:
            job_id = job.get("job_id") or job.get("file_id")
            if not job_id:
                continue
            jobs.append(
                DltTraceJob(
                    load_id=load_id,
                    job_id=job_id,
                    table_name=job.get("table_name"),
                    file_format=job.get("file_format"),
                    state=job.get("state"),
                    file_size_bytes=job.get("file_size"),
                    elapsed_s=job.get("elapsed"),
                    failed_message=job.get("failed_message"),
                    created_at=_coerce_ts(job.get("created_at")),
                )
            )
    return tuple(jobs)


def _step_record(step: dict) -> DltTraceStep:
    name = step.get("step") or "unknown"
    started_at = _coerce_ts(step.get("started_at"))
    finished_at = _coerce_ts(step.get("finished_at"))
    duration_s = _duration_s(step.get("started_at"), step.get("finished_at"))
    exception = str(step.get("step_exception"))[:2000] if step.get("step_exception") else None
    return DltTraceStep(
        step=name,
        started_at=started_at,
        finished_at=finished_at,
        duration_s=duration_s,
        exception=exception,
        jobs=_job_records(step.get("step_info") or {}) if name in ("load", "run") else (),
    )


def _trace_record(transaction_id: str | int, trace: dict) -> DltTrace:
    """Turn a trace dict into the run to record. Values are kept as the trace held them."""
    steps = trace.get("steps") or []
    started_at = _coerce_ts(trace.get("started_at"))
    finished_at = _coerce_ts(trace.get("finished_at"))
    duration_s = _duration_s(trace.get("started_at"), trace.get("finished_at"))
    success, exception = _derive_success_and_exception(steps)
    return DltTrace(
        transaction_id=transaction_id,
        pipeline_name=trace.get("pipeline_name"),
        started_at=started_at,
        finished_at=finished_at,
        duration_s=duration_s,
        engine_version=trace.get("engine_version"),
        success=success,
        exception=exception,
        steps=tuple(_step_record(step) for step in steps),
    )


def capture_dlt_trace_from_dict(metadata_db: Path | MetadataBackend, trace: dict) -> str | None:
    """Record one dlt trace (as returned by ``PipelineTrace.asdict()``).

    Idempotent: re-calling with the same ``transaction_id`` is a no-op.
    ``metadata_db`` is the store's file or an open backend, as for
    :func:`capture_dlt`. Returns the transaction_id on capture, None on skip.
    """
    transaction_id = trace.get("transaction_id")
    if not transaction_id:
        return None
    with _opened(metadata_db) as backend:
        # Checked before the trace is read, so a recorded run is skipped even when its steps can't be read.
        if backend.has_dlt_trace(transaction_id):
            return None
        recorded = backend.record_dlt_trace(_trace_record(transaction_id, trace))
    return transaction_id if recorded else None


def capture_dlt_trace(
    metadata_db: Path | MetadataBackend,
    pipeline_name: str,
    pipelines_dir: Path | None = None,
) -> str | None:
    """Load ``<pipelines_dir>/<name>/trace.pickle`` and capture it.

    Without ``pipelines_dir``, reads from wherever dlt keeps pipelines by
    default (``DLT_DATA_DIR``, else ``~/.dlt/pipelines``).

    Returns the transaction_id on capture, None if the trace is missing or
    already present in the metadata DB.
    """
    trace = _load_trace_dict(pipeline_name, pipelines_dir)
    if trace is None:
        return None
    return capture_dlt_trace_from_dict(metadata_db, trace)


# ---------------------------------------------------------------------------
# Best-effort wrappers for call sites that must never raise
# ---------------------------------------------------------------------------

_CAPTURE_ERRORS = (duckdb.Error, OSError, ValueError, MetadataError)
"""Failures a capture can expect after an ingest; ``MetadataError`` is a store the backend could not open."""


def capture_dlt_safe(metadata_db: Path, raw_db: Path) -> None:
    """Best-effort wrapper around capture_dlt; warns instead of raising."""
    try:
        capture_dlt(metadata_db, raw_db)
    except _CAPTURE_ERRORS as exc:
        warnings.warn(
            f"Could not record dlt loads in run history at {metadata_db} ({failure_summary(exc)}); "
            "the ingest itself was not affected.",
            TycoonWarning,
            stacklevel=2,
        )


def capture_dlt_trace_safe(
    metadata_db: Path,
    pipeline_name: str | None,
    pipelines_dir: Path | None = None,
) -> None:
    """Best-effort wrapper around capture_dlt_trace; warns instead of raising.

    A ``None`` pipeline_name is a no-op — the runner may not always know the
    pipeline name (legacy paths) and we'd rather skip the enrichment than
    crash the ingest.
    """
    if not pipeline_name:
        return
    try:
        capture_dlt_trace(metadata_db, pipeline_name, pipelines_dir)
    except _CAPTURE_ERRORS as exc:
        warnings.warn(
            f"Could not record the dlt trace for pipeline '{pipeline_name}' in run history at {metadata_db} "
            f"({failure_summary(exc)}); the ingest itself was not affected.",
            TycoonWarning,
            stacklevel=2,
        )
