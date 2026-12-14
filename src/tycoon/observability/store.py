"""The metadata DuckDB file: where it lives, its schema, and its Parquet export."""

from __future__ import annotations

from pathlib import Path

import duckdb

from tycoon.metadata_backends.duckdb_sql import OBSERVABILITY_DDL

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_METADATA_SUBDIR = ".tycoon"
_METADATA_FILENAME = "metadata.duckdb"


def metadata_db_path(project_root: Path) -> Path:
    """Return the canonical metadata.duckdb path for a project."""
    return project_root / _METADATA_SUBDIR / _METADATA_FILENAME


def ensure_schema(metadata_db: Path) -> None:
    """Create the ten run-history tables if they don't exist. Idempotent."""
    metadata_db.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(metadata_db))
    try:
        con.execute(OBSERVABILITY_DDL)
    finally:
        con.close()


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
    """Return (has_dlt, has_dbt) based on row counts in the metadata DB."""
    if not metadata_db.exists():
        return False, False
    con = duckdb.connect(str(metadata_db), read_only=True)
    try:
        ensure_exists = con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='main'"
        ).fetchall()
        names = {r[0] for r in ensure_exists}
        dlt_rows = 0
        dbt_rows = 0
        if "dlt_runs" in names:
            row = con.execute("SELECT count(*) FROM dlt_runs").fetchone()
            dlt_rows = row[0] if row else 0
        if "dbt_runs" in names:
            row = con.execute("SELECT count(*) FROM dbt_runs").fetchone()
            dbt_rows = row[0] if row else 0
        return dlt_rows > 0, dbt_rows > 0
    finally:
        con.close()
