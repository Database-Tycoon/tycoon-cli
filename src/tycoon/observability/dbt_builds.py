"""Questions the layer views ask of the dbt run ledger."""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from pathlib import Path

from tycoon.core.errors import MetadataError
from tycoon.core.events import DBT_EXECUTING_COMMANDS
from tycoon.core.metadata import MetadataLocation
from tycoon.metadata_backends import open_metadata_backend


@dataclass(frozen=True)
class ModelBuild:
    """One model's standing in the ledger."""

    latest_status: str  # dbt's word for the node in the newest run that included it
    last_success: datetime.datetime | None  # start of the newest run where it built


def model_builds(metadata_db: Path, unique_ids: list[str]) -> dict[str, ModelBuild]:
    """Per model: its status in its newest run, and when it last built successfully.

    Models no captured run has built or tried to build are absent from the result.
    A ``docs generate`` run doesn't count: it compiles models without building them.

    ``dbt_nodes.node_name`` holds the dbt ``unique_id`` (``model.<project>.<name>``),
    so callers pass unique ids rather than bare model names: a bare name never
    matches, and every layer reads "never" after a green build (gh-390).

    Times are aware UTC; the metadata backend reads them as instants.
    A missing store, or one that can't be read, yields no builds rather than an error, so the
    layer view still renders.
    """
    if not unique_ids:
        return {}
    location = MetadataLocation.default_from_file(metadata_db)
    try:
        with open_metadata_backend(location, read_only=True) as backend:
            standings = backend.dbt_node_standings(unique_ids, commands=DBT_EXECUTING_COMMANDS)
    except MetadataError:
        return {}
    return {
        unique_id: ModelBuild(latest_status=standing.latest_status, last_success=standing.last_success_at)
        for unique_id, standing in standings.items()
    }
