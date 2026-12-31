# Observability reference

Every dlt ingest and every dbt invocation captures into a local DuckDB at `.tycoon/metadata.duckdb`. This page documents every table tycoon writes there and how `tycoon data history` reads it back.

## File location

`.tycoon/metadata.duckdb` (relative to the project root).

The file is **fully disposable**. Delete it to reset the run history without touching your warehouse:

```bash
tycoon data clean --metadata
```

Tycoon recreates the schema on the next ingest / dbt run.

## When tables get written

| Captured by | Tables populated |
|---|---|
| `tycoon data sources run` | `dlt_runs`, `dlt_rows_by_table`, `dlt_trace_runs`, `dlt_trace_steps`, `dlt_trace_jobs` |
| `tycoon data transform run/test/build` | `dbt_runs`, `dbt_nodes`, `dbt_manifest_snapshots`, `dbt_schema_changes` |

`tycoon run dbt …` (passthrough) is **deliberately not** captured — see [`tycoon run`](../commands/run.md#observability-is-not-captured-for-tycoon-run) for the rationale.

## dlt tables

### `dlt_runs`

One row per dlt load.

| Column | Type | Notes |
|---|---|---|
| `source_schema` | VARCHAR | The `raw_<source>` schema name |
| `load_id` | VARCHAR | dlt's load_id (UUID-ish) |
| `status` | INTEGER | 0 = success, non-zero = failure |
| `inserted_at` | TIMESTAMP | When dlt finalized the load |
| `schema_version_hash` | VARCHAR | dlt's schema-version fingerprint |
| `captured_at` | TIMESTAMP | When tycoon mirrored the row in |

### `dlt_rows_by_table`

One row per (load_id, table) pair.

| Column | Type | Notes |
|---|---|---|
| `source_schema` | VARCHAR | |
| `table_name` | VARCHAR | |
| `load_id` | VARCHAR | Foreign key to `dlt_runs` |
| `rows_loaded` | BIGINT | |
| `captured_at` | TIMESTAMP | |

For `write_disposition: append`, this is exact. For `replace` / `merge`, only the most recent load's counts stay accurate (replacement loads overwrite the underlying table).

### `dlt_trace_runs` (v0.1.3+)

One row per dlt invocation, populated from the pipeline's `trace.pickle` in dlt's working directory, `<pipelines_dir>/<name>/trace.pickle`. Capture reads it from the directory the pipeline actually ran in, so a `DLT_DATA_DIR` override is followed too. Without one, that's `~/.dlt/pipelines`.

| Column | Type | Notes |
|---|---|---|
| `transaction_id` | VARCHAR | dlt's transaction id |
| `pipeline_name` | VARCHAR | |
| `started_at` | TIMESTAMP | |
| `finished_at` | TIMESTAMP | |
| `duration_s` | DOUBLE | seconds |
| `engine_version` | VARCHAR | dlt version that ran |
| `success` | BOOLEAN | |
| `exception` | VARCHAR | NULL on success |
| `captured_at` | TIMESTAMP | |

### `dlt_trace_steps` (v0.1.3+)

Per-step timing breakdown.

| Column | Type | Notes |
|---|---|---|
| `transaction_id` | VARCHAR | Foreign key to `dlt_trace_runs` |
| `step` | VARCHAR | extract / normalize / load |
| `started_at` | TIMESTAMP | |
| `finished_at` | TIMESTAMP | |
| `duration_s` | DOUBLE | seconds |
| `step_exception` | VARCHAR | NULL on success |

### `dlt_trace_jobs` (v0.1.3+)

Per-job byte sizes and elapsed times.

| Column | Type | Notes |
|---|---|---|
| `transaction_id` | VARCHAR | Foreign key to `dlt_trace_runs` |
| `load_id` | VARCHAR | |
| `job_id` | VARCHAR | |
| `table_name` | VARCHAR | |
| `file_format` | VARCHAR | parquet / jsonl / etc. |
| `state` | VARCHAR | dlt's job state |
| `file_size_bytes` | BIGINT | |
| `elapsed_s` | DOUBLE | seconds |
| `failed_message` | VARCHAR | NULL on success |
| `created_at` | TIMESTAMP | |

## dbt tables

### `dbt_runs`

One row per dbt invocation.

| Column | Type | Notes |
|---|---|---|
| `invocation_id` | VARCHAR | dbt's invocation_id |
| `command` | VARCHAR | run / test / build / docs |
| `started_at` | TIMESTAMP | |
| `elapsed_s` | DOUBLE | seconds |
| `success` | BOOLEAN | |
| `models_ok` | INTEGER | |
| `models_error` | INTEGER | |
| `tests_passed` | INTEGER | |
| `tests_failed` | INTEGER | |
| `dbt_version` | VARCHAR | |
| `target_name` | VARCHAR | dev / prod / etc. |
| `captured_at` | TIMESTAMP | |

### `dbt_nodes`

One row per (model, test) per invocation.

| Column | Type | Notes |
|---|---|---|
| `invocation_id` | VARCHAR | Foreign key to `dbt_runs` |
| `node_name` | VARCHAR | |
| `resource_type` | VARCHAR | model / test / snapshot / seed |
| `status` | VARCHAR | |
| `execution_time_s` | DOUBLE | seconds |
| `rows_affected` | BIGINT | NULL for tests |
| `compile_time_s` | DOUBLE | seconds |
| `message` | VARCHAR | dbt's message (error text on failure, NULL on success) |

### `dbt_manifest_snapshots` (v0.1.3+)

One row per dbt invocation. Stores a fingerprint of `target/manifest.json` so subsequent invocations can compute schema diffs.

| Column | Type | Notes |
|---|---|---|
| `invocation_id` | VARCHAR | Foreign key to `dbt_runs` |
| `generated_at` | TIMESTAMP | The `generated_at` from the manifest itself |
| `dbt_schema_version` | VARCHAR | dbt manifest schema version |
| `fingerprint_json` | VARCHAR | Compact JSON: per-node SQL checksum + column name → type map |
| `captured_at` | TIMESTAMP | |

### `dbt_schema_changes` (v0.1.3+)

One row per change detected when comparing the latest snapshot against the previous one.

| Column | Type | Notes |
|---|---|---|
| `invocation_id` | VARCHAR | The invocation whose snapshot revealed the change |
| `prev_invocation_id` | VARCHAR | The invocation we diffed against |
| `change_type` | VARCHAR | `model_added`, `model_removed`, `sql_changed`, `column_added`, `column_removed`, `column_type_changed` |
| `unique_id` | VARCHAR | dbt's stable node id (e.g. `model.my_project.fct_orders`) |
| `column_name` | VARCHAR | NULL for `model_*` and `sql_changed` |
| `old_value` | VARCHAR | NULL for adds; previous type for `column_type_changed`; previous SHA for `sql_changed` |
| `new_value` | VARCHAR | NULL for removes |
| `captured_at` | TIMESTAMP | |

The first snapshot in a project's history doesn't produce any rows here — there's nothing to diff against. From the second invocation onwards, every change is one row.

## Parquet exports

After every capture, tycoon re-exports the same data to Parquet under `rill/tycoon_data/_tycoon/`:

```
rill/tycoon_data/_tycoon/
├── dlt_runs.parquet
├── dlt_rows_by_table.parquet
├── dlt_trace_runs.parquet
├── dlt_trace_steps.parquet
├── dlt_trace_jobs.parquet
├── dbt_runs.parquet
├── dbt_nodes.parquet
├── dbt_manifest_snapshots.parquet
└── dbt_schema_changes.parquet
```

The auto-generated `_tycoon_dlt_usage` and `_tycoon_dbt_usage` Rill dashboards read these via Rill's `local_file` connector. The Parquet export is what keeps dashboards current without manual refresh.

The files sit inside `rill/` because Rill only reads local files from its own project directory. `rill/tycoon_data/` has its own `.gitignore`, so git skips the exports. Up to v0.2.7 they were written to `data/parquet/`, which you can delete.

## Surfaces over this data

| Surface | What it shows |
|---|---|
| `tycoon data history` | Recent runs (terminal table) |
| `tycoon data history show <id>` | Drilldown for one run |
| `tycoon data status` | Per-source freshness + run count |
| `tycoon doctor` | "metadata DB present, N dlt + M dbt runs captured" |
| `_tycoon_dlt_usage` (Rill dashboard) | Time-series of ingestion success / row counts |
| `_tycoon_dbt_usage` (Rill dashboard) | Time-series of dbt invocations |
| `tycoon data query --db .tycoon/metadata.duckdb "..."` | Direct SQL access to anything above |

## Direct SQL examples

### Recent failures

```bash
tycoon data query --db .tycoon/metadata.duckdb \
  "SELECT command, target_name, started_at, models_error, tests_failed
   FROM dbt_runs
   WHERE success = false
   ORDER BY started_at DESC
   LIMIT 10"
```

### Which models changed SQL between runs

```bash
tycoon data query --db .tycoon/metadata.duckdb \
  "SELECT node_name, count(*) AS times_changed
   FROM dbt_schema_changes
   WHERE change_type = 'sql_changed'
   GROUP BY node_name
   ORDER BY times_changed DESC"
```

### Largest dlt loads by bytes

```bash
tycoon data query --db .tycoon/metadata.duckdb \
  "SELECT j.transaction_id, sum(j.file_size_bytes) AS total_bytes
   FROM dlt_trace_jobs j
   GROUP BY j.transaction_id
   ORDER BY total_bytes DESC
   LIMIT 10"
```

## Best-effort capture

A capture never changes the command's exit code when it fails on a DuckDB, file or value error. It prints a `WARN` line on stderr that names the cause instead. A missing or malformed `run_results.json` or `manifest.json`, or a missing `trace.pickle`, produces a no-op: the row just doesn't appear in the capture tables, and nothing is printed.

After an ingest, the dlt load and trace captures each print their own warning, for example `WARN Could not record dlt loads in run history at <path> (<cause>); the ingest itself was not affected.` A `trace.pickle` that dlt cannot turn into a dict, which is what a trace written by another dlt version does, prints `WARN Could not read the dlt trace for pipeline '<name>' (<cause>); ...` and the ingest carries on. A `trace.pickle` that cannot be unpickled at all is skipped without a warning for now.

After `tycoon data transform run`, `test` or `build`, and the dbt build in `tycoon data run-all`, tycoon adds the run to run history, captures `dbt_runs`, `dbt_nodes` and the manifest tables, and refreshes the Rill usage dashboards. Each step reports the failures it expects on stderr while the command keeps dbt's own exit code:

- Adding the run to run history. A run that could not be written to `.tycoon/metadata.duckdb`: `Warning: this run was not recorded in <path>: <cause>`.
- The dbt captures: `WARN Could not record the dbt run in run history at <path> (<cause>); ...` and `WARN Could not record dbt schema changes in run history at <path> (<cause>); ...`.
- Refreshing the Rill usage dashboards: `WARN Could not refresh the Rill usage dashboards (<cause>).`

A metadata file that cannot be opened or written is reported once. The "not recorded" line comes first and the later steps stay quiet about the same file. When dbt exits 0 without writing `run_results.json` there is no run to record, so the schema-changes warning reports it instead.

Any other error in the dbt steps is not hidden: it stops the command with exit code 1.

If captures stop showing up, check:

1. `.tycoon/metadata.duckdb` exists and is writable
2. The tycoon command actually completed (look at its own exit code)
3. For dlt traces: `<pipelines_dir>/<pipeline>/trace.pickle` exists, where `<pipelines_dir>` is `$DLT_DATA_DIR/pipelines` when that variable is set and `~/.dlt/pipelines` otherwise
4. For dbt manifests: `<dbt_project_dir>/target/manifest.json` exists after the run

## Related

- [`tycoon data history`](../commands/data/history.md)
- [`tycoon data clean`](../commands/data/query.md#clean-remove-warehouse-files) — `--metadata` flag
- [v0.1.3 release notes](../releases/v0.1.3.md) — observability v2 (trace + manifest) shipping notes
