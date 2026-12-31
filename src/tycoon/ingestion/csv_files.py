"""Read local and remote CSV files for filesystem sources, naming the file when one can't be read."""

from __future__ import annotations

import glob
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import dlt

from tycoon.core.errors import IngestionError
from tycoon.project import CsvOptions

_ROWS_PER_CHUNK = 10_000


def csv_reader(options: CsvOptions | None) -> Any:
    """Return a dlt transformer that parses each CSV file of a filesystem resource.

    Reads like dlt's own ``read_csv()``, which can't say which file a parsing
    error came from when a glob matches several.
    """

    @dlt.transformer(name="read_csv")
    def read_csv_files(items: Iterable[Any]) -> Iterator[list[dict[str, Any]]]:
        import pandas as pd

        kwargs = options.pandas_kwargs() if options else {}
        for item in items:
            try:
                with item.open() as file:
                    for frame in pd.read_csv(file, chunksize=_ROWS_PER_CHUNK, **kwargs):
                        yield frame.to_dict(orient="records")
            except ValueError as exc:  # pandas' parser and empty-file errors, and UnicodeDecodeError
                name = item.get("relative_path") or item["file_name"]
                raise IngestionError(
                    f"Could not read {name}: {str(exc).strip()}. If the file isn't plain comma-separated text with "
                    "a header on its first line, describe its layout with `csv:` options in tycoon.yml."
                ) from exc

    return read_csv_files


def table_name_for(path: Path) -> str:
    """Return the table a file loads into: its name without the extension, as dlt would write it."""
    from dlt.common.normalizers.naming.snake_case import NamingConvention

    words = re.sub(r"\W+", "_", path.stem)
    # The scaffolder skips tables with a leading or double underscore, because dlt uses those for its own.
    name = re.sub(r"_+", "_", NamingConvention().normalize_table_identifier(words)).strip("_")
    if not name:
        raise IngestionError(
            f"Can't make a table name from {path.name}. Rename the file, or list it under `resources:`."
        )
    return f"file_{name}" if name[0].isdigit() else name


def files_by_table(directory: Path, file_glob: str) -> dict[str, Path]:
    """Map a table name to each file ``file_glob`` matches, sorted by path.

    Raises ``IngestionError`` when two files would load into the same table,
    since the second would replace the first.
    """
    tables: dict[str, Path] = {}
    for match in sorted(glob.glob(str(directory / file_glob), recursive=True)):
        path = Path(match)
        if not path.is_file():
            continue
        table = table_name_for(path)
        if table in tables:
            first, second = (p.relative_to(directory) for p in (tables[table], path))
            raise IngestionError(
                f"{first} and {second} would both load into the table '{table}'. "
                "Rename one, or list the files under `resources:` with a table_name for each."
            )
        tables[table] = path
    return tables
