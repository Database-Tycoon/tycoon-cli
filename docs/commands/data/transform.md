# `tycoon data transform`

Run dbt transformations against the warehouse. Five subcommands wrap the dbt CLI.

| Command | dbt equivalent |
|---|---|
| `tycoon data transform run` | `dbt run` |
| `tycoon data transform test` | `dbt test` |
| `tycoon data transform build` | `dbt build` |
| `tycoon data transform docs` | `dbt docs generate` + `dbt docs serve` |
| `tycoon data transform freshness` | `dbt source freshness` |

Every `run`, `test`, `build` and `docs` invocation is captured into `.tycoon/metadata.duckdb` (the observability DB) and re-exports the auto-generated `_tycoon_dbt_*` Rill dashboards. `freshness` records one entry in run history instead; see [its section](#freshness-check-how-recently-sources-were-loaded).

## Why not just use `dbt` directly?

You can — `tycoon run dbt ...` passes through. But `tycoon data transform` adds:

1. **dbt executable resolution** — uses the venv-colocated `dbt` so a system-wide `dbt` from a different install can't shadow the version tycoon pins.
2. **Profile resolution from `tycoon.yml`** — honors `dbt_profiles_dir` / `dbt_profile` / `dbt_target` from `tycoon.register dbt`'s persisted flags. CLI flags still win.
3. **Observability capture** — every run lands in `.tycoon/metadata.duckdb` for `tycoon data history`.
4. **Rill dashboard refresh** — re-exports the dbt-runs Parquet so the `_tycoon_dbt_usage` dashboard stays current.

## Common flags

`run`, `test` and `build` share these. `freshness` takes `--target` and `--select` but not `--full-refresh`:

```
-t, --target TEXT        dbt target name (dev / prod / ...). Default: tycoon.yml's
                         dbt_target, then dbt's own resolution
-s, --select TEXT        dbt model selection syntax (e.g. 'staging+', 'tag:nightly')
--full-refresh           Drop and recreate incremental models
-h, --help               Show this message and exit
```

## `run` — execute models

```bash
tycoon data transform run                          # all models
tycoon data transform run --select stg_widgets     # one model
tycoon data transform run --select staging+         # one model + descendants
tycoon data transform run --target prod             # specific target
tycoon data transform run --full-refresh            # rebuild incrementals
```

Equivalent to `dbt run` plus tycoon's observability bookkeeping.

## `test` — run dbt tests

```bash
tycoon data transform test                          # all tests
tycoon data transform test --select staging         # tests for a layer
```

Equivalent to `dbt test`. Pass / fail counts surface in `tycoon data history show <invocation_id>`.

## `build` — run + test together

```bash
tycoon data transform build                         # all models + tests
tycoon data transform build --select fct_orders+    # one model + descendants + their tests
```

Equivalent to `dbt build`. The recommended day-to-day command — combines `run` and `test` and stops if any test fails.

## `docs` — generate and serve dbt docs

```bash
tycoon data transform docs                          # default port 8081
tycoon data transform docs --port 9090
```

Wraps `dbt docs generate` followed by `dbt docs serve`. Press Ctrl-C to stop.

## `freshness`: check how recently sources were loaded

```bash
tycoon data transform freshness                         # every source with a freshness block
tycoon data transform freshness --select source:raw     # one source
tycoon data transform freshness --target prod
```

Runs `dbt source freshness` with the same dbt executable and the same target, profile and profiles-dir resolution as `build`. dbt's output streams as usual, and tycoon exits with dbt's own exit code, so a CI job gates on exactly what dbt decides:

| Result | Exit code |
|---|---|
| Every source is `pass` or `warn` | 0 |
| No source has a freshness block, or `--select` matched none | 0 |
| Any source is `error` (older than `error_after`) or hit a runtime error | 1 |
| dbt itself failed, for example an unknown target | 2 |

dbt only checks sources that have both a `loaded_at_field` and a `freshness` block. For a table loaded by dlt, `_dlt_load_id` holds the load time as epoch seconds in a string, so convert it before comparing:

```yaml
sources:
  - name: raw
    tables:
      - name: orders
        loaded_at_field: "to_timestamp(_dlt_load_id::double)"
        freshness:
          warn_after: {count: 1, period: day}
          error_after: {count: 2, period: day}
```

`_dlt_load_id::timestamp` does not work: DuckDB cannot cast that string to a timestamp, and the source fails with a `Conversion Error`. Load-time freshness also measures when tycoon last loaded the table, not when the publisher last updated the data behind it.

### Run history

Each run appends one `source freshness` entry to `tycoon data history`, with dbt's verdict for every source. `tycoon data history show <id>` lists each source with its status, the latest `loaded_at_field` value and its age, and prints dbt's error text for any source that hit a runtime error. See [`tycoon data history`](history.md#source-freshness-runs).

A freshness run does not write `dbt_runs` rows or refresh the Rill dashboards: dbt writes no `run_results.json` for it.

### dbt's log file

dbt 1.12 leaves a source that hit a runtime error out of `target/sources.json`, so tycoon also reads dbt's JSON log to recover that source and its error. For this command, tycoon passes `--log-format-file json --log-path .tycoon/logs/dbt-freshness`, which means:

- dbt's file log for freshness runs is `.tycoon/logs/dbt-freshness/dbt.log`, one JSON object per line.
- Freshness runs do not appear in `dbt_project/logs/dbt.log`. The other subcommands still write there.
- Terminal output is unchanged.

## Profile / target resolution

For each invocation, tycoon resolves the dbt CLI args in this order:

| What | Resolution |
|---|---|
| `--target` | CLI flag → `tycoon.yml`'s `dbt_target` → "dev" |
| `--profiles-dir` | `tycoon.yml`'s `dbt_profiles_dir` → `<dbt_project_dir>/profiles.yml` if co-located → none (dbt falls back to `~/.dbt/profiles.yml`) |
| `--profile` | `tycoon.yml`'s `dbt_profile` → none (dbt uses `dbt_project.yml`'s `profile:`) |

`tycoon register dbt --profiles-dir / --profile / --target` writes those keys into `tycoon.yml` so you don't pass them every invocation.

## MotherDuck targets need a token

When the resolved dbt target opens MotherDuck, through its `path` or any `attach:` entry starting with `md:` or `motherduck:`, every subcommand, `freshness` included, checks for a token before starting dbt. With none, it exits 1 with one line:

```
ERROR No MotherDuck token for md:analytics: export MOTHERDUCK_TOKEN and run again.
```

Without the check, dbt-duckdb would open a browser sign-in and wait for it. The check looks where dbt-duckdb looks, and when.

If the target's `path` is MotherDuck, the token has to be available when dbt-duckdb connects to it:

- `MOTHERDUCK_TOKEN` or `motherduck_token` is set in the environment.
- The path carries `?motherduck_token=<value>`.
- `config_options` sets `motherduck_token`.
- `settings` or the `motherduck` plugin's `config` sets the token, and no `attach:` entry is MotherDuck. With a MotherDuck attachment, dbt-duckdb applies `settings` and the plugin config only after connecting, so they don't count for the `path`.

If the `path` is a local file and only `attach:` entries are MotherDuck, any of the above counts, and so does a token in the query of any MotherDuck attachment. In `settings`, the plugin config and attach queries, dbt-duckdb reads `motherduck_token`, `token`, `MOTHERDUCK_TOKEN` and `TOKEN`, in that order, and the last one present wins, even when it is empty. Two `motherduck` plugin entries without an `alias` count as one, and the later entry wins, as in dbt-duckdb.

A token saved at `~/.duckdb/motherduck_token` does not count, as for `tycoon data query`. `tycoon data run-all` runs the same check before its dbt step, and so does `tycoon data analyze --build`.

## Observability captured per run

`.tycoon/metadata.duckdb` accumulates one row per invocation in `dbt_runs` (target, version, duration, success counts) and one row per model/test in `dbt_nodes` (status, exec time, rows_affected). v0.1.3+ also captures the manifest fingerprint into `dbt_manifest_snapshots` and a "what changed" diff into `dbt_schema_changes`.

`tycoon data history show <invocation_id>` is the terminal view over all of this.

## Related

- [`tycoon register dbt`](../register.md#tycoon-register-dbt) — set `dbt_target` etc. for transform runs
- [`tycoon data history`](history.md) — drill into a past invocation
- [Reference: Observability tables](../../reference/observability.md) — full schema of `dbt_runs` / `dbt_nodes` / `dbt_manifest_snapshots`
- [Concepts → The CLI is a thin facade over real tools](../../getting-started/concepts.md#4-the-cli-is-a-thin-facade-over-real-tools)
