# `tycoon init`

Scaffold a new tycoon project from a built-in template.

## Synopsis

```
tycoon init [OPTIONS]

Options:
  -t, --template TEXT      Template name to scaffold from
  -n, --name TEXT          Project name (default: template name or current directory name)
  --list-templates         List available templates and exit
  -p, --param TEXT         Template parameter in 'name=value' form (repeatable)
  --upgrade                Migrate tycoon.yml to the current schema version, add
                           missing secret and data rules to .gitignore, and exit
  --no-venv                Scaffold without building the project's own .venv
  -h, --help               Show this message and exit
```

## Quick start

```bash
mkdir my-project && cd my-project
tycoon init --template csv-import --name my-project
```

Or the full interactive wizard:

```bash
tycoon init
```

The wizard asks about each component (ingestion, warehouse, dbt, Rill) with sensible defaults. Pick `none` for any component you don't use.

## What gets created

In the current directory:

```
my-project/
├── tycoon.yml              # the config you'll touch most
├── data/                   # DuckDB files + parquet exports
├── dbt_project/            # dbt models (if scaffolded)
├── rill/                   # Rill dashboards (if scaffolded)
├── pyproject.toml          # declares tycoon + its dbt/dlt/duckdb stack
├── uv.lock                 # pins the exact resolved versions
├── .python-version         # pins the interpreter
├── .venv/                  # the project's own isolated environment
└── .gitignore
```

If the directory already has a `.gitignore`, `init` keeps your lines and appends any of its secret rules (`.env`, `.dlt/secrets.toml`, `**/profiles.yml`) and generated-data rules (`data/parquet/`, `rill/tmp/`) that are missing, under `# Added by tycoon` comments. A generated-data rule is skipped if you have an exception under that folder, such as `!data/parquet/reference.parquet`. Running `init --upgrade` in an existing project does the same.

A `.gitignore` that `init` creates also ignores the files you put in `data/input/`, apart from the sample. To commit your source files, delete the two `data/input` lines. An existing `.gitignore` doesn't get those lines, because the project may already commit files from there.

Right after scaffolding, `init` builds the project's own `.venv` via [`tycoon setup`](setup.md)'s underlying flow: a `pyproject.toml` declaring `database-tycoon`, synced with `uv sync`. This is what makes a freshly added source actually runnable on the first try, its dependencies install into this environment, not wherever tycoon happens to be running.

If the directory already has its own `pyproject.toml`, `.python-version`, or `.venv`, this step is skipped entirely, with a message naming which one, so `init` never rewrites an existing Python project's environment. Run [`tycoon setup`](setup.md) yourself if you want tycoon to manage it anyway.

Pass `--no-venv` to skip this step unconditionally and scaffold without an environment:

```bash
tycoon init --template csv-import --no-venv
```

The exact tree depends on the template. See [Reference: Templates](../reference/templates.md) for what each template ships.

## Templates

`tycoon init --list-templates` shows them. The two featured built-in:

- `csv-import` — fully offline, smoke-test the full pipeline
- `nyc-transit` — live ingestion from NYC public APIs

See [Reference: Templates](../reference/templates.md) for the full list.

## Template parameters

Some templates declare parameters in their `template.yml`. Pass them with `--param`:

```bash
tycoon init --template <name> --param key=value --param other=value
```

If you omit a parameter the template requires, `init` prompts interactively.

Placeholders use `{{ name }}` / `{{ owner }}` syntax in any `.yml`, `.yaml`, `.sql`, `.md`, or `.txt` file the template ships. dbt's own `{{ ref(...) }}` Jinja passes through untouched.

## Picking a project name

With a template, the project keeps the template's name unless you pass `--name`. Without a template, the default is the current directory name. Override with `--name`:

```bash
tycoon init --template csv-import --name my-analytics
```

The name shows up in:

- `tycoon.yml`'s `name:` field
- dlt pipeline names (`my-analytics-files-pipeline`)

## After init

```bash
tycoon doctor                        # health check
tycoon data sources run files        # ingest first source
tycoon data transform run            # run dbt
tycoon data analyze files --rill     # generate dashboards
tycoon start --only rill             # serve dashboards
```

See [Your first project](../getting-started/first-project.md) for a 10-minute walkthrough.

## Upgrading an existing project: `--upgrade`

When tycoon's `tycoon.yml` schema gains new fields, existing projects
keep working — but commands will warn:

```
tycoon.yml is at schema version 1, current is 2. Run 'tycoon init --upgrade' to migrate.
```

`tycoon init --upgrade` is that migration:

```bash
cd my-project
tycoon init --upgrade
```

It edits `tycoon.yml` in place — adding any missing blocks with their
defaults (currently `metadata:`) and stamping
[`schema_version`](../reference/tycoon-yml.md#schema_version) to the
current value. Your comments, blank lines, and the project's own
`version:` field are left untouched. It is idempotent: run it twice and
the second run reports the file is already up to date and writes
nothing.

If `tycoon.yml` declares a `schema_version` *newer* than the installed
tycoon supports, `--upgrade` (and any data command) exits with an error
asking you to upgrade tycoon-cli instead — it never downgrades a file.

## Re-running `init`

`tycoon init` refuses to overwrite an existing `tycoon.yml`. To reset a project:

```bash
rm -rf my-project && mkdir my-project && cd my-project
tycoon init --template csv-import
```

### Adding components you skipped

If you picked "Skip" on the dbt or Rill prompts during the wizard, you can add them later non-destructively without re-running `init`:

```bash
tycoon register dbt --create     # bootstrap a sibling dbt project
tycoon register rill ./rill      # or register an existing one
```

See [`tycoon register`](register.md#-create-bootstrap-a-new-dbt-project) for the full `--create` behavior.

## Related

- [Reference: tycoon.yml](../reference/tycoon-yml.md) — full schema of what `init` writes
- [`tycoon register`](register.md) — attach existing dbt / Rill / warehouse to a project
