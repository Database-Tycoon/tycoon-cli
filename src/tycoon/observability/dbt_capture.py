"""Read dbt's run results and manifest, and record them in the metadata store."""

from __future__ import annotations

import json
import os
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import duckdb

from tycoon.core.errors import MetadataError, MetadataUnavailable, failure_summary
from tycoon.core.events import DBT_ERROR_STATUSES
from tycoon.core.ledger import DbtInvocation, DbtNodeExecution, ManifestSnapshot, SchemaChange
from tycoon.core.metadata import MetadataBackend
from tycoon.deprecation import TycoonWarning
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
# dbt capture
# ---------------------------------------------------------------------------


def _parse_run_results_timestamp(ts: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp from dbt's run_results.json."""
    if not ts:
        return None
    try:
        cleaned = ts.replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned)
    except ValueError:
        return None


def _resource_type_from_unique_id(unique_id: str) -> str:
    """dbt unique_id is '<resource_type>.<project>.<name>'. Return resource_type."""
    return unique_id.split(".", 1)[0] if "." in unique_id else ""


def _earliest_started_at(results: list[dict]) -> datetime | None:
    """Find the earliest 'started_at' across every node's timing list."""
    earliest: datetime | None = None
    for res in results:
        for timing in res.get("timing", []) or []:
            ts = _parse_run_results_timestamp(timing.get("started_at"))
            if ts is None:
                continue
            if earliest is None or ts < earliest:
                earliest = ts
    return earliest


def _timing_duration(result: dict, name: str) -> float | None:
    """Return the duration in seconds of a named timing ('compile' / 'execute')."""
    for t in result.get("timing", []) or []:
        if t.get("name") != name:
            continue
        started = _parse_run_results_timestamp(t.get("started_at"))
        completed = _parse_run_results_timestamp(t.get("completed_at"))
        if started and completed:
            return (completed - started).total_seconds()
    return None


def _parse_run_results(data: object, command: str | None, exit_code: int | None) -> DbtInvocation | None:
    """Turn run_results.json into the invocation to record.

    Returns None when the top level is not shaped like dbt's or there is no invocation_id.
    Entries that are not node results (not an object, or no string ``status``) are skipped.
    A field of the wrong type deeper in the file raises ``AttributeError``, ``KeyError``
    or ``TypeError``.
    """
    if not isinstance(data, dict):
        return None
    metadata = data.get("metadata") or {}
    args = data.get("args") or {}
    results = data.get("results") or []
    if not (isinstance(metadata, dict) and isinstance(args, dict) and isinstance(results, list)):
        return None
    results = [r for r in results if isinstance(r, dict) and isinstance(r.get("status"), str)]

    invocation_id = metadata.get("invocation_id")
    if not invocation_id:
        return None

    if exit_code is not None:
        success = exit_code == 0
    else:
        success = not any(res["status"].lower() in DBT_ERROR_STATUSES for res in results)
    started_at = _earliest_started_at(results) or _parse_run_results_timestamp(metadata.get("generated_at"))

    models_ok = models_error = tests_passed = tests_failed = 0
    nodes: list[DbtNodeExecution] = []
    for res in results:
        status = res["status"].lower()
        unique_id = res.get("unique_id", "")
        resource_type = _resource_type_from_unique_id(unique_id)
        if resource_type == "model":
            if status == "success":
                models_ok += 1
            elif status == "error":
                models_error += 1
        elif resource_type == "test":
            if status == "pass":
                tests_passed += 1
            elif status in ("fail", "error", "warn"):
                tests_failed += 1
        adapter = res.get("adapter_response") or {}
        nodes.append(
            DbtNodeExecution(
                unique_id=unique_id,
                resource_type=resource_type,
                status=res["status"],
                execution_time_s=res.get("execution_time"),
                rows_affected=adapter.get("rows_affected"),
                compile_time_s=_timing_duration(res, "compile"),
                message=res.get("message"),
            )
        )

    return DbtInvocation(
        invocation_id=invocation_id,
        command=command or args.get("which") or args.get("rpc_method") or "unknown",
        started_at=started_at,
        elapsed_s=data.get("elapsed_time"),
        success=success,
        models_ok=models_ok,
        models_errored=models_error,
        tests_passed=tests_passed,
        tests_failed=tests_failed,
        dbt_version=metadata.get("dbt_version"),
        target=args.get("target"),
        nodes=tuple(nodes),
    )


def capture_dbt(
    metadata_db: Path | MetadataBackend,
    dbt_project_dir: Path,
    command: str | None = None,
    exit_code: int | None = None,
) -> str | None:
    """Parse run_results.json and record one invocation and one row per node.

    ``metadata_db`` is an open backend, or the path of a DuckDB file to open
    for this one capture.

    ``success`` comes from dbt's ``exit_code`` when the caller has it, and
    otherwise from the node statuses, since run_results.json carries no
    top-level success flag.

    Returns the invocation_id on successful capture, or None if
    run_results.json is missing / malformed / duplicate. Entries that are not
    node results (not an object, or no string ``status``) are skipped.
    Only the store can raise: ``MetadataUnavailable`` when a file path can't
    be opened, and DuckDB's own error when a write fails.
    """
    results_path = dbt_project_dir / "target" / "run_results.json"
    if not results_path.exists():
        return None

    try:
        data = json.loads(results_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None

    try:
        invocation = _parse_run_results(data, command, exit_code)
    except (AttributeError, KeyError, TypeError):
        return None  # a field not shaped like dbt's, as in a hand-edited file
    if invocation is None:
        return None

    with _opened(metadata_db) as backend:
        recorded = backend.record_dbt_invocation(invocation)
    return invocation.invocation_id if recorded else None


# ---------------------------------------------------------------------------
# dbt manifest capture (manifest.json → fingerprint + schema diff)
# ---------------------------------------------------------------------------

_FINGERPRINTED_RESOURCE_TYPES = {"model", "seed", "snapshot"}

# DuckDB PRIMARY KEY columns must be NOT NULL. Use an empty string as a
# sentinel for change rows whose natural column_name is N/A (model-level
# changes like model_added / model_removed / sql_changed).
_NO_COLUMN_SENTINEL = ""


def _as_text(value: object) -> str:
    """A manifest value as the string the stored fingerprint holds; ``""`` when empty."""
    if not value:
        return ""
    return value if isinstance(value, str) else str(value)


def _extract_manifest_fingerprint(manifest: dict) -> dict[str, dict]:
    """Reduce a dbt manifest to the minimum needed for a schema diff.

    Returns ``{unique_id: {checksum, resource_type, columns: {name: type}}}``.
    Non-model/seed/snapshot nodes are dropped to keep the fingerprint small.
    """
    nodes = manifest.get("nodes") or {}
    out: dict[str, dict] = {}
    for unique_id, node in nodes.items():
        if not isinstance(node, dict):
            continue
        resource_type = node.get("resource_type")
        if resource_type not in _FINGERPRINTED_RESOURCE_TYPES:
            continue
        checksum_val = ""
        checksum_obj = node.get("checksum") or {}
        if isinstance(checksum_obj, dict):
            checksum_val = _as_text(checksum_obj.get("checksum"))
        columns_raw = node.get("columns") or {}
        columns: dict[str, str] = {}
        if isinstance(columns_raw, dict):
            for col_name, col in columns_raw.items():
                if isinstance(col, dict):
                    columns[col_name] = _as_text(col.get("data_type"))
                else:
                    columns[col_name] = ""
        out[unique_id] = {
            "resource_type": resource_type,
            "checksum": checksum_val,
            "columns": columns,
        }
    return out


def _diff_fingerprints(
    prev: dict[str, dict] | None,
    curr: dict[str, dict],
) -> list[dict]:
    """Return a list of change records between two fingerprints.

    Each record is a flat dict with keys ``change_type``, ``unique_id``,
    ``column_name`` (or ''), ``old_value`` / ``new_value`` (or None).
    Returns an empty list when ``prev`` is None (first capture has nothing
    to diff against).
    """
    if prev is None:
        return []

    changes: list[dict] = []
    prev_ids = set(prev)
    curr_ids = set(curr)

    for uid in sorted(curr_ids - prev_ids):
        changes.append(
            {
                "change_type": "model_added",
                "unique_id": uid,
                "column_name": _NO_COLUMN_SENTINEL,
                "old_value": None,
                "new_value": curr[uid].get("resource_type"),
            }
        )
    for uid in sorted(prev_ids - curr_ids):
        changes.append(
            {
                "change_type": "model_removed",
                "unique_id": uid,
                "column_name": _NO_COLUMN_SENTINEL,
                "old_value": prev[uid].get("resource_type"),
                "new_value": None,
            }
        )

    for uid in sorted(prev_ids & curr_ids):
        p = prev[uid]
        c = curr[uid]
        p_sum = p.get("checksum") or ""
        c_sum = c.get("checksum") or ""
        if p_sum != c_sum:
            changes.append(
                {
                    "change_type": "sql_changed",
                    "unique_id": uid,
                    "column_name": _NO_COLUMN_SENTINEL,
                    "old_value": p_sum[:64] or None,
                    "new_value": c_sum[:64] or None,
                }
            )

        p_cols = p.get("columns") or {}
        c_cols = c.get("columns") or {}
        p_col_set = set(p_cols)
        c_col_set = set(c_cols)
        for col in sorted(c_col_set - p_col_set):
            changes.append(
                {
                    "change_type": "column_added",
                    "unique_id": uid,
                    "column_name": col,
                    "old_value": None,
                    "new_value": c_cols[col] or None,
                }
            )
        for col in sorted(p_col_set - c_col_set):
            changes.append(
                {
                    "change_type": "column_removed",
                    "unique_id": uid,
                    "column_name": col,
                    "old_value": p_cols[col] or None,
                    "new_value": None,
                }
            )
        for col in sorted(p_col_set & c_col_set):
            if p_cols[col] != c_cols[col]:
                changes.append(
                    {
                        "change_type": "column_type_changed",
                        "unique_id": uid,
                        "column_name": col,
                        "old_value": p_cols[col] or None,
                        "new_value": c_cols[col] or None,
                    }
                )

    return changes


def capture_dbt_manifest(
    metadata_db: Path | MetadataBackend,
    dbt_project_dir: Path,
) -> tuple[str, int] | None:
    """Snapshot ``target/manifest.json`` and record its diff vs. the previous
    snapshot into ``dbt_schema_changes``.

    ``metadata_db`` is an open backend, or the path of a DuckDB file to open
    for this one capture. Returns ``(invocation_id, changes_recorded)`` on
    capture, or None when the manifest is missing / malformed / already
    snapshotted. Only the store can raise, as for :func:`capture_dbt`.
    """
    manifest_path = dbt_project_dir / "target" / "manifest.json"
    if not manifest_path.exists():
        return None
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None

    metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
    invocation_id = metadata.get("invocation_id") if isinstance(metadata, dict) else None
    if not invocation_id:
        return None

    try:
        fingerprint = _extract_manifest_fingerprint(manifest)
        generated_at = _parse_run_results_timestamp(metadata.get("generated_at"))
    except (AttributeError, KeyError, TypeError):
        return None  # a field not shaped like dbt's, as in a hand-edited file
    snapshot = ManifestSnapshot(
        invocation_id=invocation_id,
        generated_at=generated_at,
        dbt_schema_version=metadata.get("dbt_schema_version"),
        fingerprint=fingerprint,
    )

    with _opened(metadata_db) as backend:
        previous = backend.latest_manifest_snapshot(excluding=invocation_id)
        changes = [
            SchemaChange(**change)
            for change in _diff_fingerprints(previous.fingerprint if previous else None, fingerprint)
        ]
        recorded = backend.record_manifest_snapshot(
            snapshot, changes, previous=previous.invocation_id if previous else None
        )
    return (invocation_id, len(changes)) if recorded else None


# ---------------------------------------------------------------------------
# Wrappers that warn about the failures a capture can expect after dbt
# ---------------------------------------------------------------------------


_CAPTURE_ERRORS = (duckdb.Error, OSError, ValueError, MetadataError)
"""Failures a capture can expect after dbt has finished; anything else propagates.

``MetadataError`` is a store the backend could not open, such as a locked or
corrupt file (``MetadataUnavailable``).
"""


def is_metadata_store_failure(exc: BaseException | None) -> bool:
    """True when ``exc`` means the metadata file could not be opened or written.

    A read-only, locked or corrupt DuckDB file raises ``duckdb.IOException``, or
    ``MetadataUnavailable`` when it comes through a metadata backend. Other DuckDB
    errors, such as a conversion error from one odd value or a read the backend
    wraps in ``MetadataUnavailable`` because a table lacks a column, are not store
    failures.
    """
    if isinstance(exc, MetadataUnavailable):
        return exc.__cause__ is None or isinstance(exc.__cause__, (duckdb.IOException, OSError))
    return isinstance(exc, (duckdb.IOException, OSError))


def capture_dbt_safe(
    metadata_db: Path,
    dbt_project_dir: Path,
    command: str | None = None,
    exit_code: int | None = None,
    *,
    store_failure_reported: bool = False,
    backend: MetadataBackend | None = None,
) -> duckdb.Error | OSError | ValueError | MetadataError | None:
    """Run :func:`capture_dbt`, catching only DuckDB, file, value and run-history store errors.

    A caught error is printed as a ``TycoonWarning`` that names the cause, and returned;
    ``None`` means the capture ran or had nothing to capture. Any other exception
    propagates. ``store_failure_reported`` means the caller has already told the user
    that ``metadata_db`` could not be opened or written: a store failure (see
    :func:`is_metadata_store_failure`) is then returned without a second warning.
    ``backend`` is the store at ``metadata_db`` already open: the capture records into
    it and leaves it open, and ``metadata_db`` only names the store in the warning.
    """
    try:
        capture_dbt(metadata_db if backend is None else backend, dbt_project_dir, command, exit_code)
    except _CAPTURE_ERRORS as exc:
        _warn_unless_reported(exc, f"the dbt run in run history at {metadata_db}", store_failure_reported)
        return exc
    return None


def capture_dbt_manifest_safe(
    metadata_db: Path,
    dbt_project_dir: Path,
    *,
    store_failure_reported: bool = False,
    backend: MetadataBackend | None = None,
) -> duckdb.Error | OSError | ValueError | MetadataError | None:
    """Run :func:`capture_dbt_manifest`, catching only DuckDB, file, value and run-history store errors.

    Warns, returns and propagates as :func:`capture_dbt_safe` does, including
    ``store_failure_reported`` and ``backend``.
    """
    try:
        capture_dbt_manifest(metadata_db if backend is None else backend, dbt_project_dir)
    except _CAPTURE_ERRORS as exc:
        _warn_unless_reported(exc, f"dbt schema changes in run history at {metadata_db}", store_failure_reported)
        return exc
    return None


def _warn_unless_reported(exc: Exception, what: str, store_failure_reported: bool) -> None:
    if store_failure_reported and is_metadata_store_failure(exc):
        return
    warnings.warn(
        f"Could not record {what} ({failure_summary(exc)}); the dbt command itself was not affected.",
        TycoonWarning,
        stacklevel=3,
    )
