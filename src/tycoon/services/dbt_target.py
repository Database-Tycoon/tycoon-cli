"""What a dbt target needs on disk before dbt starts.

DuckDB won't create the directory of a database file, and it can't attach a
missing file read-only. Scaffolded projects git-ignore both the warehouse and
tycoon's metadata store, so a fresh clone has neither.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
from pydantic import BaseModel

from tycoon.core.metadata import MetadataLocation
from tycoon.dbt_profiles import attached_duckdb_files, local_duckdb_file
from tycoon.observability.store import create_store_if_missing


class DbtTargetSetup(BaseModel, frozen=True):
    """What preparing the target did, as plain text for the command to show."""

    created: tuple[str, ...] = ()
    problems: tuple[str, ...] = ()  # none of these stops dbt, which reports its own error


def prepare_dbt_target(
    raw_target: dict[str, Any], *, dbt_project_dir: Path, metadata: MetadataLocation
) -> DbtTargetSetup:
    """Create the target's warehouse directory, and tycoon's metadata store when the target attaches it.

    An empty ``raw_target`` (no profile found) needs nothing.
    """
    created: list[str] = []
    problems: list[str] = []
    # Only the directory: the database file is dbt's to open, so an unloaded raw database still gets dbt's own error.
    db_file = local_duckdb_file(raw_target, dbt_project_dir)
    if db_file is not None:
        try:
            db_file.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            problems.append(f"Could not create {db_file.parent}: {exc}")
    try:
        if _create_metadata_store(raw_target, dbt_project_dir, metadata):
            created.append(f"Created the metadata store {metadata.display()}, which the dbt profile attaches.")
    except (OSError, duckdb.Error) as exc:
        problems.append(f"Could not create the metadata store {metadata.display()}: {exc}")
    return DbtTargetSetup(created=tuple(created), problems=tuple(problems))


def _create_metadata_store(raw_target: dict[str, Any], dbt_project_dir: Path, metadata: MetadataLocation) -> bool:
    """Only tycoon's own store: any other attached database keeps dbt's own error
    until it is loaded. The store is matched by path, not by the attach's alias.
    """
    store = metadata.file
    if store is None:
        return False
    attached = {file.resolve() for file in attached_duckdb_files(raw_target, dbt_project_dir)}
    return store.resolve() in attached and create_store_if_missing(metadata)
