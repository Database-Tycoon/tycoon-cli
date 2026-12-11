# `tycoon data status`

The layered view of the project: **sources → staging → intermediate → marts**. The "is the pipeline alive?" view, organized by the canonical analytics-warehouse architecture.

## Synopsis

```
tycoon data status [OPTIONS]
```

No flags. Reads from `data/raw.duckdb`, `.tycoon/metadata.duckdb`, and the dbt manifest at `<dbt_project_dir>/target/manifest.json`.

## Output

```
╭─────────────────────────────────────────────────────────────╮
│ Data Status                                                 │
╰─────────────────────────────────────────────────────────────╯

╭─────────╮
│ Sources │
╰─────────╯
┏━━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━━━━━┳━━━━━━┳━━━━━━━━┳━━━━━━━━┓
┃ Source         ┃ Vendor   ┃ Schema       ┃ Last Sync    ┃ Freshness ┃ Runs ┃ Tables ┃   Rows ┃
┡━━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━━━━━╇━━━━━━╇━━━━━━━━╇━━━━━━━━┩
│ pokeapi        │ dlt      │ raw_pokeapi  │ 2026-05-25.. │ 12m ago   │   3  │   3    │ 1,432  │
│ orders_pg      │ fivetran │ raw_pg       │ —            │ —         │   —  │   —    │   —    │
└────────────────┴──────────┴──────────────┴──────────────┴───────────┴──────┴────────┴────────┘

Drill in with tycoon data history for per-run detail.

╭─────────╮
│ Staging │
╰─────────╯
┏━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┓
┃ Model                  ┃ Schema ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━┩
│ stg_pokeapi__pokemon   │ main   │
│ stg_pokeapi__berry     │ main   │
│ stg_pokeapi__type      │ main   │
└────────────────────────┴────────┘
3 model(s) — last build 8m ago

╭──────────────╮
│ Intermediate │
╰──────────────╯
> No intermediate models. Optional layer — typically used to combine staging models before marts.

╭───────╮
│ Marts │
╰───────╯
┏━━━━━━━━━━━━━━━━┳━━━━━━━━┓
┃ Model          ┃ Schema ┃
┡━━━━━━━━━━━━━━━━╇━━━━━━━━┩
│ fct_pokemon    │ main   │
└────────────────┴────────┘
1 model(s) — last build 8m ago
```

## What each panel shows

**Sources** — dlt sources from `tycoon.yml` and Fivetran connectors from the metadata API, unified into one table. The `Vendor` column distinguishes them. Per-source freshness (Last Sync, Freshness, Runs, Tables, Rows) is populated for dlt sources from `data/raw.duckdb` + `.tycoon/metadata.duckdb`; Fivetran rows surface via a follow-up service / sync-state detail table when `stack.ingestion = fivetran`.

Last Sync is in your local time zone and ends with its UTC offset, for example `2026-12-03 14:05 -0500`. `tycoon data history` prints a run's time the same way, and `tycoon data layers` shows the same local clock time, so one run reads the same in all three.

**Staging / Intermediate / Marts** — dbt models classified via the manifest (see [`docs/recipes/layered-architecture.md`](../../recipes/layered-architecture.md) for the classification rules). Each panel lists the models in that layer and reports the last-build timestamp computed by joining `dbt_runs` against `dbt_nodes` in the metadata DB.

## Runs that loaded nothing

A dlt run that can have emptied a table is recorded with a `zero_rows` flag and any warnings the runner raised ([#240](https://github.com/Database-Tycoon/tycoon-cli/issues/240)). That means a resource loaded with `replace` got zero rows, even when another resource in the same run loaded some, or the whole run loaded nothing because a filesystem glob matched no files. Each `replace` table that got zero rows is named in a warning. Such a run still counts toward `Runs`, but it never becomes the source's Last Sync, so it can't turn Freshness green. When a source's most recent run loaded nothing, its Freshness cell adds "last run loaded 0 rows" and a warning under the table names what was skipped:

```
│ files  │ dlt    │ raw_files │ 2026-09-27 09:56 +0000 │ 0m ago                 │    2 │      1 │             10 │
│        │        │           │                        │ last run loaded 0 rows │      │        │                │
WARN files: last run loaded 0 rows. 'files': no files matched glob 'nomatch*.csv' under 'data/input'.
```

When other tables in that run did load rows, the cell reads "a table in the last run got 0 rows" instead, and `history` shows the run's row count with "a table got 0".

An append, merge, or incremental run that finds no new records is not flagged. It is a normal sync, so it advances Last Sync like any other run.

[`tycoon data history`](history.md) marks the same run with a yellow `!` instead of a green tick, and `tycoon data history show <id>` lists its warnings.

## Empty states

| State | Panel behaviour |
|---|---|
| No sources registered | Sources panel shows a hint to run `tycoon data sources add` |
| No `data/raw.duckdb` yet | Sources rows render with `—` in freshness columns |
| No `.tycoon/metadata.duckdb` yet | Runs column shows `—`; staging/intermediate/marts last-build shows `never` |
| `transformation: none` in `tycoon.yml` | The three dbt panels collapse to a single hint pointing at `tycoon register dbt` |
| No `target/manifest.json` (dbt never compiled) | The three dbt panels collapse to a single hint pointing at `tycoon data transform run` |

Tycoon stays opinionated about the layered architecture even when it's not in place yet — the panels always appear, with hints describing what's missing.

## Related

- [`tycoon data history`](history.md) — drill into individual runs (now supports `--layer`)
- [`tycoon doctor`](../doctor.md) — broader environment health check, including the v0.1.7 layer-coverage row
- [Layered architecture recipe](../../recipes/layered-architecture.md) — the mental model behind the panels
- [Concepts → Observability is a side-effect of running](../../getting-started/concepts.md#3-observability-is-a-side-effect-of-running)
