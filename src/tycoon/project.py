"""Pydantic models for tycoon.yml project configuration."""

from __future__ import annotations

import os
import re
from enum import Enum
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    SecretStr,
    field_validator,
    model_validator,
)

from tycoon.core.motherduck import (
    MOTHERDUCK_PREFIX as MOTHERDUCK_PREFIX,
    is_motherduck as is_motherduck,
)


class IngestionTool(str, Enum):
    dlt = "dlt"
    airbyte = "airbyte"
    fivetran = "fivetran"
    meltano = "meltano"
    none = "none"


class WarehouseType(str, Enum):
    duckdb = "duckdb"
    motherduck = "motherduck"
    snowflake = "snowflake"
    bigquery = "bigquery"
    redshift = "redshift"
    other = "other"


class BITool(str, Enum):
    rill = "rill"
    metabase = "metabase"
    looker = "looker"
    tableau = "tableau"
    other = "other"
    none = "none"


class TransformationTool(str, Enum):
    dbt = "dbt"
    none = "none"


class YmlModel(BaseModel):
    """Base for tycoon.yml models.

    Keys a model does not declare are kept in ``model_extra`` instead of being
    dropped, so ``save_project`` writes them back unchanged (gh-563). Projects
    from older tycoons carry keys that were later retired, templates and users
    add their own, and a rewrite must not delete any of them.
    """

    model_config = ConfigDict(extra="allow")

    # Keys YAML 1.1 reads as something other than a string, such as a plain
    # `on`, `yes` or `1`. Pydantic rejects them as extra keys, so they are
    # held here instead and written back by save_project.
    _non_string_keys: dict[Any, Any] = PrivateAttr(default_factory=dict)

    @model_validator(mode="wrap")
    @classmethod
    def _set_aside_non_string_keys(cls, data: Any, handler: ModelWrapValidatorHandler[YmlModel]) -> YmlModel:
        if not isinstance(data, dict) or all(isinstance(key, str) for key in data):
            return handler(data)
        model = handler({key: item for key, item in data.items() if isinstance(key, str)})
        model._non_string_keys = {key: item for key, item in data.items() if not isinstance(key, str)}
        return model


class FivetranIngestionMetadata(YmlModel):
    """Credentials + group_id for the Fivetran Metadata API.

    Fivetran auth is HTTP Basic with ``api_key:api_secret``. The
    ``group_id`` scopes which connector group tycoon reads from — get
    yours from ``GET /v1/groups`` on the Fivetran API or from the
    Fivetran web UI under Settings → Account.

    ``api_key``/``api_secret`` are :class:`~pydantic.SecretStr` so they
    never leak into a ``repr``/traceback. Prefer env-var indirection —
    write ``api_secret: ${FIVETRAN_API_SECRET}`` in ``tycoon.yml`` (the
    loader expands ``${VAR}`` before validation) so the literal secret
    stays out of the committed config file.
    """

    api_key: SecretStr = Field(
        description=(
            "Fivetran API key (Basic Auth username). Recommended: ${FIVETRAN_API_KEY} rather than a literal value."
        )
    )
    api_secret: SecretStr = Field(
        description=(
            "Fivetran API secret (Basic Auth password). Recommended: "
            "${FIVETRAN_API_SECRET} rather than a literal value."
        )
    )
    group_id: str = Field(description="Fivetran group identifier.")


class StackConfig(YmlModel):
    ingestion: IngestionTool = IngestionTool.dlt
    ingestion_managed: bool = True
    ingestion_metadata: FivetranIngestionMetadata | None = Field(
        default=None,
        description=(
            "Vendor-specific metadata-API credentials. Used when "
            "``ingestion=fivetran`` to pull connector + sync state into "
            "tycoon's observability surfaces. Other ingestion vendors "
            "(Airbyte Cloud / Stitch) get their own typed sub-config when "
            "support is added."
        ),
    )
    warehouse: WarehouseType = WarehouseType.duckdb
    transformation: TransformationTool = TransformationTool.dbt
    transformation_managed: bool = True
    bi: BITool = BITool.rill
    bi_managed: bool = True


def _interpolate_env(value: str) -> str:
    """Replace ${ENV_VAR} and ${ENV_VAR:-default} patterns with env values."""

    def _replace(match: re.Match) -> str:
        var = match.group(1)
        if ":-" in var:
            name, default = var.split(":-", 1)
            return os.environ.get(name, default)
        return os.environ.get(var, match.group(0))

    return re.sub(r"\$\{([^}]+)}", _replace, value)


# ${VAR} expansion runs against the victim's full os.environ, so expanding the
# whole config would let a malicious shared tycoon.yml exfiltrate arbitrary
# secrets (${MOTHERDUCK_TOKEN}, ${AWS_SECRET_ACCESS_KEY}, ...) by planting
# references in fields that flow into generated artifacts or the notify
# webhook payload (#62). Expansion is therefore limited to the fields
# documented to carry credentials, connection strings, or machine-specific
# paths; everywhere else ``${...}`` stays literal.
#
# Patterns are tuples of on-disk yml key segments; "*" matches any single map
# key or list index. Leaves expand one string field; subtrees expand every
# string beneath the prefix.
_INTERPOLATED_LEAVES: tuple[tuple[str, ...], ...] = (
    ("database", "raw"),
    ("database", "warehouse"),
    ("stack", "ingestion_metadata", "api_key"),
    ("stack", "ingestion_metadata", "api_secret"),
    ("sync", "to"),
    ("sync", "sources", "*", "from"),
)
_INTERPOLATED_SUBTREES: tuple[tuple[str, ...], ...] = (
    # dlt source credentials: tokens, connection strings, bucket URLs.
    ("sources", "*", "config"),
    # Each resource's own path/file_glob (gh-224 multi-resource filesystem
    # sources) carries the same machine-specific values as the flat
    # config.path/config.file_glob shape above, so it needs the same
    # interpolation — otherwise `${DATA_DIR}` in a resource's path reaches
    # dlt as a literal string and silently loads zero rows.
    ("sources", "*", "resources", "*"),
)


def _path_matches(path: tuple[str, ...], pattern: tuple[str, ...]) -> bool:
    return len(path) == len(pattern) and all(p in ("*", segment) for segment, p in zip(path, pattern))


def _is_interpolated_field(path: tuple[str, ...]) -> bool:
    if any(_path_matches(path, leaf) for leaf in _INTERPOLATED_LEAVES):
        return True
    return any(
        len(path) > len(prefix) and _path_matches(path[: len(prefix)], prefix) for prefix in _INTERPOLATED_SUBTREES
    )


def _interpolate_allowed_fields(obj: Any, path: tuple[str, ...] = ()) -> Any:
    """Interpolate env vars only in the allowlisted fields of a parsed tycoon.yml."""
    if isinstance(obj, str):
        return _interpolate_env(obj) if _is_interpolated_field(path) else obj
    if isinstance(obj, dict):
        return {k: _interpolate_allowed_fields(v, (*path, str(k))) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_interpolate_allowed_fields(v, (*path, str(i))) for i, v in enumerate(obj)]
    return obj


# Source names flow into filesystem paths (models/staging/<source_name>/) and
# generated dbt SQL ({{ source('<name>', '<table>') }}); schema names become
# DuckDB schemas / dlt dataset names. Constraining them to identifier-safe
# characters blocks path traversal (../..) and SQL/jinja quote breakout from a
# shared tycoon.yml (#65). Source names additionally allow "-" because the CLI
# and shipped templates use hyphenated names (e.g. nyc-dot) and derive schemas
# via replace("-", "_").
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SOURCE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


def _validate_identifier(kind: str, value: str) -> str:
    """Shared identifier check for type/schema/table/table_name fields.

    Centralizing this means the rule and its wording can't drift between
    the several fields that need it (source name has its own hyphen-aware
    check above; this one is for identifiers that flow into generated
    Python/SQL/jinja rather than filesystem paths).
    """
    if not _IDENTIFIER_RE.match(value):
        raise ValueError(
            f"{kind} {value!r} is not a valid identifier (letters, digits, and underscores only; "
            "must not start with a digit)"
        )
    return value


class CsvOptions(BaseModel):
    """How to read CSV files that aren't plain comma-separated text with a header on the first line.

    Unlike the other tycoon.yml models this one rejects unknown keys: a typo
    here would silently load the file with the wrong layout.
    """

    model_config = ConfigDict(extra="forbid")

    delimiter: str | None = Field(default=None, min_length=1, description="Column separator (default: a comma)")
    skiprows: int | None = Field(default=None, ge=0, description="Lines to skip before the header row")
    quotechar: str | None = Field(
        default=None, min_length=1, max_length=1, description="Character that quotes a value (default: a double quote)"
    )
    escapechar: str | None = Field(
        default=None, min_length=1, max_length=1, description="Character that escapes a quote inside a value"
    )
    encoding: str | None = Field(default=None, min_length=1, description="Text encoding (default: utf-8)")

    def pandas_kwargs(self) -> dict[str, Any]:
        return self.model_dump(exclude_none=True)


class ResourceConfig(YmlModel):
    """One named resource within a multi-resource filesystem source.

    Each resource is self-contained: its own table name, its own location,
    and its own glob. Resources under the same source can point at
    completely different directories or buckets (gh-224).
    """

    table_name: str = Field(description="Destination table name for this resource")
    path: str = Field(description="Directory, file, or bucket URL to read from")
    file_glob: str = Field(
        default="",
        description="Glob pattern for files to include, relative to path. Leave unset when path is a single file.",
    )
    csv: CsvOptions | None = Field(default=None, description="How to read this resource's CSV files")

    @field_validator("table_name")
    @classmethod
    def _check_table_name(cls, v: str) -> str:
        return _validate_identifier("table_name", v)


class SourceConfig(YmlModel):
    """Configuration for a registered data source."""

    type: str = Field(description="dlt source type (e.g. rest_api, sql_database, filesystem)")
    config: dict[str, Any] = Field(default_factory=dict, description="Config passed to dlt source")
    schema_name: str = Field(alias="schema", description="Target schema in raw database")
    tables: list[str] | None = Field(default=None, description="Optional table filter")
    dbt_package: str | None = Field(default=None, description="Optional dbt hub package name")
    resources: list[ResourceConfig] | None = Field(
        default=None,
        description=(
            "Named resources for a multi-resource filesystem source. When absent, "
            "a filesystem source uses the older flat config.path/config.file_glob shape; "
            "both shapes are read, so existing tycoon.yml files keep working unchanged (gh-224)."
        ),
    )

    model_config = {"populate_by_name": True}

    @field_validator("type")
    @classmethod
    def _check_type(cls, v: str) -> str:
        # `type` names a dlt source module: it reaches `dlt init` argv and
        # filesystem paths, so it gets the strict identifier charset.
        return _validate_identifier("source type", v)

    @field_validator("schema_name")
    @classmethod
    def _check_schema_name(cls, v: str) -> str:
        return _validate_identifier("schema", v)

    @field_validator("tables")
    @classmethod
    def _check_tables(cls, v: list[str] | None) -> list[str] | None:
        for table in v or []:
            _validate_identifier("table", table)
        return v

    @model_validator(mode="after")
    def _check_resources_consistency(self) -> "SourceConfig":
        """Reject config shapes that validate cleanly but silently misbehave at run time.

        - Two resources sharing a table_name would have the second overwrite
          the first each run (write_disposition=replace) — the exact
          table-collision class gh-222 fixes, reintroduced via YAML.
        - `resources` alongside the flat config.path/bucket_url/file_glob
          shape leaves the flat keys silently ignored by the runner.
        - `resources` on a non-filesystem type is silently ignored (and
          especially confusing for rest_api, whose config already has an
          unrelated `resources` key of its own).
        """
        if not self.resources:
            return self

        if self.type != "filesystem":
            raise ValueError(f"'resources' is only supported for type 'filesystem' sources, got type {self.type!r}")

        flat_keys = {"path", "bucket_url", "file_glob"} & self.config.keys()
        if flat_keys:
            raise ValueError(
                f"'resources' and the flat config key(s) {sorted(flat_keys)} are mutually exclusive; "
                "use 'resources' for a multi-resource source or the flat shape for a single one, not both"
            )

        seen: set[str] = set()
        for resource in self.resources:
            if resource.table_name in seen:
                raise ValueError(
                    f"duplicate table_name {resource.table_name!r} in 'resources'; "
                    "each resource needs a unique table_name"
                )
            seen.add(resource.table_name)

        return self


class DatabaseConfig(YmlModel):
    """Database file paths (relative to project root)."""

    raw: str = Field(default="data/raw.duckdb", description="Raw ingestion database")
    warehouse: str = Field(default="data/warehouse.duckdb", description="Transformed warehouse database")


class SyncSourceSpec(YmlModel):
    """One source-of-data for `tycoon data sync`.

    The ``from`` field accepts any DuckDB-attachable URL: ``md:<catalog>`` for
    MotherDuck, ``./other.duckdb`` for a local DuckDB file. v0.1.4 ships
    MotherDuck + local-DuckDB only; Postgres / etc. land later.
    """

    from_: str = Field(
        alias="from",
        description="Source URL — md:<catalog>, /path/to/other.duckdb, etc.",
    )
    schemas: list[str] = Field(
        default_factory=lambda: ["*"],
        description="Schema-name globs (fnmatch) to include. Default: all.",
    )
    tables: list[str] = Field(
        default_factory=lambda: ["*"],
        description="Table-name globs (fnmatch) to include within the selected schemas. Default: all.",
    )

    model_config = {"populate_by_name": True}


class SyncConfig(YmlModel):
    """Top-level ``sync:`` block — defaults for ``tycoon data sync``."""

    to: str = Field(
        default="data/local_snapshot.duckdb",
        description="Default destination DuckDB file (relative to project root).",
    )
    sources: list[SyncSourceSpec] = Field(default_factory=list)
    mode: str = Field(
        default="replace",
        description="Default sync mode: replace | append | skip-existing.",
    )


class TransformConfig(YmlModel):
    """Top-level ``transform:`` block — defaults for transform-side commands."""

    auto_scaffold: bool = Field(
        default=True,
        description=(
            "When True (default), `tycoon data sources run <name>` "
            "auto-runs the `tycoon data analyze` flow after a successful "
            "ingest if no staging models exist yet for that source. Set "
            "to False to opt out project-wide; pass --no-scaffold for a "
            "one-shot opt-out."
        ),
    )
    auto_osi_scaffold: bool = Field(
        default=False,
        description=(
            "When True, `tycoon data transform run` and `tycoon data analyze` "
            "auto-invoke `tycoon semantics scaffold` after a successful build. "
            "Default False in v0.1.6 — opt in once you've validated the "
            "Conservative scaffold matches your project conventions. "
            "Best-effort: never breaks the underlying transform on OSI failure."
        ),
    )


class RuntimeEntry(YmlModel):
    """One named ingestion runtime declared under ``runtimes:``."""

    type: Literal["dlt-managed", "dlt-project", "fivetran", "airbyte", "estuary"]
    # only meaningful for dlt-project; ignored for cloud-managed runtimes
    path: str | None = None


class MetadataConfig(YmlModel):
    """Where tycoon stores its internal state (run history, source records).

    ``backend: duckdb_file`` is the only supported backend in v0.1.x.
    ``path`` is relative to the project root.
    """

    backend: str = "duckdb_file"
    path: str = ".tycoon/metadata.duckdb"


class NotifyConfig(YmlModel):
    """Optional ``notify:`` block — non-secret notification prefs (#46).

    The webhook URL itself comes from ``$TYCOON_NOTIFY_WEBHOOK_URL`` and never
    lives here. This block only holds preferences safe to commit.
    """

    severities: list[str] = Field(
        default_factory=lambda: ["success", "error"],
        description=(
            "Which severities `--notify` emits on a pipeline run. Defaults to "
            "success + error (info is for manual `tycoon notify` calls)."
        ),
    )
    label: str | None = Field(
        default=None,
        description="Optional source label included in the payload (e.g. project or channel name).",
    )


class TycoonProject(YmlModel):
    """Top-level tycoon.yml schema."""

    # The file as load_project parsed it, before ${VAR} expansion.
    _as_written: Any = PrivateAttr(default=None)

    name: str = Field(default="my-project", description="Project name")
    version: str = Field(default="0.1.0", description="Project version")
    description: Any = Field(
        default=None,
        description=(
            "Free-form project description, usually a string. Written by bundled templates; "
            "tycoon does not act on it, so any value loads."
        ),
    )
    schema_version: int | None = Field(default=None, description="Tycoon schema version (managed by tycoon)")
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    sources: dict[str, SourceConfig] = Field(default_factory=dict, description="Registered data sources")
    dbt_project_dir: str = Field(default="dbt_project", description="Path to dbt project")
    dbt_profiles_dir: str | None = Field(
        default=None,
        description=(
            "Path to the directory containing profiles.yml. Defaults to "
            "<dbt_project_dir>/profiles.yml if present, otherwise dbt's "
            "default of ~/.dbt/profiles.yml."
        ),
    )
    dbt_profile: str | None = Field(
        default=None,
        description=("Profile name within profiles.yml. Defaults to the `profile:` field in dbt_project.yml."),
    )
    dbt_target: str | None = Field(
        default=None,
        description=(
            "Target within the profile (dev / prod / ...). Defaults to the profile's `target:` field, then 'dev'."
        ),
    )
    rill_dir: str = Field(default="rill", description="Path to Rill dashboards")
    sync: SyncConfig | None = Field(default=None, description="`tycoon data sync` defaults")
    transform: TransformConfig = Field(
        default_factory=lambda: TransformConfig(),
        description="Defaults for transform-side commands (`data analyze`, `data sources run`).",
    )
    stack: StackConfig = Field(default_factory=StackConfig)
    warehouse_connection: Any = Field(
        default=None,
        description=(
            "Optional record of the warehouse account, usually a mapping with an `account` key. "
            "`tycoon register warehouse` reads it to flag a mismatch with the dbt profile and "
            "ignores any other shape, so any value loads."
        ),
    )
    runtimes: dict[str, RuntimeEntry] = Field(
        default_factory=dict,
        description=(
            "Named ingestion runtimes. Keys are arbitrary labels (e.g. 'shopify', "
            "'custom_pipeline'); each entry declares which ingestion tool owns that "
            "pipeline and, for dlt-project runtimes, where the project lives."
        ),
    )
    metadata: MetadataConfig = Field(
        default_factory=MetadataConfig,
        description=(
            "Where tycoon stores internal state (run history, source records). "
            "Defaults to a local DuckDB file at .tycoon/metadata.duckdb."
        ),
    )
    notify: NotifyConfig = Field(
        default_factory=lambda: NotifyConfig(),
        description="Notification preferences for `--notify` runs and `tycoon notify`.",
    )

    @field_validator("sources")
    @classmethod
    def _check_source_names(cls, v: dict[str, SourceConfig]) -> dict[str, SourceConfig]:
        for name in v:
            if not _SOURCE_NAME_RE.match(name):
                raise ValueError(
                    f"source name {name!r} is not a valid identifier "
                    "(letters, digits, underscores, and hyphens only; "
                    "must not start with a digit or hyphen)"
                )
        return v

    @field_validator("dbt_project_dir", "dbt_profiles_dir", "rill_dir")
    @classmethod
    def _check_path_field(cls, v: str | None) -> str | None:
        if v is not None and any(ch in v for ch in "\x00\n\r"):
            raise ValueError("path must not contain NUL, newline, or carriage-return characters")
        return v


PROJECT_FILENAME = "tycoon.yml"

SCHEMA_VERSION = 2


def load_project(project_root: Path) -> TycoonProject | None:
    """Load and validate tycoon.yml from the given root. Returns None if not found."""
    path = project_root / PROJECT_FILENAME
    if not path.exists():
        return None
    raw = yaml.safe_load(path.read_text())
    if raw is None:
        return TycoonProject()
    project = TycoonProject.model_validate(_interpolate_allowed_fields(raw))
    project._as_written = raw
    return project


def save_project(project: TycoonProject, project_root: Path) -> None:
    """Write tycoon.yml to disk, keeping the user's comments and formatting.

    An existing file is loaded with ruamel.yaml and the model's data is
    merged onto it (gh-177), so comments, blank lines, key order, and
    quoting survive and only the values tycoon changed are rewritten. A
    save that changes nothing leaves the file untouched.

    Preserves the hand-authored ``stack.ingestion_metadata`` block from
    the existing file verbatim. Those credentials are ``SecretStr`` (a
    plain dump would mask them to ``**********``) and may be written as
    ``${ENV}`` references that ``load_project`` has already expanded;
    re-dumping the in-memory value would either corrupt the config or
    flatten an env-ref into its literal secret. tycoon never edits that
    block, so round-tripping the on-disk form is always correct. The same
    reasoning keeps any other ``${ENV}`` reference, in a field
    ``load_project`` expands, whose expansion still matches the model's
    value: the one on disk, or else the one the project was loaded with.
    """
    from tycoon.yaml_merge import merge_into, roundtrip_yaml

    path = project_root / PROJECT_FILENAME
    data = project.model_dump(by_alias=True, exclude_none=True, mode="json")
    text = path.read_text() if path.exists() else ""
    ryaml = roundtrip_yaml(text)
    existing = ryaml.load(text) if text else None
    if not isinstance(existing, dict):
        path.write_text(yaml.dump(data, default_flow_style=False, sort_keys=False))
        return

    loaded = _interpolate_allowed_fields(yaml.safe_load(text))
    _keep_written_values(project, data, loaded, existing)
    _keep_env_references(data, existing)
    _keep_env_references(data, project._as_written)

    existing_meta = (existing.get("stack") or {}).get("ingestion_metadata")
    if existing_meta is not None and isinstance(data.get("stack"), dict):
        data["stack"]["ingestion_metadata"] = existing_meta

    _, changed = merge_into(existing, data, _same_scalar)
    if changed:
        with path.open("w") as f:
            ryaml.dump(existing, f)


# Top-level fields tycoon reads but never writes. Like unknown keys, they are
# written back exactly as the user wrote them.
_FREE_FORM_FIELDS = frozenset({"description", "warehouse_connection"})


def _keep_written_values(value: Any, data: Any, loaded: Any, written: Any) -> None:
    """Put the on-disk node of every key tycoon doesn't own into ``data``, the dump of ``value``.

    Unknown keys and free-form fields can hold any YAML, and the dump changes
    some of it: the file was parsed as YAML 1.1 for the model, the dump is
    JSON-typed, and the merge compares it with a YAML 1.2 parse. A date would
    come back quoted, ``yes`` as ``true``, ``12:30:00`` as ``45000``, and a
    key written with no value would be left out and deleted. ``loaded`` is the
    file as ``load_project`` parsed it and ``written`` its round-trip
    document. A key is copied only while the model still holds the value it
    was loaded with, so a value changed in memory is still written.
    """
    if isinstance(value, list) and isinstance(data, list):
        loaded = loaded if isinstance(loaded, list) else []
        written = written if isinstance(written, list) else []
        for i, (item, item_data) in enumerate(zip(value, data)):
            _keep_written_values(item, item_data, _item_at(loaded, i), _item_at(written, i))
        return
    if not isinstance(data, dict):
        return
    # A node that is not on disk, such as a source restored after a failed
    # `sources add --force`, still gets its non-string keys back.
    loaded = loaded if isinstance(loaded, dict) else {}
    written = written if isinstance(written, dict) else {}
    if isinstance(value, BaseModel):
        fields = type(value).model_fields
        unowned = dict(value.model_extra or {})
        if isinstance(value, TycoonProject):
            unowned.update({name: getattr(value, name) for name in _FREE_FORM_FIELDS})
        for key, item in unowned.items():
            if key in loaded and key in written and loaded[key] == item:
                data[key] = written[key]
        non_string_keys = value._non_string_keys if isinstance(value, YmlModel) else {}
        for key, item in non_string_keys.items():
            written_keys = [k for k in written if _as_yaml11_key(k) == key]
            if written_keys and key in loaded and loaded[key] == item:
                for written_key in written_keys:
                    data[written_key] = written[written_key]
            else:
                data[key] = item
        for name, field in fields.items():
            if name not in unowned:
                key = field.alias or name
                _keep_written_values(getattr(value, name), data.get(key), loaded.get(key), written.get(key))
    elif isinstance(value, dict):
        for key, item in value.items():
            _keep_written_values(item, data.get(key), loaded.get(key), written.get(key))


def _item_at(items: list[Any], index: int) -> Any:
    return items[index] if index < len(items) else None


def _as_yaml11_key(key: Any) -> Any:
    """Return the key ``yaml.safe_load`` reads for ``key``, a key of the round-trip document.

    The round-trip parser reads YAML 1.2, where a plain ``on``, ``yes`` or
    ``off`` is a string; ``load_project`` reads YAML 1.1, where it is a
    boolean. A quoted key is a string in both, and the round-trip parser
    gives it a ``str`` subclass that keeps the quotes.
    """
    if type(key) is not str:
        return key
    try:
        return yaml.safe_load(key)
    except yaml.YAMLError:
        return key


def _keep_env_references(data: Any, as_written: Any, path: tuple[str, ...] = ()) -> Any:
    """Put back each ``${VAR}`` reference from ``as_written`` whose expansion ``data`` holds.

    ``as_written`` is the file on disk, or the file as ``load_project``
    parsed it, before expansion. The second covers a value that is no
    longer on disk, such as a source restored after a failed
    ``sources add --force``, which would otherwise be written with the
    secret filled in. Only fields that ``load_project`` expands are considered;
    elsewhere ``${...}`` is literal text and the model's value is written
    as it is. Even there, a value changed in memory is still written.
    """
    if isinstance(data, dict) and isinstance(as_written, dict):
        pairs = [(key, item, as_written[key]) for key, item in data.items() if key in as_written]
    elif isinstance(data, list) and isinstance(as_written, list):
        pairs = list(zip(range(len(data)), data, as_written))
    else:
        pairs = []
    for key, item, item_as_written in pairs:
        kept = _keep_env_references(item, item_as_written, (*path, str(key)))
        if kept is not item:
            data[key] = kept
    if (
        isinstance(as_written, str)
        and isinstance(data, str)
        and as_written != data
        and _is_interpolated_field(path)
        and _interpolate_env(as_written) == data
    ):
        return as_written
    return data


def _same_scalar(old: Any, new: Any) -> bool:
    # bool is an int subclass, so `1 == True` would hide a real type change.
    if isinstance(old, bool) != isinstance(new, bool):
        return False
    return old == new


def migrate_project(project_root: Path) -> bool:
    """Upgrade tycoon.yml to SCHEMA_VERSION in place.

    Adds ``metadata:`` with defaults if the key is absent, then stamps
    ``schema_version`` when it is absent or older than SCHEMA_VERSION.
    The user's ``version`` field is never touched. Writes back only when
    a change is needed. Returns True if the file was modified, False if
    already up to date (idempotent). Comments and blank lines are
    preserved via ruamel.yaml.
    """
    from tycoon.yaml_merge import roundtrip_yaml

    path = project_root / PROJECT_FILENAME
    if not path.exists():
        return False

    text = path.read_text()
    ryaml = roundtrip_yaml(text)
    raw = ryaml.load(text)

    if not isinstance(raw, dict):
        return False

    existing = raw.get("schema_version")
    if existing is not None and (isinstance(existing, bool) or not isinstance(existing, int)):
        raise ValueError(f"tycoon.yml schema_version must be an integer, got {type(existing).__name__}: {existing!r}")
    if existing is not None and existing > SCHEMA_VERSION:
        raise ValueError(
            f"tycoon.yml schema_version {existing} is newer than this tycoon supports ({SCHEMA_VERSION}). "
            "Upgrade tycoon-cli to use this project."
        )

    changed = False

    if "metadata" not in raw:
        defaults = MetadataConfig()
        raw["metadata"] = {"backend": defaults.backend, "path": defaults.path}
        changed = True

    if existing is None or existing < SCHEMA_VERSION:
        raw["schema_version"] = SCHEMA_VERSION
        changed = True

    if changed:
        with path.open("w") as f:
            ryaml.dump(raw, f)

    return changed


def set_project_name(project_root: Path, name: str) -> None:
    """Set ``name`` in tycoon.yml, keeping comments and blank lines.

    ruamel writes YAML 1.2, where a bare ``yes`` or ``on`` is a string, but
    ``load_project`` reads with PyYAML (YAML 1.1), where those are booleans.
    The name is quoted whenever PyYAML would not read the bare form back as
    the same string, so ``--name yes`` round-trips instead of failing
    validation on the next load.
    """
    from ruamel.yaml.scalarstring import DoubleQuotedScalarString

    from tycoon.yaml_merge import roundtrip_yaml

    path = project_root / PROJECT_FILENAME
    if not path.exists():
        return
    text = path.read_text()
    ryaml = roundtrip_yaml(text)
    raw = ryaml.load(text)
    if not isinstance(raw, dict):
        return
    try:
        reads_back = yaml.safe_load(name) == name
    except yaml.YAMLError:
        reads_back = False
    raw["name"] = name if reads_back else DoubleQuotedScalarString(name)
    with path.open("w") as f:
        ryaml.dump(raw, f)
