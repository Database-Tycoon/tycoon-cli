"""Rill dashboards for dbt models, with an export that follows every dbt run (gh-813).

``tycoon data analyze <model> --rill`` writes a source, a metrics view and an
explore for one model in the local warehouse. The committed source YAML is also
the record of which models have dashboards: each dbt run exports those models
again, so a fresh clone needs nothing but a build.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

import duckdb
import yaml

from tycoon.core.errors import TycoonError
from tycoon.scaffolding.rill_generator import (
    _RILL_DATA_DIRNAME,
    _generate_explore_yaml,
    _generate_metrics_view_yaml,
    _generate_source_yaml,
    _rill_data_dir,
    _source_yaml_path,
)
from tycoon.utils.duckdb_utils import quote_identifier

_MART_SUBDIR = "_marts"


class MartNotFound(TycoonError):
    """No single table or view in the warehouse has the name the user gave."""

    code = "warehouse.model_not_found"


class RillNameTaken(TycoonError):
    """A Rill source with the model's name already reads something else."""

    code = "rill.source_name_taken"


class MartDashboard(NamedTuple):
    written: list[Path]
    kept: list[Path]


@contextmanager
def _open_warehouse(warehouse: Path, raw: Path | None) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open the warehouse read-only, with the raw database attached under the name dbt views use for it."""
    with duckdb.connect(str(warehouse), read_only=True) as con:
        if raw is not None and raw.exists() and raw.resolve() != warehouse.resolve():
            raw_literal = str(raw).replace("'", "''")
            con.execute(f"ATTACH '{raw_literal}' AS raw (READ_ONLY)")
        yield con


def _find_model(con: duckdb.DuckDBPyConnection, name: str) -> tuple[str, str]:
    """Return the ``(schema, table)`` for ``name``, which may be ``model`` or ``schema.model``."""
    schema, _, table = name.rpartition(".")
    matches = con.execute(
        "SELECT table_schema, table_name FROM information_schema.tables "
        "WHERE table_catalog = current_database() AND table_name = ? AND (? = '' OR table_schema = ?) "
        "ORDER BY table_schema",
        [table, schema, schema],
    ).fetchall()
    if not matches:
        raise MartNotFound(f"No table or view named '{name}' in the warehouse.")
    if len(matches) > 1:
        options = ", ".join(f"{found_schema}.{found_table}" for found_schema, found_table in matches)
        raise MartNotFound(f"More than one schema has '{name}'. Pass one of: {options}.")
    return matches[0]


def _export(con: duckdb.DuckDBPyConnection, schema: str, table: str, rill_dir: Path) -> Path:
    parquet = _rill_data_dir(rill_dir, f"{_MART_SUBDIR}/{schema}") / f"{table}.parquet"
    parquet_literal = str(parquet).replace("'", "''")
    con.execute(
        f"COPY (SELECT * FROM {quote_identifier(schema)}.{quote_identifier(table)}) "
        f"TO '{parquet_literal}' (FORMAT PARQUET)"
    )
    return parquet


def generate_mart_dashboard(
    warehouse: Path, name: str, rill_dir: Path, *, raw: Path | None = None, force: bool = False
) -> MartDashboard:
    """Export one warehouse model and write the Rill files for it.

    Files that already exist are kept unless ``force``: a mart's dashboard is
    the one people edit. The export itself is always refreshed.
    """
    with _open_warehouse(warehouse, raw) as con:
        schema, table = _find_model(con, name)
        source = rill_dir / "sources" / f"{table}.yaml"
        if source.exists() and not force and _mart_read_by(source, rill_dir) != (schema, table):
            raise RillNameTaken(
                f"{source.relative_to(rill_dir)} already exists and doesn't read an export of {schema}.{table}. "
                "Re-run with --force to replace it."
            )
        columns = con.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_catalog = current_database() AND table_schema = ? AND table_name = ? "
            "ORDER BY ordinal_position",
            [schema, table],
        ).fetchall()
        parquet = _export(con, schema, table, rill_dir)

    metrics_view = f"{table}_mv"
    files = {
        source: _generate_source_yaml(parquet, rill_dir),
        rill_dir / "metrics" / f"{metrics_view}.yaml": _generate_metrics_view_yaml(table, columns),
        rill_dir / "dashboards" / f"{table}.yaml": _generate_explore_yaml(schema, table, metrics_view),
    }
    result = MartDashboard(written=[], kept=[])
    for path, content in files.items():
        if path.exists() and not force:
            result.kept.append(path)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        result.written.append(path)
    return result


def _mart_read_by(source: Path, rill_dir: Path) -> tuple[str, str] | None:
    """Return the ``(schema, table)`` whose export this Rill source reads, or None if it reads anything else."""
    try:
        data = yaml.safe_load(source.read_text())
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return None
    path = data.get("path") if isinstance(data, dict) else None
    prefix = _source_yaml_path(rill_dir / _RILL_DATA_DIRNAME / _MART_SUBDIR, rill_dir) + "/"
    if not isinstance(path, str) or not path.startswith(prefix) or not path.endswith(".parquet"):
        return None
    schema, _, table = path.removeprefix(prefix).removesuffix(".parquet").partition("/")
    return (schema, table) if table and "/" not in table else None


def marts_with_dashboards(rill_dir: Path) -> list[tuple[str, str]]:
    """Return the ``(schema, table)`` of every model a Rill source here reads an export of."""
    marts = {_mart_read_by(source, rill_dir) for source in (rill_dir / "sources").glob("*.yaml")}
    return sorted(mart for mart in marts if mart is not None)


def refresh_mart_exports(warehouse: Path | None, rill_dir: Path, *, raw: Path | None = None) -> list[str]:
    """Export every model that has a dashboard again. Returns one message per model that failed."""
    marts = marts_with_dashboards(rill_dir)
    if not marts or warehouse is None or not warehouse.exists():
        return []
    problems = []
    with _open_warehouse(warehouse, raw) as con:
        for schema, table in marts:
            try:
                _export(con, schema, table, rill_dir)
            except (duckdb.Error, OSError) as exc:
                problems.append(f"{schema}.{table}: {str(exc).splitlines()[0]}")
    return problems
