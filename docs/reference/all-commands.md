# All commands and options

Every tycoon command on one scrollable page, with every flag. For
worked examples and rationale, follow the per-command page link in
each section header.

!!! tip "Conventions"
    - `[OPTIONS]` brackets mark optional flags
    - `<NAME>` (angle brackets) mark required values
    - Every command supports `-h` / `--help`

---

## Project

### [`tycoon init`](../commands/init.md)

```
tycoon init [OPTIONS]

Options:
  -t, --template TEXT      Template to scaffold from (csv-import,
                           nyc-transit)
  -n, --name TEXT          Project name (default: current directory name)
  --list-templates         List available templates and exit
  -p, --param TEXT         Template parameter in 'name=value' form (repeatable)
  --upgrade                Migrate tycoon.yml to the current schema version,
                           add missing secret and data rules to .gitignore,
                           and exit
```

### [`tycoon register dbt`](../commands/register.md#tycoon-register-dbt)

```
tycoon register dbt [OPTIONS] SOURCE

Arguments:
  SOURCE                   Local path or GitHub URL of the dbt project

Options:
  --profiles-dir PATH      Directory containing profiles.yml
                           (default: <SOURCE>/profiles.yml, then ~/.dbt/profiles.yml)
  --profile NAME           Profile name within profiles.yml
                           (default: dbt_project.yml's `profile:` field)
  --target NAME            Target within the profile (default: profile's `target:`, then 'dev')
  --no-attach-metadata     Skip wiring `.tycoon/metadata.duckdb` as `tycoon_meta`
                           into the registered profile
```

### [`tycoon register rill`](../commands/register.md#tycoon-register-rill)

```
tycoon register rill [OPTIONS] SOURCE

Arguments:
  SOURCE                   Local path or GitHub URL of the Rill project
```

### [`tycoon register warehouse`](../commands/register.md#tycoon-register-warehouse)

```
tycoon register warehouse [OPTIONS]

Options:
  --type TEXT              duckdb / motherduck (or local / cloud / md aliases)
  --path TEXT              For --type duckdb: local file path
                           (default: data/warehouse.duckdb)
  --catalog TEXT           For --type motherduck: catalog name (becomes md:<NAME>)
  --no-prompt              Fail rather than prompt — for CI
  --force                  Overwrite an existing warehouse without prompting
```

### [`tycoon doctor`](../commands/doctor.md)

```
tycoon doctor [OPTIONS]
```

No flags. Runs every check and prints one panel per check.

### [`tycoon docs serve`](../commands/docs.md)

```
tycoon docs serve [OPTIONS]

Options:
  -p, --port INTEGER       Port (default: 8000)
  --host TEXT              Bind interface (default: 127.0.0.1)
  --no-open                Don't try to open a browser
```

### [`tycoon docs build`](../commands/docs.md)

```
tycoon docs build [OPTIONS]

Options:
  --strict                 Fail on warnings (broken links, missing pages, etc.)
```

---

## Data pipeline

### [`tycoon data sources catalog`](../commands/data/sources.md#catalog-browse-available-source-types)

```
tycoon data sources catalog
```

No flags. Prints the catalog of available source types.

### [`tycoon data sources add`](../commands/data/sources.md#add-register-a-new-source)

```
tycoon data sources add [SOURCE_TYPE]

Arguments:
  [SOURCE_TYPE]            Source type — run 'tycoon data sources catalog'
                           to see all options. Prompts if not passed.
```

### [`tycoon data sources list`](../commands/data/sources.md#list-list-registered-sources)

```
tycoon data sources list
```

### [`tycoon data sources show`](../commands/data/sources.md#list-list-registered-sources)

```
tycoon data sources show NAME

Arguments:
  NAME                     Source name to drill into
```

### [`tycoon data sources explore`](../commands/data/sources.md#explore-inspect-a-source)

```
tycoon data sources explore [OPTIONS] [source_name]

Options:
  -n, --sample <int range>  Number of sample rows to show.  [default: 10;
                            x>=1]
```

List all sources with metadata, or inspect one source's schema, sample rows,
and run history.

### [`tycoon data layers`](../commands/data/layers.md)

```
tycoon data layers
```

The layered architecture with the vendor of every object, and each dbt
model's latest status and last successful build.

### [`tycoon data sources run`](../commands/data/sources.md#run-ingest)

```
tycoon data sources run [SOURCE_NAME] [OPTIONS]

Arguments:
  [SOURCE_NAME]            Source to run (default: all)

Options:
  --max-records INTEGER    Cap rows per resource (cheap test runs)
```

### [`tycoon data sources migrate`](../commands/data/sources.md#add-register-a-new-source)

```
tycoon data sources migrate SOURCE_TYPE

Arguments:
  SOURCE_TYPE              Source type to migrate, e.g. github
```

### [`tycoon data sources remove`](../commands/data/sources.md#remove-unregister-a-source)

```
tycoon data sources remove NAME

Arguments:
  NAME                     Source to remove
```

### [`tycoon data transform run`](../commands/data/transform.md#run-execute-models)

```
tycoon data transform run [OPTIONS]

Options:
  -t, --target TEXT        dbt target (default: tycoon.yml's dbt_target, then 'dev')
  -s, --select TEXT        dbt model selection (e.g. 'staging+', 'tag:nightly')
  --full-refresh           Drop and recreate incremental models
```

### [`tycoon data transform test`](../commands/data/transform.md#test-run-dbt-tests)

```
tycoon data transform test [OPTIONS]

Options:
  -t, --target TEXT
  -s, --select TEXT
```

### [`tycoon data transform build`](../commands/data/transform.md#build-run-test-together)

```
tycoon data transform build [OPTIONS]

Options:
  -t, --target TEXT
  -s, --select TEXT
  --full-refresh
```

### [`tycoon data transform docs`](../commands/data/transform.md#docs-generate-and-serve-dbt-docs)

```
tycoon data transform docs [OPTIONS]

Options:
  -t, --target TEXT
  --port INTEGER           Port for dbt docs serve (default: 8081)
```

### [`tycoon data transform freshness`](../commands/data/transform.md#freshness-check-how-recently-sources-were-loaded)

```
tycoon data transform freshness [OPTIONS]

Options:
  -t, --target TEXT
  --profile TEXT
  --profiles-dir PATH
  -s, --select TEXT        dbt source selection (e.g. 'source:raw')
```

### [`tycoon data sync`](../commands/data/sync.md)

```
tycoon data sync [OPTIONS]

Options:
  --from TEXT              Source URL (repeatable). md:<catalog> or local .duckdb
  --to PATH                Destination DuckDB file (default: tycoon.yml's sync.to)
  --schema TEXT            Filter to one schema (applied to every --from source)
  --tables TEXT            Glob filter for table names (e.g. 'mart.*,dim_*')
  --mode TEXT              replace (default) | append | skip-existing
```

### [`tycoon data query`](../commands/data/query.md#query-read-only-sql)

```
tycoon data query SQL [OPTIONS]

Arguments:
  SQL                      SQL query (read-only by default)

Options:
  --db PATH                Override which DuckDB to query (default: warehouse)
  --source NAME            Query a source's raw schema
  -f, --format FORMAT      table (default), csv, json or markdown
  --allow-writes           On MotherDuck, run statements other than read-only queries
```

### [`tycoon data schema`](../commands/data/query.md#schema-dump-tables-row-counts-sizes)

```
tycoon data schema [OPTIONS]

Options:
  --schema TEXT            Only show schemas matching this name or glob
  --raw                    Only show the raw database
  --warehouse              Only show the warehouse
  --include-dlt            Also show dlt's _dlt_* bookkeeping tables
  --exact                  Count rows exactly on MotherDuck instead of estimating
```

### [`tycoon data clean`](../commands/data/query.md#clean-remove-warehouse-files)

```
tycoon data clean [OPTIONS]

Options:
  --all                    Also remove rill/tmp, dbt target/, dbt_packages/, logs/
  --metadata               Remove .tycoon/metadata.duckdb
                           (preserved by default, even with --all)
```

### [`tycoon data history`](../commands/data/history.md)

```
tycoon data history [OPTIONS]

Options:
  --tool TEXT              Filter to dlt or dbt (default: both)
  --limit INTEGER          Number of recent runs (default: 10)
```

### [`tycoon data history show`](../commands/data/history.md#show-id-drill-into-one-run)

```
tycoon data history show ID

Arguments:
  ID                       Load id (dlt) or invocation id (dbt). Short prefix OK.
```

### [`tycoon data status`](../commands/data/status.md)

```
tycoon data status
```

No flags. Per-source freshness, row counts, and capture history.

### [`tycoon data analyze`](../commands/data/analyze.md)

```
tycoon data analyze SOURCE [OPTIONS]

Arguments:
  SOURCE                   Name of a registered source

Options:
  --no-dbt                 Don't generate dbt staging models
  --rill                   Also generate Rill source / metrics_view / dashboard YAMLs
```

### [`tycoon data run-all`](../commands/data/run-all.md)

```
tycoon data run-all [OPTIONS]

Options:
  --max-records INTEGER    Cap rows per source
  --skip-dbt               Don't run dbt build after ingest
  --skip-on-error          Continue past failed sources
```

### `tycoon data observability scaffold`

```
tycoon data observability scaffold [OPTIONS]

Options:
  --no-attach              Skip the profiles.yml ATTACH wiring
  --no-models              Skip the staging-model generation
```

Generates `dbt_project/models/_tycoon/` (nine `stg_tycoon__*` views + `dim_runs` mart) and ATTACHes `.tycoon/metadata.duckdb` as `tycoon_meta` in the dbt profile. Idempotent.

---

## Services

### [`tycoon start`](../commands/start.md)

```
tycoon start [OPTIONS]

Options:
  --skip TEXT              Server(s) to skip. Repeatable: --skip rill
  --only TEXT              Only start these server(s): rill, quack. Repeatable.
```

Starts the Rill dashboards (port 9009) and the Quack warehouse server
(port 9494).

### [`tycoon stop`](../commands/start.md#tycoon-stop)

```
tycoon stop [OPTIONS] [SERVICES]...

Arguments:
  [SERVICES]...            Specific server(s) to stop. Defaults to all
                           (rill, quack).

Options:
  --force                  With no PID file, also stop whatever is listening
                           on the servers' ports.
```

### [`tycoon city`](../commands/city.md)

```
tycoon city [OPTIONS]

Options:
  --path TEXT              Project directory, DuckDB file, or md: catalog to
                           render (default: this project).
  --port INTEGER           Port to serve on.  [default: 8000]
  --host TEXT              Interface to bind.  [default: 127.0.0.1]
  --theme TEXT             Visual theme to render with.  [default: default]
  --dist PATH              Built web bundle directory (defaults to the one
                           shipped with tycoon).
  --pricing PATH           TOML file declaring the compute rate the budget
                           block is billed at.
```

The renderer ships with tycoon; there is nothing extra to install.

---

## Fire & Response

### [`tycoon fire`](../commands/fire.md)

```
tycoon fire [OPTIONS]

Options:
  -r, --run <str>  Show failing tests in one run. Takes a run id (or prefix)
                   from tycoon data history or from this command.
```

Failing tests, each counted by its newest result across captured runs: the
buildings on fire in the 3D city. Models that failed to build are not fires;
when there are any, the output says how many and points at `tycoon data
history`.

### [`tycoon firehouse`](../commands/fire.md#tycoon-firehouse)

```
tycoon firehouse
```

Fire trucks on duty, one per failing test, counted the same way as
`tycoon fire`.

---

## Tools

### [`tycoon run`](../commands/run.md)

```
tycoon run TOOL [TOOL_ARGS...]

Tools:
  dlt                      The dlt CLI
  dbt                      The dbt CLI
  rill                     The Rill CLI
  duckdb                   The DuckDB CLI (when installed externally)
```

All arguments after `TOOL` are forwarded verbatim. tycoon does not interpret them.

---

## Top-level

### `tycoon --version`

```
tycoon --version
tycoon -V
```

Print version and exit.

### `tycoon -h` / `--help`

Show help. Works at every level:

```bash
tycoon -h
tycoon data -h
tycoon data sync -h
tycoon register dbt -h
```
