"""Questions the layer views ask of the dbt run ledger."""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from pathlib import Path

import duckdb

from tycoon.metadata_backends.duckdb_file import DuckDBFileBackend


@dataclass(frozen=True)
class ModelBuild:
    """One model's standing in the ledger."""

    latest_status: str  # dbt's word for the node in the newest run that included it
    last_success: datetime.datetime | None  # start of the newest run where it built


def model_builds(metadata_db: Path, unique_ids: list[str]) -> dict[str, ModelBuild]:
    """Per model: its status in its newest run, and when it last built successfully.

    Models the ledger has never seen are absent from the result.

    ``dbt_nodes.node_name`` holds the dbt ``unique_id`` (``model.<project>.<name>``),
    so callers pass unique ids rather than bare model names: a bare name never
    matches, and every layer reads "never" after a green build (gh-390).

    Times are aware UTC; the metadata backend reads them as instants.
    A store that can't be read yields no builds rather than an error, so the
    layer view still renders.
    """
    if not unique_ids or not metadata_db.exists():
        return {}
    try:
        with DuckDBFileBackend(metadata_db, read_only=True) as backend:
            standings = backend.dbt_node_standings(unique_ids)
    except duckdb.Error:
        return {}
    return {
        unique_id: ModelBuild(latest_status=standing.latest_status, last_success=standing.last_success_at)
        for unique_id, standing in standings.items()
    }
