"""Centralized dbt profile resolution for tycoon.

Resolution order matches dbt's own CLI (so `tycoon ... --profiles-dir
foo` and `dbt ... --profiles-dir foo` find the same file):

    1. CLI flag (``--profiles-dir`` / ``--profile`` / ``--target``)
    2. ``tycoon.yml`` overrides (``dbt_profiles_dir`` / ``dbt_profile`` /
       ``dbt_target``)
    3. Co-located ``<dbt_project_dir>/profiles.yml`` (dbt 1.5+ default)
    4. ``$DBT_PROFILES_DIR`` env var
    5. ``~/.dbt/profiles.yml``

Public API:

* :func:`resolve_profile` — full resolution → :class:`ResolvedProfile`.
* :func:`discover_profiles` — list every profile in the resolved
  ``profiles.yml`` (used by ``tycoon profiles list``).
* :func:`extract_dbt_warehouse_target` — typed view of the active
  output target (adapter, identifier, display, details).
* :func:`motherduck_locations_without_token`: the MotherDuck databases a
  target would open with no token, so callers can refuse before dbt starts.
* :func:`local_duckdb_file`: the local DuckDB file a target's ``path`` opens,
  so callers can create its directory before dbt starts.
* :func:`attached_duckdb_files`: the local DuckDB files a target's ``attach:``
  entries open, so callers can tell which stores a run depends on.
* :class:`DbtWarehouseTarget`, :class:`ProfileOverrides`,
  :class:`ResolvedProfile` — data containers.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import yaml

from tycoon.core.errors import DbtProfileInvalid
from tycoon.core.motherduck import has_motherduck_token, is_token_value
from tycoon.project import is_motherduck

# --------------------------------------------------------------------------
# Data containers
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ProfileOverrides:
    """CLI-supplied overrides; ``None`` means "fall through to next layer"."""

    profiles_dir: Path | None = None
    profile: str | None = None
    target: str | None = None


@dataclass(frozen=True)
class DbtWarehouseTarget:
    """Structured view of a dbt profile's active output target.

    ``adapter_type`` is the raw dbt adapter type (``duckdb``, ``snowflake``,
    ``bigquery``, ``redshift``, ``postgres``, ...). ``identifier`` is the
    best single-field locator for the warehouse:

    * duckdb (local)  → absolute filesystem path
    * duckdb (md:*)   → the full ``md:<name>`` string
    * snowflake       → ``<account>`` (dbt's ``account`` field)
    * bigquery        → ``<project>``
    * redshift        → ``<host>``
    * anything else   → whatever looks distinctive (may be empty)

    ``display`` is a human-friendly string for prompts / warnings. For
    DuckDB and MotherDuck this equals ``identifier``; for Snowflake it's
    ``snowflake://<account>[/<database>]``.
    """

    adapter_type: str
    identifier: str
    display: str
    details: dict[str, str]

    @property
    def tycoon_warehouse_type(self) -> str | None:
        """Map adapter_type → tycoon's WarehouseType string, or None if unknown."""
        if self.adapter_type == "duckdb":
            return "motherduck" if is_motherduck(self.identifier) else "duckdb"
        if self.adapter_type in {"snowflake", "bigquery", "redshift"}:
            return self.adapter_type
        return None


@dataclass(frozen=True)
class ResolvedProfile:
    """Outcome of resolving a tycoon project's dbt profile.

    ``profiles_yml`` is the file we actually read. ``profile`` and
    ``target`` are the names of the active profile and its active
    output target. ``warehouse`` carries the parsed adapter view.

    ``source`` documents which resolution layer won, so doctor commands
    can explain *why* tycoon picked this profile.
    """

    profiles_yml: Path
    profile: str
    target: str
    warehouse: DbtWarehouseTarget | None
    source: str
    raw_target: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------
# Search-path resolution
# --------------------------------------------------------------------------


def _candidate_profile_dirs(
    project_root: Path,
    dbt_project_dir: Path,
    overrides: ProfileOverrides,
    project_dbt_profiles_dir: str | None,
) -> list[tuple[Path, str]]:
    """Return ``[(dir, source_label), ...]`` in resolution order.

    ``source_label`` is recorded on the returned :class:`ResolvedProfile`
    so doctor output can say *why* the chosen file was chosen.
    """
    out: list[tuple[Path, str]] = []

    if overrides.profiles_dir is not None:
        d = overrides.profiles_dir.expanduser()
        if not d.is_absolute():
            d = (project_root / d).resolve()
        out.append((d, "CLI --profiles-dir"))

    if project_dbt_profiles_dir:
        d = Path(project_dbt_profiles_dir).expanduser()
        if not d.is_absolute():
            d = (project_root / d).resolve()
        out.append((d, "tycoon.yml dbt_profiles_dir"))

    if dbt_project_dir.exists():
        out.append((dbt_project_dir, "<dbt_project_dir>/profiles.yml"))

    env = os.environ.get("DBT_PROFILES_DIR")
    if env:
        out.append((Path(env).expanduser().resolve(), "$DBT_PROFILES_DIR"))

    out.append((Path.home() / ".dbt", "~/.dbt/profiles.yml"))
    return out


def _first_existing_profiles_yml(
    candidates: list[tuple[Path, str]],
) -> tuple[Path, str] | None:
    """Walk candidates, return the first ``profiles.yml`` that exists."""
    for d, source in candidates:
        f = d / "profiles.yml"
        if f.exists():
            return f, source
    return None


# --------------------------------------------------------------------------
# Profile parsing
# --------------------------------------------------------------------------


# dbt parses with libyaml when PyYAML has it. PyYAML's own parser rejects some files
# that libyaml reads, such as one with a tab before a comment.
_DbtYamlLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def load_dbt_yaml(path: Path) -> Any:
    """Parse one of dbt's YAML files the way dbt does: as UTF-8, with libyaml.

    Raises ``DbtProfileInvalid`` when it can't be read or isn't valid YAML.
    """
    try:
        return yaml.load(path.read_text(encoding="utf-8"), Loader=_DbtYamlLoader)  # nosec B506 - a safe loader
    except OSError as exc:
        raise DbtProfileInvalid(f"Could not read {path}: {exc.strerror or exc}.") from exc
    except UnicodeDecodeError as exc:
        raise DbtProfileInvalid(f"{path} is not UTF-8 text.", fix="Save it as UTF-8 and run again.") from exc
    except (yaml.YAMLError, ValueError) as exc:
        # PyYAML raises a plain ValueError for a value it can't build, such as the date 2026-02-30.
        raise DbtProfileInvalid(f"{path} is not valid YAML: {_yaml_problem(exc)}.") from exc


def _load_profiles_yml(path: Path) -> dict[str, Any] | None:
    """Parse ``profiles.yml``. Returns ``None`` when the file is empty.

    Raises ``DbtProfileInvalid`` when it can't be read or doesn't hold a YAML mapping.
    """
    data = load_dbt_yaml(path)
    if data is None:
        return None
    if not isinstance(data, dict):
        raise DbtProfileInvalid(f"{path} must be a YAML mapping of profile names to profiles.")
    return data


def _yaml_problem(exc: Exception) -> str:
    """PyYAML's complaint on one line, without any text it quotes from the file.

    An unquoted password that starts with ``!`` or ``*`` is read as a YAML tag or
    alias, and PyYAML names it in the message.
    """
    if not isinstance(exc, yaml.MarkedYAMLError) or not exc.problem:
        return _before_quote(" ".join(str(exc).split()))
    from_file = isinstance(exc, (yaml.constructor.ConstructorError, yaml.composer.ComposerError))
    problem = _before_quote(exc.problem) if from_file else exc.problem
    mark = exc.problem_mark
    return f"{problem} (line {mark.line + 1})" if mark is not None else problem


def _before_quote(text: str) -> str:
    # Python quotes a value with " when it holds a '.
    return re.split(r"\s['\"]", text, maxsplit=1)[0].rstrip(":")


def _read_dbt_project_profile_name(dbt_project_dir: Path) -> str | None:
    """Read the ``profile:`` field from ``dbt_project.yml``.

    Raises ``DbtProfileInvalid`` when the file can't be read or isn't valid YAML.
    """
    f = dbt_project_dir / "dbt_project.yml"
    if not f.exists():
        return None
    data = load_dbt_yaml(f)
    if not isinstance(data, dict):
        return None
    val = data.get("profile")
    return str(val) if val else None


def _adapter_view(target: dict[str, Any], dbt_project_dir: Path) -> DbtWarehouseTarget:
    """Build a :class:`DbtWarehouseTarget` from a raw dbt target dict.

    Raises ``ValueError`` when a DuckDB target's ``path`` can't name a file.
    """
    adapter_type = str(target.get("type") or "")

    if adapter_type == "duckdb":
        path = target.get("path")
        if not path:
            return DbtWarehouseTarget("duckdb", "", "duckdb", {})
        if not isinstance(path, str):
            raise ValueError("`path` must be text")
        if "\0" in path:
            raise ValueError("`path` contains a NUL character")
        if is_motherduck(str(path)):
            return DbtWarehouseTarget("duckdb", str(path), str(path), {})
        abs_path = Path(path)
        if not abs_path.is_absolute():
            abs_path = (dbt_project_dir / abs_path).resolve()
        return DbtWarehouseTarget("duckdb", str(abs_path), str(abs_path), {})

    if adapter_type == "snowflake":
        account = str(target.get("account") or "")
        database = str(target.get("database") or "")
        display = f"snowflake://{account}" + (f"/{database}" if database else "")
        return DbtWarehouseTarget(
            "snowflake",
            account,
            display,
            {
                "database": database,
                "schema": str(target.get("schema") or ""),
                "warehouse": str(target.get("warehouse") or ""),
                "role": str(target.get("role") or ""),
            },
        )

    if adapter_type == "bigquery":
        project = str(target.get("project") or "")
        dataset = str(target.get("dataset") or target.get("schema") or "")
        display = f"bigquery://{project}" + (f"/{dataset}" if dataset else "")
        return DbtWarehouseTarget(
            "bigquery",
            project,
            display,
            {
                "dataset": dataset,
                "method": str(target.get("method") or ""),
                "location": str(target.get("location") or ""),
            },
        )

    if adapter_type == "redshift":
        host = str(target.get("host") or "")
        database = str(target.get("dbname") or target.get("database") or "")
        display = f"redshift://{host}" + (f"/{database}" if database else "")
        return DbtWarehouseTarget(
            "redshift",
            host,
            display,
            {"database": database, "schema": str(target.get("schema") or "")},
        )

    return DbtWarehouseTarget(adapter_type, "", adapter_type or "unknown", {})


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def resolve_profile(
    project_root: Path,
    dbt_project_dir: Path,
    project_dbt_profiles_dir: str | None = None,
    project_dbt_profile: str | None = None,
    project_dbt_target: str | None = None,
    overrides: ProfileOverrides | None = None,
) -> ResolvedProfile | None:
    """Resolve the active dbt profile for a tycoon project.

    Returns ``None`` if no ``profiles.yml`` can be found in any of the
    standard locations, or if the named profile is missing.

    Raises ``DbtProfileInvalid`` when the first ``profiles.yml`` found is
    unreadable or malformed. Like dbt, it doesn't move on to the next location.
    Raises it too when the profile name has to come from ``dbt_project.yml``
    and that file can't be read or parsed.
    """
    overrides = overrides or ProfileOverrides()
    dbt_project_dir = dbt_project_dir.expanduser().resolve()

    candidates = _candidate_profile_dirs(
        project_root=project_root,
        dbt_project_dir=dbt_project_dir,
        overrides=overrides,
        project_dbt_profiles_dir=project_dbt_profiles_dir,
    )
    found = _first_existing_profiles_yml(candidates)
    if found is None:
        return None
    profiles_yml, source = found

    data = _load_profiles_yml(profiles_yml)
    if data is None:
        return None

    profile_name = overrides.profile or project_dbt_profile or _read_dbt_project_profile_name(dbt_project_dir)
    if not profile_name:
        return None

    profile = data.get(profile_name)
    if not isinstance(profile, dict):
        return None

    target_name = overrides.target or project_dbt_target or profile.get("target") or "dev"
    if isinstance(target_name, (list, dict, set)):
        raise DbtProfileInvalid(
            f"{profiles_yml}: `target` in profile '{profile_name}' must be a single name, such as dev."
        )
    outputs = profile.get("outputs") or {}
    raw_target = outputs.get(target_name) if isinstance(outputs, dict) else None
    if not isinstance(raw_target, dict):
        # Profile exists but the target doesn't — return a partial result so
        # doctor commands can flag the mismatch.
        return ResolvedProfile(
            profiles_yml=profiles_yml,
            profile=profile_name,
            target=str(target_name),
            warehouse=None,
            source=source,
            raw_target={},
        )

    try:
        warehouse = _adapter_view(raw_target, dbt_project_dir)
    except ValueError as exc:
        raise DbtProfileInvalid(f"{profiles_yml}: in profile '{profile_name}', target '{target_name}', {exc}.") from exc

    return ResolvedProfile(
        profiles_yml=profiles_yml,
        profile=profile_name,
        target=str(target_name),
        warehouse=warehouse,
        source=source,
        raw_target=raw_target,
    )


@dataclass(frozen=True)
class DiscoveredProfile:
    """One row in `tycoon profiles list`."""

    name: str
    targets: list[str]
    default_target: str
    adapter_types: dict[str, str]  # target_name -> adapter type


def discover_profiles(profiles_yml: Path) -> list[DiscoveredProfile]:
    """List every profile in a ``profiles.yml`` with its targets + adapters.

    Used by ``tycoon profiles list``. Returns an empty list on missing /
    malformed files (the caller already knows the file existed because
    it came from :func:`resolve_profile`).
    """
    try:
        data = _load_profiles_yml(profiles_yml)
    except DbtProfileInvalid:
        return []
    if data is None:
        return []
    out: list[DiscoveredProfile] = []
    for name, body in data.items():
        if not isinstance(body, dict) or name == "config":
            continue
        outputs = body.get("outputs") or {}
        if not isinstance(outputs, dict):
            continue
        targets = list(outputs.keys())
        adapters = {t: str((outputs[t] or {}).get("type") or "") for t in targets if isinstance(outputs[t], dict)}
        default_target = body.get("target") or (targets[0] if targets else "")
        out.append(
            DiscoveredProfile(
                name=str(name),
                targets=targets,
                default_target=str(default_target),
                adapter_types=adapters,
            )
        )
    return out


def extract_dbt_warehouse_target(
    dbt_project_dir: Path,
    profiles_dir: Path | None = None,
    profile_name: str | None = None,
    target_name: str | None = None,
) -> DbtWarehouseTarget | None:
    """Backwards-compat shim used by ``tycoon init`` and ``tycoon register``.

    Mirrors the function previously defined inline in ``commands/init.py``.
    Returns ``None`` if the active profile/target can't be resolved.
    """
    overrides = ProfileOverrides(
        profiles_dir=profiles_dir,
        profile=profile_name,
        target=target_name,
    )
    try:
        resolved = resolve_profile(
            project_root=dbt_project_dir,
            dbt_project_dir=dbt_project_dir,
            overrides=overrides,
        )
    except DbtProfileInvalid:
        return None
    if resolved is None:
        return None
    return resolved.warehouse


# The spellings dbt-duckdb's motherduck plugin reads a token from, in the order
# ``get_md_config_settings`` checks them: the last one present wins.
_DBT_DUCKDB_TOKEN_KEYS = ("motherduck_token", "token", "MOTHERDUCK_TOKEN", "TOKEN")
_MOTHERDUCK_PLUGIN_MODULES = {"motherduck", "dbt.adapters.duckdb.plugins.motherduck"}


def _picked_token(config: dict[str, Any]) -> Any:
    """The token ``get_md_config_settings`` picks from ``config``, or ``None`` when no spelling is present."""
    token = None
    for key in _DBT_DUCKDB_TOKEN_KEYS:
        if key in config:
            token = config[key]
    return token


def _is_token(value: Any) -> bool:
    # dbt renders only Jinja, so a ``${VAR}`` reaches DuckDB as literal text (#554).
    return isinstance(value, str) and is_token_value(value)


def _config_options_token(target: dict[str, Any]) -> Any:
    """``config_options`` goes to ``duckdb.connect`` unchanged, where option names are case-insensitive."""
    options = target.get("config_options")
    if not isinstance(options, dict):
        return None
    return {str(key).lower(): value for key, value in options.items()}.get("motherduck_token")


def _motherduck_plugin_configs(target: dict[str, Any]) -> list[dict[str, Any]]:
    """The config of each motherduck plugin dbt-duckdb builds for ``target``, in the order it calls them.

    Mirrors dbt-duckdb 1.10: ``DuckDBCredentials.__post_init__`` appends a bare
    motherduck plugin when no entry's module is ``motherduck``;
    ``initialize_plugins`` gives each entry ``settings`` overlaid with its own
    ``config`` and keys it by ``alias`` or the module's last dotted name, so a
    later entry with the same key replaces an earlier one.
    """
    settings = target.get("settings")
    base = dict(settings) if isinstance(settings, dict) else {}
    raw = target.get("plugins")
    entries = (
        [p for p in raw if isinstance(p, dict) and isinstance(p.get("module"), str)] if isinstance(raw, list) else []
    )
    if "motherduck" not in [entry["module"] for entry in entries]:
        entries.append({"module": "motherduck"})

    built: dict[str, dict[str, Any] | None] = {}
    for entry in entries:
        module = entry["module"]
        key = entry.get("alias") or module.split(".")[-1]
        own = entry.get("config")
        config = {**base, **own} if isinstance(own, dict) else dict(base)
        built[key] = config if module in _MOTHERDUCK_PLUGIN_MODULES else None
    return [config for config in built.values() if config is not None]


def _query_options(location: str) -> dict[str, str]:
    """dbt-duckdb's ``get_config_from_path``."""
    return {key: values[0] for key, values in parse_qs(urlparse(location).query).items()}


def _token_at_connect(target: dict[str, Any], plugins: list[dict[str, Any]], md_attach: list[str]) -> Any:
    """The token in the config dbt-duckdb hands ``duckdb.connect``.

    It starts from ``config_options``; with no MotherDuck attachment, each
    motherduck plugin's ``update_connection_config`` then writes the token it picks.
    """
    token = _config_options_token(target)
    if not md_attach:
        for config in plugins:
            picked = _picked_token(config)
            if picked is not None:
                token = picked
    return token


def _token_before_attach(target: dict[str, Any], plugins: list[dict[str, Any]], md_attach: list[str]) -> Any:
    """The last token the motherduck plugins SET in ``configure_connection`` before the ATTACHes.

    Each plugin merges the attach queries, its own config and the current
    ``settings``, sets what ``get_md_config_settings`` picks, and pops
    ``motherduck_token`` from ``settings`` once it has set it.
    """
    settings = target.get("settings")
    current_settings = dict(settings) if isinstance(settings, dict) else {}
    queries: dict[str, str] = {}
    for location in md_attach:
        queries.update(_query_options(location))
    token = None
    for config in plugins:
        picked = _picked_token({**queries, **config, **current_settings})
        if picked is not None:
            token = picked
            current_settings.pop("motherduck_token", None)
    return token


def motherduck_locations_without_token(target: dict[str, Any]) -> list[str]:
    """The ``md:`` or ``motherduck:`` databases a dbt-duckdb target would open with no token.

    A target reaches MotherDuck through its ``path`` and through every ``attach:``
    entry whose ``path`` is MotherDuck. With no token, dbt-duckdb opens a browser
    sign-in and waits (#492). Returns an empty list when the target opens no
    MotherDuck database or has a token where dbt-duckdb 1.10 would use one.

    A token in the environment always counts. A MotherDuck ``path`` otherwise
    needs one in its own query or in the config dbt-duckdb passes to
    ``duckdb.connect``. The attachments are not checked once the path has a
    token, because the MotherDuck extension reuses the signed-in session for
    them; that is the extension's behaviour, not something dbt-duckdb does.
    With a local ``path``, the token dbt-duckdb sets before attaching counts,
    as does one in ``config_options``.
    """
    path = target.get("path")
    attach = target.get("attach")
    entries = attach if isinstance(attach, list) else []
    attach_paths = [e.get("path") if isinstance(e, dict) else e for e in entries]
    md_attach = [p for p in attach_paths if isinstance(p, str) and is_motherduck(p)]
    md_path = path if isinstance(path, str) and is_motherduck(path) else None
    locations = ([md_path] if md_path else []) + md_attach
    # An empty target has no query, so this asks about the environment alone.
    if not locations or has_motherduck_token(""):
        return []

    plugins = _motherduck_plugin_configs(target)
    at_connect = _token_at_connect(target, plugins, md_attach)
    if md_path is not None:
        covered = has_motherduck_token(md_path) or _is_token(at_connect)
    else:
        covered = _is_token(at_connect) or _is_token(_token_before_attach(target, plugins, md_attach))
    return [] if covered else locations


def local_duckdb_file(target: dict[str, Any], dbt_project_dir: Path) -> Path | None:
    """The local DuckDB file a dbt-duckdb target's ``path`` opens, or ``None``.

    A relative ``path`` is resolved against ``dbt_project_dir``, where dbt runs.
    Returns ``None`` for a target that is not DuckDB, has no ``path`` (dbt-duckdb
    then opens an in-memory database), or whose ``path`` is not a plain local
    file: MotherDuck, ``:memory:``, a URL scheme such as ``s3://``, or text with
    an unrendered Jinja expression or statement, or a ``~user`` home that cannot
    be expanded. ``attach:`` entries are not considered.
    """
    if target.get("type") != "duckdb":
        return None
    return _plain_local_file(target.get("path"), dbt_project_dir)


def attached_duckdb_files(target: dict[str, Any], dbt_project_dir: Path) -> list[Path]:
    """The local DuckDB files a dbt-duckdb target's ``attach:`` entries open.

    Each entry is a mapping with a ``path`` (a bare string is also accepted,
    as dbt-duckdb does). An entry whose ``type`` is set and is not ``duckdb``
    (``sqlite``, ``postgres``, ...) is skipped, as is one that is not a mapping
    or string or whose ``path`` is not a plain local file, by the same rules as
    :func:`local_duckdb_file`. A relative ``path`` is resolved against
    ``dbt_project_dir``. The target's own ``path`` is not included.
    """
    entries = target.get("attach")
    if not isinstance(entries, list):
        return []
    files: list[Path] = []
    for entry in entries:
        if isinstance(entry, dict):
            if entry.get("type") not in (None, "duckdb"):
                continue
            entry = entry.get("path")
        file = _plain_local_file(entry, dbt_project_dir)
        if file is not None:
            files.append(file)
    return files


def _plain_local_file(path: Any, dbt_project_dir: Path) -> Path | None:
    """``path`` as a local file path, or ``None`` when it is not a plain local file.

    Not plain: empty, MotherDuck, ``:memory:``, a URL scheme such as ``s3://``,
    text with an unrendered Jinja expression or statement, a NUL character, or
    a ``~user`` home that cannot be expanded.
    """
    if not isinstance(path, str) or not path.strip() or "\0" in path:
        return None
    if is_motherduck(path) or path.startswith(":memory:") or "://" in path or "{{" in path or "{%" in path:
        return None
    try:
        resolved = Path(path).expanduser()
    except RuntimeError:
        return None
    if not resolved.is_absolute():
        resolved = dbt_project_dir / resolved
    return resolved


_SECRET_KEYS = {
    "password",
    "private_key",
    "private_key_passphrase",
    "client_secret",
    "secret",
    "api_key",
    "token",
    "access_token",
    "refresh_token",
}


def redact_secrets(value: Any) -> Any:
    """Recursively redact common secret-bearing fields. Used by ``profiles show``."""
    if isinstance(value, dict):
        return {k: ("***redacted***" if k.lower() in _SECRET_KEYS else redact_secrets(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_secrets(v) for v in value]
    return value
