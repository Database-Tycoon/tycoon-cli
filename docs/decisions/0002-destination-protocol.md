# 0002: One destination path, then a Destination protocol with DuckDB and MotherDuck

- **Status:** Accepted with Amendment 1 (amendment accepted 2026-12-03). Original text accepted 2026-12-03 by the maintainer. Timing: PRs 1 and 2 (error base and cycle fix; NYC pipelines on raw_destination) start in v0.2.6; PR 3 (#110) may follow if review allows; #118 and PRs 5a/5b in v0.2.7. Amendment 2 (four new Destination methods, `run_user_sql`, `DestinationQueryFailed`) accepted 2026-12-12 through record 0010.
- **Date:** 2026-12-03
- **Issues:** #110 (T4-2), #118 (T6-1), parent #429 Phase 1; relates to #491, #430 (closed), #111, #116
- **Read against:** `origin/v0.2.6` at `ffa9e31`

## Context

The raw database is reached three different ways today, and none of them is a seam tycoon's own commands can use.

1. **The dlt destination.** `src/tycoon/ingestion/destination.py` (46 lines) is one function, `raw_destination(target: str | Path) -> dlt Destination`. It returns `dlt.destinations.duckdb(text)` for a path (line 29) and `dlt.destinations.motherduck(...)` for an `md:` or `motherduck:` target (line 46), after a token check (line 30) and a pyarrow check (line 38). It is used by `runner.run_source` (runner.py:787) and by every shim template in `ingestion/source_manager.py` (`_SHIMS`, lines 93, 117, 142, 164 and on). Those shims are written into user directories (`~/.tycoon/sources/` or `<project>/.tycoon/sources/`), so `from tycoon.ingestion.destination import raw_destination` is code that lives on users' disks, not only in our repo.
2. **Three hardcoded pipelines.** `mta_pipeline.py:99`, `mta_bus_speeds_pipeline.py:97` and `nyc_dot_pipeline.py:99` build `dlt.destinations.duckdb(str(raw_db_path))` themselves. `run_source` keeps them local-only with an explicit guard (runner.py:744 to 748).
3. **Direct DuckDB introspection.** `data analyze` (`commands/explore.py:115` and `:255`) and the post-run staging auto-scaffold (`commands/sources.py:912`) refuse an `md:` raw database outright, then call `cfg.raw_db`, `.exists()` and `utils/duckdb_utils.get_tables(path)`. `scaffolding/dbt_generator.generate_staging_models` opens the file itself with `duckdb.connect(str(raw_db_path), read_only=True)` twice (dbt_generator.py:208 and :235). `TycoonConfig.raw_db` (config.py:207) exits the process on a MotherDuck target.

There is an import cycle: `ingestion/destination.py` imports `IngestionError` from `ingestion/runner.py` inside the function (lines 31 and 39), and `runner.py` imports `raw_destination` at module level (line 26). `IngestionError` is one of six ad hoc `RuntimeError` subclasses; there is no shared error base.

Token handling: `raw_destination` already calls `tycoon.motherduck.has_motherduck_token`, the rule #491 makes canonical. `tycoon/motherduck.py` imports `typer` and `tycoon.utils.console` at module level because `require_motherduck_token` raises `typer.Exit` (line 62).

Release pressure: the v0.2.6 milestone is due 2026-12-11 with 26 open issues and was projected on 2026-12-03 to slip by about 36 days. There is no release over the last two weeks of 2026; v0.2.7 is due 2027-01-01.

## Decision

`raw_destination` stays as the stable entry point for dlt, and becomes a thin call into a `Destination` object built from the resolved target string. Every pipeline, including the three legacy ones, goes through it. The same `Destination` object serves tycoon's own read-only introspection, so `data analyze` and the auto-scaffold work on MotherDuck without a second dispatch on the `md:` prefix.

### Layers

| Layer | Module | Owns |
|---|---|---|
| domain | `src/tycoon/core/errors.py` (new) | `TycoonError` base and the subclasses below. No I/O. |
| domain | `src/tycoon/core/destination.py` (new) | `Destination` protocol, `DestinationKind`, `TableRef`, `ColumnRef`. Imports no `duckdb`, no `dlt` at runtime (the dlt type only under `TYPE_CHECKING`), nothing from `tycoon.config`. Matches `core/metadata.py`. |
| adapters | `src/tycoon/destinations/__init__.py` (new) | `build_destination()`, the one dispatch on `is_motherduck()`. |
| adapters | `src/tycoon/destinations/duckdb.py` (new) | `DuckDBDestination`. The only module allowed to call `dlt.destinations.duckdb`. |
| adapters | `src/tycoon/destinations/motherduck.py` (new) | `MotherDuckDestination`. The only module allowed to call `dlt.destinations.motherduck`. Owns the pyarrow check and the "database does not exist" explanation. |
| ingestion (adapter-side facade, kept for generated shims) | `src/tycoon/ingestion/destination.py` | `raw_destination()`, reduced to: build, call `dlt_destination()`, map `DestinationError` to `IngestionError`. |
| service stand-in | `src/tycoon/scaffolding/dbt_generator.py` | Which tables are worth scaffolding (drops `_dlt_*`, `__` nested, leading `_`). That filter is a product decision, so it stays out of the adapter. |
| interfaces | `commands/explore.py`, `commands/sources.py` | Build the destination from `cfg.raw_target`, call `require_motherduck_token` at the edge as `db.py` and `semantics.py` already do, format results, map errors to exit codes. |

Adapters never import `tycoon.config` (it builds the singleton on import) and never put the raw target into an error message. Interfaces apply `redact_secrets` / `display_target` as they do today.

### Interfaces

```python
# src/tycoon/core/errors.py  (domain)
class TycoonError(RuntimeError):
    code: ClassVar[str] = "tycoon_error"
    def __init__(self, message: str, *, fix: str | None = None) -> None: ...
    message: str
    fix: str | None            # str(exc) == message, unchanged output

class IngestionError(TycoonError):            code = "ingestion_failed"
class DestinationError(TycoonError):          code = "destination_error"
class DestinationUnavailable(DestinationError): code = "destination_unavailable"
class MotherDuckTokenMissing(DestinationUnavailable): code = "motherduck_token_missing"
class MissingExtra(DestinationError):         code = "missing_extra"   # pyarrow for MotherDuck loads
```

`TycoonError` subclasses `RuntimeError` so every existing `except RuntimeError` and `isinstance(exc, IngestionError)` keeps matching. `tycoon.ingestion.runner.IngestionError` stays importable and is the same class object.

```python
# src/tycoon/core/destination.py  (domain)
DestinationKind = Literal["duckdb", "motherduck"]

class TableRef(BaseModel, frozen=True):
    schema_name: str
    name: str

class ColumnRef(BaseModel, frozen=True):
    name: str
    data_type: str

@runtime_checkable
class Destination(Protocol):
    @property
    def kind(self) -> DestinationKind: ...
    @property
    def target(self) -> str: ...                       # as resolved; callers redact before printing
    def ping(self) -> bool: ...                         # never raises, never opens a browser sign-in
    def list_tables(self, schema_name: str | None = None) -> list[TableRef]: ...
    def list_columns(self, schema_name: str, table_name: str) -> list[ColumnRef]: ...
    def dlt_destination(self) -> DltDestination: ...    # raises DestinationError
```

```python
# src/tycoon/destinations/__init__.py  (adapters)
def build_destination(target: str | Path) -> Destination: ...

# src/tycoon/destinations/duckdb.py
class DuckDBDestination:
    def __init__(self, path: Path) -> None: ...
    # ping: path.is_file()
    # list_tables / list_columns: read_only connection, information_schema,
    #   excluding information_schema and pg_catalog; missing file raises
    #   DestinationUnavailable
    # dlt_destination: dlt.destinations.duckdb(str(path))  (same string as today)

# src/tycoon/destinations/motherduck.py
class MotherDuckDestination:
    def __init__(self, target: str) -> None: ...        # "md:x" or "motherduck:x"; normalised to md: for dlt
    # ping: False without connecting when has_motherduck_token() is False;
    #   otherwise connect, SELECT 1, close; duckdb.Error -> False
    # list_tables / list_columns: token check first (MotherDuckTokenMissing with
    #   tycoon.motherduck.missing_token_message), no read_only (DuckDB refuses it
    #   for md:; write protection comes from the token's scope, as data query
    #   documents), scoped to table_catalog = current_database() as data schema does
    # dlt_destination: token check, pyarrow check (MissingExtra), then
    #   dlt.destinations.motherduck(MOTHERDUCK_PREFIX + name)
def explain_missing_database(exc: BaseException) -> DestinationUnavailable | None: ...
```

```python
# src/tycoon/ingestion/destination.py  (kept, signature frozen)
def raw_destination(target: str | Path) -> DltDestination:
    try:
        return build_destination(target).dlt_destination()
    except DestinationError as exc:
        raise IngestionError(exc.message, fix=exc.fix) from exc
```

```python
# src/tycoon/scaffolding/dbt_generator.py
def generate_staging_models(
    raw_db_path: Path | Destination,   # a Path is wrapped in DuckDBDestination
    schema_name: str, source_name: str, output_dir: Path, *, force: bool = False,
) -> GenerateResult: ...

# src/tycoon/utils/duckdb_utils.py
def get_tables(db_path: Path) -> list[tuple[str, str]]: ...  # thin call into DuckDBDestination;
                                                             # missing file or DestinationError -> [] as today
```

### Departures from the issue text (to state in the PR bodies)

- #110 specifies `read(query: str) -> list[dict]`. Dropped. A free-form SQL method lets every caller keep writing raw SQL against the raw database, which is the pattern this seam exists to remove. `list_columns` covers the one consumer that needed it (`generate_staging_models`). A method is added when a second consumer needs one, not before.
- #110 has `introspect()` skip `_` and `__` tables. That filter moves to `dbt_generator`, because "which tables deserve a staging model" is scaffolding policy; `data schema` and others want every table.
- #110 has `build_destination(target, project_root)`. `project_root` is dropped: `cfg.raw_target` and `cfg.warehouse_target` are already resolved, and a second resolution path would drift.
- #110 has `id() -> str`. It becomes `kind: DestinationKind`, a `Literal` so a type checker catches a misspelled branch.
- #118 accepts a bare `"my_db"`. Dropped. `build_destination` never produces one, and a third spelling is one more thing `is_motherduck` would have to agree with.

## Compatibility

No `tycoon.yml` key, flag, value or metadata column is added or changed. No new value exists for an older tycoon to misread, so there is no "first version that understands" to name for config. The first version where `data analyze` and the auto-scaffold accept an `md:` raw database is whichever release carries PR 5b (target v0.2.7, see Slicing); older tycoon versions keep the existing one-line refusal.

What an upgrading user sees:

- **Local DuckDB project (every project created by 0.1.x or 0.2.x with default settings).** Identical behaviour. `DuckDBDestination.dlt_destination()` passes the same `str(path)` to `dlt.destinations.duckdb` that `raw_destination` and the legacy modules pass today. `data analyze` prints the same "Raw database not found at ..." text and generates the same files. `get_tables` returns the same pairs and still returns `[]` on a missing file or a DuckDB error. Each PR that touches these paths carries an upgrade test: a 0.2.x-shaped `tycoon.yml` with `database.raw: data/raw.duckdb` and a raw file already loaded, asserting the same output and file set.
- **Generated shims on disk.** `from tycoon.ingestion.destination import raw_destination` and its `(target: str | Path)` signature are frozen and treated as public surface. Shims written before #430 that hardcode `dlt.destinations.duckdb` keep working locally; on a MotherDuck target they still hit the existing refusal at runner.py:946. Nothing asks the user to regenerate a shim.
- **Python importers.** `tycoon.ingestion.runner.IngestionError` stays, same class. `generate_staging_models(raw_db_path=Path(...))` keeps working.
- **MotherDuck raw project (possible since v0.2.5).** Ingestion error messages for a missing token or missing pyarrow are byte-for-byte the same, still raised as `IngestionError`. Two things change, both from refusal to working, and both go in the changelog and release notes:
  - `tycoon data analyze` on an `md:` raw database lists and scaffolds instead of exiting 1. `analyze --rill` still refuses up front, before any dbt file is written, because the Rill generator reads a local file.
  - After `data sources run` on an `md:` raw database, the auto-scaffold now writes staging models where it used to print a skip line. This is the behaviour local projects have always had, it only fires when no staging model references the source, and the existing opt-outs (`--no-scaffold`, `transform.auto_scaffold: false`) apply. The info line it prints names both opt-outs.
- **No deprecation is introduced.** Nothing is removed, so the one-minor-release warning rule is not triggered. Removing the `Path` form of `generate_staging_models` or the `runner.IngestionError` re-export later would need it.

## Token handling and #491

This record adds no token rule. Both adapters and the edge checks use `tycoon.motherduck.has_motherduck_token` and `missing_token_message`, which already exist on v0.2.6 and which #491 makes the single source. So PR 4 does not wait for #491 to merge, and #491 does not wait for this work. The file sets do not overlap: #491 touches `commands/doctor.py`, `commands/transform.py`, `tycoon_city/export/build.py` and their tests; this record touches none of them.

One request goes to #491 rather than being done here, to avoid two PRs editing `tycoon/motherduck.py`: split the pure predicate (`has_motherduck_token`, `missing_token_message`) from the interface helper (`require_motherduck_token`, which raises `typer.Exit`), or make the `typer` and console imports lazy. Until then, importing the predicate from an adapter pulls `typer` into the adapter layer. That is tolerated now and becomes a violation when the `import-linter` contracts land. If #491 closes without the split, open a follow-up issue for it.

## Slicing

Every PR counts `CHANGELOG.md`. Files marked (n) are new. Each is shippable alone: CI green, no half-built feature reachable from the CLI.

| PR | Issue / title scope | Counted files | Depends on | Ships |
|---|---|---|---|---|
| 1 | `refactor(gh-110)`: typed error base, break the destination/runner cycle | `core/errors.py` (n), `ingestion/runner.py`, `ingestion/destination.py`, `tests/test_core_errors.py` (n), `CHANGELOG.md` = 5 | none | No behaviour change. Removes two function-local imports and the cycle. Test: importing `tycoon.ingestion.destination` in a fresh interpreter does not import `runner`; `runner.IngestionError is core.errors.IngestionError`. |
| 2 | `refactor(gh-110)`: legacy NYC pipelines use `raw_destination` | `mta_pipeline.py`, `mta_bus_speeds_pipeline.py`, `nyc_dot_pipeline.py`, `tests/test_ingestion.py`, `CHANGELOG.md` = 5 | none | No behaviour change. The runner's local-only guard for these pipelines stays (lifting it is a new feature nobody has asked for). |
| 3 | `feat(gh-110)`: `Destination` protocol, `DuckDBDestination`, `build_destination` | `core/destination.py` (n), `destinations/__init__.py` (n), `destinations/duckdb.py` (n), `ingestion/destination.py`, `utils/duckdb_utils.py`, `tests/test_destinations.py` (n), `CHANGELOG.md` = 7 | 1 and 2 | Live from day one, not dead code: `raw_destination`'s local branch and `get_tables` both route through `DuckDBDestination`. The MotherDuck branch of `raw_destination` stays as is until PR 4. Adds a source-scan test that `dlt.destinations.duckdb(` appears only in `destinations/duckdb.py` (needs PR 2 merged). Closes #110. |
| 4 | `feat(gh-118)`: `MotherDuckDestination`; `raw_destination` is a facade | `destinations/motherduck.py` (n), `destinations/__init__.py`, `ingestion/destination.py`, `tests/test_destinations.py`, `tests/test_motherduck_destination.py`, `tests/test_raw_post_load_guards.py`, `CHANGELOG.md` = 7 | 3 | No user-visible change; MotherDuck ingestion messages identical. The two test files only move the pyarrow patch target into the adapter (same count). Extends the source-scan test to `dlt.destinations.motherduck(`. |
| 5a | `refactor(gh-118)`: `generate_staging_models` reads through a `Destination` | `scaffolding/dbt_generator.py`, `tests/test_explore.py` or the generator's existing test file, `CHANGELOG.md` = 3 | 3 | No behaviour change. Removes both `duckdb.connect` calls from the generator. Can be reviewed in parallel with PR 4. |
| 5b | `feat(gh-118)`: `data analyze` and the auto-scaffold work on a MotherDuck raw database | `commands/explore.py`, `commands/sources.py`, `destinations/motherduck.py` (`explain_missing_database`), `ingestion/runner.py` (calls it instead of its own regex), `tests/test_analyze_destination.py` (n), `tests/test_raw_post_load_guards.py` (the #430 skip test flips), `CHANGELOG.md` = 7 | 4 and 5a | The user-visible feature. Tests: local upgrade case unchanged, `md:` case with `duckdb.connect` faked at the boundary (the existing `_never_reach_motherduck` guard stays), `--rill` on `md:` refuses before writing. Manual check through the token-gated e2e job (#437) before merge, including that dbt compiles the generated `source('raw', ...)` against a MotherDuck profile. Closes #118. |

Stacks: PR 1 and PR 2 are independent and can be opened in parallel. PR 3 stacks on both. PR 4 and PR 5a each stack on PR 3 and are independent of each other. PR 5b stacks on PR 4 and PR 5a. Use `gh stack` for the PR 3 to PR 5b chain.

If PR 5b runs over the cap during review, split the runner change and `explain_missing_database` out ahead of it (3 files).

**What can realistically land by 2026-12-11:** PR 1 and PR 2 (small, no behaviour change, independent), and PR 3 if review turns around within two days of opening. That closes #110 in v0.2.6. **v0.2.7 (due 2027-01-01):** PR 4, 5a and 5b, closing #118. Recommendation for the maintainer: move #118 to the v0.2.7 milestone now and update the roadmap line that puts both #110 and #118 in v0.2.6; #434 (legacy capture through the metadata backend) is also slated for v0.2.7 and does not overlap these files. Shipping 5b in the last days before 2026-12-11 is the wrong trade: it is the only user-visible step and it needs a real MotherDuck run.

Not in this record: OSI scaffolding on MotherDuck (#298), Rill on MotherDuck, `--json` for `data analyze`, moving the analyze flow into a services module (that follows the vertical-slice pattern once it exists), lifting the legacy pipelines' local-only guard, and the runtime registry (#111), which will call `raw_destination` or `build_destination` unchanged.

## Ratchets

| Count | Effect |
|---|---|
| `dlt.destinations.duckdb` / `.motherduck` call sites outside `destinations/` | 5 to 0 (proposed new ratchet, enforced by the source-scan test from PR 3) |
| Import cycles in `ingestion/` | 1 to 0 (PR 1) |
| Function-local imports | down by 2 (PR 1) |
| `duckdb_connect_in_commands` | unchanged at 15; PRs 5a and 5b add none to `commands/` |
| `duckdb.connect` outside adapters | down by 3 (`dbt_generator` x2, `get_tables`), moved into `destinations/` |
| `config_singleton_imports` | unchanged; adapters must not import `tycoon.config`, and no PR adds a reader |
| `exits_in_src` | down by 1 net in PR 5b (two MotherDuck refusals in `explore.py` go, one `--rill` refusal comes) |
| `bare_except_exception` | unchanged; adapters catch `duckdb.Error` only |
| `patches_of_tycoon_internals` | unchanged in PR 4 (five `_has_pyarrow` patches move target, none added); new tests patch only `duckdb.connect` and the environment |
| Type errors | new modules written to pass a strict checker; no checker gates CI yet, so this is reviewed, not measured |

## Alternatives rejected

- **Introspect through dlt instead of DuckDB.** dlt's stored schema (`pipeline.default_schema`) lists tables and columns without a connection, and its `sql_client` works for both destinations. Rejected for introspection: `analyze` must describe what is in the database, including tables loaded before per-project dlt state (gh-394) or by hand, and constructing a named pipeline only to read a schema couples analyze to pipeline naming. The protocol keeps this open: an adapter can switch its internals to dlt's dataset access later without touching callers. For loading, we do reuse upstream fully: both adapters return dlt's own destination classes.
- **Two protocols, one for loading and one for inspection.** Two factories would dispatch on the same prefix, which is the duplication this record removes.
- **Additive-only #110 with no consumer,** as the issue states. Rejected: routing `raw_destination`'s local branch and `get_tables` through it costs two files and proves the seam against real behaviour instead of leaving it unused for a release.
- **Delete `raw_destination` and point the shim templates at `build_destination`.** Breaks every shim already written to users' disks. The facade is five lines.
- **A `raw_destination()` method on `TycoonConfig`.** Config would import adapters, inverting the layering, and it would add readers of the singleton.
- **Do the `tycoon.motherduck` split here.** It collides with #491 on the same file in the same release.

## Deviations from repo conventions

- CONTRIBUTING.md ("Code conventions") says to avoid backwards-compat shims and delete aggressively. These PRs keep `raw_destination` with its current signature, keep `IngestionError` importable from `tycoon.ingestion.runner`, and keep `generate_staging_models` accepting a `Path`. `raw_destination` is imported by source shims that `tycoon data sources add` has already written into users' `~/.tycoon/sources/` and `<project>/.tycoon/sources/` directories; removing or renaming it would make `tycoon data sources run` fail with an `ImportError` on the next upgrade, with no migration path short of deleting and re-adding each source. The other two keep the change free of churn in callers and tests. Cost: a five-line facade, one re-export and one `isinstance` branch, each covered by a test.
- Surrounding code defines each error as a standalone `RuntimeError` subclass in the module that raises it (six today, for example `runner.IngestionError`, `pipeline_state.StateCarryOverError`). PR 1 adds a shared `TycoonError` base in `core/errors.py` with a stable `code` and an optional `fix`, and moves `IngestionError` onto it. Reason: the destination module and the runner both need the error, and defining it in the runner is what creates the import cycle at `ingestion/destination.py:31`. A shared base also lets a later `--json` output report a stable error code instead of message text. Cost: one small module; `str(exc)` and `isinstance` behaviour are unchanged.
- #110 and #118 specify a `read(query)` method, a dlt-table filter inside `introspect()`, a `project_root` argument and bare-name MotherDuck targets. The PRs depart from each, for the reasons under "Departures from the issue text" above; each PR body repeats the relevant one.

## Amendment 1 (2026-12-03)

- **Status:** Accepted 2026-12-03 by the maintainer (go-ahead on #616). Record 0002 stays Accepted. Where it conflicts with the sections above, this section wins.
- **Read against:** `origin/v0.2.6` at `dace74d`; draft PR #561 (gh-552); PR #574 (gh-564, branch `feat/gh-110-destination-protocol` at `c8dcf1d`); PR #573 (gh-565).

### Clash

Two PRs define a public class with the same name and different contracts.

| | Draft PR #561 (gh-552) | Record 0002, Interfaces |
|---|---|---|
| Home | `src/tycoon/core/motherduck.py` (new, stdlib-only) | `src/tycoon/core/errors.py` |
| Parent | `RuntimeError` | `DestinationUnavailable` |
| Constructor | `MotherDuckTokenMissing(target: str)`; sets `.target` (query dropped), `.message = missing_token_message(target)`, `.fix = MISSING_TOKEN_FIX` | `(message, *, fix=)` |

`core/errors.py` arrives with #574 and holds only `TycoonError` and `IngestionError`. `DestinationUnavailable` arrives with #110 (record PR 3). Shipping both classes would give `except MotherDuckTokenMissing` two meanings depending on the import line, which is a silent bug for any caller.

A second, smaller drift: record 0002 specifies `TycoonError.__init__(message, *, fix=None)`. #574 ships `TycoonError.__init__(*args, fix=None)` so that `IngestionError` keeps `RuntimeError`'s constructor (commit `c8dcf1d`). #574's signature is the one that holds; the Interfaces block above is superseded on that point.

### Decision

One class, one home, one constructor:

```python
# src/tycoon/core/motherduck.py  (domain; stdlib plus tycoon.core.errors only)
class MotherDuckTokenMissing(DestinationUnavailable):   # final parent; see "Reparenting"
    code: ClassVar[str] = "motherduck_token_missing"
    def __init__(self, target: str) -> None:
        # super().__init__(missing_token_message(target), fix=MISSING_TOKEN_FIX)
        # self.target = target with its query part dropped
    target: str
    message: str      # == str(exc) == missing_token_message(target)
    fix: str          # == MISSING_TOKEN_FIX
```

- **Home is `tycoon.core.motherduck`**, not `core/errors.py`. The message and fix are derived from the token rule that lives in that module, so the error lives beside it. `core/errors.py` does not define or re-export it: a re-export would need `core/errors.py` to import `core/motherduck.py`, which imports `core/errors.py`, a cycle.
- **Constructor is `(target)`,** as #561 has it. Every raiser holds a target, not a message; deriving the message inside the class means no call site can drift from `missing_token_message`, and the query part (where a token can sit) is dropped in one place. Under #574's base it calls `TycoonError.__init__(message, fix=...)`, so `str(exc)`, `.message` and `.fix` are the same values #561 produces today.
- **The parent changes, nothing else does.** `RuntimeError` to `TycoonError` to `DestinationUnavailable` only narrows the class within `RuntimeError`, so every `except RuntimeError` and every existing `isinstance` keeps matching.
- `core/errors.py` stays stdlib-only. #110 adds `DestinationError`, `DestinationUnavailable` and `MissingExtra` there as plain classes, and removes the `MotherDuckTokenMissing` line from its plan.

### Reparenting: who does it

The final parent needs both #561 (the class) and #110 (`DestinationUnavailable`). #110 is at the 8-file cap (see "Count corrections"), so it never touches `core/motherduck.py`. #616 stacks on #110 and imports from #561, so it always lands after both.

| Merge order | Who reparents | Extra counted files |
|---|---|---|
| #561 merges after #110 | #561 itself, onto `DestinationUnavailable` | 0 (it adds the file) |
| #561 merges after #574 but before #110 | #561 parents on `TycoonError` (adds `code`); #616 moves it to `DestinationUnavailable` | #616: +1 (`core/motherduck.py`) |
| #561 merges before #574 | #561 keeps `RuntimeError`; #616 moves it to `DestinationUnavailable` | #616: +1 |

In every order the class reaches `DestinationUnavailable` no later than #616, which is the first PR that raises it from an adapter. #616 now hard-depends on #561 as well as #110. If #561 stalls, #616 waits; it does not define a stand-in.

### #561's stdlib-only test

The property holds: `core/errors.py` (as in #574) imports only `__future__` and `typing`, so `import tycoon.core.motherduck` still loads no third-party module and none of `tycoon.config`, `typer`, `rich`, `pydantic`.

The test as written in #561 would fail after reparenting. `TestCoreModule.test_import_loads_only_the_standard_library` allows `own = {"tycoon", "tycoon.core", "tycoon.core.motherduck"}` and treats any other loaded module whose top level is not in `sys.stdlib_module_names` as third-party; `tycoon.core.errors` would trip it. Request to #561 while it is still a draft: add `"tycoon.core.errors"` to `own` now (harmless while it is not loaded). Then no later reparenting PR edits `tests/test_motherduck_token.py`, which keeps #616 at 8 files. #616 adds one assertion to `tests/test_destinations.py` (already in its set): `isinstance(MotherDuckTokenMissing("md:x"), DestinationUnavailable)` and `.code == "motherduck_token_missing"`.

### Where adapters import from

Adapters (`destinations/__init__.py`, `destinations/motherduck.py`) import `is_motherduck`, `has_motherduck_token`, `missing_token_message`, `MOTHERDUCK_PREFIX` and `MotherDuckTokenMissing` from `tycoon.core.motherduck`. Never from `tycoon.motherduck` (imports `typer` and the console), `tycoon.project` (pydantic, yaml) or `tycoon.config` (builds the singleton on import). `require_motherduck_token` stays in `tycoon.motherduck` and is called only by interfaces.

This replaces the "One request goes to #491" paragraph under "Token handling and #491": #561 (gh-552) performs the predicate/interface split, so the adapter layer no longer pulls in `typer`, and no follow-up issue is needed for it. #110 lands before or after #561; if before, `build_destination` imports `is_motherduck` from `tycoon.project` (the same object once #561 re-exports it), and #616 switches that import to `tycoon.core.motherduck` in a file already in its set.

### Ingestion message stays byte-for-byte

The class's message (`No MotherDuck token for md:x: export MOTHERDUCK_TOKEN and run again.`) differs from the text `raw_destination` raises today ("database.raw is MotherDuck, but MOTHERDUCK_TOKEN is not set in the environment. ..."). The Compatibility section promises the ingestion text is unchanged, so in #616 the facade maps this one error explicitly, before the general branch:

```python
# src/tycoon/ingestion/destination.py  (#616)
try:
    return build_destination(target).dlt_destination()
except MotherDuckTokenMissing as exc:
    raise IngestionError(RAW_TOKEN_MESSAGE, fix=exc.fix) from exc   # today's text, moved to a constant
except DestinationError as exc:
    raise IngestionError(exc.message, fix=exc.fix) from exc
```

`str(exc)` for a user is unchanged; `IngestionError.fix` gains a value where it was `None`, which is additive.

### Compatibility

No `tycoon.yml` key, flag, value or metadata column changes. `MotherDuckTokenMissing` has never shipped in a release, so there is no old import path to keep; its first release carries the single definition. The first version that exposes it is v0.2.6 if #561 lands there. Existing `tycoon.config`, `tycoon.project` and `tycoon.motherduck` names keep resolving to the same objects (#561's `test_existing_import_paths_still_resolve`).

### Issue mapping and milestone

Record PRs map to issues and PRs as follows. The maintainer chose to keep #118 in v0.2.6, which overrides the "What can realistically land by 2026-12-11" recommendation above to move it to v0.2.7.

| Record PR | Issue | PR | Milestone |
|---|---|---|---|
| 1 | gh-564 | #574 | v0.2.6 |
| 2 | gh-565 | #573 | v0.2.6 |
| 3 | gh-110 | in progress on `feat/gh-110-destination-protocol` | v0.2.6 |
| (new, prerequisite of 4) | gh-552 | #561 (draft) | v0.2.6 |
| 4 | #616 (child of #118) | not opened | v0.2.6 |
| 5a | #617 (child of #118) | not opened | v0.2.6 |
| 5b | #618 (child of #118) | not opened | v0.2.6 |

Issue #118 closes when #618 merges; title scopes use the sub-issue numbers (`feat(gh-616)`, `refactor(gh-617)`, `feat(gh-618)`). The risk named above still applies: #618 is the only user-visible step and needs a real MotherDuck run through the token-gated e2e job (#437) before merge.

### Count corrections

| Record PR | Change | Counted files |
|---|---|---|
| 2 (#573) | Opened without a `CHANGELOG.md` entry; its diff is the three pipelines and `tests/test_ingestion.py` | 4, not 5 |
| 3 (#110) | Also edits `core/errors.py` (adds `DestinationError`, `DestinationUnavailable`, `MissingExtra`) | 8, at the cap. Nothing else may join; `core/motherduck.py` stays out |
| 4 (#616) | Also edits `core/motherduck.py` when it does the reparent (two of three merge orders) | 7 or 8 |
| 5b (#618) | Also edits `docs/commands/data/analyze.md` (the MotherDuck refusal is documented there) | 8, at the cap. Requires `uv run mkdocs build --strict` and `scripts/check_docs_publishable.py`. The fallback split above (runner change and `explain_missing_database` first) now applies to any further growth |

Stacks are unchanged, with one addition: #616 depends on #561 as well as #110. #561 is independent of #574, #573 and #110.

### Ratchets

No count gets worse. One public class name instead of two. `patches_of_tycoon_internals`, `config_singleton_imports`, `duckdb_connect_in_commands` and `bare_except_exception` are unaffected by this amendment. Adapters stop importing `typer` transitively, which removes a future `import-linter` violation before the contract exists.

### Alternatives rejected

- **Home in `core/errors.py` with `(message, *, fix=)`,** as the original record had. Every raiser would build the message itself and could forget to drop the query part; and `core/errors.py` would need the token rule, or callers would need two imports for one error.
- **Both classes, one aliasing the other.** Still two import paths for one error, and an alias in `core/errors.py` creates an import cycle.
- **#110 does the reparent.** It is at 8 counted files.
- **Leave it on `RuntimeError` permanently.** Callers could not catch every destination failure through `DestinationError`, and `--json` would lose the stable `code`.
