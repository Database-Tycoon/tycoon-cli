"""One setup path from a database path to a city with its visual state derived.

`tycoon_city.export.cli` and `tycoon_city.webserve` both start here, so the exported
`city.json` and the served one describe the same city by construction rather
than by two call sites being kept in step.

Deliberately no engine or camera: those are presentation, and presentation
lives in the web client now (the pygame renderer retired in Phase D).
"""

import os
import re
from datetime import datetime
from pathlib import Path

from ..catalog.errors import CatalogError
from ..catalog.loader import load_context
from ..catalog.models import PipelineContext
from ..catalog.tycoon_project import is_motherduck, read_project_info
from ..sim.channels import DEFAULT_BINDINGS, VisualChannel, apply_signals
from ..sim.city import CityMap
from ..sim.generator import generate_city
from ..sim.tiles import ZoneStyle


# A copy of the token check in `tycoon.core.motherduck`: the renderer does not
# import `tycoon`. Keep the two in step.
# `~/.duckdb/motherduck_token` is deliberately not a token source: on DuckDB 1.5.4
# a valid token in that file, with both variables unset, still started the sign-in.
_TOKEN_ENV_NAMES = ("MOTHERDUCK_TOKEN", "motherduck_token")
_QUERY_TOKEN_RE = re.compile(r"[?&]motherduck_token=([^&\s]*)", re.IGNORECASE)
# A source given on the command line or in the environment reaches this check
# uninterpolated. A project's warehouse has `${VAR}` expanded, but keeps a
# `${VAR}` whose variable is unset and any `${VAR:-default}` (which the CLI
# expands and the city does not). Either would go to DuckDB as literal text and
# start the sign-in (#554), so it does not count.
_ENV_REFERENCE_RE = re.compile(r"\$\{([^}]*)\}")
_VARIABLE_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _query_token_values(source: str) -> list[str]:
    return [match.group(1) for match in _QUERY_TOKEN_RE.finditer(source)]


def _unexpanded_token_reference(source: str) -> str | None:
    """The `${VAR}` a `motherduck_token=` value still refers to, or None.

    Only the variable name is kept: a `${VAR:-default}` default can be the token itself.
    """
    for value in _query_token_values(source):
        reference = _ENV_REFERENCE_RE.search(value)
        if reference:
            name = _VARIABLE_NAME_RE.match(reference.group(1))
            return "${" + (name.group(0) if name else "...") + "}"
    return None


def _has_motherduck_token(source: str) -> bool:
    """A token in the environment or in the `md:` string. The stored file and an unexpanded `${VAR}` do not count."""
    if any(os.environ.get(name, "").strip() for name in _TOKEN_ENV_NAMES):
        return True
    return any(value and not _ENV_REFERENCE_RE.search(value) for value in _query_token_values(source))


def _motherduck_catalog(db_path: str | Path) -> str | None:
    """The MotherDuck catalog a load of `db_path` connects to, if any: `db_path`
    itself, or the warehouse of the tycoon project directory it names (#511)."""
    source = str(db_path)
    if is_motherduck(source):
        return source
    if not Path(source).is_dir():
        return None
    try:
        info = read_project_info(source)
    except ValueError:  # a broken tycoon.yml is the loader's to report, in its own words
        return None
    if info is None or not isinstance(info.warehouse_path, str):
        return None
    return info.warehouse_path


def require_motherduck_token(db_path: str | Path) -> None:
    """Raise `CatalogError` for an `md:` or `motherduck:` catalog with no token (#460).

    Without one, DuckDB starts a browser sign-in and blocks until it finishes.
    A tycoon project directory is checked against its warehouse. A file, or a
    project with a local warehouse, returns at once and never reaches the lookup.
    """
    source = _motherduck_catalog(db_path)
    if source is None or _has_motherduck_token(source):
        return
    name = source.split("?", 1)[0]
    reference = _unexpanded_token_reference(source)
    reason = "" if reference is None else f"motherduck_token holds {reference}, which was not expanded; "
    raise CatalogError(f"No MotherDuck token for {name}: {reason}export MOTHERDUCK_TOKEN and run again.")


def build_city(
    db_path: str | Path,
    style_rules: list[tuple[str, ZoneStyle]],
    bindings: dict[VisualChannel, str] | None = None,
    now: datetime | None = None,
) -> tuple[PipelineContext, CityMap]:
    """Read a catalog, lay it out, and derive visual state from data.

    `db_path` is anything `load_context` dispatches on: a DuckDB file, an
    `md:` catalog, or a **tycoon project directory** — the last of which is
    what gets dbt-manifest lineage and run history onto the map.

    Takes `style_rules` rather than a whole theme so this module needs nothing
    from the renderer; they are the only part of a theme the layout depends on.

    Raises `CatalogError` if the source cannot be opened or read, or is an
    `md:` catalog with no MotherDuck token.
    """
    require_motherduck_token(db_path)
    ctx = load_context(db_path)
    city = generate_city(ctx, style_rules)
    # `now` is injected for determinism (tests, byte-stable goldens on
    # runs-free catalogs); None means the wall clock, which is what the
    # exporter and server want.
    apply_signals(city, ctx, DEFAULT_BINDINGS if bindings is None else bindings, now=now)
    return ctx, city
