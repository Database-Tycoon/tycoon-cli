# 0005: One metadata access layer and a run ledger

- **Status:** Accepted 2026-12-03 by the maintainer, as proposed, with the recommended answers to the open questions: one flip in 0.2.10; `TYCOON_METADATA_PATH` overrides `tycoon.yml`; a dedicated MotherDuck database named in `metadata.path`, no default until #128; `MetadataNotRecorded` on stderr; keep a `.v1-backup` before #600 migrates. Amended 2026-12-12 in four places by record 0010 (accepted); see its "Amendments to 0005".
- **Date:** 2026-12-03
- **Issues:** #596 (this design), #434 (legacy capture through the backend, v0.2.7), #520 (`metadata.path` and `metadata.backend` ignored, v0.2.7), #120 (`MotherDuckMetadataBackend`, v0.2.8), #129 (readers and writers open the backend `metadata.backend` names, v0.2.8), #342 (history per worktree, v0.2.8), #600 (`TIMESTAMPTZ` migration, v0.3.0), #598 and #599 (naive time reads, v0.2.7), #532 (dbt invocation id on events, v0.2.8), #513, #433, #601, #319 (status reads), #524 (fire's time-window match), #438 (docs pointer). Parent: #429.
- **Read against:** `origin/v0.2.6` at `ffa9e31`; open PRs #579 (freshness events), #556 (status and history time formatting) and #558 (city reads metadata times as UTC); records 0001, 0002 and 0003 (accepted); DuckDB 1.5.4 behaviour checked in a scratch file (below).
- **Coordinates with:** 0004 (being written in parallel: typed results, error contract, JSON envelope, the `data status` slice). Section "The interface 0004's status service calls" is the agreed seam.

## Context

### The protocol covers two tables of twelve

- `MetadataBackend` (`src/tycoon/core/metadata.py:17-23`) has four methods over `events` and `snapshots`. Its one implementation, `DuckDBFileBackend` (`src/tycoon/metadata_backends/duckdb_file.py:39-130`), creates those two tables (`duckdb_file.py:15-36`). `snapshots` has no caller in `src/`.
- `observability/store.py:26-143` defines ten more tables in the same file: `dlt_runs`, `dlt_rows_by_table`, `dbt_runs`, `dbt_nodes`, `dlt_trace_runs`, `dlt_trace_steps`, `dlt_trace_jobs`, `dbt_manifest_snapshots`, `dbt_schema_changes`, `fivetran_connectors`. Earlier counts said eleven; the DDL holds ten. The ratchet baseline below uses the measured ten.
- Writers of those ten, each with its own `duckdb.connect`: `observability/dlt_capture.py:81` (`capture_dlt`, which ATTACHes the raw file into the metadata connection to avoid DuckDB's same-file config clash, issue #24, `dlt_capture.py:66-72`), `dlt_capture.py:285` (traces), `observability/dbt_capture.py:120` (`capture_dbt`), `dbt_capture.py:374` (manifest diff), `ingestion/fivetran_sync.py:48`. Every one calls `ensure_schema` first (`store.py:146-153`).
- These ten tables are public surface, not an implementation detail. `docs/reference/observability.md` documents each one, the Parquet export (`store.py:160-196`) feeds the Rill usage dashboards, `tycoon observability` scaffolds dbt models that `SELECT` from them through a `tycoon_meta` ATTACH (`scaffolding/observability_dbt.py:116-122`, `:187-241`), and the city reads them directly (`tycoon_city/catalog/run_history.py:173`).

### Commands read the file themselves

`duckdb.connect` on the metadata file, outside `metadata_backends/`, in `src/tycoon`: 18 sites.

| Site | What it asks |
|---|---|
| `commands/status.py:94-103` `_query_run_counts` | dlt loads per schema. **Dead code:** no caller in `src/`. |
| `commands/status.py:133-158` `_query_layer_last_build` | newest successful build across a layer's models (counts `docs` runs, #513) |
| `commands/fire.py:112-136` | newest status per test and per model |
| `commands/fire.py:152-166` | invocations by id prefix |
| `commands/fire.py:169-209` | maps a history event to an invocation by command and a 10-minute window (#524) |
| `commands/fire.py:224-242` | failing tests and model errors in one invocation |
| `commands/source_explorer.py:65-91` | load count, last load, last status, total rows per schema (reads `inserted_at` naive, #599) |
| `commands/doctor.py:560` | dlt and dbt run counts |
| `observability/dbt_builds.py:20-50` | per-model latest status and last success (`data layers`) |
| `ingestion/fivetran_sync.py:100` | latest snapshot per connector (reads naive times as UTC, #598) |
| `observability/store.py:149, 188, 203` | DDL, Parquet export, "is there any data" |
| the five capture writers above | |

`DuckDBFileBackend(...)` is constructed by hand at seven sites (`ingestion/runner.py:425`, `commands/transform.py:188`, `status.py:66`, `history.py:178`, `history.py:230`, `layers.py:58`, `fire.py:183`), mostly behind function-local imports.

Of the 15 `duckdb.connect` the `duckdb_connect_in_commands` count matched in `commands/`: 8 are metadata reads (status 2, fire 4, source_explorer 1, doctor 1), 6 are raw or warehouse access (source_explorer 2, db 3, schema_listing 1), and 1 is the text of a docstring (`doctor.py:251`), which the count's grep matches.

### `metadata.path` and `metadata.backend` are parsed and never read

`MetadataConfig` (`project.py:364-374`) holds `backend: str = "duckdb_file"` and `path: str = ".tycoon/metadata.duckdb"`. `init --upgrade` writes both (`project.py:584-586`). Every reader and writer instead calls `metadata_db_path(root)` (`store.py:17-19`), which hard-codes the path: 21 call sites, plus 5 that spell the path out (`commands/observability.py:106`, `commands/register.py:340`, `scaffolding/templates.py:291` and `:615`, `tycoon_city/catalog/tycoon_project.py:77`). A user who sets either key gets no effect and no warning (#520). `backend` is a free string, so a typo or `motherduck` is silently a local file.

### No run id

`BaseEvent` (`core/events.py:10-15`) has `event_id`, `source_id`, `runtime_id`, `timestamp`. A `data run-all` produces N dlt events and one dbt event with nothing in common. `DbtRunCompleted` does not record dbt's `invocation_id`, so `fire --run` matches events to `dbt_runs` by a 10-minute window (`fire.py:50`, `:169-209`). `RunCompleted.load_id` holds the first dlt load id (`runner.py:504`). `RunSummary.run_id` in `core/history.py` is not a run id: it is the id `data history` prints (the dlt `load_id`, else the event id). #579 adds `SourceFreshnessChecked` with `dbt_invocation_id`, and record 0003 reserved `run_id: str | None = None` on `BaseEvent` for this record.

### Time

- `events.timestamp` and `snapshots.updated_at` are `TIMESTAMPTZ`. The ten observability tables use naive `TIMESTAMP`. Writers bind UTC-aware datetimes, so DuckDB stores the writer session's local wall clock (#327).
- Readers disagree. `status.py:150`, `dbt_builds.py:41` and `fire.py:197` cast `::TIMESTAMPTZ`, which reads the wall clock in the reader's session zone and is exact when reader and writer share a zone. `fivetran_sync.py` treats the values as UTC (#598). `source_explorer.py:80-88` prints the raw naive value (#599). #558 brings the city onto the cast; #556 brings `status` and `history` display onto one formatter (`utils/timefmt.py`).
- Checked on DuckDB 1.5.4 in a scratch file: `ALTER TABLE ... ALTER col TYPE TIMESTAMPTZ USING col::TIMESTAMPTZ` works on `dbt_runs.started_at`, and fails on `fivetran_connectors.captured_at` with "Cannot change the type of a column that has a UNIQUE or PRIMARY KEY constraint specified". After the change, the 0.2.6 read pattern (`MAX(col)::TIMESTAMPTZ`) and the 0.2.6 write pattern (binding an aware datetime) both still give the right instant.

## Decision

1. **One access layer.** `MetadataBackend` grows methods named for the questions callers ask, not for tables. One DuckDB-SQL implementation serves both the local file and MotherDuck; they differ only in how they connect. The ten observability tables keep their names and columns (they are public surface) and are written only through the backend. Artifact parsing (dbt JSON, dlt trace pickles, Fivetran API objects) stays in `observability/` and `ingestion/`, and hands typed records to the backend.
2. **One resolver for where metadata lives.** `TycoonConfig.metadata_location` resolves `TYCOON_METADATA_PATH`, then `metadata.path`, then the default, and every reader and writer opens the store through `open_metadata_backend(location)`. Until every site does, a non-default value warns and the default is used. One release flips it on for both keys.
3. **A run id in the event payload.** `BaseEvent.run_id: str | None = None`. It lives in the JSON payload, so there is no DDL and no data migration. dbt steps also carry `dbt_invocation_id`; dlt steps already carry `load_id`. Readers treat `None` as "this event is its own run".
4. **Time.** Every read method returns aware UTC datetimes through one SQL helper. #600 later converts the ten tables to `TIMESTAMPTZ` with a versioned migration, before MotherDuck becomes reachable, so MotherDuck never needs migrating.

### Layers

| Layer | Module | Owns |
|---|---|---|
| domain | `core/metadata.py` | `MetadataBackend` protocol, `EventFilter`, `MetadataLocation`, `resolve_metadata_location`, `MetadataNotRecorded` warning |
| domain | `core/ledger.py` (new) | Typed records written to and read from the ledger: `DbtInvocation`, `DbtNodeResult`, `ManifestSnapshot`, `SchemaChange`, `DltTrace`, `NodeStanding`, `DbtInvocationSummary`, `DltSourceHealth`, `FivetranConnectorSnapshot`, `MetadataCounts`; later `Run`, `RunStep`, `new_run_id()` |
| domain | `core/events.py` | `run_id` on `BaseEvent`; `dbt_invocation_id` on `DbtRunCompleted` |
| domain | `core/errors.py` (append-only for C) | `MetadataError` and subclasses |
| domain (read model) | `core/history.py` | Steps grouped by run; old rows as their own run |
| adapters | `metadata_backends/duckdb_sql.py` (new) | `DuckDBSqlBackend`: all DDL, every query, the `instant()` helper, later the schema marker and migrations |
| adapters | `metadata_backends/duckdb_file.py` | `DuckDBFileBackend(DuckDBSqlBackend)`: connect to a file, `read_only`, `mkdir` |
| adapters | `metadata_backends/motherduck.py` (new, #120) | `MotherDuckMetadataBackend(DuckDBSqlBackend)`: token check, connect to `md:<database>` |
| adapters | `metadata_backends/__init__.py` | `open_metadata_backend()`, the one dispatch on `location.backend` |
| adapters (artifact parsing) | `observability/dbt_capture.py`, `dlt_capture.py`, `dbt_freshness.py`, `ingestion/fivetran_sync.py` | Read dbt, dlt and Fivetran outputs into `core/ledger.py` records. No SQL, no `duckdb` import once moved. |
| services edge | `config.py` | `TycoonConfig.metadata_location` (a property over the resolver) and the warnings in `validate()` |
| services | `services/status.py` (0004), later the ingest and transform services (a later record on the dbt runtime) | Product rules over the facts: what counts as "last build", which run is "latest", minting run ids |
| interfaces | `commands/*` | Open the backend through the location, call a service or a read method, format |

Adapters never import `tycoon.config`, `typer` or `rich`. The backend never decides product rules: it returns facts (statuses, instants, counts), and the service decides that `docs` is not a build or that a zero-row load does not make a source fresh.

### Interfaces

```python
# src/tycoon/core/metadata.py  (domain)

MetadataBackendKind = Literal["duckdb_file", "motherduck"]

class MetadataLocation(BaseModel, frozen=True):
    backend: MetadataBackendKind
    target: str                                    # absolute file path, or "md:<database>"
    origin: Literal["default", "tycoon.yml", "environment"]

    @property
    def file(self) -> Path | None: ...             # None on MotherDuck
    def display(self) -> str: ...                  # relative to the project root when inside it; never a token

    @classmethod
    def default(cls, project_root: Path) -> MetadataLocation: ...   # <root>/.tycoon/metadata.duckdb

def resolve_metadata_location(
    settings: MetadataConfig,
    project_root: Path,
    environ: Mapping[str, str],
) -> MetadataLocation:
    """TYCOON_METADATA_PATH, else metadata.path, else the default.

    A relative path is relative to the project root; '~' is expanded.
    backend 'duckdb_file' with an 'md:'/'motherduck:' target, or backend
    'motherduck' with anything else, raises MetadataConfigError naming the fix.
    An unknown backend raises MetadataConfigError naming the accepted values.
    Pure: reads only its arguments."""

class EventFilter(BaseModel):
    source_id: str | None = None
    event_type: str | None = None
    since: datetime | None = None
    run_id: str | None = None                      # added with the run id (C10b)

class MetadataBackend(Protocol):
    # events (existing, unchanged)
    def append_event(self, event: BaseEvent) -> None: ...
    def query_events(self, filter: EventFilter | None = None) -> list[BaseEvent]: ...
    def upsert_snapshot(self, kind: str, key: str, blob: dict) -> None: ...
    def read_snapshot(self, kind: str, key: str) -> dict | None: ...

    # dbt (C2, C4, C11)
    def record_dbt_invocation(self, invocation: DbtInvocation) -> bool: ...        # False when already captured
    def latest_manifest_snapshot(self, *, excluding: str) -> ManifestSnapshot | None: ...
    def record_manifest_snapshot(
        self, snapshot: ManifestSnapshot, changes: Sequence[SchemaChange], *, previous: str | None
    ) -> bool: ...
    def dbt_node_standings(
        self,
        unique_ids: Collection[str] | None = None,
        *,
        resource_type: str | None = None,
        commands: Collection[str] | None = None,   # None: every captured command
    ) -> dict[str, NodeStanding]: ...
    def dbt_invocations(
        self,
        *,
        id_prefix: str | None = None,
        command: str | None = None,
        captured_between: tuple[datetime, datetime] | None = None,
    ) -> list[DbtInvocationSummary]: ...                                              # newest first
    def dbt_node_results(self, invocation_id: str) -> list[DbtNodeResult]: ...

    # dlt (C3, C12)
    def mirror_dlt_loads(self, raw_db: Path) -> int: ...                               # ATTACHes raw_db read-only, as capture_dlt does
    def record_dlt_trace(self, trace: DltTrace) -> bool: ...
    def dlt_source_health(self) -> dict[str, DltSourceHealth]: ...                    # keyed by source schema

    # Fivetran (C13b)
    def record_fivetran_snapshot(self, connectors: Sequence[FivetranConnectorSnapshot]) -> None: ...
    def latest_fivetran_snapshot(self) -> list[FivetranConnectorSnapshot]: ...
    def fivetran_connector_ids(self) -> set[str]: ...

    # whole store (C13)
    def counts(self) -> MetadataCounts: ...
    def export_parquet(self, out_dir: Path) -> dict[str, Path]: ...

    def __enter__(self) -> MetadataBackend: ...
    def __exit__(self, *args: object) -> None: ...

class MetadataNotRecorded(TycoonWarning):
    """Run history for a step could not be written. The step itself is unaffected."""
```

```python
# src/tycoon/core/ledger.py  (domain; read records shown, write records mirror the table columns)

class NodeStanding(BaseModel, frozen=True):
    unique_id: str
    resource_type: str
    latest_status: str                  # dbt's word in the newest invocation that included the node
    latest_at: AwareDatetime            # start of that invocation
    last_success_at: AwareDatetime | None   # start of the newest invocation where status was success or pass

class DbtInvocationSummary(BaseModel, frozen=True):
    invocation_id: str
    command: str | None
    target: str | None
    started_at: AwareDatetime | None
    captured_at: AwareDatetime | None
    models_ok: int
    models_errored: int
    tests_passed: int
    tests_failed: int

class DltSourceHealth(BaseModel, frozen=True):
    source_schema: str
    loads: int
    last_loaded_at: AwareDatetime | None
    last_status: int | None             # dlt's _dlt_loads.status; 0 means completed
    rows_total: int

class MetadataCounts(BaseModel, frozen=True):
    dlt_loads: int
    dbt_invocations: int
```

```python
# src/tycoon/core/errors.py  (appended; code format follows 0004, rename before any of these reaches JSON)
class MetadataError(TycoonError):          code = "metadata.error"
class MetadataStoreMissing(MetadataError): code = "metadata.missing"        # read-only open of a store that does not exist yet
class MetadataUnavailable(MetadataError):  code = "metadata.unavailable"    # locked, unreadable, MotherDuck token missing
class MetadataSchemaTooNew(MetadataError): code = "metadata.schema_too_new" # added with #600
class MetadataConfigError(ProjectFileError): code = "project.metadata_invalid"
```

```python
# src/tycoon/metadata_backends/__init__.py  (adapters)
def open_metadata_backend(location: MetadataLocation, *, read_only: bool = False) -> MetadataBackend:
    """duckdb_file: DuckDBFileBackend; a read-only open of a missing file raises
    MetadataStoreMissing without creating it. motherduck: MotherDuckMetadataBackend
    (read_only is ignored; an md: connection cannot open read-only)."""

# src/tycoon/metadata_backends/duckdb_sql.py  (adapters)
def instant(column: str) -> str:
    """SQL for a stored time as an instant: f"{column}::TIMESTAMPTZ".
    Naive (schema v1) values are read in the session zone, exact when the reader
    shares the writer's zone; on TIMESTAMPTZ columns the cast is a no-op."""

class DuckDBSqlBackend:
    """Every MetadataBackend method, written once against a DuckDB connection.
    Subclasses implement _connect() only. Every datetime it returns is aware UTC."""
```

```python
# src/tycoon/config.py  (services edge)
class TycoonConfig:
    @property
    def metadata_location(self) -> MetadataLocation: ...
```

Capture functions keep their names and take either form during the transition, the pattern 0002 used for `generate_staging_models`:

```python
def capture_dbt(metadata: Path | MetadataBackend, dbt_project_dir: Path,
                command: str | None = None, exit_code: int | None = None) -> str | None: ...
def capture_dbt_manifest(metadata: Path | MetadataBackend, dbt_project_dir: Path) -> tuple[str, int] | None: ...
def capture_dlt(metadata: Path | MetadataBackend, raw_db: Path) -> int: ...
def capture_dlt_trace_from_dict(metadata: Path | MetadataBackend, trace: dict) -> str | None: ...
def sync_fivetran_metadata(client: FivetranClient, metadata: Path | MetadataBackend) -> SyncResult: ...
```

A `Path` is opened as `DuckDBFileBackend(path)`, exactly what happens today. So `runner.py` and `transform.py` keep working unchanged while #434 lands, and each switches to `open_metadata_backend(cfg.metadata_location)` in its own slot. The `Path` branch is removed when its last caller is gone, before the flip (C15).

### Why per-question methods, one SQL implementation, and typed tables

- **Questions, not tables.** Callers ask about nine things: events, newest status per node, invocations, nodes in one invocation, per-source load health, Fivetran snapshots, counts, the export, and the manifest diff's previous fingerprint. A repository per table would hand them the storage shape this layer exists to hide, and every new table would widen the protocol. A free-form `query(sql)` is rejected for the reason 0002 rejected `read(query)`.
- **One SQL module.** MotherDuck speaks DuckDB SQL. Writing the queries twice would be the duplication 0002 removed for destinations. #120 becomes one small subclass plus a contract-test parameter, as the issue already expects.
- **The ten tables stay tables.** They are documented, exported to Parquet, read by scaffolded dbt models, Rill and the city. Turning them into events would break all four. Events stay the ledger's spine (one row per step, carrying the run id); the tables keep the per-node and per-job detail, joined through `dbt_invocation_id` and `load_id`.
- **`mirror_dlt_loads` takes the raw path.** It keeps the #24 workaround intact (ATTACH the raw file into the metadata connection). A MotherDuck metadata connection is a local DuckDB with the MotherDuck extension, so the same ATTACH of a local raw file works; #120's tests confirm it. A MotherDuck raw database is still not mirrored, as today (`runner.py:566`).

### The interface 0004's status service calls

Agreed with 0004 as the read side of the `data status` slice. Everything here exists after C4 and C5 (v0.2.7).

```python
# src/tycoon/services/status.py  (0004 owns the module and StatusResult; C owns what it calls)
from tycoon.core.errors import MetadataStoreMissing, MetadataUnavailable
from tycoon.core.metadata import EventFilter
from tycoon.metadata_backends import open_metadata_backend

def project_status(cfg: TycoonConfig) -> StatusResult:
    try:
        with open_metadata_backend(cfg.metadata_location, read_only=True) as md:
            loads = md.query_events(EventFilter(event_type="run_completed"))
            standings = md.dbt_node_standings(model_ids, resource_type="model")
    except MetadataStoreMissing:
        ...   # no history yet: not an error; sources read "never"
    except MetadataUnavailable as exc:
        ...   # a warning on the result (code, message, fix); panels read "unknown"; exit 0 as today
```

Rules for the slice:
- The service, not the backend, applies product rules: a zero-row load never becomes `last_sync` (gh-240), and a layer's last build is the newest `last_success_at` over its models.
- Every datetime the service receives is aware UTC. The CLI formats it with `utils/timefmt` (#556). JSON carries ISO 8601 with offset.
- `_query_run_counts` (`status.py:94-103`) is dead and is deleted by slice PR 2. Both `duckdb.connect` calls leave `status.py`.
- Fivetran stays on `fivetran_sync.latest_connector_snapshot(path)` until C13b. Until the flip `cfg.metadata_location.file` is always a path, so the service passes it. After C13b it calls `md.latest_fivetran_snapshot()`, and the live refresh opens a write backend only when Fivetran is configured.
- Later status PRs (v0.2.8, all on `status.py` in the serial order #513, #433, #129, #601, #319) use, in order: `dbt_node_standings(..., commands=BUILD_COMMANDS)` where the service defines `BUILD_COMMANDS = frozenset({"build", "run", "seed", "snapshot"})` (#513); `NodeStanding.latest_status` and `latest_at` for the latest attempt (#433); `query_events(EventFilter(event_type="source_freshness_checked"))` (#601); `RunCompleted.warnings` from the same events (#319). None needs a new backend method beyond the `commands` parameter, which ships with #513.

### Where metadata lives: resolution, precedence, MotherDuck, worktrees

**Precedence:** `TYCOON_METADATA_PATH` (per machine, never committed), then `metadata.path` in `tycoon.yml`, then `<project root>/.tycoon/metadata.duckdb`. The environment wins because a committed file cannot hold a per-machine path (#342). It is the same order dbt and dlt use for their own settings.

**Before the flip (from v0.2.7):** `metadata_location` returns the default. `validate()` emits one `TycoonConfigWarning` when the requested location differs, for example: `tycoon.yml: metadata.path is set to 'history/meta.duckdb', which this version does not use yet; run history stays in .tycoon/metadata.duckdb. tycoon 0.2.10 will use the setting.` An unknown `metadata.backend` value gets a warning naming the accepted values, and `motherduck` gets a warning naming 0.2.10. Nothing fails, because nothing failed before.

**The flip (C15, planned v0.2.10):** `metadata_location` returns the resolved location, and `metadata.backend` becomes `Literal["duckdb_file", "motherduck"]` in `MetadataConfig`, so an unknown value stops the command with `MetadataConfigError`. It lands only when these ratchets are at 0: `metadata_db_path` callers outside `metadata_backends/`, hand-built metadata paths, and `Path` callers of capture functions. Otherwise readers and writers would disagree about where history is, which is the half-built state #429 warned about. Upgrade guard: when the resolved file does not exist and the default file does, warn once per invocation: `metadata.path points at <x>, which does not exist yet; your existing run history is in .tycoon/metadata.duckdb. Move it there (mv .tycoon/metadata.duckdb <x>) to keep it.` tycoon never moves the file itself.

**MotherDuck:** `metadata.backend: motherduck` with `metadata.path: md:<database>`.
- The store is a dedicated database. The tables live in its `main` schema with the same unqualified DDL as the file, so `ATTACH 'md:<database>' AS tycoon_meta` gives the scaffolded dbt models the same `tycoon_meta.main.<table>` names (#128 decides whether profiles attach it).
- There is no default database name. The scaffold default belongs to #128.
- A write-open creates the database if absent. A read-open of a missing database raises `MetadataStoreMissing`.
- The token rules are `tycoon.motherduck.has_motherduck_token` and `missing_token_message` (#491). The target is printed through `display_target`, never raw.
- Concurrent writers (a laptop and CI) are the point of a shared store. Every write is an idempotent append (`ON CONFLICT DO NOTHING`) or `INSERT OR REPLACE` for Fivetran.
- Before #120 merges, its contract tests must confirm against a real MotherDuck (#437's token-gated job) that `PRIMARY KEY`, `ON CONFLICT`, `CREATE INDEX`, local `ATTACH ... (READ_ONLY)` and `COPY ... TO '<local path>'` behave as on a file. I could not confirm these from MotherDuck's public docs. If any differs, `DuckDBSqlBackend` gets one overridable hook for it, not a second query set.

**Worktrees (#342):** set `TYCOON_METADATA_PATH` to one absolute path, or use MotherDuck, where every checkout shares the store by name. The default does not move to the git common directory: that would silently move history for every existing worktree user and does nothing for projects outside git. From the flip, `doctor` reports when the project is a linked worktree (`git rev-parse --git-dir` differs from `--git-common-dir`) and the metadata location is the default, and names the variable.

**Consumers that hold a path, not a connection:**
- `data clean --metadata` deletes the resolved file. On MotherDuck it skips with "tycoon never deletes a remote database", matching the raw-database rule in `db.py`.
- `tycoon observability` and `register dbt` write the resolved absolute path into the dbt profile's `tycoon_meta` ATTACH. On MotherDuck they skip and point at #128. Profiles written before a path change keep the old path; `doctor` reports the mismatch.
- `init` keeps creating the default file. A new project has no other setting yet, and no bundled template sets `metadata:` (checked).
- The city (`tycoon_city/catalog/tycoon_project.py:77`) resolves the location with the pure `resolve_metadata_location`. It already avoids `tycoon.config`, and `core/metadata.py` does not import it. It keeps its own read-only SQL over the documented schema, as any user query may. On MotherDuck it reports "run history on MotherDuck is not shown yet" until its owners add it.

### The run id

**Minting.** One id per user invocation, minted by the outermost code that starts work, passed down explicitly, never read from a global:
- `run_source(..., run_id: str | None = None)` mints one with `new_run_id()` when given none.
- `data run-all` mints one and passes it to every source and to the transform step.
- The transform service from a later record on the dbt runtime takes `run_id: str | None = None` the same way. That covers `run`, `test`, `build` and `freshness`.
- When the ingest and run-all services exist, minting moves into them. Adapters never mint.
- `new_run_id()` returns `str(uuid4())`, the same shape as `event_id`, so prefix matching in `history show` works unchanged.

**How each kind of fact is tied:**

| Fact | Where it is stored | Tie to the run |
|---|---|---|
| dlt step (started, completed, failed) | `events` (`RunStarted`, `RunCompleted`, `RunFailed`) | `run_id` on the event |
| dlt loads and per-table rows | `dlt_runs`, `dlt_rows_by_table` | `RunCompleted.load_id` (dlt's own id) |
| dlt trace | `dlt_trace_*` | `load_id` on `dlt_trace_jobs` |
| dbt invocation | `events` (`DbtRunCompleted`), `dbt_runs` | `run_id` and the new `dbt_invocation_id` on the event (#532) |
| dbt nodes and tests | `dbt_nodes` | `invocation_id` |
| source freshness | `events` (`SourceFreshnessChecked`) | `run_id`; `dbt_invocation_id` is already there (#579) |
| findings (`fire`) | derived from `dbt_nodes` | through the invocation |

**Upstream carries it too.** When tycoon invokes dbt it sets `DBT_ENV_CUSTOM_ENV_TYCOON_RUN_ID=<run id>`. dbt copies every `DBT_ENV_CUSTOM_ENV_*` variable into `metadata.env` of its artifacts (`run_results.json`, `manifest.json`, `sources.json`) and into `info.extra` of its structured log (dbt docs, `env_var` reference). So dbt's own files say which tycoon run produced them, and the dbt adapter can check that a `run_results.json` belongs to this run instead of comparing mtimes (`transform.py:127-131`, #513's second cause). dlt has no equivalent tag on `_dlt_loads`, so dlt facts tie through `load_id`, which is dlt's own key.

**No new table, no column, no migration.** `run_id` and `dbt_invocation_id` live in the JSON payload. `query_events(EventFilter(run_id=...))` filters with `json_extract_string(payload, '$.run_id')`, which is fine at one row per step. A column comes later only if a measured query needs it; adding one is nullable and invisible to older readers.

**Old rows.** Every event written before the field exists validates with `run_id=None` (the default). Readers group by `event.run_id or event.event_id`, so an old event is a run of one step, which is exactly what `data history` shows today. `DbtRunCompleted` without `dbt_invocation_id` keeps `fire`'s 10-minute window as the fallback; with it, `fire --run` joins exactly (#524). Older tycoon versions (0.1.10 to 0.2.x) ignore the payload fields, because `BaseEvent` uses pydantic's default `extra="ignore"`.

**`Run` and `RunStep`.** The domain shape, built with its first reader (C10b), not before:

```python
class RunStep(BaseModel, frozen=True):
    step_id: str                 # the id data history prints today (load_id for dlt loads, else event_id)
    run_id: str                  # event.run_id, or step_id for rows written before the field existed
    kind: Literal["dlt_load", "dlt_failure", "dbt_invocation", "source_freshness"]
    source_id: str
    runtime_id: str
    status: Literal["success", "failed"]
    warned: bool = False
    started_at: AwareDatetime
    duration_seconds: float
    dlt_load_id: str | None = None
    dbt_invocation_id: str | None = None

class Run(BaseModel, frozen=True):
    run_id: str
    started_at: AwareDatetime
    status: Literal["success", "failed"]   # failed when any step failed
    steps: tuple[RunStep, ...]
```

`RunSummary.run_id` keeps its current meaning (the id `history show` accepts), because that id is what users type. The grouping key is a new field, `RunSummary.ledger_run_id: str | None = None`. Renaming `RunSummary.run_id` to `step_id` is left to a later record, when history gets `--json`. The first user-visible reader: `data history show <id>` prints `Part of run <8 chars>: 3 dlt loads, 1 dbt build` when the step has siblings. Old rows print nothing new.

A run-level event (the command line, tycoon version, git branch and commit, as #342 suggests) is not added. Every question asked so far is answered from the steps. It is added when a reader needs a fact the steps cannot give.

### Time: read-side normalisation now, `TIMESTAMPTZ` with #600

**Now (from C4).**
- Every read method selects stored times through `instant(col)` and converts results to aware UTC in Python. Domain records only hold aware UTC.
- Writers keep binding aware UTC datetimes, so files written from now on have the same shape as older ones.
- The documented limit stays: a schema-v1 file read in a different zone from the one that wrote it reads off by the difference, and so does a row from the repeated autumn hour. The CLI's readers have that limit today, and #558 gives the city the same one.
- #598 and #599 ship as their own small v0.2.7 fixes using the same `::TIMESTAMPTZ` convention, because they are user-visible bugs on the v0.2.7 milestone and their files move behind the backend only in v0.2.10. When those reads move, the backend's `instant()` replaces their casts.

**#600 (v0.2.9, before the flip).**
- **Marker.** A new table, `tycoon_schema_migrations (version INTEGER, applied_at TIMESTAMPTZ, tycoon_version VARCHAR, session_time_zone VARCHAR)`. A store without it is version 1.
- **Version 2.** Every timestamp column in the ten tables is `TIMESTAMPTZ`. New stores, including every MotherDuck store, are created at version 2. MotherDuck is not user-reachable before the flip, so no MotherDuck store ever needs migrating.
- **Migration.** It runs on the first write-open of a version-1 file by the release that carries #600. Read-only opens never migrate; `instant()` reads both shapes.
- **Steps.** Per table, create the version-2 table, `INSERT ... SELECT col::TIMESTAMPTZ`, drop the old table, rename. All of it runs in one transaction, then the marker row is written. `ALTER ... TYPE` cannot be used, because it refuses `fivetran_connectors.captured_at`, a primary-key column (verified above).
- **Assumption.** The migration reads naive values in the current session zone, the same assumption every reader makes today. It records that zone in the marker row, so a wrong guess can be diagnosed.
- **Backup.** Before migrating, copy the file to `.tycoon/metadata.duckdb.v1-backup`. The existing `.gitignore` pattern `.tycoon/metadata.duckdb*` (`templates.py:109`) already covers that name. tycoon never deletes the copy (sign-off item 4).
- **Too new.** A store whose marker is newer than the running tycoon knows raises `MetadataSchemaTooNew` for reads, with "upgrade tycoon" as the fix. Capture skips with a `MetadataNotRecorded` warning.
- **Downgrade.** A 0.2.6 to 0.2.8 tycoon opening a migrated file still works. `CREATE TABLE IF NOT EXISTS` is a no-op, its aware writes into `TIMESTAMPTZ` are correct, and its `::TIMESTAMPTZ` reads are no-ops (verified above). #598's fix must have merged first, so no released reader treats these values as naive UTC. The #600 PR checks this by hand with `uvx database-tycoon==0.2.6` against a migrated file.
- **Downstream effects, documented in its changelog.** Parquet exports become UTC-adjusted timestamps, so Rill dashboards stop showing local wall clock as UTC. The scaffolded `stg_tycoon__*` models' `run_at` columns become `TIMESTAMP WITH TIME ZONE`, so user SQL that compares them with naive timestamps may need a cast.

## Compatibility

What an upgrading user sees, by situation. No project has to change anything to keep working.

| Situation | What changes |
|---|---|
| Local project, default settings (every project 0.1.x to 0.2.6 created) | Nothing visible until #600. Same file, same tables, same columns, same history. One addition from C2/C3: when run history cannot be written (a locked or unwritable file), one `MetadataNotRecorded` line on stderr names the cause and the path, instead of silence. The command's exit code never changes. |
| Existing `.tycoon/metadata.duckdb` from 0.1.10 to 0.2.6 | Readable by every PR here. C1 creates through the backend the same ten tables `ensure_schema` already creates, with identical DDL. Events written before the run id read as runs of one step. With #600 (0.2.9) the file is migrated on first write and a `.v1-backup` copy is kept. |
| Downgrade from any of these releases to 0.2.6 | Works. New payload fields are ignored. `tycoon_schema_migrations` is ignored. Migrated `TIMESTAMPTZ` columns read and write correctly. Older readers from 0.1.10 to 0.2.5 skip unknown event types, as 0003 established. |
| `metadata.path` set to a non-default value | 0.2.7 to 0.2.9: a warning on stderr that the setting is not used yet, naming 0.2.10. From 0.2.10 the setting is used; if that file is absent and the default exists, a warning gives the `mv` command. |
| `metadata.backend` set to anything other than `duckdb_file` | 0.2.7 to 0.2.9: a warning naming the accepted values, with `motherduck` named as coming in 0.2.10; history stays local. From 0.2.10: `motherduck` works; any other value stops project commands with exit 1 and a message naming the accepted values (`doctor` reports it as an error row). |
| `backend: motherduck` read by a tycoon older than 0.2.10 | Silently uses the local file, as every release before this one does with any value. That cannot be fixed retroactively, so the 0.2.10 release notes say it. |
| `TYCOON_METADATA_PATH` | New in 0.2.10. Older versions ignore it. |
| dbt artifacts | From the release that carries C10c, tycoon-invoked dbt runs show `TYCOON_RUN_ID` under `metadata.env` in `run_results.json` and `manifest.json`, and in `dbt_metadata_envs`. Plain `dbt` runs are unaffected. |
| Python callers of `capture_dbt`, `capture_dlt`, `capture_dlt_trace_from_dict`, `sync_fivetran_metadata`, `ensure_schema`, `metadata_db_path`, `DuckDBFileBackend` | Unchanged signatures, or supersets (`Path | MetadataBackend`). None is exported from `tycoon/__init__.py`, so none is public API. The `Path` branches go before the flip; `metadata_db_path` goes with its last caller. Both are internal removals, listed in the changelog. |
| City, Rill, scaffolded dbt observability models | Unchanged until #600, then timestamp columns are `TIMESTAMPTZ` (above). The city's `timezone('UTC', col::timestamptz)` from #558 is correct on both shapes. |

**First version that understands each new value:**
- `metadata.backend: motherduck`, an honoured `metadata.path` and `TYCOON_METADATA_PATH`: 0.2.10 (flip PR C15).
- The `run_id` payload field: 0.2.9 (C10a).
- `dbt_invocation_id` on `DbtRunCompleted`: the release that carries C10c, targeted at 0.2.9.
- Metadata schema version 2: 0.2.9 (#600).

**Deprecations:** none introduced. Nothing a user relies on is removed.

## Slicing

Cap: 8 counted files per PR, a changelog file included (either `CHANGELOG.md` or a `changelog.d/` fragment, if the fragment proposal is accepted). (n) marks a new file. Every PR is shippable alone: CI green, no half-built path reachable from the CLI. Titles scope to the issue named; sub-issues are filed where one issue spans several PRs.

### v0.2.7 (MotherDuck step 2: #434, plus what slice PR 2 needs)

| PR | Title | Counted files | Depends on | Ships |
|---|---|---|---|---|
| C1 | `refactor(gh-434): one module owns the metadata schema` | `metadata_backends/duckdb_sql.py` (n), `metadata_backends/duckdb_file.py`, `observability/store.py`, `tests/test_metadata_contract.py`, changelog = **5** | none | No behaviour change. `DuckDBSqlBackend` holds the event methods and all twelve tables' DDL. `DuckDBFileBackend` keeps only `_connect`. `ensure_schema` delegates to the same DDL. Upgrade test: a file built with 0.2.5's `ensure_schema` text plus 0.2.5-shaped events opens and reads unchanged. |
| C2 | `refactor(gh-434): dbt capture writes through the metadata backend` | `core/metadata.py`, `core/ledger.py` (n), `metadata_backends/duckdb_sql.py`, `observability/dbt_capture.py`, `tests/test_explore.py` (existing `capture_dbt` tests), `tests/test_observability_manifest.py`, `tests/test_metadata_contract.py`, changelog = **8** | C1 | Same rows in `dbt_runs`, `dbt_nodes`, `dbt_manifest_snapshots`, `dbt_schema_changes`. `capture_dbt*` accept `Path | MetadataBackend`. `transform.py` is not touched. The `_safe` wrappers report the cause as `MetadataNotRecorded`. |
| C3 | `refactor(gh-434): dlt capture writes through the metadata backend` | `core/metadata.py`, `core/ledger.py`, `metadata_backends/duckdb_sql.py`, `observability/dlt_capture.py`, `tests/test_explore.py` (existing `capture_dlt` tests), `tests/test_observability_trace.py`, `tests/test_metadata_contract.py`, changelog = **8** | C2 (same files) | Same rows in the five dlt tables. `runner.py` is not touched. **Stretch for v0.2.7:** nothing depends on it before C10a, so it can slip to v0.2.8 without harm. |
| C4 | `feat(gh-434): typed metadata reads for node standings, with aware UTC times` | `core/metadata.py` (`dbt_node_standings`, `MetadataLocation`), `core/ledger.py`, `core/errors.py` (append), `metadata_backends/__init__.py` (`open_metadata_backend`), `metadata_backends/duckdb_sql.py` (`instant`), `observability/dbt_builds.py` (delegates; its `duckdb.connect` goes), `tests/test_metadata_contract.py`, changelog = **8** | C1, #574 merged | Live from day one: `data layers` reads through it. Subprocess test under `TZ=America/New_York` and `Asia/Tokyo`, as `test_status_last_build.py` does. |
| C5 | `feat(gh-520): resolve the metadata location and warn when a setting is not used yet` | `core/metadata.py` (`resolve_metadata_location`), `config.py` (`metadata_location`, warnings in `validate()`), `tests/test_metadata_location.py` (n), `docs/reference/tycoon-yml.md`, changelog = **5** | C4; A4 merged (`config.py` is serial) | Warnings only; the location is always the default. Upgrade test: a 0.2.5 `tycoon.yml` from `tests/fixtures/old_projects.py` with the default `metadata:` block warns nothing; one with `path: other.duckdb` warns once. |
| (0004) | slice PR 2: status service | owned by 0004 | C4, C5, slice PR 1 | Calls the interface above. Removes `status.py`'s two `duckdb.connect` and the dead `_query_run_counts`. |

C1 to C3 are one stack (`gh stack`), on files workstream C owns. C4 stacks on C1 and is independent of C2 and C3; it conflicts with C2 only in `core/metadata.py` and `duckdb_sql.py`, so open it after C2 merges or rebase it. C5 stacks on C4. #434 is satisfied for writers by C2 and C3 and for the status reads by slice PR 2. Its `data history` part is #129 (C8).

**v0.2.7 realism.** The v0.2.7 review budget allows about four refactor PRs. C1 to C3 are spine work (#434), so they do not count. C4 and C5 are the slice's own prerequisites and count with the slice. If the budget binds, C3 moves to v0.2.8 first, then C5 and slice PR 2 together.

**File ordering on `transform.py`.** #434 no longer needs a turn on `transform.py` in P1: the capture functions keep their `Path` form, so routing needs no call-site change. The call site switches to the configured location in C7, ahead of workstream E's extraction in P2.

### v0.2.8 (MotherDuck step 3: #120, #129)

| PR | Title | Counted files | Depends on | Ships |
|---|---|---|---|---|
| C6 | `feat(gh-120): MotherDuck metadata backend` | `metadata_backends/motherduck.py` (n), `metadata_backends/__init__.py`, `tests/test_metadata_contract.py` (parametrised; MotherDuck skipped without `MOTHERDUCK_TOKEN`), `tests/test_motherduck_metadata_backend.py` (n; `duckdb.connect` faked at the boundary for the connection string and DDL), changelog = **5** | C4 (C2, C3 for the full contract) | Not reachable from the CLI: config does not accept `motherduck` until C15. Manual run through #437's token-gated job for the checks listed above, before merge. |
| C7 | `refactor(gh-434): transform records into the configured metadata store` | `commands/transform.py`, `tests/test_templates_e2e.py`, changelog = **3** | C2, C5; B4 merged; first in the P2 queue on `transform.py`, before E's extraction | Opens `open_metadata_backend(cfg.metadata_location)` once per invocation and passes it to capture and `append_event`. No behaviour change before the flip. |
| C8 | `feat(gh-129): data history reads through the configured metadata store` | `commands/history.py`, `tests/test_history.py`, changelog = **3** | C4, C5; #571 merged | `MetadataStoreMissing` keeps today's "No run history yet" hint, printing `location.display()`. Two function-local imports go. |
| #513, #433 | status PRs per 0004's pattern | `services/status.py`, `status.py` as needed | slice PR 2 | `#513` adds the `commands` parameter to `dbt_node_standings` (`core/metadata.py`, `duckdb_sql.py`, contract test). |

C6, C7 and C8 are independent of each other.

### v0.2.9 (run id across dlt and dbt, `fire`, #600)

| PR | Title | Counted files | Depends on | Ships |
|---|---|---|---|---|
| C10a | `feat(gh-NEW): record a run id on dlt runs` | `core/events.py` (`run_id`), `core/ledger.py` (`new_run_id`), `ingestion/runner.py` (accept or mint; open the configured store; this completes `runner.py`'s metadata plumbing in phase P3), `commands/run_all.py` (mint one per run-all), `tests/test_run_all.py`, `tests/test_metadata_contract.py`, changelog = **7** | C3, C5 | Payload field only. Test: a 0.2.6-shaped event and a new one round-trip through one file. |
| C10b | `feat(gh-NEW): data history shows the other steps of a run` | `core/metadata.py` (`EventFilter.run_id`), `metadata_backends/duckdb_sql.py`, `core/history.py` (`ledger_run_id`, grouping), `commands/history.py`, `tests/test_history.py`, `tests/test_metadata_contract.py`, changelog = **7** | C10a (stack), C8 | The first reader. Old rows show no new line. |
| C10c | `feat(gh-532): dbt steps carry the run id and dbt's invocation id` | in E's transform service and dbt adapter (location fixed by a later record on the dbt runtime), `commands/run_all.py` (passes the run id to transform), tests, changelog; held to 8 | C10a; E's extraction merged | Sets `DBT_ENV_CUSTOM_ENV_TYCOON_RUN_ID`; `DbtRunCompleted` and `SourceFreshnessChecked` get `run_id`; `DbtRunCompleted` gets `dbt_invocation_id`. By the agreed file ordering, this goes into E's new service, not `transform.py`. |
| C11 | `refactor(gh-524): fire reads findings through the metadata backend` | `commands/fire.py`, `core/metadata.py` (`dbt_invocations`, `dbt_node_results`), `core/ledger.py`, `metadata_backends/duckdb_sql.py`, `tests/test_fire_command.py`, `tests/test_metadata_contract.py`, changelog = **7** | C4; C10c for the exact join | All four `duckdb.connect` leave `fire.py`. The history-id match uses `dbt_invocation_id` when the event has it, and the existing window otherwise, so old rows behave as today. |
| C-TZ | `feat(gh-600): store metadata times with their time zone` | `metadata_backends/duckdb_sql.py` (version-2 DDL, marker, migration, too-new check), `core/errors.py` (append), `observability/store.py`, `docs/reference/observability.md`, `tests/test_metadata_migration.py` (n; writes a v1 file under `TZ=America/New_York` in one subprocess, migrates in another, checks instants, the PK table, idempotence, backup, that read-only opens do not migrate), changelog = **6** | C1; #598 merged | Needs the maintainer's sign-off (metadata schema). |

C10a and C10b are a stack. C10c and C11 follow E. C-TZ is independent of the run id work.

### v0.2.10 (the rest, then the flip)

| PR | Title | Counted files | Depends on |
|---|---|---|---|
| C12 | `refactor(gh-599): sources explore reads load health through the metadata backend` | `commands/source_explorer.py`, `core/metadata.py`, `core/ledger.py`, `metadata_backends/duckdb_sql.py`, tests (2), changelog = **7** | D's raw-read change in `source_explorer.py` first (file ordering) |
| C13a | `refactor(gh-520): doctor, data clean and data layers use the configured metadata store` | `commands/doctor.py` (`counts()`; worktree report; the docstring that the count matches), `commands/db.py` (`clean --metadata`), `commands/layers.py`, tests (3), changelog = **7** | C4; D's #572 on `doctor.py` merged |
| C13b | `refactor(gh-434): Fivetran snapshots and the Parquet export go through the metadata backend` | `ingestion/fivetran_sync.py`, `commands/fivetran.py`, `scaffolding/rill_generator.py`, `observability/store.py`, `services/status.py`, tests (2), changelog = **8** | C4; A's config work in `rill_generator.py` merged |
| C14 | `refactor(gh-520): dbt profiles attach the configured metadata file` | `commands/observability.py`, `commands/register.py`, `scaffolding/observability_dbt.py`, tests (2), changelog = **6** | A's single `tycoon.yml` writer in `register.py` merged |
| City | owners' PR: the city resolves the metadata location | `tycoon_city/catalog/tycoon_project.py`, its test, changelog | C5 |
| C15 | `feat(gh-520): honour metadata.path, metadata.backend and TYCOON_METADATA_PATH` | `config.py`, `project.py` (`Literal` backend), `observability/` capture modules and `fivetran_sync.py` (drop the `Path` branch; or a separate PR if the count runs over), `docs/reference/tycoon-yml.md`, `docs/reference/observability.md`, `tests/test_metadata_location.py`, upgrade test, changelog; held to 8 | all of the above; C-TZ; the three ratchets at 0 |

C15 closes #520, #129 and #342. If it slips past v0.2.10, it ships first thing in v0.3.0, which still meets #437 (MotherDuck end to end in v0.3.0).

**Recommended milestone moves:**
- #520 and #342 from v0.2.7 and v0.2.8 to v0.2.10. The warning part of #520 still ships in v0.2.7 (C5).
- #129's flip to v0.2.10; its history reads stay in v0.2.8 (C8).
- #600 from v0.3.0 to v0.2.9.
- #120 stays in v0.2.8, unreachable until the flip.

This brings MotherDuck run history (#429 Phase 2) to users in 0.2.10, ahead of #429's original v0.3.0, with nothing half-reachable before then.

## Ratchets

Counts by grep on `ffa9e31`, with the patterns used at the time. #662 tracks the ratchets now, and some patterns have changed since (`exits_in_src` there counts only exits below the CLI edge).

| Count | Now | After v0.2.7 (C1-C5 + slice PR 2) | At C15 | Direction |
|---|---|---|---|---|
| Metadata tables written outside `MetadataBackend` (new) | 10 | 1 (`fivetran_connectors`; 6 if C3 slips) | 0 | better |
| `duckdb.connect` on the metadata store outside `metadata_backends/`, `src/tycoon` (new) | 18 | 10 (capture 4, `ensure_schema` 1, `dbt_builds` 1 and status 2 gone; 12 if C3 slips) | 0 | better |
| `duckdb_connect_in_commands` (#662) | 15 | 13 | 6 from C's side (the raw and warehouse sites belong to D; the docstring match goes in C13a) | better |
| `DuckDBFileBackend(` built outside `metadata_backends/` (new) | 7 | 6 | 0 | better |
| `metadata_db_path(` callers plus hand-built metadata paths outside `metadata_backends/` (new) | 26 | about 22 | 0 | better |
| Callers passing a `Path` to capture and Fivetran functions (new, transitional) | 6 (runner 2, transform 2, status 1, `commands/fivetran.py` 1) | 6 | 0 | better at the flip |
| `config_singleton_imports` (#662) | 20 | unchanged; no new reader. Adapters and `core/` never import `tycoon.config`. | | same or better |
| `bare_except_exception` (#662) | 41 | unchanged in count; the capture `_safe` wrappers keep their broad catch (they guard the product step) but now record the cause as `MetadataNotRecorded`. New code catches `duckdb.Error`, `OSError` and the metadata errors by name. | lower as C11 and C12 delete their commands' broad catches | same, then better |
| `exits_in_src` (#662) | 155 | unchanged | lower: `fire`'s ambiguous-prefix exit becomes a typed error when 0004's handler exists | same or better |
| Function-local imports | 104 | down by about 6 (`DuckDBFileBackend`, `EventFilter`, `RunCompleted` in status, history, layers) | down further | better |
| `patches_of_tycoon_internals` (#662) | 157 | no new ones. Contract and migration tests use real files and subprocesses under `TZ`. MotherDuck unit tests patch `duckdb.connect` only (an external boundary). | | same or better |
| Type errors | no checker in CI | new modules fully annotated, no `type: ignore` | | same, not worse |

## Alternatives rejected

- **Turn the ten tables into events.** One write path and no new protocol methods, but it breaks the documented schema, the Parquet export, the scaffolded dbt models, Rill and the city at once, and it would duplicate every existing row. It breaks what existing users rely on.
- **A repository class per table behind the backend.** It exposes storage shape to callers and widens with every table. The callers' nine questions are the stable part.
- **A generic `query(sql)` on the backend.** Callers would keep writing SQL against the storage format. Rejected for the same reason as `read(query)` in 0002.
- **Write metadata with dlt** (a dlt pipeline into a DuckDB or MotherDuck destination, or dlt's own "load the trace" pattern). It reuses upstream, but dlt adds its own columns and nested tables, changing the public schema, and it adds a pipeline run with its own state to every capture. dlt's `_dlt_loads` stays the source of truth that tycoon mirrors.
- **Separate SQL for MotherDuck.** Two copies of every query that would drift. One implementation with a connect hook, plus one overridable hook if MotherDuck turns out to differ.
- **Metadata in a schema of the MotherDuck warehouse database.** It mixes history into the database dbt rebuilds and `data clean` targets, needs different qualification per backend, and breaks `tycoon_meta.main.<table>` in the scaffolded models.
- **Default the metadata path to the git common directory (#342).** It silently moves history for existing worktree users and does nothing outside git. The variable plus a `doctor` report is opt-in.
- **Honour `metadata.path` in v0.2.7 as #520 asks.** Writers in `runner.py` and `transform.py` cannot switch until their slots, so readers and writers would disagree for two releases. The warning gives users the truth now.
- **A context variable holding the current run id.** Less plumbing, but it is a hidden global; tycoon passes context explicitly. Two functions gain a parameter, and the service layer will own it.
- **A `runs` table, or a run-level event.** Nothing asked so far needs facts the steps lack. It is added when a reader does.
- **`run_id` as a column on `events`.** DDL that older binaries meet, for a filter that touches tens of rows. The payload is enough. A column can be added later as a nullable addition.
- **Store naive UTC instead of `TIMESTAMPTZ` (#600).** Still ambiguous to every SQL reader; `events` already uses `TIMESTAMPTZ`.
- **`ALTER COLUMN ... TYPE` for the migration.** DuckDB 1.5.4 refuses it on primary-key columns (`fivetran_connectors.captured_at`).
- **#600 in v0.3.0, after MotherDuck writes.** Then MotherDuck stores would need the migration too. Doing it in v0.2.9, before the flip, means they never do.
- **Fold #598 and #599 into the backend moves.** Their files move only in v0.2.10, and both are user-visible bugs on v0.2.7. Two small fixes now are worth the two lines that later move.

## Deviations from repo conventions

1. **Old signatures kept during the move (C2, C3, C13b).** `CONTRIBUTING.md` ("Code conventions") says to avoid backwards-compat shims and delete aggressively. `capture_dbt`, `capture_dbt_manifest`, `capture_dlt`, `capture_dlt_trace_from_dict` and `sync_fivetran_metadata` keep accepting a file `Path` next to the new backend argument. Their callers are `ingestion/runner.py` and `commands/transform.py`, which other open work is editing in the same weeks. Taking a backend without breaking those callers lets this PR route every write through one store without touching either file, so it cannot conflict with them. Cost: one `isinstance` branch per function, covered by the existing capture tests. The branches are removed before `metadata.path` is honoured, tracked in #NNN.
2. **A setting that warns before it works (C5).** `metadata.path` and `metadata.backend` have been accepted and ignored since 0.1.10 (#520). This PR does not honour them yet, and does not drop them. It warns on stderr when they are set to anything other than the defaults, naming the release that will use them. Honouring them now would make the commands already moved read one file while `data sources run` still writes another, so a user would see history vanish. Dropping them would delete a key that `init --upgrade` writes into every upgraded project. Cost: one warning branch in `TycoonConfig.validate()`, removed by the PR that honours the settings.
3. **Metadata SQL moves out of command modules (C4, C8, C11, C12, C13a).** The surrounding commands query `.tycoon/metadata.duckdb` directly. These PRs move each query into `metadata_backends/duckdb_sql.py` behind a typed method, and the command calls the method. The same queries must run against a MotherDuck metadata store (#120, #129), and a command that opens the file itself cannot follow `metadata.backend`. Cost: one method and one record type per question, each covered by the backend contract tests that also run against MotherDuck.
4. **Capture failures are reported, not swallowed (C2, C3; review comment on the lines).** The capture wrappers use `except Exception: pass`. They now emit one `MetadataNotRecorded` warning on stderr with the cause and the store's location, and the command's exit code is unchanged. A locked or unwritable metadata file otherwise leaves a run missing from `data history` with no explanation (`docs/reference/observability.md`, "Best-effort capture", asks users to diagnose exactly this by hand).

## Decisions that needed the maintainer's sign-off

1. **Metadata schema:**
   - `run_id` on every event and `dbt_invocation_id` on `DbtRunCompleted` (payload, additive).
   - The `tycoon_schema_migrations` table.
   - The `TIMESTAMPTZ` migration, which changes column types under the Parquet export, Rill and the scaffolded dbt models.
2. **`tycoon.yml` schema and environment:**
   - The warnings from 0.2.7.
   - `metadata.backend` becomes a closed set in 0.2.10. Unknown values then stop project commands.
   - `metadata.path` honoured, `md:` targets for the MotherDuck backend.
   - The new `TYCOON_METADATA_PATH` variable, and its precedence over `tycoon.yml`.
3. **Auth:** the MotherDuck metadata backend uses `MOTHERDUCK_TOKEN` through the existing token rules (#491). No new credential.
4. **Possible data loss:** the #600 migration rewrites every observability table. Mitigated by one transaction and a `.v1-backup` copy that tycoon never deletes. Is the backup wanted, and should a later release remove it?
5. **Milestone moves:** listed under Slicing (#520, #342, #129's flip to v0.2.10).
6. **File ordering changes:** #434 frees its P1 turn on `transform.py`. C needs turns on `doctor.py` (P4, after D), `commands/fivetran.py`, `rill_generator.py`, `register.py` and `observability.py` (P4, after A), and a city-owner PR in P4.

## Open questions (answered at acceptance; see Status)

1. **Flip timing:** one flip in 0.2.10 for `metadata.path`, `metadata.backend` and the variable, once every reader follows (recommended)? The alternative is two flips: path in 0.2.9 and MotherDuck in 0.2.10. That touches most call sites twice.
2. **Variable name and precedence:** `TYCOON_METADATA_PATH`, overriding `tycoon.yml`?
3. **MotherDuck store:** a dedicated database named in `metadata.path: md:<database>`, with no default until #128 scaffolds one?
4. **Capture failures:** should a `MetadataNotRecorded` line appear on stderr when history could not be written (recommended), or stay silent as today?
5. **Migration backup:** keep a `.v1-backup` copy of the metadata file before #600 migrates it?
