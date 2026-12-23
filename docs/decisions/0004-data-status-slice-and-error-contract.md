# 0004: The `data status` reference slice, the error contract and the JSON envelope

- **Status:** Accepted 2026-12-03 by the maintainer, with all four open questions answered yes and sign-off items 4 (WARN line when history cannot be read) and 5 (rename the codes in #574 before merge) approved.
- **Amended 2026-12-14:** the "run history could not be read" warning is emitted on stderr, as a `TycoonWarning`, rather than on stdout, to match record 0001 and the other tycoon warnings. Shipped in #698.
- **Date:** 2026-12-03
- **Issues:** #564 (error base, PR #574), #596 (metadata access layer, record 0005), #513 and #433 (pull the slice into v0.2.7 and v0.2.8), #601 and #319 (later `data status` fields), #603 (transform `--json`, builds on the envelope), #597 and #608 (later typed-error migrations that adopt the code format). Issues to file: one per slice PR (S1, S2a, S2b, S3a), and one to move `commands/layers.py` onto the status service.
- **Read against:** `origin/v0.2.6` at `ffa9e31`, and the diffs of open PRs #574 (`core/errors.py`), #569 (`tycoon.deprecation`, warning channel), #575 and #580 (CLI context, status reads it), #556 (`utils/timefmt.py`).
- **Builds on:** 0001 (Accepted: warning channel, `validate()`, CLI context), 0002 (Accepted: `core/errors.py`, destination codes), 0003 (Accepted: events stay the ledger's backbone).

## Context

### `commands/status.py` holds every layer at once

On `ffa9e31` the module is 439 lines and does four jobs:

- **Metadata reads with raw SQL.** `_sources_from_backend` (`status.py:48-91`) reads `run_completed` events through `DuckDBFileBackend`, with three function-local imports (lines 62-64) and `except Exception: return {}` (line 90). `_query_layer_last_build` (`status.py:133-160`) opens the metadata file itself with `duckdb.connect` (line 150) and joins `dbt_runs` and `dbt_nodes`, which live outside `MetadataBackend` (`observability/store.py:46-71`). Its `::TIMESTAMPTZ` cast (line 152) is load-bearing: `capture_dbt` writes UTC into a naive `TIMESTAMP` column, and `tests/test_status_last_build.py:110-130` checks the age across three time zones.
- **Dead code.** `_query_run_counts` (`status.py:94-105`) holds the other `duckdb.connect` (line 101) and has no caller in `src/`. The only reference is a docstring at `tests/test_history.py:39`. So of the two direct connects the `duckdb_connect_in_commands` count matches in this file, one is deleted outright and one moves.
- **A network call with a write.** `_refresh_fivetran_cache` and `_live_refresh_fivetran` (`status.py:243-290`) call the Fivetran API and write a snapshot into `fivetran_connectors` on every `data status`, with two `except Exception` blocks (lines 260, 287). `latest_connector_snapshot` (`ingestion/fivetran_sync.py:92-122`) opens its own connection to read it back.
- **Rendering and exiting.** Panels, tables and hints print straight to the shared console. A missing `tycoon.yml` prints with `error()` and raises `typer.Exit(1)` (`status.py:364-366`).

The file has five `except Exception:` (lines 90, 104, 158, 260, 287). Every metadata failure, including a file locked by a concurrent `run-all`, shows as "never" with no explanation. `commands/layers.py:45` and `:75` carry a second copy of `_sources_from_backend` and `_freshness_label`. Tests import private names: `tests/test_status_last_build.py:96,117` (`_query_layer_last_build`, `_freshness_label`) and `tests/test_fivetran.py:314,340,357` (`_live_refresh_fivetran`).

In flight on v0.2.6: #580 makes `status_cmd` take `ctx` and read config from `CliState` (from #575), and threads `metadata_db` through the helpers. #556 moves `_freshness_label` into `utils/timefmt.freshness_label` and prints Last Sync in local time. Both edit `status.py`, so the slice starts after them.

### The error contract is undecided, and the records disagree

- **Location.** 0001 A4 names `src/tycoon/errors.py`. 0002 and PR #574 put the base in `src/tycoon/core/errors.py`. #574 is in review; #608 and #561 already build on `tycoon.core` as the stdlib-only domain package (`core/motherduck.py`).
- **Code format.** 0001 uses dotted codes (`project.invalid`, `project.schema_too_new`). 0002 and #574 use flat snake case (`tycoon_error`, `ingestion_failed`, `destination_unavailable`, `motherduck_token_missing`, `missing_extra`). #574's CHANGELOG entry calls the code "stable". No code is emitted in any output, listed in any doc, or exported from `tycoon/__init__.py`, so none is public yet.
- **Exits.** Measured on `ffa9e31`: 120 `typer.Exit(1)`, 16 `typer.Exit(0)`, 6 `typer.Exit(2)` (usage errors in `notify.py:17,22,53` and `schedule.py:46,53,67`), 3 `SystemExit(1)` (config loading), and child-process passthroughs (`run.py:31`, `docs.py:125`, `transform.py:345,375,406`, `run_all.py:148`, `explore.py:241`, `profiles.py:179`, `city.py:115`). Click exits 2 on its own usage errors. So the exit codes users see today are 0, 1, 2 and the child's code.
- **Streams.** `utils/console.error` already writes to stderr (`console.py:31-32`); `warn` and `info` write to stdout (`console.py:27-28,35-36`). #569 routes `TycoonWarning`s to stderr, once each per invocation, from `_OrderedGroup.invoke` in `cli.py`.
- **Machine output today.** Only `data query --format json` (`db.py:178-185`), which prints bare rows. No reporting command has JSON.

## Decision

### Part 1. The error contract for all of tycoon

#### 1.1 Where errors live: `src/tycoon/core/errors.py`

The error hierarchy lives in `tycoon.core.errors`, as #574 builds it. `src/tycoon/errors.py` is not created.

- `core/` is the domain package: `core/events.py`, `core/metadata.py`, `core/history.py`, and from #561 `core/motherduck.py`. Errors are domain types, so they belong with them.
- #574 is in review there, and 0002 (accepted) names it.
- The short public path comes later from `tycoon/__init__.py` (a later record on the public Python API and JSON output re-exports `TycoonError`), so the module path never needs to be short.

What changes for 0001 (folded into its planned addendum): A4 does not create `src/tycoon/errors.py`. It imports `ProjectFileError` and `UnsupportedSchemaVersionError` from `tycoon.core.errors`. Whichever of A4 and S1 (below) merges first adds the project classes exactly as written in 1.3; the other imports them. `core/errors.py` stays append-only for everyone but theme B.

`tycoon.deprecation` (#569) stays where it is. It is already documented on the public compatibility page.

#### 1.2 Code format: dotted `area.condition`

Every code matches `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$`.

- **area** is where the user looks to fix it, not the Python module: `project` (anything in `tycoon.yml`), `metadata`, `destination`, `motherduck`, `ingestion`, `dbt`, `fivetran`, `environment` (missing extras, executables), `usage`, `internal`.
- **condition** is a short snake-case state: `not_found`, `invalid`, `schema_too_new`, `unavailable`, `failed`, `token_missing`.
- Codes are unique across errors and warnings. A test walks every `TycoonError` subclass and checks the pattern and uniqueness.
- Once a code is listed on the docs page (`docs/reference/machine-output.md`, added by S1), it is never renamed and never reused for another condition. A narrower condition gets a new subclass with a new code. The JSON error object carries `parent_codes` (Part 2), so a consumer matching the old code still matches.

Why dotted: an agent can branch on the area with a prefix test, areas don't collide as the list grows (`token_missing` alone doesn't say which service), and it matches the class hierarchy readers already see. Flat snake case gives neither.

Migration before anything is public. Ask #574's author to amend it before merge (two strings and two test assertions). If #574 merges unamended, S1 does the rename. No release documents a code before S1, so no deprecation is owed.

| Was (0002 / #574 / #608) | Becomes |
|---|---|
| `tycoon_error` (base) | `tycoon.error` |
| `ingestion_failed` | `ingestion.failed` |
| `destination_error` | `destination.error` |
| `destination_unavailable` | `destination.unavailable` |
| `motherduck_token_missing` (#608, 0002 PR 4) | `motherduck.token_missing` |
| `missing_extra` (0002 PR 4) | `environment.missing_extra` |
| `project.invalid`, `project.schema_too_new` (0001) | unchanged |

#### 1.3 The base and the first classes

```python
# src/tycoon/core/errors.py  (domain: no typer, no rich, no I/O)
DetailValue = str | int | float | bool | None
CODE_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")

class TycoonError(RuntimeError):
    code: ClassVar[str] = "tycoon.error"
    def __init__(
        self,
        *args: object,
        fix: str | None = None,
        details: Mapping[str, DetailValue] | None = None,
    ) -> None: ...
    message: str                         # str(self), unchanged from #574
    fix: str | None
    details: Mapping[str, DetailValue]   # empty when not given; never holds secret values
    # the cause is __cause__: always `raise XError(...) from exc`

class TycoonUsageError(TycoonError):          code = "usage.invalid"

class ProjectError(TycoonError):              code = "project.error"
class ProjectNotFoundError(ProjectError):     code = "project.not_found"
class ProjectFileError(ProjectError):         code = "project.invalid"
class UnsupportedSchemaVersionError(ProjectFileError): code = "project.schema_too_new"
#   details={"found": 99, "supported": 2}

class MetadataUnavailableError(TycoonError):  code = "metadata.unavailable"   # added by S2a

class IngestionError(TycoonError):            code = "ingestion.failed"       # from #574
```

Rules for every error:
- `message` is one or more plain sentences. No rich markup. Code spans in backticks (`` `tycoon init` ``). No secret values, no raw connection strings; key paths only, as 0001 already requires.
- `fix` is an imperative sentence naming the command or key to change, or `None`.
- `details` holds JSON scalars with snake-case keys, documented per code on the docs page.
- `TycoonError` stays a `RuntimeError`, so every `except RuntimeError` and every `isinstance` check keeps matching.

#### 1.4 Who raises and who exits

- **Below command functions** (domain, services, adapters, helpers): never `typer.Exit`, `sys.exit`, `SystemExit`, or printing an error. Raise a `TycoonError` subclass, with `from exc` when wrapping.
- **Command functions:** in new and touched code, don't print-then-`typer.Exit(1)`. Raise or let a `TycoonError` propagate. Replace an early `typer.Exit(0)` with `return`. Passing a child process's exit code through (`raise typer.Exit(rc)` for dbt or `tycoon run`) stays allowed, in the command function only. A later record on the dbt runtime owns the dbt cases.
- **One handler,** in `_OrderedGroup.invoke` in `cli.py`, inside the `catch_warnings` block #569 adds:

```python
# src/tycoon/cli.py, _OrderedGroup.invoke (sketch)
try:
    return super().invoke(ctx)
except TycoonError as exc:
    render_error(exc)                                   # stderr, human form (S1) or envelope (S3a)
    raise click.exceptions.Exit(exit_code_for(exc)) from exc
```

- **Interface helpers** live in a new interfaces module:

```python
# src/tycoon/commands/output.py  (interfaces)
class ExitCode(IntEnum):
    OK = 0
    FAILURE = 1
    USAGE = 2

def exit_code_for(exc: BaseException) -> ExitCode: ...   # TycoonUsageError and click.UsageError -> 2, any other TycoonError -> 1
def render_error(exc: TycoonError) -> None: ...          # human form below
```

- **Human form, on stderr:** `ERROR <message> <fix>` on one line when the message is one line, the fix on its own line when the message spans lines. Backtick spans render bold, so `` `tycoon init` `` looks as `[bold]tycoon init[/bold]` does today. When `__cause__` is set, one dim line follows: `cause: <ExceptionType>: <redacted message>`, passed through the canonical `redact_secrets` (wherever #561 and #562 leave it).
- **Unexpected exceptions** (not `TycoonError`) keep today's traceback and exit 1 in human mode. This is the one place a broad `except` is allowed, and only in JSON mode (Part 2), where it records the cause.
- **Not-yet-migrated paths** stay as they are: `TycoonConfig.ensure_valid()` and `load_config()` keep raising `SystemExit(1)` for their existing callers, as 0001 designed. The CLI guard switches from `ensure_valid()` to A4's `validate()` in S3a, so project errors reach the handler and can be rendered as JSON.

#### 1.5 The exit-code table

| Exit | Meaning | Source today |
|---|---|---|
| 0 | Success. Includes reports that describe problems in the data, such as stale sources. | `typer.Exit(0)` and normal return |
| 1 | tycoon or the project failed: any `TycoonError` that is not a usage error, and unexpected exceptions | 120 `typer.Exit(1)`, `SystemExit(1)` |
| 2 | Usage: invalid arguments or options. Click's own usage errors and `TycoonUsageError` | Click, `notify.py`, `schedule.py` |
| child's code | Commands that wrap a process (`tycoon run`, the dbt-backed `data transform` commands, `run-all`'s dbt step) exit with that process's code. Each such command's docs page says so. | the passthrough sites above |

No existing failure changes its exit status. The detail an agent needs is in `error.code`, which is far richer than any exit table. A future code above 2 may only arrive with a new opt-in flag (for example a `--fail-on-stale` on status), never by reassigning an existing failure.

### Part 2. The JSON envelope (public surface from 0.2.8)

Every `--json` command writes exactly one JSON document to stdout, followed by a newline, on success and on failure. The envelope's keys are always present:

```json
{
  "schema_version": 1,
  "command": "data status",
  "tycoon_version": "0.2.8",
  "ok": true,
  "data": { "...": "the command's result model" },
  "error": null,
  "warnings": []
}
```

On failure, `ok` is `false`, `data` is `null`, and `error` is set:

```json
"error": {
  "code": "project.schema_too_new",
  "parent_codes": ["project.invalid", "project.error", "tycoon.error"],
  "message": "tycoon.yml has schema_version 99, and this tycoon understands up to 2.",
  "fix": "Upgrade tycoon, or open the project with the version that wrote it.",
  "details": {"found": 99, "supported": 2},
  "cause": null
}
```

`cause` is `{"type": "duckdb.IOException", "message": "<redacted>"}` when the error wraps one, else `null`. `parent_codes` comes from the class's MRO, nearest first, ending at `tycoon.error`.

Each warning is:

```json
{"code": "fivetran.unreachable", "message": "Fivetran API unreachable (HTTP 500). Showing the last cached snapshot.", "subject": "fivetran", "fix": null}
```

Rules:
- **Versioning.** `schema_version` is per command and versions the whole document for that command. Adding a field with a default, or a new enum value in a field documented as open, is additive and doesn't bump. Removing, renaming, retyping or changing the meaning of a field bumps it. A bump follows the deprecation policy: the old version stays available for at least one minor release, behind a selector that a later record on the public Python API and JSON output designs. The envelope keys above are frozen. They only gain optional keys.
- **Streams.** In JSON mode, stdout carries only the document. For the invocation, the handler points the shared rich `console` at stderr, so any not-yet-migrated code that prints can't corrupt stdout. Tycoon warnings still print on stderr as #569 documents, and are also collected into `warnings`.
- **Where warnings come from.** (a) `TycoonWarning`s raised during the invocation, including config validation, deduplicated as on stderr. Code: the warning instance's `code` attribute if set, else the category's (`TycoonConfigWarning` gives `project.warning`, `TycoonDeprecationWarning` gives `deprecation.warning`). A3 should pass finer codes (`project.unknown_key`, `project.retired_key`, `project.schema_outdated`). The collector falls back, so this isn't a hard dependency. (b) The result's own `warnings` (degraded reads), lifted out of `data` so warnings live in one place.
- **Errors before the command body.** An invalid `tycoon.yml` or a Click usage error with `--json` already parsed still produces an envelope (`project.invalid`, `usage.invalid`) and the table's exit code. If Click fails before it reads `--json`, Click's usage text goes to stderr as today, and stdout is empty with exit 2.
- **Unexpected exceptions in JSON mode:** `internal.unexpected`, with the exception's type and redacted message in `cause`, plus the traceback on stderr, exit 1.
- **Values.** Timestamps are UTC RFC 3339 (`2026-12-03T10:00:00Z`). Durations are seconds as numbers. Enums are lowercase strings. A missing value is `null`, never the dash placeholder the tables print. Keys are snake case. List order is deterministic and matches the human view.
- **Where it lives.** The envelope is an interface concern. The library returns typed results and raises typed errors, with no envelope. So `Envelope`, `ErrorObject` and `WarningObject` live in `commands/output.py`, and MCP later imports them from there.

```python
# src/tycoon/commands/output.py  (interfaces, S3a)
ResultT = TypeVar("ResultT", bound=BaseModel)

class CauseObject(BaseModel):   type: str; message: str
class ErrorObject(BaseModel):   code: str; parent_codes: list[str]; message: str; fix: str | None; details: dict[str, DetailValue]; cause: CauseObject | None
class WarningObject(BaseModel): code: str; message: str; subject: str | None = None; fix: str | None = None

class Envelope(BaseModel, Generic[ResultT]):
    schema_version: int
    command: str
    tycoon_version: str
    ok: bool
    data: ResultT | None
    error: ErrorObject | None
    warnings: list[WarningObject]

def json_option(*, schema_version: int) -> Any: ...   # typer.Option("--json", is_eager=True); its callback records mode, command path and version for this invocation
def in_json_mode() -> bool: ...
def emit_result(result: BaseModel) -> None: ...        # builds the Envelope and prints it to the real stdout
```

The per-invocation JSON state is a `ContextVar` set by the option callback and reset by `_OrderedGroup.invoke`, so repeated `CliRunner` invocations in one test process never leak.

`data query --format json` is unchanged. It prints rows for scripts, it isn't a report, and wrapping it would break existing pipelines. A later record on the public Python API and JSON output decides whether reporting-style output reaches it.

JSON Schema: S3a's tests validate output by round-tripping it through `Envelope[StatusResult]`. Publishing schema files generated by `model_json_schema()` is left to a later record on the public Python API and JSON output.

### Part 3. The `data status` vertical slice

#### 3.1 Layers

| Layer | Module | Owns |
|---|---|---|
| domain | `core/status.py` (new) | `StatusResult` and its parts, `Freshness` and the one rule that bands an age. No I/O. |
| domain | `core/errors.py` | `ProjectNotFoundError`, `MetadataUnavailableError`, `ResultWarning` |
| domain (protocol) | `core/metadata.py` | `MetadataReader`, the read side status needs |
| services | `services/__init__.py`, `services/status.py` (new) | `project_status()`: classifies sources and models, reads the ledger, refreshes Fivetran, builds the result. No printing, no exits, no `typer` or `rich` imports, no working-directory reads. |
| adapters | `metadata_backends/duckdb_file.py`, `metadata_backends/__init__.py` | Read-only tolerance of old files, `last_successful_build`, `open_metadata_reader` |
| adapters (unchanged) | `ingestion/fivetran_sync.py`, `ingestion/fivetran_client.py` | Fivetran API and snapshot table, as today |
| interfaces | `commands/status.py` | Options, calls the service, renders panels from `StatusResult` or emits the envelope |
| interfaces | `utils/timefmt.py` | Label text and rich style. Takes the band from `Freshness`, so the thresholds exist once. |

`tycoon/layers.py` (classification) stays as is, and the service calls it. The service takes `TycoonConfig`, as 0001 says every service does. `config.py` still imports `rich` for `ensure_valid`. That's a transitive import the planned import-linter contracts will list with a removal issue. The service itself imports neither.

#### 3.2 Domain model

```python
# src/tycoon/core/errors.py  (S1)
class ResultWarning(BaseModel, frozen=True):
    code: str               # CODE_PATTERN
    message: str
    subject: str | None = None
    fix: str | None = None
```

```python
# src/tycoon/core/status.py  (S2b)
class Freshness(StrEnum):
    FRESH = "fresh"     # under 24 hours
    AGING = "aging"     # under 7 days
    STALE = "stale"     # 7 days or more
    NEVER = "never"     # tracked, never loaded or built

def freshness_of(at: datetime | None, *, now: datetime) -> Freshness: ...

class EmptyLatestRun(BaseModel, frozen=True):
    partial: bool                         # some tables loaded, at least one got 0 rows
    warnings: list[str]

class SourceStatus(BaseModel, frozen=True):
    name: str
    vendor: Literal["dlt", "fivetran"]
    schema_name: str | None               # None: registered, never materialised
    last_loaded_at: AwareDatetime | None  # newest run that loaded rows
    freshness: Freshness | None           # None: not tracked here (Fivetran rows, unmaterialised dlt)
    runs: int
    tables: int
    rows_loaded: int
    rows_by_table: dict[str, int]
    latest_run_empty: EmptyLatestRun | None

class FivetranConnectorStatus(BaseModel, frozen=True):
    connector_id: str
    name: str | None
    service: str | None
    sync_state: str | None
    succeeded_at: AwareDatetime | None
    failed_at: AwareDatetime | None
    paused: bool

class ModelStatus(BaseModel, frozen=True):
    name: str
    unique_id: str
    schema_name: str | None

class LayerStatus(BaseModel, frozen=True):
    layer: Literal["staging", "intermediate", "mart"]
    models: list[ModelStatus]
    last_successful_build_at: AwareDatetime | None
    freshness: Freshness | None           # None when the layer has no models

class TransformationStatus(BaseModel, frozen=True):
    state: Literal["not_configured", "no_manifest", "ready"]
    layers: list[LayerStatus]             # empty unless ready; always staging, intermediate, mart when ready

class StatusResult(BaseModel, frozen=True):
    project: str
    generated_at: AwareDatetime
    sources: list[SourceStatus]           # tycoon.yml order, then Fivetran connectors by name
    fivetran_connectors: list[FivetranConnectorStatus] | None   # None unless stack.ingestion is fivetran
    run_history_recorded: bool            # drives the "Drill in with tycoon data history" hint
    transformation: TransformationStatus
    warnings: list[ResultWarning]         # lifted into the envelope by the CLI
```

Field names avoid `schema`, which shadows a pydantic attribute. This follows 0002's `TableRef.schema_name`.

Planned additive fields, each with a default so `schema_version` stays 1: `SourceStatus.freshness_check` (#601, from `SourceFreshnessChecked` events, 0003), `SourceStatus.latest_run_warnings` (#319), `LayerStatus.latest_attempt` (#433). #513 changes which runs count toward `last_successful_build_at` (build and run commands only). That's a fix to the value's meaning that matches what the field name already says, so it goes in the changelog under Fixed and doesn't bump.

#### 3.3 Service

```python
# src/tycoon/services/status.py
def project_status(
    cfg: TycoonConfig,
    *,
    refresh_fivetran: bool = True,
    now: datetime | None = None,          # injected in tests; defaults to datetime.now(UTC)
) -> StatusResult:
    """Raise ProjectNotFoundError when there is no tycoon.yml, ProjectFileError when it is invalid
    (via cfg.validate() from 0001 A4). Never raise for unreadable metadata or an unreachable
    Fivetran API: those become ResultWarnings (metadata.unavailable, fivetran.unreachable,
    fivetran.credentials_incomplete) and the rest of the result is still built."""

def refresh_fivetran_snapshot(client: FivetranClient, metadata_db: Path) -> ResultWarning | None:
    """The old _live_refresh_fivetran, public so test_fivetran.py stops importing a private name.
    Catches FivetranAPIError, httpx.HTTPError, duckdb.Error and OSError, not Exception."""
```

If A4's `validate()` hasn't merged when S2b is built, the service raises `ProjectFileError` from `cfg.format_load_error()` and switches to `validate()` in A4.

#### 3.4 Reads: a narrow read protocol now, the metadata layer in 0005

```python
# src/tycoon/core/metadata.py  (S2a)
class MetadataReader(Protocol):
    def query_events(self, filter: EventFilter | None = None) -> list[BaseEvent]: ...
    def last_successful_build(self, node_ids: Sequence[str]) -> AwareDatetime | None: ...
```

```python
# src/tycoon/metadata_backends/__init__.py  (S2a)
@contextmanager
def open_metadata_reader(project_root: Path) -> Iterator[MetadataReader | None]:
    """Read-only view of the project's metadata store. Yields None when nothing has been recorded
    yet. Raises MetadataUnavailableError (from the duckdb.Error) when the store exists but can't be
    opened: locked by a concurrent writer, or not a DuckDB file."""
```

`DuckDBFileBackend` changes, in `metadata_backends/duckdb_file.py`:
- In read-only mode it reads `information_schema.tables` once on enter. `query_events` returns `[]` when `events` is absent (metadata written before 0.1.10, which had no `events` table, per 0003). `last_successful_build` returns `None` when `dbt_runs` or `dbt_nodes` is absent.
- `last_successful_build` runs today's query from `status.py:151-156` on the backend's existing connection, `::TIMESTAMPTZ` cast included. So status opens one connection instead of two, and the time-zone test keeps passing.
- `DuckDBFileBackend` satisfies `MetadataReader` structurally. `MetadataBackend` itself isn't widened, so 0005's first question (per-table methods or repositories) stays open.

What waits for record 0005, and how this slice hands over:
- Where `last_successful_build` finally lives: a `MetadataBackend` method or a repository. A rename is one internal PR. Neither name is public.
- `metadata.path` and `metadata.backend` (#520). `open_metadata_reader` is the single place that resolves the store, so #520 changes one function.
- The MotherDuck reader (#129) and its contract tests (#120).
- The Fivetran snapshot read and write (`fivetran_connectors`, one of the 11 tables outside the backend). Until then the service calls `ingestion/fivetran_sync.py` with `metadata_db_path(cfg.root)`, exactly as `status.py` does today.
- `TIMESTAMPTZ` storage (#600). The adapter keeps the cast, so callers already get aware datetimes and nothing above the adapter changes when #600 lands.
- The command filter for #513: a keyword-only `commands: Collection[str] | None = None` on `last_successful_build`, added by #513, additive.

#### 3.5 CLI

`status_cmd(ctx, json: bool = json_option(schema_version=1))` reads config from `CliState`, calls `project_status`, then either renders or emits. The renderer reproduces today's panels, tables, hints and stdout `WARN` lines in the same order. It prints the header, then any `fivetran.*` warnings, then Sources (zero-row notes under the table), the Fivetran detail, the history hint, then the dbt panels or their hint. The new `metadata.unavailable` warning is a `TycoonWarning` on stderr, so it appears right after the header when both streams share a terminal.

#### 3.6 Tests: what a behaviour test looks like

- **Service level** (`tests/test_status_service.py`): build a project with the shared factory (`tests/fixtures/tycoon_factory.py`, `make_tycoon_project`). Seed events through `DuckDBFileBackend.append_event` and dbt runs through `observability.capture_dbt`, the same writers tycoon uses. Call `project_status(TycoonConfig(project_root=tmp_path), now=FIXED)` and assert on typed fields (`freshness is Freshness.FRESH`, `latest_run_empty.partial`). No `chdir`, no patches.
- **CLI level:** `monkeypatch.chdir(project)` then `cli_runner.invoke(app, ["data", "status"])`. Assert on `result.stdout` and `result.stderr` separately (Click 8.4 keeps them apart). The existing CLI tests in `test_history.py`, `test_zero_row_reporting.py`, `test_status_last_build.py`, `test_cli_context.py` and `test_fivetran.py` are the regression net for the human output. They pass unchanged, apart from swapping private imports for public ones.
- **JSON** (`tests/test_json_output.py`): `json.loads(result.stdout)` succeeds, and `Envelope[StatusResult].model_validate(...)` accepts it. Failure cases: no project, invalid project, too-new schema, locked metadata. Each asserts `ok`, `error.code`, the exit code, and that stdout holds exactly one document. A docs-completeness test checks that every code from walking the `TycoonError` subclasses appears on the docs page.
- **May be patched:** environment variables (`TZ`, `MOTHERDUCK_TOKEN`), the HTTP boundary through `httpx.MockTransport` (as `test_fivetran.py` already does), `duckdb.connect` only to simulate MotherDuck. Time goes in through `now=`. Nothing under `tycoon.` is patched, and no private name is imported.
- **Upgrade case** (in S2a and again at CLI level in S2b):
  1. The 0.1.9 `tycoon.yml` from A3's `tests/fixtures/old_projects.py`, or the inline copy #580 adds if A3 hasn't merged.
  2. A metadata file created with the observability DDL as of the `v0.1.9` tag (`git show v0.1.9:src/tycoon/observability/store.py`), which has no `events` table.
  3. A 0.2.5-shaped `events` table holding a `run_completed` payload written before `zero_rows` and `warnings` existed.

  Each asserts exit 0, sources listed, no metadata warning, and the right layer ages. S3a adds `--json` to the same case and asserts `ok: true`.

## Compatibility

What an upgrading user sees:

| Area | Before | After | From |
|---|---|---|---|
| `data status` human output | as today | Same text, order and streams. Two exceptions. (1) When the metadata store exists but can't be read (locked by a running `run-all`, corrupt), a new warning on stderr `WARN Run history could not be read: <cause>. Showing sources without run history.` replaces the silent "never". (2) On Fivetran-managed projects, the header appears after the Fivetran API call returns rather than before. Timing only, same text. | 0.2.7 (S2a), 0.2.8 (S2b) |
| "No tycoon.yml found" from `data status` | `ERROR` line on stderr, exit 1 | Same text, stream and exit code, now raised as `project.not_found` | 0.2.7 (S1) |
| Any `TycoonError` that escapes a command | Python traceback, exit 1 | `ERROR <message> <fix>` on stderr, a `cause:` line when there is one, exit 1. No shipped command lets one escape today; this is a safety net. | 0.2.7 (S1) |
| Exit codes | 0, 1, 2, child's code | Unchanged. Now documented as a table. | 0.2.7 |
| `data status --json` | absent | New flag, envelope v1, `schema_version` 1 | 0.2.8 (S3a) |
| Error and warning codes | not emitted | Listed on the docs page from 0.2.7. Emitted in JSON from 0.2.8. Public surface from 0.2.7. | 0.2.7 / 0.2.8 |
| `TycoonError.code` values (Python) | #574's snake form, if it ships unamended in 0.2.6 | Dotted form. Undocumented and unexported until S1, so no deprecation is owed. The CHANGELOG notes the rename under Changed. | 0.2.7 |
| `data query --format json` | bare rows | unchanged | |
| `tycoon.yml`, metadata DDL | | No change. The slice only reads, so 0.2.6 and older binaries open the same files. | |

- **Old projects.** A 0.1.x `tycoon.yml` loads as 0001 describes. A metadata file from before 0.1.10 (no `events` table) now gives empty run history through the adapter, where today a swallowed exception gives the same result. A 0.2.5 file's older payloads validate thanks to field defaults (`core/events.py:30-32`).
- **Python importers.** `tycoon.ingestion.runner.IngestionError` stays the same class. `tycoon.commands.status` private helpers go away. They were never public, and only tests imported them. `utils.timefmt.freshness_label` keeps its signature and output.
- **Deprecations:** none introduced or ended.
- **First version that understands a new value:** 0.2.8 for `--json` on `data status` and envelope `schema_version` 1. No config or metadata value is added.

## Slicing

Counted files include tests, docs, `mkdocs.yml` and the changelog entry (`CHANGELOG.md`, or one `changelog.d/` fragment if the fragment proposal is accepted; it counts as one file either way). `(n)` marks a new file.

| PR | Title scope | Counted files | Depends on | Ships |
|---|---|---|---|---|
| S1 | `refactor(gh-NEW)`: commands raise typed errors; one handler turns them into exits | `core/errors.py`, `commands/output.py` (n), `cli.py`, `commands/status.py`, `tests/test_error_contract.py` (n), `docs/reference/machine-output.md` (n: exit table, human error form, code list), `mkdocs.yml`, changelog = **8** | #574, #569, #575 merged (`cli.py` is serial: #569, then #575, then S1); #580 and #556 merged (`status.py` serial) | Code format and rename, project and usage classes, `ResultWarning`, handler, `ExitCode`. `data status`'s no-project path raises `ProjectNotFoundError`, so the handler is live on day one with identical output. Tests cover pattern and uniqueness, the exit table, and rendering through a test command attached as `test_deprecation.py` (#569) does. |
| S2a | `refactor(gh-NEW)`: `data status` reads run history through the metadata backend | `core/metadata.py`, `core/errors.py` (`MetadataUnavailableError`, append), `metadata_backends/__init__.py`, `metadata_backends/duckdb_file.py`, `commands/status.py`, `tests/test_metadata_contract.py`, `tests/test_status_last_build.py`, changelog = **8** | #580, #556 merged. Textually after S1 on `status.py`; logically independent, so it can go first if S1 is blocked. | Both `duckdb.connect` calls leave `status.py` (one deleted as dead code). Read-only tolerance, `open_metadata_reader`, the unreadable-metadata warning (Fixed entry). `test_status_last_build.py` drops its private imports and keeps its three-time-zone check through the reader. Upgrade test with 0.1.9 metadata. |
| S2b | `refactor(gh-NEW)`: `data status` builds a typed `StatusResult` in a service | `core/status.py` (n), `services/__init__.py` (n), `services/status.py` (n), `commands/status.py`, `utils/timefmt.py`, `tests/test_status_service.py` (n, includes the CLI-level upgrade case), `tests/test_fivetran.py` (imports `refresh_fivetran_snapshot`), changelog = **8** | S2a. A4 preferred (else the fallback in 3.3). | `status.py` becomes formatting only. No output change except the Fivetran header timing. `timefmt` takes the band from `Freshness`. If review pushes it over the cap, split the Fivetran move out first (`services/status.py`, `commands/status.py`, `tests/test_fivetran.py`, changelog = 4). |
| S3a | `feat(gh-NEW)`: `tycoon data status --json` | `commands/output.py` (envelope, `json_option`, emit, warning collector), `cli.py` (JSON branch of the handler, guard calls `validate()`), `commands/status.py`, `tests/test_json_output.py` (n), `docs/reference/machine-output.md` (envelope section), `docs/commands/data/status.md`, `docs/reference/all-commands.md`, changelog = **8** | S2b; 0001 A4 merged (`validate()` raising `ProjectFileError`); this record's envelope accepted | The first public JSON. The ratchet "commands with machine output" goes from 1 to 2. |

Order and stacking:
- S1, S2a, S2b and S3a all touch `commands/status.py`, which is edited serially. They form one chain in workstream C, merged in that order. No PR from another workstream touches `status.py` until S3a merges, so #513, #433, #601 and #319 queue behind it, in phase P2.
- Use `gh stack` for the chain, at most three open at once, all on one release branch. Never stack on the unmerged v0.2.6 PRs (#574, #569, #575, #580, #556). Build locally until they merge.
- S1 also waits on `cli.py` being free. S3a edits `cli.py` again, after A4 and #609 if those are open.

What lands when:
- **v0.2.7** (one review week, about 4 merges): S1 and S2a. S2b is a stretch.
- **v0.2.8:** S2b if it slipped, then S3a. Those are the third slice PR plus the #513 and #433 riders that follow it.
- **Follow-ups pulled by later features:** `commands/layers.py` drops its copies of `_sources_from_backend` and `_freshness_label` and reads `project_status` (C, filed now, done when C next touches `layers.py`). `history --json` (F, v0.2.9) reuses `Envelope` and `ResultWarning` unchanged.

## Ratchets

Ratchet names (#662) where they exist. "New" means a count to add to #586's config.

| Count | Change from the slice | Direction |
|---|---|---|
| `duckdb_connect_in_commands` | 15 to 13 (`status.py:101` deleted, `status.py:150` moved onto the backend's existing connection) | better |
| `duckdb.connect` in `src/` overall | down by 2 | better |
| `exits_in_src` | down by 1 (`status.py:366`) | better |
| New: exits outside `cli.py` and command functions | 0 in `core/`, `services/`, `metadata_backends/` | held at 0 |
| `bare_except_exception` | down by 5 (all of `status.py`). The service catches named exceptions. The one broad catch added is the JSON-mode handler in `cli.py`, which records the cause. Net down by 4. | better |
| Function-local imports | down by about 10 (`status.py:62-64,96,145,252-253,281,295-299,378`) | better |
| Private-name imports in tests | down by 5 (`test_status_last_build.py:96,117`, `test_fivetran.py:314,340,357`) | better |
| `patches_of_tycoon_internals` | unchanged by S1 to S3a. New tests add 0. | same |
| `config_singleton_imports` | unchanged (#580 already removed status's). Services never import `config`. | same |
| New: metadata tables read outside the backend | `dbt_runs` and `dbt_nodes` reads move inside `metadata_backends/`. `fivetran_connectors` stays outside until 0005. | better |
| New: commands with machine output | 1 to 2 (S3a) | better |
| Type errors | New modules written to pass a strict checker. `services/` and `core/status.py` join the gated set the day a type checker gates CI. No `type: ignore` added. | same, not worse |

## Alternatives rejected

- **`src/tycoon/errors.py` as the home.** A second home for domain types beside `core/`, with #574 already in review in `core/`. The short import path comes from `tycoon/__init__.py` re-exports instead.
- **Flat snake-case codes (`ingestion_failed`).** No area to branch on, and names collide as services multiply (`token_missing` for which one?).
- **Numeric codes (`E1042`).** Opaque to the people and agents reading them, and they need a lookup table to mean anything.
- **A richer exit table (sysexits 64 to 78, or one code per area).** It would change the exit status of about 120 existing failure paths that users' scripts see. The JSON `error.code` carries the detail instead.
- **New exit codes only under `--json`.** The same failure would exit differently depending on an output flag. Confusing, and it makes scripts mode-dependent.
- **No envelope, bare result on stdout.** Errors would need a second shape, and warnings would have nowhere to go. An agent couldn't tell a failed run from an empty result without reading stderr.
- **Envelope in the domain layer.** The library returns results and raises. The envelope only exists at a process boundary.
- **A global `tycoon --json` flag.** It would apply to commands that have no JSON yet. The per-command flag declares support explicitly. A later record on the public Python API and JSON output may add a global form.
- **Warnings only on stderr in JSON mode, or only in the envelope.** The first makes agents parse stderr. The second breaks the stderr promise on the published compatibility page. Doing both costs nothing extra.
- **Operational problems (Fivetran down, metadata locked) as Python warnings.** A library caller would have to install a warnings filter to learn that its status is partial. A `warnings` list on the result is typed and visible.
- **Adding status reads to `MetadataBackend` now.** It would decide 0005's first question ahead of the record. The narrow `MetadataReader` is satisfied by the existing backend and folds into whatever 0005 picks.
- **Hand-written JSON Schemas, or the `jsonschema` package in tests.** pydantic already generates the schema and validates the document. That's upstream code tycoon doesn't maintain.
- **One PR for the whole slice.** Around 20 files, four times the cap, and it would mix a refactor with a new public surface.

## Deviations from repo conventions

1. **Typed errors and one exit handler instead of print-and-exit (S1, S2b).** The surrounding commands print with `error()` and `raise typer.Exit(1)` where they detect a problem. `src/` has 154 such exits against 6 exception classes. These PRs raise `TycoonError` subclasses with a stable `code` and an optional `fix`, and one handler in `cli.py` prints the same `ERROR` line to stderr and exits with the same status. The cause stays available to callers other than the CLI (the coming `--json` output, Python callers), and tests can assert on an error's code instead of matching text. Cost: one handler and a small module, both covered by tests that check the rendered text and exit code are unchanged.
2. **A new `services/` package and `commands/output.py` (S1, S2b).** No repo doc says where non-CLI logic goes, and `commands/status.py` reads metadata with raw SQL, calls the Fivetran API, writes a snapshot and renders, in 439 lines. `commands/layers.py:45` holds a copy of its reader. Moving the logic into `services/status.py`, which returns a typed result, lets `data layers`, `--json` and Python callers share one implementation. Cost: two small packages. The CLI tests that already cover `data status` pass unchanged, which shows the output didn't move.
3. **Error codes renamed before first publication (S1, if #574 merged unamended).** #574 introduced flat codes such as `ingestion_failed`. This PR renames them to a dotted `area.condition` form (`ingestion.failed`) before any doc lists them or any output carries them. One format is needed before codes become public, and the dotted form lets callers group by area. No released doc or output referenced the old values.
4. **Compatibility paths kept (S1).** CONTRIBUTING.md ("Code conventions") says to avoid backwards-compat shims. `TycoonConfig.ensure_valid()` and `load_config()` keep raising `SystemExit(1)` for the seven commands not yet migrated, and `TycoonError` stays a `RuntimeError`, so existing `except RuntimeError` handlers keep matching. Removing them in one change would touch every command module, far past the 8-file cap. Each migration PR removes its module's use.

## Decisions that needed the maintainer's sign-off

1. **The JSON envelope shape (Part 2).** It needed the maintainer's sign-off and becomes public in 0.2.8. A later record on the public Python API and JSON output, and #603, build on it.
2. **Error-code format and the code list** become public surface when S1's docs page ships (0.2.7).
3. **Exit-code table** documented as a contract (0, 1, 2, child's code).
4. **New `WARN` line** when run history can't be read, replacing a silent blank (S2a).
5. **Asking #574's author to amend the codes before merge.**

## Open questions (answered at acceptance; see Status)

1. Accept envelope v1 as written: frozen keys `schema_version`, `command`, `tycoon_version`, `ok`, `data`, `error`, `warnings`, with a per-command `schema_version`? Recommended yes.
2. Accept dotted `area.condition` codes, with `parent_codes` in the JSON error object so a later, finer code doesn't break consumers? Recommended yes.
3. Keep the exit table at 0, 1, 2 plus passthrough, with no new codes for existing failures? Recommended yes.
4. In JSON mode, send tycoon warnings both to stderr and into `warnings`? Recommended yes.
