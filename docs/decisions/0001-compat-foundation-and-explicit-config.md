# 0001: Compatibility foundation and explicit config

- **Status:** Accepted 2026-12-03 by the maintainer, as proposed, with all three open questions answered yes: `init --upgrade` deletes the three retired keys and lists them; `x-` prefix is the documented way to keep custom keys; #175's transform part moves to v0.2.7 and #175 splits into per-module sub-issues.
- **Date:** 2026-12-03
- **Issues:** #189 (schema_version enforcement), #175 (remaining config singleton uses). Both on milestone v0.2.6 (due 2026-12-11).
- **Code read:** `origin/v0.2.6` at `ffa9e31`.

## Context

### How config is loaded today

- `src/tycoon/config.py:320` builds `config = TycoonConfig()` at import time. `TycoonConfig.__init__` (`config.py:132`) walks up from the working directory (`_find_project_root`, `config.py:114`) and reads and validates `tycoon.yml` as a side effect of `import tycoon.config`. Load and validation errors are stored on `_load_error` (`config.py:174-181`) and only reported when someone calls `ensure_valid()` (`config.py:158`).
- `load_config()` (`config.py:294-316`) is the only place that checks `schema_version`. It exits on a version newer than `SCHEMA_VERSION` (2, `project.py:487`) and warns on a missing or older one. It prints with `rich` and raises `SystemExit`, so it cannot be used as a library call.
- Callers of `load_config()`: `commands/sources.py`, `sync_cmd.py`, `explore.py`, `run_all.py`, `layers.py`, `fire.py`, `source_explorer.py` (7 modules). `commands/city.py` deliberately avoids `tycoon.config` and duplicates the root walk (`city.py:13-20`, `city.py:39`) because of the import-time side effect.
- Readers of the singleton (`from tycoon.config import config`), measured by grep on `ffa9e31`: 17 modules, 20 import statements, about 139 lines that dereference it. By module: `doctor` 33, `db` 24, `transform` 23, `register` 12, `status` 8, `semantics` 6, `start` 5, `profiles` 5, `observability` 5, `fivetran` 4, `ingestion/runner` 4 (all function-local imports, `runner.py:555,601,729,898`), `history` 3, `setup` 2, `schedule` 2, `notify` 1, `scaffolding/rill_generator` 1 (function-local, `rill_generator.py:385`), `cli` 1.
- `cli.py:51-59`: `_ProjectContext.invoke` runs `config.ensure_valid()` on the singleton for every leaf command except `city`, `docs`, `doctor`, `init`, `run` (`cli.py:73`). So an invalid `tycoon.yml` is already caught for every project command, but the schema-version check is not, because it lives only in `load_config()`.

### What #189 observed, still true on v0.2.6

A project with `schema_version: 99` is refused by `data sources list` and accepted by `doctor`, `db`, `transform`, `history`, `observability`, `status` and the rest. A project without `schema_version` gets the upgrade nudge only from the 7 `load_config()` commands. `docs/reference/tycoon-yml.md:56-62` already promises that commands warn on an old version and exit on a newer one, so the code is behind its own documentation.

### Unknown keys are dropped, and then deleted on save

- Every model in `project.py` uses pydantic's default `extra="ignore"`. An unknown or misspelled key in `tycoon.yml` is discarded without a word.
- Worse, `save_project` (`project.py:502-538`) dumps the model and merges it onto the existing file with `merge_into`, and `_merge_map` (`yaml_merge.py:88-97`) deletes every key that is not in the dump. I verified this on `ffa9e31`: a file holding `description:`, `warehouse_connection.account` and `stack.orchestrator` loses all three the first time `tycoon data sources add` (the only `save_project` caller, `sources.py:522,546,553,774`) rewrites it.
- Keys this affects in real projects:
  - `description:` is written by three of the four bundled templates (`templates/github-analytics`, `csv-import`, `weather-station`), and no model field holds it.
  - `warehouse_connection.account` is read raw by `tycoon register warehouse` (`register.py:428`) and documented in `docs/commands/register.md:110`, but is not in the model.
  - Keys retired in 0.1.10 (PR #147, `bbfca9f`): `stack.orchestrator` and `stack.orchestrator_managed` (written by `tycoon init` from 0.1.0 to 0.1.9, since `StackConfig` defaulted them) and the whole `ask:` block (`AskConfig`, `LLMConfig`). I diffed the model's fields across every tag; these are the only fields ever removed.

### No compatibility machinery

There is no `warnings.warn` in `src/`. Warnings print through `utils/console.warn`, which writes to stdout (`console.py:27-28`), the same stream as command output. `migrate_project` (`project.py:550-597`) is one function with hard-coded steps, not a registry keyed by version.

### Tests

62 test lines patch the singleton (`setattr(<mod>, "config", ...)`, string-path patches, or bare `status_mod.config = cfg` at `tests/test_history.py:458,482`, which leaks into later tests because it is not undone). `_rebind_config` exists twice (`tests/test_templates_e2e.py:45`, `tests/test_run_all.py:22`) and patches both `commands.transform.config` and `tycoon.config.config`, because `runner.py` reads the singleton at call time.

## Decision

Two tracks that share no logic and can be built in parallel.

- **Track A, compatibility foundation (#189 plus a data-loss fix):** keep unknown keys, report them, route tycoon's warnings through one channel, and run the schema check inside config validation so every project command gets it.
- **Track B, explicit config (#175):** build `TycoonConfig` once in the root Typer callback, put it on the Click context, and migrate commands to read it from there. The module-level singleton becomes a lazy stand-in that resolves to the same object during a CLI invocation, so modules not yet migrated keep working and agree with migrated ones.

### Layer ownership

| Piece | Layer | Module |
|---|---|---|
| `tycoon.yml` models, `extra="allow"` base | domain | `src/tycoon/project.py` |
| Retired-key table, unrecognised-key finder (later: migration registry) | domain | `src/tycoon/project_compat.py` (new) |
| Warning categories and `deprecated()` | domain | `src/tycoon/deprecation.py` (new) |
| Typed config errors | domain | `src/tycoon/errors.py` (new, minimal) |
| `TycoonConfig.validate()`, `load_config()`, active-config context | services edge (config loading) | `src/tycoon/config.py` |
| Rendering warnings to stderr, mapping errors to exit codes | interfaces | `src/tycoon/cli.py`, `src/tycoon/utils/console.py` |
| `CliState`, `project_config(ctx)` | interfaces | `src/tycoon/commands/context.py` (new) |

None of the new domain modules imports `typer` or `rich`.

### A1. Keep unknown keys (pydantic `extra="allow"`)

All `tycoon.yml` models inherit one base:

```python
# src/tycoon/project.py
class YmlModel(BaseModel):
    """Base for tycoon.yml models. Unknown keys are kept, so they survive a save and can be reported."""
    model_config = ConfigDict(extra="allow")
```

`SourceConfig` and `SyncSourceSpec` keep `populate_by_name=True`; pydantic v2 merges subclass config onto the base. Extras land in `model.model_extra`, `model_dump()` includes them, and `save_project` therefore writes them back unchanged. Values under extras are never `${VAR}`-interpolated (they are not on the allowlist at `project.py:119-136`), so a dumped extra equals its on-disk text and `merge_into` leaves it alone.

`extra="forbid"` is rejected: every project created by 0.1.0 to 0.1.9 carries `stack.orchestrator`, so forbidding unknown keys would make those projects fail to load.

Two keys tycoon itself writes or reads become real fields, so they stop being "unknown":

```python
description: str | None = Field(default=None, description="Free-form project description. Written by bundled templates; tycoon does not act on it.")
warehouse_connection: dict[str, Any] | None = Field(default=None, description="Optional record of the warehouse account, read by `tycoon register warehouse` to flag a mismatch with the dbt profile.")
```

### A2. One warning channel and the deprecation helper

```python
# src/tycoon/deprecation.py
class TycoonWarning(UserWarning):
    """Base for every warning tycoon emits. Filter it with -W or PYTHONWARNINGS."""

class TycoonConfigWarning(TycoonWarning):
    """tycoon.yml holds something tycoon ignores or no longer acts on."""

class TycoonDeprecationWarning(TycoonWarning, FutureWarning):
    """A user-facing feature is deprecated. FutureWarning so Python shows it by default."""

def deprecated(
    what: str,
    *,
    removed_in: str,
    replacement: str | None = None,
    since: str | None = None,
    how_to_migrate: str | None = None,
    stacklevel: int = 2,
) -> None:
    """Warn that `what` is deprecated and will be removed in `removed_in`.

    Message shape: "<what> is deprecated[ since <since>] and will be removed in
    tycoon <removed_in>. Use <replacement> instead. <how_to_migrate>"
    """

def config_warning(message: str, *, stacklevel: int = 2) -> None:
    """Emit a TycoonConfigWarning."""
```

Rules:
- Library callers get standard Python warnings. They can silence or escalate them with stdlib filters (`-W error::tycoon.deprecation.TycoonDeprecationWarning`, `PYTHONWARNINGS`), and tests assert them with `pytest.warns`. Nothing new to maintain.
- `FutureWarning`, not `DeprecationWarning`, as the deprecation base, because Python hides `DeprecationWarning` outside `__main__` and the audience is end users.
- The CLI renders them in one place: `_OrderedGroup.invoke` (the root group in `cli.py`) wraps the whole invocation:

```python
# src/tycoon/cli.py, inside _OrderedGroup
def invoke(self, ctx: click.Context) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("always", TycoonWarning)
        warnings.showwarning = render_tycoon_warning_once()  # fresh dedup set per invocation
        return super().invoke(ctx)
```

```python
# src/tycoon/utils/console.py
def render_tycoon_warning_once() -> Callable[..., None]:
    """A showwarning hook that prints each distinct TycoonWarning once, to stderr, as 'WARN <message>'.
    Other warning categories fall through to the previous hook."""
```

  `catch_warnings()` restores the filter list and `showwarning` on exit, so nothing leaks into the next `CliRunner` call in a test session. Dedup is per invocation, not per process, so a second test that expects the warning still sees it.
- Warnings go to **stderr**. Stdout stays for command output, which keeps pipes clean today and is a precondition for `--json` later.
- A test in `tests/test_deprecation.py` greps `src/` for `deprecated(` calls with a literal `removed_in` and fails once `tycoon.__version__` reaches it, so a deprecation cannot outlive its removal date unnoticed.

### A3. Report unknown and retired keys

```python
# src/tycoon/project_compat.py
@dataclass(frozen=True, slots=True)
class KeyFinding:
    path: str                      # dotted on-disk path, e.g. "stack.orchestrator", "sources.github.schemaa"
    kind: Literal["unknown", "retired"]
    message: str                   # full sentence, names the fix

RETIRED_KEYS: Mapping[str, str] = {
    "stack.orchestrator": "0.1.10",
    "stack.orchestrator_managed": "0.1.10",
    "ask": "0.1.10",
}

def find_unrecognised_keys(project: TycoonProject) -> list[KeyFinding]:
    """Walk model_extra through nested models, dicts of models and lists of models.

    Keys starting with 'x-' are never reported. Paths use on-disk aliases ('schema', 'from').
    A retired key (or anything under it) yields one 'retired' finding; anything else yields an
    'unknown' finding with a difflib.get_close_matches suggestion when one exists.
    """
```

Messages (values are never printed, only key paths, so a secret pasted under a misspelled key cannot leak to a terminal or CI log):

- unknown: `tycoon.yml: 'dbt_projet_dir' is not a tycoon setting and is ignored. Did you mean 'dbt_project_dir'? To keep custom data here without this warning, prefix the key with 'x-'.`
- retired: `tycoon.yml: 'stack.orchestrator' has had no effect since tycoon 0.1.10, when Dagster orchestration was removed. Delete it from tycoon.yml.`

Free-form maps are not checked: `sources.<name>.config` belongs to dlt and is `dict[str, Any]`, so it has no extras.

`TycoonConfig.reload()` stores the findings (`self._key_findings`). It does not emit them, because the singleton still loads at import time until B1 lands, before the CLI's warning channel exists. They are emitted by `validate()` (A4).

### A4. Schema check inside config validation (#189)

```python
# src/tycoon/errors.py  (minimal; the full hierarchy is designed with the data status slice)
class TycoonError(Exception):
    code: ClassVar[str] = "tycoon.error"
    def __init__(self, message: str, *, fix: str | None = None) -> None: ...

class ProjectFileError(TycoonError):
    code = "project.invalid"

class UnsupportedSchemaVersionError(ProjectFileError):
    code = "project.schema_too_new"
```

```python
# src/tycoon/config.py
class TycoonConfig:
    def __init__(self, project_root: Path | None = None) -> None: ...   # unchanged: never raises
    def validate(self) -> None:
        """Raise ProjectFileError for an unreadable or invalid tycoon.yml, and
        UnsupportedSchemaVersionError for schema_version > SCHEMA_VERSION.
        Emit a TycoonConfigWarning for a missing or older schema_version, and one per KeyFinding."""
    def ensure_valid(self) -> None:
        """CLI shim kept for existing callers: validate(), print TycoonError message and fix to stderr, SystemExit(1)."""

def load_config(project_root: Path | None = None) -> TycoonConfig:
    """Build a TycoonConfig at project_root (default: walk up from cwd) and ensure_valid() it."""
```

- The version check moves out of `load_config()` into `validate()`. `load_config()` keeps its behaviour (same messages, same exit code 1) and gains an optional `project_root` argument.
- Because `_ProjectContext.invoke` already calls `ensure_valid()` for every project leaf command, every guarded command now refuses a too-new schema and nudges on an old one. That is option 1 of #189 with no new exclusion list: `init` (so `init --upgrade` stays reachable), `city`, `docs`, `doctor` and `run` are excluded exactly as they are today.
- `doctor` does not exit on these. Its `_check_tycoon_yml` (`doctor.py:194-201`) reports a too-new version as an error row, an old version as a warning row with the `init --upgrade` fix, and each key finding as a warning row. That is the command people run when something looks wrong, so it should say the most.

### B1. Build config once at the interface edge

```python
# src/tycoon/commands/context.py
@dataclass(frozen=True, slots=True)
class CliState:
    config: TycoonConfig

def project_config(ctx: click.Context) -> TycoonConfig:
    """The TycoonConfig the root callback built for this invocation."""
    return ctx.find_object(CliState).config   # raises a clear RuntimeError if called outside the CLI
```

```python
# src/tycoon/cli.py
@app.callback()
def _root(ctx: typer.Context, version: bool = ...) -> None:
    cfg = TycoonConfig()                       # from cwd; never raises
    ctx.obj = CliState(config=cfg)
    ctx.with_resource(activated(cfg))          # see strangler below; reset when the root context closes
```

`_ProjectContext.invoke` switches from the singleton to `project_config(self).ensure_valid()`, so the guard and the command validate and use the same object.

A migrated command takes the context and passes config down explicitly:

```python
def status_cmd(ctx: typer.Context) -> None:
    cfg = project_config(ctx)
    ...
    _refresh_fivetran_cache(cfg, project)      # helpers take cfg, never import it
```

Below the interface, functions take `cfg: TycoonConfig` (or the narrower values they need, such as `root: Path`) as a parameter. They never call `project_config` or touch `click`.

No global `--project-dir` option is added. It would be a new public flag and nothing in v0.2.6 needs it; the callback is the place it would go later.

### B1 strangler: the singleton becomes a lazy stand-in

```python
# src/tycoon/config.py
_ACTIVE: ContextVar[TycoonConfig | None] = ContextVar("tycoon_active_config", default=None)

@contextmanager
def activated(cfg: TycoonConfig) -> Iterator[TycoonConfig]:
    """Make cfg the config that not-yet-migrated modules see for the duration of the block."""

def current_config() -> TycoonConfig:
    """The activated config, else one built from cwd on first use and cached (the old import-time behaviour, deferred)."""

class _LegacyConfig:
    """Stand-in for the old module-level singleton. Delegates attribute access to current_config().
    Removed when the last module stops importing `config` (removal issue filed with B1)."""
    def __getattr__(self, name: str) -> Any:
        return getattr(current_config(), name)

config: TycoonConfig = cast(TycoonConfig, _LegacyConfig())
```

Effects:
- `import tycoon.config` no longer reads the disk. The reason `city.py` duplicates the root walk goes away (cleaning that up is a separate boy-scout change, not part of this record).
- During a CLI invocation, unmigrated modules (`runner.py`'s call-time imports included) resolve to the same `TycoonConfig` the callback built and the guard validated. So migrated and unmigrated code cannot disagree about the root.
- Existing tests that `monkeypatch.setattr(mod, "config", cfg)` still work, because they replace the module attribute. Nothing breaks on the day B1 lands; patches are deleted module by module as each one migrates.
- No code assigns attributes on the singleton (checked: no `config.<attr> = ` in `src/` or `tests/`), so a read-only `__getattr__` proxy is enough.

### How tests stop patching

- CLI-level tests do what a user does: `monkeypatch.chdir(project)` then `cli_runner.invoke(app, [...])`. The callback builds config from that directory, so no patch of `config` is needed for migrated commands, and none of `tycoon.config.config` for unmigrated deep readers either (the activated context covers them). `_rebind_config` in both files is deleted with the transform migration.
- Service-level tests call the function with `TycoonConfig(project_root=tmp_path)` directly. No `chdir`, no patch.
- Upgrade tests load old-shape files from `tests/fixtures/old_projects.py` (new in A3): `tycoon.yml` text captured by running the real `tycoon init` of 0.1.9 and 0.2.5 (`uvx database-tycoon==<v> init ...`), not hand-written. This is the first piece of a shared set of old-shape project fixtures for upgrade tests.
- Each migration PR deletes the patches for its module and adds no new patch of tycoon internals.

### Migrations keyed by schema version: designed here, built with the first schema bump

No v0.2.6 feature changes `SCHEMA_VERSION`, so the registry is not built now. When a feature first bumps it, that PR moves `migrate_project`'s steps into:

```python
# src/tycoon/project_compat.py
Migration = Callable[[CommentedMap], list[str]]      # mutates the ruamel doc, returns human-readable changes
MIGRATIONS: Mapping[int, Migration]                  # key = from-version; a missing schema_version is treated as 1

def migrate(doc: CommentedMap) -> list[str]:
    """Apply MIGRATIONS from the doc's version up to SCHEMA_VERSION, stamp it, return what changed."""
```

`init --upgrade` then prints each returned change instead of one generic line. Today's single step (add `metadata:` defaults, stamp 2) becomes `MIGRATIONS[1]` with identical output on disk.

### `data status` as the first command, and the vertical slice

Yes, `data status` should be the first command migrated to explicit config, but only the config step in v0.2.6. The full vertical slice is a separate record, 0002 (published as 0004).

- It is already in #175's scope, is the smallest of the three (8 references, 439 lines), and its tests (`test_status_last_build.py`, `test_history.py`, `test_zero_row_reporting.py`) hold 6 of the singleton patches, including the two leaky bare assignments.
- The full slice (typed `StatusResult`, a status service, its two direct `duckdb.connect` calls at `status.py:101,150` moved behind `MetadataBackend`, typed errors, `--json`, behaviour tests) is too large for the 8 days left, and its JSON output shape needs the maintainer's sign-off. It is pulled by #433 and #513, both already on v0.2.7 and both changing `data status`. Doing the config step now means the slice in v0.2.7 starts from a file that already takes explicit config, and becomes the reference later PRs copy.

## Compatibility

What an upgrading user sees, by project age. Nothing here requires them to change their project to keep working.

| Project | Before (0.2.5) | After (0.2.6) |
|---|---|---|
| Created by 0.1.0 to 0.1.9 (no `schema_version`, has `stack.orchestrator`, maybe `ask:`) | Upgrade nudge from 7 commands only; retired keys ignored silently; `data sources add` deletes them | Upgrade nudge from every project command (stderr), plus one line per retired key saying to delete it. Everything else unchanged. `init --upgrade` behaves as today. |
| Created from a bundled template (has `description:`) | `description` silently ignored, deleted on first `sources add` | No warning; `description` is kept. |
| Has `warehouse_connection.account` | Deleted on first `sources add`, so the Snowflake mismatch hint stops working | Kept. |
| Has a misspelled or custom key | Silently ignored, then deleted on save | One warning naming the key and a close match; kept on save. Prefix with `x-` to keep custom data quietly. |
| `schema_version` newer than 2 | Refused by 7 commands, accepted by the rest | Refused by every project command with the same message and exit code 1. `doctor` reports it; `init`, `city`, `docs`, `run` unaffected. No released tycoon writes a version above 2, so no real project hits this today. |
| Python callers of `tycoon.config.config` / `load_config()` | Import-time read from cwd | Same values, read on first use instead of at import. `load_config()` signature is a superset (optional `project_root`). Warnings arrive as `TycoonWarning` subclasses, filterable with stdlib tools. |

- **No `SCHEMA_VERSION` bump.** Files tycoon 0.2.6 writes stay readable by 0.2.5. Bumping to 3 to strip retired keys was rejected: older tycoons would then refuse the file outright, which hurts teams on mixed versions.
- **First version that understands a new value:** 0.2.6 for `description`, `warehouse_connection` (as modelled fields) and the `x-` key prefix. Older versions ignore all three, as they always have.
- **Output stream change:** the stale-schema warning moves from stdout to stderr. A script that greps stdout for it would stop matching; that is unlikely and is called out in the changelog.
- **Noise:** projects without `schema_version` now see the nudge on every project command instead of 7. That is the documented behaviour (`docs/reference/tycoon-yml.md:56-58`) and one `tycoon init --upgrade` clears it. Retired-key lines persist until the user deletes the keys (see open question 1).
- **Deprecations ended:** none. Nothing is removed.

## Slicing

Cap: 8 counted files per PR (`CONTRIBUTING.md`, "Keep PRs small"). Counts below include tests, docs and `CHANGELOG.md`.

### Track A: compatibility foundation

| PR | Title | Files (count) | Depends on |
|---|---|---|---|
| A1 | `fix(gh-NEW): keep unknown tycoon.yml keys when tycoon rewrites the file` | `src/tycoon/project.py` (YmlModel base, `description`, `warehouse_connection`), `tests/test_project.py`, `CHANGELOG.md` **(3)** | none |
| A2 | `feat(gh-189): route tycoon warnings through one channel and add a deprecation helper` | `src/tycoon/deprecation.py` (new), `src/tycoon/utils/console.py`, `src/tycoon/cli.py`, `tests/test_deprecation.py` (new), `docs/reference/compatibility.md` (new: deprecation policy, how to filter warnings), `mkdocs.yml` **(6)** | none |
| A3 | `feat(gh-189): warn about unknown and retired tycoon.yml keys` | `src/tycoon/project_compat.py` (new), `src/tycoon/config.py`, `tests/fixtures/old_projects.py` (new), `tests/test_project_compat.py` (new), `docs/reference/tycoon-yml.md`, `CHANGELOG.md` **(6)** | A1, A2 |
| A4 | `fix(gh-189): check schema_version for every project command` | `src/tycoon/errors.py` (new), `src/tycoon/config.py`, `src/tycoon/commands/doctor.py`, `tests/test_config.py`, `tests/test_check.py` (doctor), `tests/test_cli_surface.py` (every guarded command refuses version 99 and nudges on none), `CHANGELOG.md` **(7)** | A2; A3 textually (`config.py`) |

A1 and A2 are independent and can be built in parallel. A3 stacks on both (open it on A2's branch once A1 has merged). A4 stacks on A3. A2 adds no user-visible change and its `deprecated()` has no caller until the first deprecation; `config_warning()` gets its first callers one PR later in A3.

### Track B: explicit config

| PR | Title | Files (count) | Depends on |
|---|---|---|---|
| B1 | `refactor(gh-175): build config once in the root callback` | `src/tycoon/commands/context.py` (new), `src/tycoon/cli.py`, `src/tycoon/config.py` (`activated`, `current_config`, lazy stand-in), `tests/test_cli_context.py` (new), `tests/test_config.py` **(5)** | none |
| B2 | `refactor(gh-175): data status reads config from the CLI context` | `src/tycoon/commands/status.py`, `tests/test_status_last_build.py`, `tests/test_history.py`, `tests/test_zero_row_reporting.py`, plus an upgrade test (0.1.9-shaped project runs `data status` cleanly) in `test_status_last_build.py` **(4)** | B1; upgrade test uses A3's fixtures if merged, else inlines one file captured the same way |
| B3 | `refactor(gh-175): db commands read config from the CLI context` | `src/tycoon/commands/db.py`, `tests/test_db_command.py`, `tests/test_motherduck_token.py`, `tests/test_quack.py` **(4)** | B1 |
| B4 | `refactor(gh-175): transform reads config explicitly` | `src/tycoon/commands/transform.py` (helpers take `cfg`), `src/tycoon/commands/run_all.py`, `src/tycoon/commands/explore.py` (pass their existing `cfg`), `tests/test_templates_e2e.py`, `tests/test_run_all.py` (delete both `_rebind_config`) **(5)** | B1 |

B1 is independent of Track A and can start on day one. B2, B3 and B4 each stack on B1 and are independent of each other, so they can be built in parallel once B1 is open. Track A and Track B both touch `cli.py` and `config.py`, in different functions; whichever merges second rebases. For zero rebase risk, run B1 as a stack on A4 instead.

### What lands by 2026-12-11 and what moves

Realistic for v0.2.6, with one human reviewer and 8 days: **A1, A2, A3, A4, B1, B2.** That closes #189 and the data-loss bug, and lands the explicit-config seam with its first command.

Stretch for v0.2.6: B3 (mechanical, 4 files).

v0.2.7: B4 (transform; larger, touches the dbt path), the `data status` vertical slice (record 0002, published as 0004, with #433 and #513), and the migration registry only if a v0.2.7 feature bumps `SCHEMA_VERSION`.

Later, pulled by features as they touch each module (boy-scout, one module per PR): `doctor`, `register`, `semantics`, `start`, `profiles`, `observability`, `fivetran`, `history`, `setup`, `schedule`, `notify`, then `ingestion/runner.py` and `scaffolding/rill_generator.py` (these two take `cfg` from their callers once the runtime registry work reshapes `run_source`). When the last reader is gone, a final PR deletes `_LegacyConfig`.

Issue housekeeping: file a new bug issue for A1; split #175 into sub-issues (status v0.2.6, db v0.2.6 stretch, transform v0.2.7) plus one tracking issue for the remaining modules and the stand-in's removal.

## Ratchets

| Count (measured on `ffa9e31`) | Now | After v0.2.6 plan (A1-A4, B1, B2) | Direction |
|---|---|---|---|
| Modules importing the singleton | 17 | 15 (`cli`, `status`) ; 14 with B3 | better |
| Lines dereferencing the singleton | ~139 | ~130 ; ~106 with B3 | better |
| Test lines patching the singleton | 62 | 56 ; 53 with B3 ; 49 after B4 | better |
| Readers of `tycoon.yml` that run at import time | 1 | 0 | better |
| `duckdb.connect` in `commands/` | 15 | 15 (the two in `status.py` move in record 0002, published as 0004) | same |
| Patches of tycoon internals overall | ~390 | lower by the singleton patches removed; no new ones | better |
| `warnings.warn` sites / typed error classes | 0 / 6 | 2 helpers / 6 + 3 | better |
| Type errors | no checker in CI | new modules fully annotated; no `type: ignore` added; `cast` used once for the stand-in | same, not worse |

The counts above are from grep, with the patterns used at the time, and are meant to show direction. Issue #662 tracks the ratchets now, and some patterns have changed since.

## Deviations from repo conventions

1. **Compatibility paths instead of deletion (A3, B1).** `CONTRIBUTING.md` "Code conventions" says "no backwards-compat shims" because pre-1.0 users are not locked in. These PRs keep two compatibility paths. A3 tolerates keys that tycoon 0.1.0 to 0.1.9 wrote (`stack.orchestrator`, `stack.orchestrator_managed`, `ask`) and tells the user to delete them, instead of rejecting the file: every project initialised before 0.1.10 carries `stack.orchestrator`, so rejecting it would stop those projects from loading on upgrade. B1 keeps `tycoon.config.config` working as a lazy stand-in while 16 modules still read it; removing it in one change would touch about 139 lines across 17 modules and 62 test patches, far past the 8-file cap. Cost: one table of three keys and one 10-line proxy class, both covered by tests. Removal of the stand-in is tracked in its own issue. The CONTRIBUTING wording itself is a separate discussion.
2. **Warnings on stderr (A2).** `utils/console.warn` prints to stdout. tycoon's compatibility warnings print to stderr instead, so command output on stdout stays clean for pipes and for machine-readable output. Existing `warn()` calls are unchanged.
3. **Commands read config from the Typer context (B2-B4).** The surrounding modules import a module-level `config`. Migrated commands take `ctx: typer.Context` (as `commands/run.py` already does) and pass config down as a parameter, so each invocation and each test uses the project it was pointed at without patching module globals. The singleton patches these PRs delete are the evidence.

## Alternatives rejected

- **`extra="forbid"`:** breaks every pre-0.1.10 project on upgrade.
- **A separate raw-dict walker for unknown keys:** a second copy of the schema that drifts from the models, and it does not fix the save-time deletion. Pydantic's `model_extra` gives both for free.
- **Logging instead of `warnings`:** no category filtering, no `-W`/`PYTHONWARNINGS`, no `pytest.warns`. The stdlib already does this job.
- **`DeprecationWarning` as the base:** hidden by default outside `__main__`, so CLI users would never see it.
- **Schema check in the root callback (#189 option 1 as written):** would need its own exclusion list for `init`, `city`, `doctor`, duplicating `cli.py:73`. The guard already runs `ensure_valid()` on exactly the right commands.
- **Keep the eager singleton unchanged during the transition:** migrated and unmigrated code could disagree about the root in tests, and `_rebind_config`-style multi-module patches would stay until the very last module migrates.
- **Remove the singleton in one sweep:** about 10 PRs that no feature pulls. A standalone rewrite.
- **Global `--project-dir` option now:** a new public flag with no v0.2.6 feature asking for it.
- **Bump `SCHEMA_VERSION` to 3 and strip retired keys in a migration:** older tycoons would refuse every upgraded file.
- **Full `data status` vertical slice in v0.2.6:** does not fit in 8 days, needs a JSON-shape decision, and its pulling issues are on v0.2.7.

## Decisions that needed the maintainer's sign-off

1. **`tycoon.yml` schema behaviour:** new warnings for unknown and retired keys; `description` and `warehouse_connection` become documented fields; the `x-` prefix convention for custom keys; unknown keys now survive a save.
2. **Possible data loss, existing:** `save_project` deletes unknown keys today, including `warehouse_connection` and the templates' `description`. A1 fixes it; it should ship in v0.2.6 regardless of the rest.
3. **Schema-version enforcement widened (#189):** every project command now refuses `schema_version > 2` and nudges on older files.
4. **Error codes** (`project.invalid`, `project.schema_too_new`) become public surface once any JSON output carries them. Not in these PRs; settled in record 0002 (published as 0004).
5. **Removing `tycoon.config.config`** at the end of the transition. It is not exported from `tycoon/__init__.py`, so it is internal, but removal still comes back to the maintainer when the time comes.

## Open questions (answered at acceptance; see Status)

1. Should `tycoon init --upgrade` delete the three retired keys and list what it removed? Recommended yes (they have done nothing since 0.1.10 and the warning otherwise never goes away without a hand edit). If yes, it is one small PR after A3 (`project.py` `migrate_project`, `commands/init.py`, a test, `CHANGELOG.md`), and it touches user files, so it needs the maintainer's call.
2. Accept the `x-` prefix as the documented way to keep custom keys in `tycoon.yml`?
3. Accept moving #175's `transform` part to v0.2.7 and splitting #175 into per-module sub-issues?


## Correction (2026-12-03, from building A2, PR #569)

Python rejects a dotted class path such as `tycoon.deprecation.TycoonDeprecationWarning` in `-W` and `PYTHONWARNINGS` at startup ("Invalid -W option ignored: invalid module name", checked on 3.12 and 3.13). From the command line, filter by the built-in bases instead: `ignore::FutureWarning` (deprecations only), `ignore::UserWarning` (all tycoon warnings), `error::FutureWarning`. Naming tycoon's classes works only from Python code and pytest `filterwarnings`. The CLI uses `filterwarnings(..., append=True)` rather than `simplefilter` so a user's own filter still wins. A3 and A4 docs must not promise `-W error::tycoon...` on the command line.


## Deprecation policy approved (2026-12-03)

The maintainer approved the public policy in `docs/reference/compatibility.md` (PR #569) as written: a feature deprecated in 0.2.x keeps working through every later 0.2.x release and is removed in 0.3.0 at the earliest; each deprecation is listed under Deprecated in the CHANGELOG and its removal under Removed.
