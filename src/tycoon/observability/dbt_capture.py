"""Record dbt invocations and manifest fingerprints in the metadata DuckDB."""

from __future__ import annotations

import json
import warnings
from datetime import UTC, datetime
from pathlib import Path

import duckdb

from tycoon.core.errors import MetadataUnavailable
from tycoon.core.events import DBT_ERROR_STATUSES
from tycoon.deprecation import TycoonWarning
from tycoon.observability.store import ensure_schema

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


def _parse_run_results(
    data: object, command: str | None, exit_code: int | None
) -> tuple[list[object], list[list[object]]] | None:
    """Turn run_results.json into a ``dbt_runs`` row (without ``captured_at``) and ``dbt_nodes`` rows.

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
    node_rows: list[list[object]] = []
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
        node_rows.append(
            [
                invocation_id,
                unique_id,
                resource_type,
                res["status"],
                res.get("execution_time"),
                adapter.get("rows_affected"),
                _timing_duration(res, "compile"),
                res.get("message"),
            ]
        )

    run_row: list[object] = [
        invocation_id,
        command or args.get("which") or args.get("rpc_method") or "unknown",
        started_at,
        data.get("elapsed_time"),
        success,
        models_ok,
        models_error,
        tests_passed,
        tests_failed,
        metadata.get("dbt_version"),
        args.get("target"),
    ]
    return run_row, node_rows


def capture_dbt(
    metadata_db: Path,
    dbt_project_dir: Path,
    command: str | None = None,
    exit_code: int | None = None,
) -> str | None:
    """Parse run_results.json and insert one invocation + one row per node.

    ``success`` comes from dbt's ``exit_code`` when the caller has it, and
    otherwise from the node statuses, since run_results.json carries no
    top-level success flag.

    Returns the invocation_id on successful capture, or None if
    run_results.json is missing / malformed / duplicate. Entries that are not
    node results (not an object, or no string ``status``) are skipped.
    Only the database writes can raise.
    """
    results_path = dbt_project_dir / "target" / "run_results.json"
    if not results_path.exists():
        return None

    try:
        data = json.loads(results_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None

    try:
        parsed = _parse_run_results(data, command, exit_code)
    except (AttributeError, KeyError, TypeError):
        return None  # a field not shaped like dbt's, as in a hand-edited file
    if parsed is None:
        return None
    run_row, node_rows = parsed
    invocation_id = run_row[0]

    ensure_schema(metadata_db)

    con = duckdb.connect(str(metadata_db))
    try:
        pre = con.execute("SELECT 1 FROM dbt_runs WHERE invocation_id = ?", [invocation_id]).fetchone()
        if pre is not None:
            return None  # already captured

        con.execute(
            """
            INSERT INTO dbt_runs
              (invocation_id, command, started_at, elapsed_s, success,
               models_ok, models_error, tests_passed, tests_failed,
               dbt_version, target_name, captured_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [*run_row, datetime.now(tz=UTC)],
        )
        for node_row in node_rows:
            con.execute(
                """
                INSERT INTO dbt_nodes
                  (invocation_id, node_name, resource_type, status,
                   execution_time_s, rows_affected, compile_time_s, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                node_row,
            )

        return invocation_id
    finally:
        con.close()


# ---------------------------------------------------------------------------
# dbt manifest capture (manifest.json → fingerprint + schema diff)
# ---------------------------------------------------------------------------

_FINGERPRINTED_RESOURCE_TYPES = {"model", "seed", "snapshot"}

# DuckDB PRIMARY KEY columns must be NOT NULL. Use an empty string as a
# sentinel for change rows whose natural column_name is N/A (model-level
# changes like model_added / model_removed / sql_changed).
_NO_COLUMN_SENTINEL = ""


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
            checksum_val = checksum_obj.get("checksum") or ""
        columns_raw = node.get("columns") or {}
        columns: dict[str, str] = {}
        if isinstance(columns_raw, dict):
            for col_name, col in columns_raw.items():
                if isinstance(col, dict):
                    columns[col_name] = col.get("data_type") or ""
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


def _load_previous_fingerprint(
    con: duckdb.DuckDBPyConnection,
    exclude_invocation_id: str,
) -> tuple[str | None, dict[str, dict] | None]:
    """Return (prev_invocation_id, fingerprint) of the most recent snapshot."""
    row = con.execute(
        """
        SELECT invocation_id, fingerprint_json
        FROM dbt_manifest_snapshots
        WHERE invocation_id <> ?
        ORDER BY COALESCE(generated_at, captured_at) DESC
        LIMIT 1
        """,
        [exclude_invocation_id],
    ).fetchone()
    if row is None:
        return None, None
    prev_id, fp_json = row
    if not fp_json:
        return prev_id, None
    try:
        return prev_id, json.loads(fp_json)
    except (json.JSONDecodeError, TypeError):
        return prev_id, None


def capture_dbt_manifest(
    metadata_db: Path,
    dbt_project_dir: Path,
) -> tuple[str, int] | None:
    """Snapshot ``target/manifest.json`` and write its diff vs. the previous
    snapshot into ``dbt_schema_changes``.

    Returns ``(invocation_id, changes_recorded)`` on capture, or None when
    the manifest is missing / malformed / already snapshotted.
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
    dbt_schema_version = metadata.get("dbt_schema_version")
    ensure_schema(metadata_db)
    captured_at = datetime.now(tz=UTC)

    con = duckdb.connect(str(metadata_db))
    try:
        pre = con.execute(
            "SELECT 1 FROM dbt_manifest_snapshots WHERE invocation_id = ?",
            [invocation_id],
        ).fetchone()
        if pre is not None:
            return None

        prev_invocation_id, prev_fingerprint = _load_previous_fingerprint(con, exclude_invocation_id=invocation_id)
        changes = _diff_fingerprints(prev_fingerprint, fingerprint)

        con.execute(
            """
            INSERT INTO dbt_manifest_snapshots
              (invocation_id, generated_at, dbt_schema_version,
               fingerprint_json, captured_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                invocation_id,
                generated_at,
                dbt_schema_version,
                json.dumps(fingerprint, sort_keys=True),
                captured_at,
            ],
        )

        for change in changes:
            con.execute(
                """
                INSERT INTO dbt_schema_changes
                  (invocation_id, prev_invocation_id, change_type, unique_id,
                   column_name, old_value, new_value, captured_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                [
                    invocation_id,
                    prev_invocation_id,
                    change["change_type"],
                    change["unique_id"],
                    change["column_name"],
                    change["old_value"],
                    change["new_value"],
                    captured_at,
                ],
            )

        return invocation_id, len(changes)
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Wrappers that warn about the failures a capture can expect after dbt
# ---------------------------------------------------------------------------


_CAPTURE_ERRORS = (duckdb.Error, OSError, ValueError)
"""Failures a capture can expect after dbt has finished; anything else propagates."""


def is_metadata_store_failure(exc: BaseException | None) -> bool:
    """True when ``exc`` means the metadata file could not be opened or written.

    A read-only, locked or corrupt DuckDB file raises ``duckdb.IOException``, or
    ``MetadataUnavailable`` when it comes through a metadata backend. Other DuckDB
    errors, such as a conversion error from one odd value, are not store failures.
    """
    return isinstance(exc, (duckdb.IOException, OSError, MetadataUnavailable))


def capture_dbt_safe(
    metadata_db: Path,
    dbt_project_dir: Path,
    command: str | None = None,
    exit_code: int | None = None,
    *,
    store_failure_reported: bool = False,
) -> duckdb.Error | OSError | ValueError | None:
    """Run :func:`capture_dbt`, catching only DuckDB, file and value errors.

    A caught error is printed as a ``TycoonWarning`` that names the cause, and returned;
    ``None`` means the capture ran or had nothing to capture. Any other exception
    propagates. ``store_failure_reported`` means the caller has already told the user
    that ``metadata_db`` could not be opened or written: a store failure (see
    :func:`is_metadata_store_failure`) is then returned without a second warning.
    """
    try:
        capture_dbt(metadata_db, dbt_project_dir, command, exit_code)
    except _CAPTURE_ERRORS as exc:
        _warn_unless_reported(exc, f"the dbt run in run history at {metadata_db}", store_failure_reported)
        return exc
    return None


def capture_dbt_manifest_safe(
    metadata_db: Path,
    dbt_project_dir: Path,
    *,
    store_failure_reported: bool = False,
) -> duckdb.Error | OSError | ValueError | None:
    """Run :func:`capture_dbt_manifest`, catching only DuckDB, file and value errors.

    Warns, returns and propagates as :func:`capture_dbt_safe` does, including
    ``store_failure_reported``.
    """
    try:
        capture_dbt_manifest(metadata_db, dbt_project_dir)
    except _CAPTURE_ERRORS as exc:
        _warn_unless_reported(exc, f"dbt schema changes in run history at {metadata_db}", store_failure_reported)
        return exc
    return None


def _warn_unless_reported(exc: Exception, what: str, store_failure_reported: bool) -> None:
    if store_failure_reported and is_metadata_store_failure(exc):
        return
    warnings.warn(
        f"Could not record {what} ({type(exc).__name__}: {exc}); the dbt command itself was not affected.",
        TycoonWarning,
        stacklevel=3,
    )
