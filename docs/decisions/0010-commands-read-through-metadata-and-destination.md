# 0010: Commands read through two seams: the metadata backend for history, the Destination for data

- **Status:** Accepted 2026-12-12 by the maintainer (all six decisions below; decision 4 as written: M1 #434, M2a #664, M2b #665, M7 #666 and M3 #667 on v0.2.7)
- **Date:** 2026-12-07
- **Issues:** #596 (this design, milestone v0.2.9). Related: #434, #520, #599, #513, #433, #129 (metadata, theme C); #110 (PR #625), #118 with #616 (PR #631), #617 (PR #628), #618 (PR #634), #632 (PR #633) (Destination, theme D); #578 and #591, #592 (CLI context, theme A); #564 (PR #574, the error base).
- **Read against:** `origin/v0.2.6` at `2bd6a27` (after the v0.2.6 release prep merge). The diffs of every open PR were taken against that commit with `git diff origin/v0.2.6...<head>`, so stacked PRs show their real reach, not their base lag. `origin/v0.2.7` is 55 commits behind `origin/v0.2.6` and has nothing of its own.
- **Relation to other records:** This record does not replace 0005 (Accepted). 0005 stays the design of the metadata protocol, the run ledger, location resolution and the `TIMESTAMPTZ` migration. This record decides the command side of #596, which 0005 sliced before the Destination work, the CLI context and the milestone moves of 2026-12-06 existed. It amends 0005 in four named places (listed under "Amendments to 0005") and proposes Amendment 2 to 0002 for the six raw and warehouse sites. Numbers 0006 to 0009 are reserved for records not yet written, so this one is 0010.

## Context

### The 14 sites, by what they read

`git grep 'duckdb.connect' origin/v0.2.6 -- src/tycoon/commands` gives 14 calls. The 15th that #596 counts was the docstring at `doctor.py:251`, which is gone on `2bd6a27`.

| # | Site | Reads | Question asked | Config comes from |
|---|---|---|---|---|
| 1 | `status.py:101` `_query_run_counts` | metadata | dlt loads per schema. Dead: no caller in `src/`. | context (`project_config`) |
| 2 | `status.py:150` `_query_layer_last_build` | metadata | newest successful build over a layer's models | context |
| 3 | `fire.py:124` `_standing_findings_from_metadata` | metadata | any run captured; each test's and model's newest status | `load_config()` at `fire.py:246` |
| 4 | `fire.py:159` `_invocations_by_prefix` | metadata | invocation ids by prefix | same |
| 5 | `fire.py:189` `_invocation_for_history_id` | metadata | invocations of one command with their capture time (the 10-minute window) | same |
| 6 | `fire.py:227` `_run_findings` | metadata | failing tests and model errors in one invocation | same |
| 7 | `source_explorer.py:77` `_source_health` | metadata | loads, last load, last status, rows for one schema; prints the naive `inserted_at` (#599) | `load_config()` at `source_explorer.py:115` |
| 8 | `doctor.py:556` `_check_observability` | metadata | dlt and dbt run counts | singleton (`from tycoon.config import config`) |
| 9 | `source_explorer.py:32` `_raw_db_tables` | raw | tables and columns in one schema | `load_config()` |
| 10 | `source_explorer.py:53` `_sample_rows` | raw | first N rows of one table | same |
| 11 | `db.py:59` `_has_schema` | raw (any local `data/*.duckdb`) | does this file hold schema `raw_<name>` | context |
| 12 | `db.py:278` `query` | raw or warehouse, MotherDuck | the user's own SQL | context |
| 13 | `db.py:280` `query` | raw or warehouse, local file | the user's own SQL, read-only | context |
| 14 | `schema_listing.py:96` `_motherduck_schema_rows` | raw or warehouse, MotherDuck | tables with type and catalog estimate; exact `count(*)` with `--exact` | caller passes the target |

Eight sites read tycoon's own history in `.tycoon/metadata.duckdb`. Six read the user's raw or warehouse data. Each command that reads history also does its own `exists()` check and wraps the read in a broad `except Exception` that returns an empty answer: `fire.py` 4, `source_explorer.py` 3, `status.py` 5 (`grep -c 'except Exception'`).

Two more readers sit just outside `commands/` and answer command questions: `observability/dbt_builds.py:37` (`data layers`) and `observability/store.py:203` `has_any_observability_data` (`doctor`).

### The metadata seam today

`MetadataBackend` (`core/metadata.py:17-23`) covers `events` and `snapshots` only. `DuckDBFileBackend` is built by hand at 7 sites, including `fire.py:183` and `status.py:66`. Commands find the file through `metadata_db_path(cfg.root)`, 14 times in `commands/` (`db.py` 3, `fire.py` 2, `fivetran.py` 2, `transform.py` 2, and one each in `doctor`, `history`, `layers`, `source_explorer`, `status`). `metadata.path` and `metadata.backend` are parsed and ignored (#520). 0005 designed the read methods, `MetadataLocation`, `open_metadata_backend` and the typed metadata errors; none of it has been built.

### The Destination seam as it now exists in open PRs

0002 sketched the protocol. The open stack made it concrete, and it differs from the #110 issue text:

- #625 (`feat/gh-110-destination-protocol`, stacked on #574): `core/destination.py` with `Destination` (`kind`, `target`, `ping`, `list_tables`, `list_columns`, `dlt_destination`), `TableRef`, `ColumnRef`; `destinations/duckdb.py`; `build_destination(target)`; `get_tables` and `raw_destination`'s local branch route through it. It deliberately drops `read(query)` so that tycoon code cannot keep writing raw SQL against user data.
- #628 (#617): `generate_staging_models` reads through a `Destination`.
- #631 (#616): `MotherDuckDestination`. It takes the token, display and redaction rules from `tycoon.core.motherduck` (#561), cannot open `read_only` on `md:`, and reparents `MotherDuckTokenMissing` under `DestinationUnavailable`.
- #633 (#632) and #634 (#618): pyarrow `MissingExtra`, and `data analyze` plus the post-ingest scaffold on a MotherDuck raw database. #634 notes that `MotherDuckDestination` keeps one connection for its lifetime.

None of the six raw and warehouse command sites is on that stack. They are planned for workstream D in v0.2.9 ("Warehouse reads in `db`, `schema_listing` and `source_explorer` go through `Destination`"), but no record has said which methods they need. With the protocol as #625 ships it, only site 11 can move: `list_tables` and `list_columns` cannot sample rows, count rows, report catalog estimates or run a user's query.

### The CLI context

PR #575 builds one `TycoonConfig` in the root callback and stores it as `CliState.config` (`commands/context.py`); `project_config(ctx)` reads it, and `_ProjectContext` runs `ensure_valid()` before every project command (`cli.py:57-63`). `status` (#580) and `db` (#583) read it. Of the commands this record touches, `fire` and `source_explorer` still call `load_config()`, which builds a second config from the working directory, and `doctor` reads the singleton. #578 deletes the singleton once nothing imports it. #591 (history) and #592 (doctor) move two commands onto the context; nothing tracks `fire`, `source_explorer` or `layers`, which use `load_config()` rather than the singleton.

### Files held by open PRs on 2026-12-07

Taken from the three-dot diffs against `origin/v0.2.6`:

- Destination stack (#574, #625, #628, #631, #633, #634, #561, #621): `core/errors.py`, `core/destination.py`, `destinations/*`, `ingestion/destination.py`, `ingestion/runner.py`, `utils/duckdb_utils.py`, `scaffolding/dbt_generator.py`, `commands/explore.py`, `commands/sources.py`, `config.py`, `project.py`, `core/motherduck.py`, `motherduck.py`; tests `test_core_errors.py`, `test_destinations.py`, `test_explore.py`, `test_motherduck_destination.py`, `test_motherduck_token.py`, `test_raw_post_load_guards.py`.
- Status and history (#556, #584, #630): `commands/status.py`, `commands/layers.py`, `commands/history.py`, `commands/transform.py`, `core/history.py`, `utils/timefmt.py`; tests `test_history.py`, `test_layers_command.py`, `test_status_last_build.py`, `test_zero_row_reporting.py`, `test_transform_freshness.py`.
- Others: `commands/doctor.py` and `ingestion/pipeline_state.py` (#545), `observability/dbt_freshness.py` (#619), `commands/semantics.py` and `scaffolding/osi_*` (#541, #542), the NYC pipelines (#573).
- `CHANGELOG.md` is in nearly every open PR. #627 (changelog fragments) is open.

Free of open PRs: `core/metadata.py`, `core/events.py`, `metadata_backends/*`, `observability/store.py`, `observability/dbt_builds.py`, `observability/dbt_capture.py`, `observability/dlt_capture.py`, `ingestion/fivetran_sync.py`, `commands/fire.py`, `commands/source_explorer.py`, `commands/db.py`, `commands/schema_listing.py`, `commands/context.py`; tests `test_metadata_contract.py`, `test_fire_command.py`, `test_db_command.py`.

## Decision

### 1. Two seams, split by whose data it is

- **tycoon's own history** (events, the ten observability tables, snapshots) is read and written only through `MetadataBackend`, opened with `open_metadata_backend(location)`. Its methods are named for the questions callers ask, as 0005 decided.
- **The user's data** (the raw database, the warehouse, any `data/*.duckdb` file) is read only through `Destination`, built with `build_destination(target)`. Its methods are named for introspection questions, plus one method for the user's own SQL (section 5).
- A command never calls `duckdb.connect`. It takes config from the CLI context, opens the seam it needs, and either calls a typed method or calls a service that does.

The metadata store is not a `Destination`, does not implement the protocol, and is never built by `build_destination`. They differ in every property that matters: the metadata store is written by tycoon on every run and must accept concurrent idempotent appends; a destination is written only by dlt and dbt, and tycoon only reads it. On MotherDuck the metadata store is a dedicated database (0005), not a schema in the raw or warehouse database, so `data clean` and dbt rebuilds never touch history.

### 2. What the two seams share, and what they don't

- **Shared:** the target rules in `tycoon.core.motherduck` (#561): `is_motherduck`, `has_motherduck_token`, `missing_token_message`, `display_target`, `redact_secrets`. `MotherDuckMetadataBackend` (#120) and `MotherDuckDestination` (#631) both import these and nothing from each other.
- **Not shared:** connection code. Each MotherDuck adapter calls `duckdb.connect` itself (two call sites, two lines each). A shared connector module waits for a third caller; after this record's slices there are exactly two adapter-level `md:` connect sites, both under a contract test.
- **Errors are parallel families under `TycoonError`:** `DestinationError` and `DestinationUnavailable` (D, #625) for user data; `MetadataError`, `MetadataStoreMissing`, `MetadataUnavailable` (0005) for history. A missing MotherDuck token on the metadata store raises `MetadataUnavailable` with the message and fix from `missing_token_message`, not `MotherDuckTokenMissing`, because #631 makes that class a `DestinationUnavailable` and a caller catching metadata failures should not need to catch destination ones. Interfaces map both families by `code`.
- **The one join point is dlt load mirroring.** `capture_dlt` ATTACHes the raw file into the metadata connection (`dlt_capture.py:57-72`, the #24 workaround for a second in-process connection with different config). That stays. 0005's `mirror_dlt_loads(raw_db: Path)` becomes `mirror_dlt_loads(raw: Destination)`: the backend ATTACHes `raw.target` read-only when `raw.kind == "duckdb"`, and returns 0 for `"motherduck"`, exactly what `runner.py:566` does today by skipping. The runner already holds the destination it built for dlt, so it passes the same object, and MotherDuck raw mirroring later becomes a change inside the backend only.

### 3. Config and the CLI context

- Every command a slice here touches reads config with `project_config(ctx)`. A slice that moves a command's reads also replaces its `load_config()` call in the same PR (`fire`, `firehouse`, `sources explore`). That removes two of the seven `load_config()` callers in `commands/` and closes a gap #587 to #593 do not cover. `doctor` stays with #592 (theme A) because #545 holds the file.
- `CliState` stays config only. It does not carry an opened `MetadataBackend` or `Destination`. A local DuckDB file opened for writing holds a process lock, and `run-all` writes history from inside the same invocation that would hold the reader; a held MotherDuck connection would also start for commands that never read history, such as `--help` paths and `init`. Seams are opened per unit of work and closed by the `with` block.
- The location of the store comes from `TycoonConfig.metadata_location` (0005, C5) once `config.py` is free; three open PRs hold it today. Until then, every command and service in this record opens the store with `open_metadata_backend(MetadataLocation.default(cfg.root), read_only=True)` (both from M7), once per entry point. That is the same file every reader uses today, and it builds no new `DuckDBFileBackend` by hand. M8 replaces each `MetadataLocation.default(cfg.root)` with `cfg.metadata_location`; their count is a ratchet (below) that must reach 0 before 0005's flip, so no reader is left on the default.
- Adapters and `core/` never import `tycoon.config`. Nothing here reads the singleton, so #578 loses no ground.

### 4. Product rules live in services, facts in adapters

`fire.py` is a findings engine. Its rules move to `services/findings.py`: fold every captured run to each node's newest status, drop nodes missing from the compiled manifest, fall back to `run_results.json` when no run is captured, resolve a run reference by invocation prefix first and history id second, apply the 10-minute window when the event lacks `dbt_invocation_id`. The backend returns facts (`NodeStanding`, `DbtInvocationSummary`, `DbtNodeResult`, `MetadataCounts`). `fire.py` parses flags, calls the service and prints. The ambiguous-prefix case keeps its message and `typer.Exit(1)` in `fire.py` until 0004's error handler exists; the service returns the candidate list and does not decide the exit.

`sources explore`'s health block and `doctor`'s counts are thin enough that the command calls the backend method directly; no service is created for one call.

### 5. Destination methods for the six raw and warehouse sites (proposed Amendment 2 to 0002)

Each is named for its question. None returns rows of tycoon's own choosing except `sample_rows`, and none takes SQL except `run_user_sql`.

| Site | Becomes |
|---|---|
| 9 `_raw_db_tables` | `list_tables(schema)` then `list_columns` per table (already in #625) |
| 10 `_sample_rows` | `sample_rows(table, limit)` |
| 11 `_has_schema` | `list_tables(schema)` is non-empty (already in #625) |
| 12, 13 `data query` | `run_user_sql(sql)` |
| 14 `_motherduck_schema_rows` | `table_stats(schema=None)`, and `count_rows(table)` for `--exact` |

`run_user_sql` is the one free-form method, and it exists because `data query` is a product feature whose input is SQL the user typed. A source-scan test in `tests/test_destinations.py` fails if `.run_user_sql(` is called anywhere in `src/` except `commands/db.py`, the same mechanism #625 uses for `dlt.destinations.duckdb(`. The write guard stays in the command: local files open read-only in the adapter as today; MotherDuck cannot open read-only, so `db.py` keeps `refused_statement` and `--allow-writes` as they are. The Quack path (`quack.connect` when `tycoon start` serves the warehouse) stays as it is: `quack.py` is already its own adapter and is not a `duckdb.connect` in `commands/`.

`schema_listing`'s local branch keeps exact counts through `count_rows`, and its MotherDuck branch keeps catalog estimates through `table_stats`. Which one to show is presentation and stays in `schema_listing.py`. On MotherDuck all reads in one listing share the destination's single connection (#634), as the function does today.

### Layers

| Layer | Module | Owns (this record) |
|---|---|---|
| domain | `core/metadata.py` | the read methods on `MetadataBackend` (0005 signatures, restated below) |
| domain | `core/ledger.py` (new) | `NodeStanding`, `DbtInvocationSummary`, `DbtNodeResult`, `DltSourceHealth`, `MetadataCounts` |
| domain | `core/destination.py` (D) | `TableStats`, `RowSet`; the four new `Destination` methods |
| domain | `core/errors.py` (append-only) | `MetadataError` family (0005); `DestinationQueryFailed` (D) |
| adapters | `metadata_backends/duckdb_sql.py` (new) | DDL and every metadata query, `instant()` |
| adapters | `metadata_backends/duckdb_file.py` | connect to a file |
| adapters | `destinations/duckdb.py`, `destinations/motherduck.py` (D) | the new methods, one implementation each |
| services | `services/findings.py` (new) | the fire rules in section 4 |
| interfaces | `commands/fire.py`, `source_explorer.py`, `doctor.py`, `db.py`, `schema_listing.py` | context, open a seam, call, format |

### Interfaces

```python
# src/tycoon/core/metadata.py  (domain; signatures from 0005, the subset commands call)
class MetadataBackend(Protocol):
    # existing: append_event, query_events, upsert_snapshot, read_snapshot, __enter__, __exit__
    def dbt_node_standings(
        self,
        unique_ids: Collection[str] | None = None,
        *,
        resource_type: str | None = None,
        commands: Collection[str] | None = None,
    ) -> dict[str, NodeStanding]: ...
    def dbt_invocations(
        self,
        *,
        id_prefix: str | None = None,
        command: str | None = None,
        captured_between: tuple[datetime, datetime] | None = None,
    ) -> list[DbtInvocationSummary]: ...                    # newest first
    def dbt_node_results(self, invocation_id: str) -> list[DbtNodeResult]: ...
    def dlt_source_health(self) -> dict[str, DltSourceHealth]: ...   # keyed by source schema
    def counts(self) -> MetadataCounts: ...
    def mirror_dlt_loads(self, raw: Destination) -> int: ...          # amended from raw_db: Path

# src/tycoon/core/ledger.py  (domain; NodeStanding, DbtInvocationSummary, DltSourceHealth,
# MetadataCounts exactly as in 0005)
class DbtNodeResult(BaseModel, frozen=True):
    invocation_id: str
    unique_id: str
    resource_type: str
    status: str                    # dbt's word: success, error, fail, pass, warn, skipped
```

```python
# src/tycoon/services/findings.py  (services; no print, no exit, no typer or rich)
class Finding(BaseModel, frozen=True):
    test: str                                  # dbt's short name, as fire prints it today
    status: Literal["fail", "error"]

class Findings(BaseModel, frozen=True):
    origin: Literal["metadata", "run_results"]
    fires: tuple[Finding, ...]
    models_errored: int
    invocation_id: str | None = None           # set for a single-run view
    command: str | None = None                 # dbt command of that run

def standing_findings(cfg: TycoonConfig) -> Findings | None: ...      # None: nothing has run
def resolve_run(cfg: TycoonConfig, ref: str) -> list[str]: ...        # [] none, >1 ambiguous
def run_findings(cfg: TycoonConfig, invocation_id: str) -> Findings: ...
```

```python
# src/tycoon/core/destination.py  (domain; D's file, proposed Amendment 2 to 0002)
class TableStats(BaseModel, frozen=True):
    table: TableRef
    kind: Literal["table", "view"]
    estimated_rows: int | None                 # the catalog's estimate; None for views or when unknown

class RowSet(BaseModel, frozen=True):
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]

class Destination(Protocol):
    # existing: kind, target, ping, list_tables, list_columns, dlt_destination
    def table_stats(self, schema_name: str | None = None) -> list[TableStats]: ...
    def count_rows(self, table: TableRef) -> int | None: ...           # None when the table is gone
    def sample_rows(self, table: TableRef, limit: int) -> RowSet: ...
    def run_user_sql(self, sql: str) -> RowSet:
        """Run SQL the user typed (tycoon data query only). Local files open read-only;
        MotherDuck cannot, so the caller guards writes. Raises DestinationQueryFailed
        with DuckDB's message, secrets redacted, as `detail`."""

# src/tycoon/core/errors.py  (append)
class DestinationQueryFailed(DestinationError):
    code = "destination.query_failed"
    detail: str                                # printed by data query as "Query failed: {detail}"
```

## Amendments to 0005

1. **`fire.py` moves before the run id.** 0005 placed C11 in v0.2.9 after C10c. It can move as soon as the read methods and errors exist, keeping the 10-minute window as the only match until `DbtRunCompleted` carries `dbt_invocation_id`; the exact join is then a change inside `services/findings.py`. It also gains `services/findings.py`, which 0005 did not plan.
2. **#599 is fixed by moving the read, not by a separate cast.** 0005 kept #599 as a stand-alone v0.2.7 fix because `source_explorer.py` moved only in v0.2.10. Here it moves in slice M5, whose `dlt_source_health` returns aware UTC through `instant()`, and the command prints it through `utils/timefmt` (#556). One PR instead of two, and no throwaway cast.
3. **`mirror_dlt_loads` takes a `Destination`** (section 2).
4. **A missing MotherDuck token on the metadata store raises `MetadataUnavailable`**, not `MotherDuckTokenMissing` (section 2), because #631 reparents that class under `DestinationUnavailable`.

## Compatibility

What an upgrading user sees:

| Situation | What changes |
|---|---|
| `tycoon fire`, `fire --run`, `firehouse` on any existing project | Nothing. Same rows, same messages, same exit codes, same fallback to `run_results.json`, same 10-minute window. A metadata file that cannot be read still falls back to `run_results.json`; from M3 the fallback is decided on `MetadataUnavailable` by name, not on any exception. |
| `tycoon data layers` | Nothing. `dbt_builds` returns UTC-aware datetimes instead of session-zone-aware ones; `layers.py:100` already converts with `astimezone()`, so the printed time is identical. Pinned by the existing `tests/test_layers_command.py`, unedited. |
| `tycoon data sources explore <name>` | "Last run" prints in local time with the shared formatter instead of the raw naive value (#599). This is the bug fix, stated in the changelog. Load count, status and rows are unchanged. |
| `sources explore` with `database.raw: md:<db>` (from R3) | Shows the schema's tables, columns and sample rows instead of "Raw database not found". Without a token it prints the existing token message as a warning and the empty state, instead of the misleading local-path message. Additive. |
| `tycoon doctor` observability line | Same text and counts. |
| `tycoon data schema`, `data schema --exact`, on a local file or MotherDuck | Same rows, same estimates, same exact counts, same `WARN` rows when unreadable (redacted). Pinned against output captured from `v0.2.6` before the change. |
| `tycoon data query`, any target, any `--format` | Same output, same `Query failed: <message>` text, same MotherDuck write guard, same `--allow-writes`, same Quack routing. |
| `tycoon data query --source x` | The file search order is unchanged. One edge case is stated in the PR: a `raw_<x>` schema with no tables in `database.raw` was a match before and is not after, so the search moves on to `data/raw_<x>.duckdb`. dlt never leaves such a schema behind; a user who created one by hand gets the per-source file, which is the one that has tables. |
| Existing `.tycoon/metadata.duckdb` from 0.1.10 to 0.2.6 | Read unchanged. No DDL changes here; M1 creates the same tables with the same text through the backend. |
| Downgrade to 0.2.6 | Works. Nothing here writes anything new to any file. |
| `tycoon.yml`, flags, environment variables | No change. No new key, value or variable, so no "first version that understands" applies. 0005's own versions (`metadata.path` honoured in 0.2.10) are unchanged. |
| Python callers | `MetadataBackend` and `Destination` gain methods; `DuckDBFileBackend`, `capture_*`, `metadata_db_path`, `get_tables`, `generate_staging_models` keep their signatures. None is exported from `tycoon/__init__.py`. A third-party class written against the 0.2.7 `Destination` protocol would stop passing `isinstance` (it is `runtime_checkable`); the changelog says so under "Internal". |
| Error codes | `metadata.*` (0005) and `destination.query_failed` become public surface when 0004's JSON envelope first prints them (0.2.8 at the earliest). Until then they are internal and may be renamed. |

No deprecation is introduced; nothing a user relies on is removed.

## Slicing

Cap: 8 counted files, a changelog file included. (n) marks a new file. "Startable now" means a branch can be cut from `origin/v0.2.6` today and every file it touches is outside all open PRs. Nothing new is opened for review before the v0.2.6 release (2026-12-11), so startable slices are built as local or draft branches and retargeted to `v0.2.7` after it is forward-merged. Internal slices with no visible change carry no changelog entry, as #628 did; that also keeps them off `CHANGELOG.md`, which every open PR touches. Slices with a visible change use a `changelog.d/` fragment if #627 has merged, else `CHANGELOG.md`.

Each slice names the issue it would be filed under. "NEW" means a sub-issue of #596, to be filed.

### Metadata side (workstream C)

| ID | Title | Counted files | Depends on | Startable now | `duckdb.connect` in `commands/` |
|---|---|---|---|---|---|
| M1 | `refactor(gh-434): one module owns the metadata schema` (= 0005 C1) | `metadata_backends/duckdb_sql.py` (n), `metadata_backends/duckdb_file.py`, `observability/store.py`, `tests/test_metadata_contract.py` = **4** | none | **Yes** | 14 |
| M2a | `refactor(gh-NEW): typed reads of dbt history through the metadata backend` | `core/metadata.py`, `core/ledger.py` (n), `metadata_backends/duckdb_sql.py`, `observability/dbt_builds.py` (delegates to `dbt_node_standings`; its `duckdb.connect` goes), `tests/test_metadata_contract.py` = **5** | M1 (stack) | **Yes** | 14 |
| M2b | `refactor(gh-NEW): typed reads of dlt load health and store counts` | `core/metadata.py`, `core/ledger.py`, `metadata_backends/duckdb_sql.py`, `observability/store.py` (`has_any_observability_data` delegates to `counts()`), `tests/test_metadata_contract.py` = **5** | M2a (stack) | **Yes** | 14 |
| M7 | `feat(gh-NEW): open the metadata store by location, with typed errors` (= rest of 0005 C4) | `core/metadata.py` (`MetadataLocation`), `core/errors.py` (append `MetadataError` family), `metadata_backends/__init__.py` (`open_metadata_backend`), `metadata_backends/duckdb_sql.py` (wrap `duckdb.Error` as `MetadataUnavailable`), `tests/test_metadata_contract.py` = **5** | M2b; #574 merged | No: `core/errors.py` is in #574, #625, #633 | 14 |
| M3 | `refactor(gh-NEW): fire reads findings through a service and the metadata backend` | `commands/fire.py`, `services/__init__.py` (n, unless 0004's S2 landed first), `services/findings.py` (n), `tests/test_fire_command.py`, `tests/test_findings_service.py` (n) = **5** | M7 | Yes once M7 merges; can be drafted on top of M7 now | 10 |
| M5 | `fix(gh-599): sources explore reads load health through the metadata backend` | `commands/source_explorer.py` (health block, context instead of `load_config()`), `tests/test_sources_explore.py` (n), changelog = **3** | M2b, M7; #556 merged (`utils/timefmt.py`) | No: needs `timefmt.py` from #556 | 9 |
| M6 | 0004's slice PR 2 (status service) | owned by 0004; removes sites 1 and 2 and the dead `_query_run_counts` | M2a, M7; #556, #584 merged; 0004 S1 | No: `status.py` is in #556, #584 | 7 |
| M4 | `refactor(gh-NEW): doctor counts history through the metadata backend` | `commands/doctor.py`, its test file, changelog only if text changes (it shouldn't) = **2** | M2b, M7; #545 and #592 merged; D's #572 per the agreed file ordering | No: `doctor.py` is in #545 | 6 |
| M8 | 0005 C5 then the sweep: `refactor(gh-520): commands open the configured metadata store` | C5 as in 0005; the sweep replaces `MetadataLocation.default(cfg.root)` in `services/findings.py`, `source_explorer.py`, `doctor.py` and 0004's status service, and the remaining `DuckDBFileBackend(metadata_db_path(...))` in `layers.py` and `history.py`, with `cfg.metadata_location`, held to 8 | C5 (`config.py` free: after #561, #621, #631) | No | 6 |

M1, M2a, M2b and M7 are one stack (`gh stack`), on files workstream C owns. M3 stacks on M7. M5, M6 and M4 each depend on M7 and are independent of each other and of M3. M8 comes last on this side.

### Raw and warehouse side (workstream D; needs Amendment 2 to 0002 accepted)

| ID | Title | Counted files | Depends on | Startable now | `duckdb.connect` in `commands/` |
|---|---|---|---|---|---|
| R1 | `refactor(gh-NEW): data schema reads table stats through the Destination` | `core/destination.py`, `destinations/duckdb.py`, `destinations/motherduck.py`, `commands/schema_listing.py`, `tests/test_destinations.py`, `tests/test_db_command.py` = **6** | #631 merged (and #633, #634 if they touch the same lines) | No: every `destinations/` file is in the open stack | 5 (after M4) |
| R2 | `refactor(gh-NEW): data query runs the user's SQL through the Destination` | `core/destination.py`, `core/errors.py` (append `DestinationQueryFailed`), `destinations/duckdb.py`, `destinations/motherduck.py`, `commands/db.py` (sites 11, 12, 13), `tests/test_destinations.py` (adds the `run_user_sql` scan), `tests/test_db_command.py` = **7** | R1 (stack, same files) | No | 2 |
| R3 | `feat(gh-118): sources explore reads a MotherDuck raw database` | `core/destination.py` (`sample_rows`), `destinations/duckdb.py`, `destinations/motherduck.py`, `commands/source_explorer.py` (sites 9, 10), `tests/test_destinations.py`, `tests/test_sources_explore.py`, changelog = **7** | R2 (stack); M5 merged (same command file, serial) | No | **0** |

R1, R2 and R3 are one stack on D's files. R3 must follow M5 on `source_explorer.py`. This reverses the earlier "D first" order on that file, because M5 is a bug fix that needs nothing from D, while R3 needs the whole Destination stack to merge first.

### What can start on v0.2.6 today

- **M1, M2a, M2b**, as a three-PR stack from `origin/v0.2.6`. They touch only `metadata_backends/`, `core/metadata.py`, `core/ledger.py` (new), `observability/store.py`, `observability/dbt_builds.py` and `tests/test_metadata_contract.py`, none of which is in an open PR, and none needs `CHANGELOG.md`. M2a is live from the day it merges, because `data layers` reads through `dbt_builds`. M2b is live through `doctor`'s `has_any_observability_data`.
- **M3 can be drafted** on top of the stack, but cannot be finished until M7, which needs `core/errors.py` from #574. If #574 merges before 2026-12-11, M7 and M3 follow immediately.
- **Nothing on the raw and warehouse side can start**: every slice adds methods to `core/destination.py` and `destinations/*`, which #625, #631, #633 and #634 hold.

Not startable for reasons outside this record: 0005's C2 and C3 (capture through the backend) both edit `tests/test_explore.py`, which #628 and #634 hold.

### Milestones

Issue #596 is on v0.2.9. Recommended: M1, M2a, M2b, M7 and M3 in v0.2.7, as #596 sub-issues; M5 in v0.2.7 with #599 (already there); M6 and M4 in v0.2.8 with the status slice and #592; R1 to R3 in v0.2.9 with the workstream D work already planned there; M8 with 0005's C5 and flip. That leaves #596 itself closable in v0.2.9 when R3 merges.

## Ratchets

Counts by `git grep` on `origin/v0.2.6` at `2bd6a27`, with the patterns used at the time. Issue #662 tracks the ratchets now, and some patterns have changed since (`exits_in_src` there counts only exits below the CLI edge).

| Count | Now | After M1 to M3 | After M4 to M6 | After R1 to R3 | Direction |
|---|---|---|---|---|---|
| `duckdb.connect` in `src/tycoon/commands/` (#662 `duckdb_connect_in_commands`) | 14 | 10 | 6 | 0 | better |
| `duckdb.connect` on the metadata store outside `metadata_backends/` (0005's count) | 18 | 11 (`ensure_schema`, `dbt_builds`, `has_any_observability_data`, fire 4) | 7 | 7 (the rest is 0005's capture, export and Fivetran work) | better |
| `load_config()` callers in `commands/` (new; feeds #578) | 7 | 6 | 5 | 5 | better |
| `DuckDBFileBackend(` built outside `metadata_backends/` | 7 | 6 (fire's goes) | 5 (status's goes with 0004's S2) | 5 | better; 0 with 0005's C7, C8 and M8 |
| `MetadataLocation.default(` outside `core/metadata.py` and `config.py` (new, transitional) | 0 | 3 (`services/findings.py` entry points) | about 6 | about 6 | must be 0 before 0005's flip; M8 does it |
| `metadata_db_path(` callers in `commands/` | 14 | 12 | 9 | 9 | better; 0 at 0005's flip |
| `bare_except_exception` (#662) | 41 | 37 (fire's 4 become named catches in the service) | 33 or fewer | lower | better |
| Free-form SQL methods on `Destination` called outside `commands/db.py` | 0 | 0 | 0 | 0, enforced by a scan test from R2 | held |
| `config_singleton_imports` (#662) | 20 | unchanged; no new reader | 19 when #592 lands | | not worse |
| `patches_of_tycoon_internals` (#662) | 157 | no new ones. `test_fire_command.py` has 0 today and keeps 0. New tests use the shared factory (`tests/fixtures/tycoon_factory.py`) and real DuckDB files. MotherDuck tests patch `duckdb.connect` only. | | | not worse |
| Type errors | no checker in CI | `core/ledger.py`, `services/findings.py` and the new adapter methods fully annotated, no `type: ignore` | | | not worse |

## Alternatives rejected

- **Make the metadata store a `Destination`** (one protocol, `build_destination(metadata_target)`). It would give history the generic introspection methods it does not need and none of the typed questions it does, and would invite reading history with `run_user_sql`. The write path differs too: dlt writes destinations, tycoon writes history.
- **One connection helper shared by both seams now.** It saves four lines across two adapters and adds a module both packages depend on. The rules that matter (token, display, redaction) are already shared through `core/motherduck.py`.
- **Put an opened backend or destination on `CliState`.** Locks a local file for the whole invocation, and opens connections for commands that never use them (section 3).
- **A generic `read(query)` on `Destination` for tycoon's own needs** (the #110 issue text). #625 rejected it for good reason; every caller would write SQL against user data again. `run_user_sql` is limited to `data query` by a test.
- **Leave `data query` on `duckdb.connect` as a declared exception.** It is the busiest of the six sites (two calls, plus Quack), and the MotherDuck branch duplicates what `MotherDuckDestination` already knows about tokens and redaction.
- **Move all of `fire.py` in one PR with its backend methods and errors.** Over the cap and over the line budget, and it would wait on #574 for the parts that don't need it.
- **Wait for `config.py` and open every store through `cfg.metadata_location` from the start.** `config.py` is held by three open PRs; waiting would push the first command move past v0.2.7. The interim construction is the one the code already uses and is counted until M8 removes it.
- **Have workstream D do `source_explorer.py` first, as first planned.** R3 waits on the whole Destination stack; M5 fixes a v0.2.7 bug and waits on nothing from D.
- **A `findings` method on the backend that returns fires directly.** That puts the product rule (what counts as a fire, the orphan rule, the fallback) in an adapter, which must hold facts only.

## Deviations from repo conventions

1. **Command reads move below `commands/` (M3, M5, M4, R1 to R3).** The surrounding command modules open DuckDB files themselves. These PRs replace each call with a typed method on the metadata backend or the destination, and the command formats the result. The same reads must work when history (#120, #129) or the raw database (#118) live on MotherDuck, and a command that opens a file path itself cannot follow either. Cost: one method and one small record type per question, each covered by contract tests that run against a real DuckDB file and, where a token is available, MotherDuck.
2. **A new `services/` module for `fire` (M3).** `commands/fire.py` holds the rules that define what a fire is (the fold to each test's newest result, the orphan rule, the fallback to `run_results.json`, the history-id window). Those rules are what the city and any future JSON output must agree on, so they move to `services/findings.py`, which returns a typed result and does no printing or exiting. `fire.py` keeps flag parsing, output and the exit on an ambiguous prefix. Cost: one new module of about 120 lines with its own tests; output is unchanged and pinned by the existing `tests/test_fire_command.py`.
3. **`fire` and `sources explore` read config from the CLI context (M3, M5).** They called `load_config()`, which rebuilds config from the working directory. The root callback already builds and validates config once per invocation (#575), and `status` and `db` read it from there. Using it here means every command in one invocation sees the same project. Cost: the command function takes `ctx`; validation and the no-project message are pinned by tests.
4. **`run_user_sql` is a free-form method on a protocol that otherwise refuses one (R2).** `data query` exists to run the user's SQL; that is its input, not tycoon's. Limiting the method to that one caller with a source-scan test keeps tycoon's own reads on typed methods.

## Decisions that needed the maintainer's sign-off

1. **This record**, including that it amends an Accepted record (0005) in the four places listed under "Amendments to 0005".
2. **Amendment 2 to 0002:** the four new `Destination` methods, `run_user_sql` as the single free-form method, and `DestinationQueryFailed`. Workstream D's next PRs (#631, #633, #634) are not affected; R1 to R3 come after them.
3. **Error code `destination.query_failed`** and the decision that a MotherDuck token failure on the metadata store is `metadata.unavailable`, not `motherduck_token_missing`. Codes become public with 0004's envelope.
4. **Milestone moves:** M1 to M3 and M7 into v0.2.7 as #596 sub-issues (#596 stays on v0.2.9 and closes with R3); R1 to R3 in v0.2.9.
5. **Order on `commands/source_explorer.py`:** metadata first (M5), then Destination (R3).
6. **The `data query --source` edge case** (an empty `raw_<x>` schema no longer matches): accept as stated, or ask for a `list_schemas()` method to keep it exact.

**Outcome, 2026-12-12:** The maintainer accepted decisions 1 to 6 as written: the record and its four amendments to 0005, Amendment 2 to 0002, the two error-code rules, the `source_explorer.py` order (C then D), and the edge case as stated (no `list_schemas()`). Decision 4 confirmed as written: M1 #434, M2a #664, M2b #665, M7 #666, M3 #667, all on v0.2.7.
