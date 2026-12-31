# `tycoon data analyze`

Scaffold dbt staging models (and optionally Rill dashboards) for a registered source. The shortcut between "I just ingested data" and "I have a typed view of it / a dashboard."

## Synopsis

```
tycoon data analyze NAME [OPTIONS]

Arguments:
  NAME     Name of a registered source. With --rill, a dbt model also works.

Options:
  --no-dbt          Don't generate dbt staging models
  --rill            Also generate Rill source / metrics_view / dashboard YAMLs
  -h, --help        Show this message and exit
```

## What it does

`analyze` introspects the source's schema in `data/raw.duckdb` and generates two things:

1. **dbt staging models** — one `stg_<source>__<table>.sql` per ingested table, plus a `schema.yml` documenting the columns. Lands under `dbt_project/models/staging/`.
2. **(Optional) Rill artifacts** — when `--rill` is passed, also generates:
   - `rill/sources/stg_<source>__<table>.yaml` (Rill source pointing at the Parquet export)
   - `rill/metrics/stg_<source>__<table>_mv.yaml` (metrics view with auto-derived dimensions + one count measure)
   - `rill/dashboards/stg_<source>__<table>.yaml` (explore dashboard)

### With a MotherDuck raw database

When `database.raw` in `tycoon.yml` is an `md:` or `motherduck:` database, `analyze` reads the source's schema from that database and writes the same dbt staging models it would for a local file. It reads only the database `database.raw` names, not the others on your MotherDuck account, and it reads every table over one connection.

- Export `MOTHERDUCK_TOKEN` first. Without a token, `analyze` exits 1 with `No MotherDuck token for md:<db>` and doesn't connect.
- `--rill` needs a local raw file, because the Rill generator exports the raw tables to Parquet from one. On MotherDuck, `analyze --rill` exits 1 before it writes any file. Run it without `--rill` to get the staging models.

`tycoon data sources run` scaffolds the same staging models after a load into MotherDuck, when the source has none yet. Pass `--no-scaffold`, or set `transform.auto_scaffold: false` in `tycoon.yml`, to skip that step.

## Dashboards for dbt models

Name a dbt model instead of a source to get a dashboard on the table or view dbt built:

```bash
tycoon data transform run
tycoon data analyze fct_orders --rill
```

This exports the model to `rill/tycoon_data/_marts/<schema>/<model>.parquet` and writes `rill/sources/<model>.yaml`, `rill/metrics/<model>_mv.yaml` and `rill/dashboards/<model>.yaml`. It doesn't write dbt files.

- **The data follows dbt.** Each successful `tycoon data transform run`, `tycoon data transform build` and `tycoon data run-all` exports the model again. Tycoon finds the models to export from the files in `rill/sources/`, so commit those. A fresh clone gets its Parquet files from its first build.
- **Your edits are kept.** Files that already exist are left alone, and `--force` overwrites them. If `rill/sources/<model>.yaml` already reads other data, the command stops and asks for `--force`.
- **Names.** A registered source wins over a model with the same name. If the model exists in more than one schema, pass `schema.model`. Two models with the same name in different schemas can't both have a dashboard, because the Rill files are named after the model.
- **Local warehouse only.** The command exits 1 when `database.warehouse` is on MotherDuck.

Every column of the model is exported. Leave columns you don't want in a dashboard out of the model.

## Examples

```bash
# Just dbt staging models
tycoon data analyze github

# dbt + Rill in one shot
tycoon data analyze github --rill

# A dashboard on a dbt model
tycoon data analyze fct_orders --rill

# Skip dbt (Rill only) — useful when you already wrote staging models by hand
tycoon data analyze github --no-dbt --rill
```

## Generated dbt staging structure

For source `github` with tables `issues`, `pull_requests`, `commits`:

```
dbt_project/models/staging/
├── stg_github__issues.sql
├── stg_github__pull_requests.sql
├── stg_github__commits.sql
└── schema.yml
```

Each `stg_*.sql` is a typed `SELECT *` from the raw schema, with `_dlt_*` internal columns excluded. Edit them to add typing, renaming, filtering — that's the whole point of staging.

`schema.yml` documents columns with their types pulled from DuckDB's `information_schema`. Run `dbt docs generate` (via `tycoon data transform docs`) to render the lineage.

## Generated Rill structure

For each table, `--rill` writes a 3-file chain:

```
rill/sources/stg_github__issues.yaml      # type: source, connector: local_file
rill/metrics/stg_github__issues_mv.yaml   # type: metrics_view, model: stg_github__issues
rill/dashboards/stg_github__issues.yaml   # type: explore, metrics_view: stg_github__issues_mv
```

The Parquet bridge is intentional — it needs no DuckLake extension, no catalog attach, and no live warehouse connection, so `--rill` output works anywhere Rill does. See [Rill 0.86 architecture in the v0.1.3 release notes](../../releases/v0.1.3.md) for how it was chosen.

> **Correction (2026-08-02).** This note previously said the bridge existed because "SQLite-backed DuckLake catalogs hold an exclusive lock that breaks Rill-while-ingesting." That named the wrong backend. The lock belongs to the catalog's **metadata database**, not to DuckLake or to SQLite: a DuckDB-backed catalog (`ducklake:foo.ducklake`, the default) is a DuckDB file, and DuckDB locks a database file to one process. A **SQLite-backed** catalog (`ducklake:sqlite:foo.sqlite`) is multi-process safe — Rill 0.86 was verified reading one live during ingest with zero lock conflicts. The bridge remains a reasonable default for the reasons above, but a DuckLake live connector is not blocked by locking. Evidence and full design in [issue #71](https://github.com/Database-Tycoon/tycoon-cli/issues/71) and [PR #74](https://github.com/Database-Tycoon/tycoon-cli/pull/74).

The auto-generated metrics view picks dimensions and measures heuristically:

- **Dimensions**: every `VARCHAR` / `BOOL` column
- **Measures**: a default `count(*)` plus `avg()` / `sum()` for `DOUBLE` / `BIGINT` columns

Customize the dashboards by hand-editing the YAML — `analyze` writes them, but won't overwrite an existing file. Re-running `analyze` skips files that already exist (with a warning) so your hand-edits are safe.

## After analyze

```bash
tycoon data transform run        # build the staging tables
tycoon start --only rill         # open the dashboards
```

## Related

- [`tycoon data sources run`](sources.md#run-ingest) — populate the raw layer first
- [Reference: Templates](../../reference/templates.md) — templates that come pre-analyzed
- [Reference: Observability tables](../../reference/observability.md) — auto-generated `_tycoon_*` dashboards
