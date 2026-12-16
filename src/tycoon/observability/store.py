"""The metadata DuckDB file: where it lives, its schema, and its Parquet export."""

from __future__ import annotations

from pathlib import Path

import duckdb

from tycoon.core.errors import MetadataStoreMissing
from tycoon.core.metadata import MetadataLocation
from tycoon.metadata_backends import open_metadata_backend
from tycoon.metadata_backends.duckdb_sql import OBSERVABILITY_DDL


def metadata_db_path(project_root: Path) -> Path:
    """Return the canonical metadata.duckdb path for a project."""
    path = MetadataLocation.default(project_root).file
    assert path is not None  # the default store is always a local file
    return path


def ensure_schema(metadata_db: Path) -> None:
    """Create the ten run-history tables if they don't exist. Idempotent."""
    metadata_db.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(metadata_db))
    try:
        con.execute(OBSERVABILITY_DDL)
    finally:
        con.close()


def create_store_if_missing(location: MetadataLocation) -> bool:
    """Create the store with its schema when it is a local file that doesn't exist yet.

    Returns True when it created the file. An existing store is not opened, and
    a location that isn't a local file (MotherDuck) is left alone.
    """
    file = location.file
    if file is None or file.exists():
        return False
    ensure_schema(file)
    return True


# ---------------------------------------------------------------------------
# Parquet export
# ---------------------------------------------------------------------------

_EXPORT_TABLES = (
    "dlt_runs",
    "dlt_rows_by_table",
    "dbt_runs",
    "dbt_nodes",
    "dlt_trace_runs",
    "dlt_trace_steps",
    "dlt_trace_jobs",
    "dbt_manifest_snapshots",
    "dbt_schema_changes",
)


def export_to_parquet(metadata_db: Path, parquet_dir: Path) -> dict[str, Path]:
    """Re-export every observability table to a Parquet file.

    Empty tables still produce Parquet files (with schema preserved) so
    Rill sources don't 404 on first view.

    Returns a mapping of table name -> Parquet path.
    """
    if not metadata_db.exists():
        return {}

    parquet_dir.mkdir(parents=True, exist_ok=True)
    ensure_schema(metadata_db)

    out: dict[str, Path] = {}
    con = duckdb.connect(str(metadata_db), read_only=True)
    try:
        for table in _EXPORT_TABLES:
            path = parquet_dir / f"{table}.parquet"
            con.execute(f"COPY (SELECT * FROM {table}) TO '{path}' (FORMAT PARQUET)")
            out[table] = path
        return out
    finally:
        con.close()


def has_any_observability_data(metadata_db: Path) -> tuple[bool, bool]:
    """Return (has_dlt, has_dbt): whether any dlt load or dbt run has been captured.

    A store that exists but can't be read raises ``MetadataUnavailable``.
    """
    location = MetadataLocation.default_from_file(metadata_db)
    try:
        with open_metadata_backend(location, read_only=True) as backend:
            counts = backend.counts()
    except MetadataStoreMissing:
        return False, False
    return counts.dlt_loads > 0, counts.dbt_invocations > 0
