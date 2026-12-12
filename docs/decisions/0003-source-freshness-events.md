# 0003: `tycoon data transform freshness` records dbt source freshness as an event

- **Status:** Accepted 2026-12-03 by the maintainer: the new event type in the metadata, the dbt log location `.tycoon/logs/dbt-freshness/`, and moving PR B to v0.2.7 if #492 hasn't merged by 2026-12-08.
- **Date:** 2026-12-03
- **Issues:** #340 (on milestone v0.2.6, due 2026-12-11). Relates to #429 (run history, the run-ledger seam), #120 and #129 (metadata backend on MotherDuck), #288 (`repair` and `data health`, dropped in v0.2.5 for lack of freshness data), #492 (MotherDuck token check before dbt, in flight on `commands/transform.py`), #524 (fire's time-window match between history ids and dbt invocations).
- **Read against:** `origin/v0.2.6` at `ffa9e31`, dbt-core 1.12.0 and dbt-duckdb 1.10.1 as pinned in `pyproject.toml:30-31`. dbt behaviour below was checked by running `dbt source freshness` against a scratch DuckDB project with those pins.
- **Builds on:** 0001 (Accepted; its B4 makes `transform.py` take config explicitly in v0.2.7) and 0002 (Accepted; its `core/errors.py` may or may not have merged when this lands, so nothing here depends on it).

## Context

### What exists

- `tycoon data transform` has `run`, `test`, `build` and `docs` (`src/tycoon/commands/transform.py:313-455`). No subcommand runs `dbt source freshness`. The city already reads `target/sources.json` directly when a user produced one by hand (`src/tycoon_city/catalog/dbt_manifest.py:363-385`, `tycoon_project.py:70`).
- Every dbt subcommand goes through `_run_dbt` (`transform.py:268-310`). It builds argv as `[dbt, dbt_cmd, "--target", ...]` (line 285) and appends `extra` after the options (lines 294-295), so a two-word subcommand like `source freshness` cannot be expressed: `extra=["freshness"]` would produce `dbt source --target dev ... freshness`, with the options on the group instead of the command.
- After dbt exits, `_run_dbt` calls `_capture_dbt_and_refresh_safe` (`transform.py:112-191`). It decides whether `target/run_results.json` belongs to this invocation by mtime (lines 127-131), captures the manifest and refreshes the Rill usage dashboards unconditionally (lines 145-148), and appends a `DbtRunCompleted` event. When `run_results.json` is stale and dbt exited non-zero, it records a failed run with no nodes and dbt's output tail as the error (lines 166-169). Both `except Exception: pass` blocks (lines 149-150, 190-191) drop the cause.
- Two other modules import private names from `transform.py`: `commands/explore.py:228` (`_run_dbt`) and `commands/run_all.py:125` (`_capture_dbt_and_refresh_safe`, `_dbt_executable`).
- The "dbt project directory not found" check is repeated verbatim in four commands (`transform.py:324-326`, `358-360`, `389-391`, `419-421`).

### The metadata store

- `events` (`src/tycoon/metadata_backends/duckdb_file.py:15-23`) has fixed columns (`event_id`, `event_type`, `source_id`, `runtime_id`, `timestamp`) and a JSON `payload`. It is one of the two tables behind `MetadataBackend` (`core/metadata.py:17-23`), the only metadata protocol. `observability/` writes 11 more tables around it (`observability/store.py:27-129`).
- `query_events` validates each payload against the discriminated `Event` union and skips a row that fails (`duckdb_file.py:104-109`). The same `except Exception: continue` is present in every release since the backend arrived in v0.1.10 (checked at v0.1.10, v0.1.11, v0.2.0, v0.2.1, v0.2.5). So any tycoon from 0.1.10 to 0.2.5 reading a file that contains an unknown `event_type` returns every other event and silently leaves that row out. Releases before 0.1.10 never read `events`.
- `BaseEvent` (`core/events.py:10-15`) has no run ID. Pydantic's default `extra="ignore"` applies, so a reader ignores payload fields it does not know.
- Readers of `events`: `HistoryRepository` (`core/history.py:68-158`, all types), `commands/fire.py:184` (`dbt_run_completed` only), `commands/status.py:67` and `commands/layers.py:59` (`run_completed` only). No reader queries `events` with raw SQL.
- `fire --run <id>` maps a `DbtRunCompleted` event to a `dbt_runs` row by command and a 10-minute time window (`fire.py:170-200`, #524) because the event does not record dbt's invocation id.

### What dbt 1.12 actually writes for `dbt source freshness`

Verified on the pinned versions with four sources (pass, warn, stale past `error_after`, and the `_dlt_load_id::timestamp` cast from #340):

1. dbt writes `target/sources.json` (schema `sources/v3`) and `manifest.json`. It does **not** write `run_results.json` (`dbt/task/freshness.py:213-217`, `result_path`). So through `_capture_dbt_and_refresh_safe`, a passing freshness run records nothing and still refreshes Rill, and a failing one records a spurious `DbtRunCompleted` with command `source` and zero nodes.
2. Exit code: 0 when every source is pass or warn; 1 when any source is `error` or `runtime error`. dbt's own crashes and usage errors exit 2.
3. `sources.json` carries `unique_id`, `status`, `max_loaded_at`, `snapshotted_at`, `max_loaded_at_time_ago_in_s` and `criteria` for pass, warn and error rows, plus `metadata.invocation_id` and `elapsed_time`. Timestamps are ISO strings with a UTC offset.
4. **A source that hits a runtime error is missing from `sources.json`.** `FreshnessExecutionResultArtifact.from_result` keeps only `SourceFreshnessResult` instances (`dbt/artifacts/schemas/freshness/v3/freshness.py:111-121`), while runtime errors are built as `PartialSourceFreshnessResult` (`dbt/task/freshness.py:80-95`). The schema still defines a `SourceFreshnessRuntimeError` row, but 1.12 never writes it. In the test, the `_dlt_load_id::timestamp` source, which is exactly the #340 dogfooding failure, appeared only in dbt's output and in its log.
5. With `--log-format-file json --log-path <dir>`, dbt writes one JSON object per line to `<dir>/dbt.log`, each with `info.name`, `info.invocation_id` and `info.ts`. `LogFreshnessResult` events carry `data.node_info.unique_id` and `data.status` for every source, including `runtime error`. `RunResultError` events carry `data.node_info.unique_id` and `data.msg`, the full error text (for the cast case: `Runtime Error in source bad_tbl ... Conversion Error: timestamp field value out of range ...`). Terminal output stays plain text, and dbt does not create the project's default `logs/` directory for that invocation.

## Decision

Add `tycoon data transform freshness`. It runs `dbt source freshness` with the same executable, target, profile and profiles-dir resolution as `build`, streams dbt's output, exits with dbt's exit code, and appends one `SourceFreshnessChecked` event to the `events` table. It does not go through `_capture_dbt_and_refresh_safe`: no `DbtRunCompleted`, no manifest capture, no Rill refresh.

### Why the result lives in the `events` payload

- **It is the one table behind the protocol.** Every write through `MetadataBackend` follows the backend when #120 and #129 move run history to MotherDuck. A new observability table would be the twelfth written around the protocol, and would stay in the local file when the rest of history moves.
- **No DDL, so no migration and a safe downgrade.** The row is invisible to 0.1.10 to 0.2.5, which skip unknown types (verified above). A new table or column would need a schema step and a story for older binaries opening the file.
- **The run ledger is built on events** (record 0005). One more event type is something the ledger inherits; a side table is something it would have to absorb.
- **Volume is small:** one row per invocation, roughly 200 bytes per source.
- **Cost, accepted:** ad hoc SQL over per-source verdicts needs `json_extract` on `payload`, and the Rill dashboards cannot read it without an export. When a consumer needs that (the `data status` column, #288), it reads the latest event through `HistoryRepository`, or a Parquet export is derived from the events. Neither is a second write path.

### Event shape

`source_id="dbt"` and `runtime_id="dbt"` match `DbtRunCompleted`, so `data history --tool dbt` includes freshness rows and `--source` hides them, as it does for every dbt row. `"dbt"` is also the key the runtime registry will use.

```python
# src/tycoon/core/events.py  (domain)

FRESHNESS_ERROR_STATUSES = frozenset({"error", "runtime error"})


class SourceFreshnessResult(BaseModel):
    unique_id: str                          # e.g. "source.my_project.raw.orders"
    status: str                             # dbt's verdict: pass, warn, error, runtime error
    max_loaded_at: datetime | None = None   # None for a runtime error
    snapshotted_at: datetime | None = None
    age_seconds: float | None = None        # dbt's max_loaded_at_time_ago_in_s
    error: str | None = None                # dbt's message for a runtime error, whitespace kept

    @property
    def errored(self) -> bool: ...          # status.lower() in FRESHNESS_ERROR_STATUSES

    @property
    def warned(self) -> bool: ...           # status.lower() == "warn"


class SourceFreshnessChecked(BaseEvent):
    event_type: Literal["source_freshness_checked"] = "source_freshness_checked"
    target: str
    select: str | None = None               # the --select passed, so the scope of the check is recorded
    dbt_invocation_id: str | None = None    # from sources.json metadata or the log; None if dbt never got that far
    duration_seconds: float = 0.0
    exit_code: int
    error: str | None = None                # invocation-level only: dbt failed before checking, or the artifact was unreadable
    sources: list[SourceFreshnessResult] = Field(default_factory=list)

    @property
    def failed(self) -> bool: ...           # exit_code != 0 or any source errored

    @property
    def warned(self) -> bool: ...           # not failed and any source warned


Event = Annotated[
    RunStarted | RunCompleted | RunFailed | SchemaSnapshot | DbtRunCompleted | SourceFreshnessChecked,
    Field(discriminator="event_type"),
]
```

Choices, with reasons:

- **`status: str`, not a `Literal`.** A status dbt adds later must not make the whole row fail validation and vanish from history. This repeats the lesson of `no-op` in dbt 1.10 (gh-341, `events.py:46-50`).
- **One event per invocation carrying all sources,** not one event per source. A ledger step maps 1:1 to one event, and the history list shows one row per command the user ran.
- **Per-source errors stay on the source;** `error` on the event is only for failures that are not about a source (unknown target, locked file, unreadable artifact). The summary line is derived when rendering, so the payload holds no duplicated text.
- **`criteria` (warn_after, error_after) is left out** for now. It can be added later as an optional field: older readers ignore it, newer readers default it on older rows.
- **Rule for later fields on this event:** every new field has a default, as `RunCompleted` and `DbtRunCompleted` already do.

### Layers

| Layer | Module | Owns |
|---|---|---|
| domain | `core/events.py` | `SourceFreshnessResult`, `SourceFreshnessChecked`, `FRESHNESS_ERROR_STATUSES`, the union member. No I/O. |
| domain (read model) | `core/history.py` | How a freshness event reads as a run: summary, status, detail. |
| adapter (dbt artifacts) | `observability/dbt_freshness.py` (new), exported from `observability/__init__.py` as that package's docstring requires (`observability/__init__.py:46`) | Reading `sources.json` and dbt's JSON log for one invocation, merging them, building the event. Imports nothing from `tycoon.config`, `typer`, `rich` or `tycoon.commands`. |
| interface | `commands/transform.py` | The `freshness` command: flags, dbt invocation (stays here until the dbt invocation moves to an adapter), opening the backend, printing a summary, the exit code. |
| interface | `commands/history.py` | Rendering freshness rows in the list and in `show`. |

```python
# src/tycoon/observability/dbt_freshness.py  (adapter)

FRESHNESS_LOG_DIR = Path(".tycoon") / "logs" / "dbt-freshness"   # relative to the project root


@dataclass(frozen=True)
class FreshnessArtifacts:
    invocation_id: str | None
    elapsed_seconds: float | None
    results: tuple[SourceFreshnessResult, ...]
    problem: str | None                     # why the artifacts could not be read, if they could not


def read_freshness_artifacts(
    sources_json: Path,
    log_dir: Path,
    *,
    started_at: float,
) -> FreshnessArtifacts: ...


def freshness_event(
    artifacts: FreshnessArtifacts,
    *,
    target: str,
    select: str | None,
    exit_code: int,
    started_at: float,
    finished_at: float,
    output_error: str | None,
) -> SourceFreshnessChecked: ...
```

Rules the adapter implements:

1. `sources.json` counts only if its mtime is at or after `started_at`, the same freshness rule as `transform.py:127-131`. A stale file is treated as absent.
2. The log is read only for lines whose `info.invocation_id` matches this invocation: the id in a fresh `sources.json`, else the id on the last `MainReportVersion` line whose `info.ts` is at or after `started_at`.
3. Rows from `sources.json` win. A source that appears in the log as `LogFreshnessResult` with status `runtime error` and is absent from `sources.json` becomes a row with `status="runtime error"` and `error` set to the `msg` of the matching `RunResultError`. If a later dbt writes runtime errors into the artifact again, the log adds nothing and the merge is a no-op.
4. Read failures (`OSError`, `json.JSONDecodeError`, `pydantic.ValidationError`) are caught by type and reported in `problem`. No bare `except Exception`. The adapter never raises for a bad artifact, because the command must still record that dbt ran and how it exited.
5. `freshness_event` sets `duration_seconds` from `elapsed_seconds` when known, else wall clock. `error` is `output_error` when dbt exited non-zero and no source errored; else `problem` when there is one; else `None`.

### The command

```python
# src/tycoon/commands/transform.py  (interface, PR B)

@app.command()
def freshness(
    target: str | None = _TARGET_OPTION,
    profile: str | None = _PROFILE_OPTION,
    profiles_dir: Path | None = _PROFILES_DIR_OPTION,
    select: str | None = _SELECT_OPTION,     # help text says "source selection syntax (e.g. 'source:raw')"
) -> None:
    """Execute dbt source freshness: check how recently each source was loaded."""
```

Its flags match `build` minus `--full-refresh`, which dbt's freshness command does not take.

Supporting changes in the same file, both forced by the feature:

- **Split `_run_dbt`.** Extract `_invoke_dbt(subcommand: Sequence[str], *, profile, profiles_dir, target, select, full_refresh, extra) -> _DbtInvocation`, where `_DbtInvocation` is a frozen dataclass of `exit_code: int`, `output_tail: list[str]`, `target: str`, `started_at: float`, `finished_at: float`. `_run_dbt` keeps its signature (because `explore.py:228` imports it) and becomes `_invoke_dbt([dbt_cmd], ...)` followed by the existing capture and OSI steps. The argv for `run`, `test`, `build` and `docs` stays byte-identical, including `extra` after the options. `freshness` calls `_invoke_dbt(["source", "freshness"], ..., extra=["--log-format-file", "json", "--log-path", str(root / FRESHNESS_LOG_DIR)])`.
- **Extract `_require_dbt_project() -> Path`** from the four copies of the directory check, so `freshness` does not add a fifth copy. Same message, same exit 1.

The command flow: build the event from the artifacts, with `output_error=_dbt_error_summary([], invocation.output_tail)` (same module, no new cross-module import). Open `DuckDBFileBackend(metadata_db_path(root))` and append the event. Print one summary line. Exit with dbt's code. A write failure is caught as `(duckdb.Error, OSError)` and printed as a dim warning naming the cause and the metadata path. It never changes the exit code, which matches the best-effort contract in `observability/__init__.py:34-36`.

### Exit codes (follow dbt)

| Situation | Exit | Event recorded |
|---|---|---|
| Every source pass or warn | 0 (dbt's) | yes |
| No source has a freshness block, or the selector matched none | 0 (dbt's) | yes, with zero sources |
| Any source `error` (stale past `error_after`) or `runtime error` | 1 (dbt's) | yes |
| dbt crash or usage error | 2 (dbt's) | yes, `sources=[]`, `error` from dbt's output tail |
| dbt not found, or no dbt project directory | 1 (tycoon's existing checks) | no, dbt never started |
| MotherDuck profile with no token (#492) | 1, before dbt starts | no |
| Metadata write fails | dbt's code, unchanged | no; warning with cause |

tycoon never turns a warn into a failure or an error into success. A CI job gates on exactly what dbt decides.

### What `tycoon data history` shows

`core/history.py`:

- `RunSummary` gains `warned: bool = False`, an additive field with a default.
- `RunDetail` gains `freshness: tuple[SourceFreshnessResult, ...] = ()`.
- A freshness event summarises as `run_id=event_id`, `command="source freshness"`, `status="failed" if e.failed else "success"`, `rows_total=len(e.sources)`, `zero_rows=not e.failed and not e.sources`, `warned=e.warned`.
- `list_runs` and `get_run` gain the branch. The detail error is `e.error` if set; else, when dbt exited non-zero, `"dbt exited with code N: X sources in error"`, the same "exited with code" wording as `_dbt_error` (`history.py:61-65`).

`commands/history.py`:

- **List:** Tool `dbt`; Ref `source freshness (<8-char id>)`; Status red cross when failed, yellow `!` when warned or nothing checked (`_status_mark` treats `warned` like `zero_rows`), else green tick. Details: duration, then `N sources` with non-zero counts appended, for example `1.2s · 12 sources · 2 warn · 1 error`, or `nothing checked` in yellow.
- **`show <id>`:** header `dbt source freshness: <id>`, then the existing Source, Status, Started and Duration lines. Status reads `failed`, `success, with N warnings` or `success, but no sources checked`. Then a `Sources` table with columns Source (the `unique_id` without its `source.<project>.` prefix), Status (pass green, warn yellow, error and runtime error red), Max loaded at (local time, as `_fmt_ts` already does), and Age (`_fmt_duration` of `age_seconds`). Each runtime error's message prints under the table as `Error: <source>: <message>`, escaped for Rich.
- `--tool dbt` includes freshness rows. `--source` hides them, as it hides all dbt rows. `--layer` keeps its documented M1 behaviour of listing all dbt invocations (`history.py:192-195`), so freshness rows appear there too. No new filter branch.
- `fire --run <freshness id>` reports `No run found`, which is correct: freshness has no tests. Its reader filters on `dbt_run_completed` (`fire.py:184`).

### How it fits the run-ledger seam (#429)

- When the ledger lands, `BaseEvent` gains `run_id: str | None = None` and a domain `Run`/`RunStep` model groups events by it. `SourceFreshnessChecked` inherits the field with no change to this type and no data migration. The freshness command then passes the run ID it was given (by `run-all` or by itself) to the event constructor.
- One event per invocation is one step. The event records `dbt_invocation_id`, which is what the ledger needs to tie a step to dbt's artifacts and logs. That avoids repeating the time-window guess `fire.py` makes for `DbtRunCompleted` (#524). Adding the same field to `DbtRunCompleted` is ledger work, not this record's.
- Rows written before the ledger have `run_id=None` and display as runs of their own, which is what `HistoryRepository` does today (`run_id=e.event_id`).
- This record deliberately does not add `run_id` now. A field nothing writes or reads would be half-built.

### Departures from the issue text (to state in the PR bodies)

- `--json` is deferred. The event model is already the result schema, so a later `--json` is one interface change plus a published schema, done with the other transform commands when the reporting commands gain `--json`. That needs a follow-up issue.
- The optional freshness column in `data status` and the Rill feed are deferred to the consumer that needs them (#288). They read the latest `SourceFreshnessChecked` through `HistoryRepository`; no new write path.
- The `loaded_at_field` default in `tycoon data analyze` is not in this record (it is scaffolding, separate issue). PR B's docs carry the working expression `to_timestamp(_dlt_load_id::double)` and the note that load-time freshness only shows when tycoon loaded, not when the publisher did.
- "Runs against a DuckLake-attached raw source": tycoon passes nothing DuckLake-specific; dbt and dbt-duckdb do the work. It is a manual check in PR B's description, not a CI test.

## Compatibility

- **Existing projects, `tycoon.yml`, flags:** no change. `freshness` is a new subcommand. `run`, `test`, `build` and `docs` produce the same argv, the same capture and the same output. PR B's refactor of `_run_dbt` is covered by the existing offline e2e tests (`tests/test_templates_e2e.py:125`, `:188`; `tests/test_e2e_demo_arc.py`).
- **Existing `.tycoon/metadata.duckdb`:** no schema change. `CREATE TABLE IF NOT EXISTS` already covers `events`. `data history` output is unchanged until the first freshness run.
- **Upgrade, then downgrade to 0.1.10 to 0.2.5:** freshness rows disappear from `data history`, `fire`, `status` and `layers`, with no error and no effect on other rows. Re-upgrading shows them again. Nothing is rewritten in either direction.
- **Older events in a newer tycoon:** unaffected; no existing event type changes.
- **Newer fields on this event read by 0.2.6:** ignored (pydantic `extra="ignore"`), as long as the rule "every new field has a default" holds.
- **dbt's file log:** a freshness run writes dbt's log to `.tycoon/logs/dbt-freshness/dbt.log` instead of the project's `logs/dbt.log`, because tycoon reads it. dbt's terminal output is unchanged. This applies only to the new command and is documented on its page. `.tycoon/` is already tycoon's state directory.
- **A `dbt` found on `PATH` instead of next to Python** (`_dbt_executable`, `transform.py:46-55`) that predates `--log-format-file` (dbt 1.5) exits 2 with dbt's usage error. tycoon pins 1.12, so this is the fallback path only. The PR notes it.
- **No deprecation is introduced.** Nothing is removed or changes meaning.
- **First version that writes and displays `source_freshness_checked`:** the release that carries PR B, targeted at 0.2.6. PR A and PR B ship in the same release; if B slips, A ships harmlessly in 0.2.6 (nothing writes the event) and the first version becomes 0.2.7. The changelog and release notes name it, and say that older versions skip these rows.

## Slicing

Per `CONTRIBUTING.md` ("An issue requires multiple PRs"), file two sub-issues under #340 and scope each PR title to its sub-issue. Every PR counts `CHANGELOG.md`. (n) marks a new file.

| PR | Title (scope is the sub-issue) | Counted files | Depends on | Ships |
|---|---|---|---|---|
| A | `feat(gh-<A>): record dbt source freshness results as metadata events` | `src/tycoon/core/events.py`, `src/tycoon/core/history.py`, `src/tycoon/observability/dbt_freshness.py` (n), `src/tycoon/observability/__init__.py`, `tests/test_dbt_freshness.py` (n), `tests/test_metadata_contract.py`, `CHANGELOG.md` = **7** | none | No user-visible change; nothing writes the event yet, and no CLI path reaches the new code. Tests: the adapter against inline payloads shaped like dbt 1.12 output (pass, warn, error rows; a runtime error present only in the log; stale `sources.json`; unreadable JSON; log lines from an earlier invocation ignored); event round trip; `HistoryRepository` over a real `DuckDBFileBackend` file seeded with 0.2.5-shaped rows (`DbtRunCompleted` without `exit_code`, `RunCompleted` without `zero_rows`) plus a freshness row, the upgrade case; and a contract test that a row with an unknown `event_type` is skipped while the rest return, which pins the downgrade guarantee and is inherited by the MotherDuck backend in #120. Changelog line under a contributors note, since the event type becomes part of the metadata schema. |
| B | `feat(gh-<B>): add tycoon data transform freshness` | `src/tycoon/commands/transform.py`, `src/tycoon/commands/history.py`, `tests/test_transform_freshness.py` (n), `docs/commands/data/transform.md`, `docs/commands/data/history.md`, `docs/reference/all-commands.md`, `CHANGELOG.md` = **7** | A, and #492 merged into `v0.2.6` | The feature. Two commits: a refactor commit (`_invoke_dbt`, `_require_dbt_project`, no behaviour change) and a feature commit. Tests are `subprocess_e2e`, driving the installed `tycoon` binary as `tests/test_e2e_demo_arc.py` does, with no patches. `init --template csv-import`, ingest, write a `sources.yml` with three tables: one passing on `to_timestamp(_dlt_load_id::double)`, one warning (a literal old `loaded_at_field` with `warn_after` only), one with `_dlt_load_id::timestamp`. Assert exit 1, then `data history` lists `source freshness` and `history show <id>` prints the `Conversion Error` text. Remove the bad table and assert exit 0 with the yellow mark. Run `transform run` first so the history also holds a pre-existing `DbtRunCompleted`, and assert both rows list. Add a case where a MotherDuck profile with no token exits 1 before dbt, written the way #492's test avoids a real token and any `md:` connection. Docs: the new section with the dlt `loaded_at_field` note, the log location, the history rendering, and the `all-commands` entry. `mkdocs build --strict` and `check_docs_publishable.py` run. Closes #340 through its sub-issues. |

**Stack:** A then B, one stack, through `gh stack`. A has no file overlap with any open work and can open now. B waits on #492.

### Rebasing B onto #492

Issue #492 adds a MotherDuck token check before dbt starts, in `commands/transform.py` and `data run-all`'s transform step, using `tycoon.motherduck.require_motherduck_token`. To avoid two branches editing `_run_dbt` at once:

1. B's author may start on top of A, but B is not opened for review until #492 has merged into `v0.2.6`. Then rebase B onto `v0.2.6` (`gh stack` rebases A and B together).
2. Wherever #492 put the check, freshness must pass through it without a second copy. If #492 put it in `_run_dbt` before `_stream_dbt`, the refactor commit moves it into `_invoke_dbt`, so `run`, `test`, `build`, `docs` and `freshness` share it. If #492 put it in each command, or in a helper the commands call, `freshness` calls the same helper.
3. Keep `run_all.py`'s imports (`_capture_dbt_and_refresh_safe`, `_dbt_executable`) and `explore.py`'s `_run_dbt` signature unchanged, so B does not touch either file and stays at 7.
4. The token test in B reuses #492's approach. If #492's test helper lives in a shared fixture, use it rather than copying it.

**After B, in v0.2.7:** 0001's B4 (`transform.py` takes config explicitly) touches the same helpers. `_invoke_dbt` and `_require_dbt_project` reduce the number of places B4 has to change. B4 rebases on B, not the other way round.

**Not in this record:** `--json` (follow-up issue), the `data status` freshness column and `repair`/`data health` (#288), a Rill freshness dashboard, the `analyze` `loaded_at_field` default, moving dbt invocation out of `transform.py` (the dbt adapter work), and `run_id` (the run ledger).

## Ratchets

| Count (grep on `ffa9e31`, patterns as used then; #662 tracks the ratchets now) | Effect |
|---|---|
| `config_singleton_imports` | unchanged. `transform.py` and `history.py` already import it; the adapter must not. |
| Lines dereferencing the singleton in `transform.py` (23 today) | down. `_require_dbt_project` turns 8 dereferences in the four checks into 2; `freshness` adds 1 (`config.root` for the metadata and log paths). Net -5. |
| `duckdb_connect_in_commands` | unchanged at 15. The event goes through `DuckDBFileBackend`. |
| `bare_except_exception` | unchanged. New code catches `OSError`, `json.JSONDecodeError`, `ValidationError`, `duckdb.Error` by name. The two existing blocks in `_capture_dbt_and_refresh_safe` are not touched. |
| `exits_in_src` | down by 2 in B. Four `raise typer.Exit(1)` become one in `_require_dbt_project`; `freshness` adds one `raise typer.Exit(rc)`. |
| Private cross-module imports | unchanged. `freshness` uses `_dbt_error_summary` and `_invoke_dbt` from its own module; A's adapter imports only domain types. |
| Function-local imports | unchanged. New code imports at module level (domain to adapter to interface; no cycle). |
| `patches_of_tycoon_internals` | unchanged. A uses real files and a real backend; B is subprocess-driven. |
| Metadata tables written outside `MetadataBackend` | unchanged at 11; freshness goes through the protocol. |
| Type errors | new modules fully annotated, no `type: ignore`. No checker gates CI yet, so this is reviewed, not measured. |

## Alternatives rejected

- **A `source_freshness` table in `observability/store.py`:** typed columns and easy SQL, but it is the twelfth table written around `MetadataBackend`. It would not follow `metadata.backend` to MotherDuck (#120, #129), would need DDL that older binaries meet unprepared, and the ledger would have to absorb it later.
- **One event per source:** turns one command into N history rows, and the ledger would group them back. The invocation is the unit of work.
- **The `snapshots` table for "latest verdict per source":** loses history, and the latest verdict is a read over events when `data status` needs it.
- **Running freshness through `_run_dbt` and `_capture_dbt_and_refresh_safe`:** dbt writes no `run_results.json`, so success records nothing, failure records a spurious `DbtRunCompleted` with command `source`, and Rill refreshes for no reason. The argv shape is also wrong for a two-word subcommand.
- **`sources.json` only:** simplest, but on the pinned dbt it silently drops every runtime error, the exact failure #340 was filed for. History would say "failed, exit 1" with no cause, and a failure must name its cause.
- **Scraping dbt's terminal output for runtime errors:** tycoon asks machine consumers never to scrape terminal output, and holds itself to the same rule. dbt's JSON log is upstream's structured interface for the same facts.
- **Writing JSON into the project's `logs/dbt.log`** (`--log-format-file json` without `--log-path`): mixes JSON and text lines in a file the user reads.
- **A temporary log directory:** the user would lose dbt's file log for freshness runs. A stable directory under `.tycoon/` keeps it, and dbt rotates it.
- **dbt's programmatic `dbtRunner` in process:** returns every node result including runtime errors, with no files to read. But it would make this the one command that runs dbt differently from the rest, and the in-process versus subprocess choice belongs to the dbt adapter work, made once for all commands. Revisit there.
- **Moving the dbt invocation into an adapter now:** that is the dbt adapter work. Pulled by the runtime registry and bring-your-own pipelines, it would push B past the cap and collide with #492.
- **`--json` in B:** possible in one more file, but the transform commands should gain it together with a published schema. A lone `--json` on one subcommand sets an ad hoc shape.

## Upstream follow-up

Check dbt-core's tracker for "runtime error missing from sources.json" (the artifact schema still defines `SourceFreshnessRuntimeError`) and link it, or open it, from PR A. When the pin moves to a dbt that writes those rows, the log merge becomes a no-op. A removal issue can then drop the log read and the `--log-path` flag, with a changelog note that freshness runs go back to `logs/dbt.log`.

## Deviations from repo conventions

1. **Artifact parsing outside the command module (A, B).** In `commands/transform.py`, dbt's `run_results.json` is read and events are built inside the command (`_capture_dbt_and_refresh_safe`). This change puts the `sources.json` and log parsing in `src/tycoon/observability/dbt_freshness.py`, which imports no config, Typer or Rich, and leaves the command to invoke dbt, write the event and print. The parser can be tested against plain files without a CLI runner or a patched config, and a later `--json` output or library call can reuse it. Cost: one more module, exported from `tycoon.observability` like its siblings.
2. **Recording failures are reported, not swallowed (B, review comment on the lines).** The surrounding capture code uses `except Exception: pass`. The freshness command catches `duckdb.Error` and `OSError` around the metadata write and prints a one-line warning with the cause and the metadata path, still exiting with dbt's code. A locked or unwritable `.tycoon/metadata.duckdb` otherwise leaves the user with a run missing from `data history` and no explanation. Cost: one dim line on stderr in a rare case.
3. **dbt's file log is redirected for this command (B).** Other transform commands leave dbt's logging alone. `freshness` passes `--log-format-file json --log-path .tycoon/logs/dbt-freshness`, because dbt 1.12 leaves sources that hit a runtime error out of `target/sources.json` (`FreshnessExecutionResultArtifact.from_result` keeps only completed results), and its JSON log is the only structured record of which source failed and why. Without it, the `_dlt_load_id::timestamp` failure that motivated #340 would be recorded as "exit 1" with no cause. Terminal output is unchanged. Cost: freshness runs are absent from `logs/dbt.log`, which the command's docs page states. Removal is tied to the upstream fix.

## Decisions that needed the maintainer's sign-off

1. **Metadata schema surface:** a new event type, `source_freshness_checked`, in `events`. Additive, but it becomes part of the documented metadata schema.
2. **Release scope:** A and B into v0.2.6 (due 2026-12-11) depends on #492 merging first. Recommendation: open A now; if #492 has not merged by 2026-12-08, move B and #340 to v0.2.7 rather than rebasing in the final days.
3. **dbt log location for this command** (deviation 3), user-visible for anyone who reads `logs/dbt.log`.
