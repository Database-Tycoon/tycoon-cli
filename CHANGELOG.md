All notable changes to this project will be documented in this file. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.6] - 2026-12-11

_Headline: **MotherDuck token checks + Apache Ossie semantics**. Every command that opens MotherDuck now checks for a token the same way and exits with a one-line message instead of opening a browser sign-in. `tycoon semantics scaffold` writes the Apache Ossie format, and `tycoon semantics upgrade` converts a hand-edited OSI v0.1.1 file. Also here: `tycoon.yml` rewrites keep keys tycoon doesn't know about, and the city opens framed on the whole city._

### Added

- **The metadata schema has a `source_freshness_checked` event type** ([#570][], part of [#340][]). One event records one `dbt source freshness` run in the `events` table of `.tycoon/metadata.duckdb`: the target, the `--select` scope, dbt's invocation id, the duration, dbt's exit code, an invocation-level error, and dbt's verdict for each source with its `max_loaded_at`, age and error text. A new reader in `tycoon.observability` builds it from `target/sources.json` and dbt's JSON log, because dbt 1.12 leaves a source that hit a runtime error out of `sources.json`, and `data history`'s read model lists it as a `source freshness` run. Nothing writes the event yet, so nothing changes for users in this release. No table or column changes; tycoon 0.1.10 to 0.2.5 skip rows of this type and return every other event, so a project can still go back to an older version. A source whose `loaded_at_field` holds only NULLs is recorded with no `max_loaded_at` and no age, because dbt 1.12 writes year 1 and a 2,000-year age for it ([#611][]). For contributors.
- **A deprecation policy, and warning classes for code that imports tycoon** ([#189][]). The new [compatibility page](https://database-tycoon.github.io/tycoon-cli/reference/compatibility/) says how tycoon retires a command, option or `tycoon.yml` setting: the release that deprecates it keeps it working and warns, the changelog lists it under Deprecated, and it stays until at least the next minor release. `tycoon.deprecation` holds the warning classes (`TycoonWarning`, `TycoonDeprecationWarning`, `TycoonConfigWarning`), which Python code and pytest can filter or turn into errors by class. The page also covers hiding or escalating them with `PYTHONWARNINGS`. No command emits one yet, so command output is unchanged.
- **Changelog entries go in their own file under `changelog.d/`** ([#620][]). A PR adds `<issue>.<section>.md`, for example `571.fixed.md`, instead of editing `CHANGELOG.md`, so two PRs no longer conflict in the `[Unreleased]` section and a merge no longer forces a rebase of every PR behind it. At release, `scripts/assemble_changelog.py` moves the fragments under `[Unreleased]` in Keep a Changelog section order, sorted by issue number, merges their link references and deletes them; `--check` reports a bad name or an unknown section without changing anything. Entries already in `CHANGELOG.md`, and open PRs that still add theirs there, keep working. For contributors.

### Changed

- **`tycoon doctor` no longer reports a cached MotherDuck sign-in as working auth** ([#490][]). Since v0.1.2, a non-empty `~/.duckdb/stored_tokens`, `~/.duckdb/motherduck_token`, `~/.config/motherduck/token` or `~/Library/Application Support/motherduck/token` was shown as `OK MotherDuck auth: OAuth (cached session)`, but DuckDB still opens a browser sign-in with only that file present, so `tycoon data query` and the other commands that open MotherDuck refuse to run. Doctor now applies the same rule as those commands: a token counts when `MOTHERDUCK_TOKEN` or `motherduck_token` is set to a non-blank value, or when the `database.warehouse` connection string carries `motherduck_token=<value>`. The lower-case variable and the connection string were not recognised by doctor before. With only a cached file, doctor prints an error that names the file and says to export `MOTHERDUCK_TOKEN`; with nothing at all, it says to export `MOTHERDUCK_TOKEN` and no longer suggests the browser sign-in. If you relied on the cached sign-in, export `MOTHERDUCK_TOKEN` (get one at [app.motherduck.com/token](https://app.motherduck.com/token)).
- **The city opens framed on the whole city** ([#386][]). The opening camera used to size itself from the flat footprint of the catalog, so a real catalog could open as a thin strip of buildings in a frame of grass with its tallest towers cut off at the top. The opening view is now fitted to the city in three dimensions, rooftop spires and usage beacons included, with a small margin. It refits when the window is resized until you move the camera, and `H` or `Home` returns to it. It follows an `R` refresh to a changed catalog, and `H` pressed in the second after a drag lands on it rather than drifting with the drag's inertia. The fit frames the full canvas, so the always-on legend can still cover part of the city at some window sizes; that is a follow-up.
- **`tycoon semantics scaffold` writes the current Apache Ossie format, and `semantics doctor` validates against it** ([#535][]). OSI is now Apache Ossie, and its reference converters accept only version `0.3.0.dev0` with the model at the root of the document. The scaffold used to write OSI v0.1.1, with the model nested in a `semantic_model:` list, which `ossie-omni export` rejected with `Unsupported Ossie version '0.1.1'`. It now writes `version: 0.3.0.dev0` with `name`, `datasets`, `metrics` and `relationships` at the root. Datasets and fields are otherwise unchanged. `tycoon semantics doctor` and the OSI check in `tycoon doctor` validate against the Ossie schema bundled with tycoon, so a v0.1.1 file no longer passes. A file that still has its `# @generated by tycoon semantics` first line is rewritten in the new format by the next `tycoon semantics scaffold`. `0.3.0.dev0` is an unreleased version of the specification, so the format can change again before Ossie's first release.
- **`tycoon semantics upgrade` converts a hand-edited OSI v0.1.1 file to the Ossie format** ([#535][]). A file whose `# @generated by tycoon semantics` first line was removed belongs to you, so the scaffold never regenerates it, and after the format change it failed every Ossie converter. `tycoon semantics scaffold` still leaves such a file alone, and its warning now names `tycoon semantics upgrade --force`. Without `--force`, `upgrade` only reports what the rewrite would keep and drop. With `--force` it copies the file to `osi.yaml.bak`, then rewrites it and keeps its datasets, metrics, relationships and non-ASCII text. `custom_extensions` become `nonportable_extensions`, with their JSON-string `data` parsed into an object (`ai_context` and any existing `nonportable_extensions` are kept as written), and the top-level `dialects` and `vendors` lists, which Ossie has no place for, are dropped. YAML comments, inline ones included, can't be kept, so the command says how many lines had them. A file it can't convert safely, such as one with several semantic models, extension `data` that isn't a JSON object, top-level keys v0.1.1 doesn't allow next to `semantic_model`, or both `custom_extensions` and `nonportable_extensions` on one entry, is left unchanged with an error saying why, and so is a file whose rewrite fails partway, for example on a full disk. `tycoon semantics doctor` and `tycoon doctor` now report a v0.1.1 file in one line naming the command that fixes it, instead of a list of schema errors.

### Fixed

- **`tycoon data layers` prints a source's last sync with its UTC offset, like `data status` and `data history`** ([#557][]). The Last Sync column showed local time without an offset, so the same run read `14:05` here and `2026-12-03 14:05 -0500` in the other two commands. It now prints the shared format, and the freshness labels (`12m ago`) come from the same code as `data status`. Stored timestamps are unchanged; only the display moves.
- **`tycoon data status` prints Last Sync in local time, like `data history` and `data layers`** ([#322][]). Last Sync was printed in UTC while the other two commands converted to your time zone, so one run showed two different clock times. It now prints local time, ending with its UTC offset, as in `2026-12-03 14:05 -0500`. `data history` (the list and `show`) prints the offset too, so its When column is six characters wider. Stored timestamps are unchanged; only the display moves.
- **Rewriting `tycoon.yml` no longer deletes keys tycoon doesn't know about** ([#563][], part of [#189][]). `tycoon data sources add` and `data sources remove` rewrite `tycoon.yml`, and every key the project models didn't declare was deleted on the way, with no warning. That removed the `description:` three bundled templates write, the `warehouse_connection.account` that `tycoon register warehouse` reads for its Snowflake account-mismatch hint, the `stack.orchestrator` and `ask:` keys projects created before 0.1.10 still carry, and any key you added yourself, at any level of the file. Those keys now survive a rewrite exactly as written, including a key with no value, a key such as `on`, `yes` or `1` that YAML reads as a boolean or a number, and values such as dates, `yes` or `12:30:00` that tycoon would otherwise rewrite in another form. `description` and `warehouse_connection` are now fields of the project model and accept any value, as before. Known keys are written exactly as before, and tycoon still doesn't act on any of the kept keys.
- **`tycoon doctor` warns when a project's dlt state can't be kept per project** ([#524][]). In a project whose `.tycoon/dlt` can't be written, such as a read-only checkout, runs fall back to dlt's shared `~/.dlt/pipelines`, but doctor still printed `OK dlt state: kept per project`. Doctor now runs the same write check as a run and prints a WARN naming the directory, the reason, and the shared directory the runs use, for a local raw database and for a MotherDuck one. To make that check, doctor creates an empty `.tycoon/dlt/pipelines` when it is missing, as the next run would.
- **`tycoon doctor` no longer suggests `uv add database-tycoon` for a `.venv` on an unsupported Python** ([#524][]). A working `.venv` on Python 3.11 or 3.14 with tycoon installed elsewhere was told to run `uv add database-tycoon`, which can't resolve against tycoon's `>=3.12,<3.14`. Doctor now reads the version from `.venv/pyvenv.cfg`, names it and the supported range, and suggests `tycoon setup --python 3.13 --force`, which rebuilds the `.venv` and re-resolves the project's dependencies. A `.venv` on 3.12 or 3.13, or one whose `pyvenv.cfg` has no readable version, gets the same advice as before.
- **`tycoon data schema --schema` no longer blames the pattern when no database could be read** ([#524][]). When the database was missing, or the MotherDuck connection failed, the WARN row was followed by `No tables in a schema matching '<pattern>'`, which pointed at the pattern when the database was the problem. That line now prints only when at least one database was read and none of them had a matching table.
- **`tycoon city` renders a project whose warehouse is on MotherDuck** ([#511][]). With `database.warehouse: md:<db>` or `motherduck:<db>` in `tycoon.yml`, the city joined the catalog name onto the project directory and failed with `Database file not found: <project>/md:<db>`. The warehouse is now read as a MotherDuck catalog, so the city shows it with the project's dbt lineage and run history, as `tycoon city --path md:<db>` could not. With no MotherDuck token, `tycoon city`, `tycoon-city` and `tycoon-city export` on such a project exit 1 with the same one-line message as an `md:` path, before connecting. Errors name the warehouse without its query string. Projects with a local warehouse are unaffected.
- **`tycoon fire --run <history id>` no longer shows the previous run for a transform that captured nothing** ([#524][]). When `run_results.json` was stale, `tycoon data transform` skipped the capture but still recorded the run in `tycoon data history`, and `fire --run` with that history id showed the failures of the previous run of the same command if it had been captured in the last 10 minutes. A capture now matches a history id only when no other dbt run was recorded between the two, so that id reports `No run found` instead.
- **`tycoon data transform` and `data run-all` no longer open a MotherDuck browser sign-in when no token is set** ([#492][]). tycoon runs dbt as a subprocess, and dbt-duckdb opens the MotherDuck connection itself, so a profile pointing at `md:` or `motherduck:` with no token reached the same browser sign-in [#460][] fixed for `data query`: a surprise at a terminal and a hang in a script, CI job or agent. `transform run`, `test`, `build` and `docs`, `data analyze --build`, and the dbt step of `run-all` now exit 1 before starting dbt with the same `No MotherDuck token for md:<db>` line as `data query`. This includes running at a terminal, where dbt used to wait for the browser sign-in: export `MOTHERDUCK_TOKEN` instead. The check reads the resolved dbt target the way dbt-duckdb does. Its `path` and every `attach:` entry count, so a target that writes to a local file and attaches an `md:` database is covered too. An `md:` `path` needs a token when dbt-duckdb connects: in `MOTHERDUCK_TOKEN` or `motherduck_token`, in the path's own query, in `config_options`, or in `settings` or the `motherduck` plugin's `config` (these two count only when no `attach:` entry is MotherDuck, because dbt-duckdb applies them after connecting otherwise). For `md:` attachments on a local `path`, `settings`, the plugin config and any attachment's query all count. dbt-duckdb's spellings `motherduck_token`, `token`, `MOTHERDUCK_TOKEN` and `TOKEN` are all accepted there. Local DuckDB targets are unaffected.
- **City build ages no longer drift by the local UTC offset** ([#327][]). The CLI records run times in `.tycoon/metadata.duckdb` as the local wall clock of the machine that wrote them, but the city read them as UTC. West of UTC a build that had just finished read as hours old, so recent-build traffic never showed; east of UTC it read as in the future and its age showed as zero. The city now converts each stored time to UTC as it reads it, the way `tycoon data status` already did, so build ages, load ages, schema-drift ages and the run times in `runs.json` are right in every zone. Existing metadata files work as they are: nothing is migrated and the stored format is unchanged. The conversion uses the time zone of the machine reading the file, so the times are exact only when the file is read in the zone it was written in. A file moved to a machine in another zone reads off by the difference, and a run recorded during the hour repeated when daylight saving time ends can read an hour off.
- **`tycoon register warehouse` recognises the same MotherDuck tokens as every other command** ([#553][]). Registering an `md:` warehouse warned about a missing token whenever `MOTHERDUCK_TOKEN` was unset, even with the lower-case `motherduck_token` exported, and stayed silent when `MOTHERDUCK_TOKEN` held only spaces. It now uses the same check as `data query`, `data schema` and `data sync`: either spelling counts, and a blank value doesn't. The warning now reads `No MotherDuck token found` and names both variables. The register, installation, environment-variable and MotherDuck recipe docs no longer offer `motherduck connect` as an alternative to a token, since `data query`, `data schema` and `data sync` exit without one.
- **The description in a generated `osi.yaml` no longer promises to keep hand-edited metrics** ([#548][]). It said metrics and relationships added by hand would be preserved on regenerate while the first-line sentinel stayed in place. The opposite was true: with the sentinel there, the next `tycoon semantics scaffold`, including the one after `tycoon data transform`, rewrote the whole file and dropped them. The description now says to remove the sentinel before editing by hand. Existing files keep the old text until they are regenerated.
- **The first run on a MotherDuck raw database keeps its dlt state when `restore_from_destination` is off** ([#524][]). Since v0.2.5 each project keeps its own dlt state, and the first run after upgrading decides whether to copy the shared state. With a raw database on MotherDuck, tycoon skipped that decision and left it to dlt to restore state from MotherDuck. With `restore_from_destination` off, the run started fresh instead, and an append resource could load its rows a second time. The run now copies the shared state as is and warns, as it already did for a local raw database it couldn't check. `tycoon doctor`, which printed `dlt state: skipped` for a MotherDuck raw database, now reports the same plan as the run, so it warns before that copy. Neither one connects to MotherDuck to make this decision.
- **An unset `${...}` token in a MotherDuck connection string no longer counts as a token** ([#554][]). With `warehouse: md:analytics?motherduck_token=${MOTHERDUCK_TOKEN}` in `tycoon.yml` and the variable unset, tycoon left the literal `${MOTHERDUCK_TOKEN}` in place and the token check accepted it, so the command went on to DuckDB, which opened a browser sign-in. Every MotherDuck token check in tycoon and in the city renderer now treats a `${...}` left in the token as no token, so `tycoon data query`, `data schema`, `data sync` (including `--from`, which is never interpolated), `semantics scaffold` and the renderer exit 1 before connecting. Their message names the variable but never a `${VAR:-default}` default: `motherduck_token holds ${MOTHERDUCK_TOKEN}, which was not expanded; export MOTHERDUCK_TOKEN and run again.` In `tycoon.yml`, a set variable is expanded into the token as before, and `MOTHERDUCK_TOKEN` in the environment still counts on its own. The dbt target check behind `tycoon data transform` and `data run-all` applies the same rule to a token in `config_options`, `settings`, the `motherduck` plugin's `config` and an attachment's query, since dbt never expands `${...}`. `tycoon doctor` no longer reports `MotherDuck auth: token (connection string)` for a connection string whose token is an unset `${...}`; it reports that no token is configured, as it does for a string with no token at all.

### Security

- **A source restored after a failed `sources add --force` keeps its `${VAR}` references** ([#563][]). When `tycoon data sources add --force --no-prompt` replaced a source and the new source's install failed, tycoon put the old source back, but wrote each `${VAR}` reference in it, such as a token in `config:`, as the value of the variable. The secret then sat in `tycoon.yml` in plain text. The restored source is now written with its references as they were.
- **The CI risk check fails when the base branch has no `check_ci_risks.py`** ([#523][]). The check runs the script from the PR's base commit so a PR cannot edit the rules that judge it, but when the base had no copy it ran the PR's own, which a PR could replace with an empty checker. The step now fails with an error asking for a rebase onto a branch that has the script. For contributors; installing tycoon from PyPI is unaffected.
- **`tycoon init` in an existing repository now ignores secret files** ([#494][]). When the project already had a `.gitignore`, `init` skipped it, so `.env`, `.dlt/secrets.toml` and `profiles.yml` files stayed trackable and a later `git add .` could commit credentials. `init` now appends whichever of those rules are missing, under an `# Added by tycoon` comment, and leaves the existing lines alone. Running it again adds nothing. `tycoon init --upgrade` adds the missing rules to an existing project the same way. A `profiles.yml` rule you wrote yourself is never undercut: tycoon adds its `!dbt_project/profiles.yml` exception only when it adds the blanket rule in the same edit.

[#189]: https://github.com/Database-Tycoon/tycoon-cli/issues/189
[#322]: https://github.com/Database-Tycoon/tycoon-cli/issues/322
[#327]: https://github.com/Database-Tycoon/tycoon-cli/issues/327
[#340]: https://github.com/Database-Tycoon/tycoon-cli/issues/340
[#386]: https://github.com/Database-Tycoon/tycoon-cli/issues/386
[#460]: https://github.com/Database-Tycoon/tycoon-cli/issues/460
[#490]: https://github.com/Database-Tycoon/tycoon-cli/issues/490
[#492]: https://github.com/Database-Tycoon/tycoon-cli/issues/492
[#494]: https://github.com/Database-Tycoon/tycoon-cli/issues/494
[#511]: https://github.com/Database-Tycoon/tycoon-cli/issues/511
[#523]: https://github.com/Database-Tycoon/tycoon-cli/issues/523
[#524]: https://github.com/Database-Tycoon/tycoon-cli/issues/524
[#535]: https://github.com/Database-Tycoon/tycoon-cli/issues/535
[#548]: https://github.com/Database-Tycoon/tycoon-cli/issues/548
[#553]: https://github.com/Database-Tycoon/tycoon-cli/issues/553
[#554]: https://github.com/Database-Tycoon/tycoon-cli/issues/554
[#557]: https://github.com/Database-Tycoon/tycoon-cli/issues/557
[#563]: https://github.com/Database-Tycoon/tycoon-cli/issues/563
[#570]: https://github.com/Database-Tycoon/tycoon-cli/issues/570
[#611]: https://github.com/Database-Tycoon/tycoon-cli/issues/611
[#620]: https://github.com/Database-Tycoon/tycoon-cli/issues/620

## [0.2.5] - 2026-11-20

### Added

- **`tycoon data sources run`, `data sources run-all` and `data run-all` can load into a MotherDuck raw database** ([#447][], part of [#430][]). With `database.raw: md:<name>` (or `motherduck:<name>`) the commands used to exit before running anything; they now hand the raw target to the runner, which builds `dlt.destinations.motherduck(...)` through one helper, `raw_destination()`, and every source shim uses the same helper. A raw database that is a local file takes the same path as before. Editing `database.raw` and `database.warehouse` in `tycoon.yml` is not enough to move a whole project: dbt reads `dbt_project/profiles.yml`, which neither that edit nor `tycoon register warehouse --type motherduck` touches (the command writes only `tycoon.yml`), so `transform` would keep building local files. Point the profile's `path` and its `raw` attach at the `md:` names too, or start a new project with `tycoon init` choosing MotherDuck, which writes both. Things to know before switching a project from a file to `md:`: the MotherDuck database must exist first (dlt does not create it; the error says so), `MOTHERDUCK_TOKEN` must be exported in the shell that runs tycoon (tycoon does not read `.env` files), dlt's MotherDuck loader needs `pyarrow` (install the `database-tycoon[motherduck]` extra, see [#459][]; the error says so), and dlt's incremental cursors start over because dlt keeps them in the destination, so the first `md:` run reloads from each source's initial value and rows already in the local file are not copied. The legacy-table warning and the run capture into `.tycoon/metadata.duckdb` do not run for an `md:` raw, so run history is not recorded for those loads. The three built-in demo pipelines (`nyc-dot`, `mta-gtfs`, `mta-bus-speeds`) stay local-only. A catalog source whose `_run.py` was installed before this release has to be re-installed to load into MotherDuck; the error names the file to delete.
- **`tycoon semantics scaffold` and the post-transform OSI scaffold read a MotherDuck warehouse** ([#298][]). With `database.warehouse: md:<db>` both open the database through `config.warehouse_target` and read only that catalog's tables, so the other databases on the account are never listed. Dataset sources come out as `<db>.<schema>.<table>`. With no MotherDuck token, `semantics scaffold` exits 1 before connecting with the same `No MotherDuck token for md:<db>` line as `data query`, and the automatic scaffold is skipped with a one-line note, because DuckDB would otherwise open a browser sign-in. The token sources are the ones `data query` accepts, so a token saved at `~/.duckdb/motherduck_token` does not count. If the database cannot be opened or read, `semantics scaffold` prints the error with the token redacted and exits 1 without touching `osi.yaml`, and the automatic scaffold prints the same error as a one-line note. `motherduck:` and upper-case `MD:` targets are recognised as MotherDuck too. Local DuckDB warehouses produce the same output as before.
- **`database-tycoon[motherduck]` extra for MotherDuck raw loads** ([#459][], part of [#430][]). dlt loads into MotherDuck through Parquet and needs `pyarrow`, which a base install does not carry. The new extra pulls in `dlt[motherduck]` at the same exact version as the base `dlt[duckdb]` pin, which adds `pyarrow` and nothing else to `uv.lock`. A base install is unchanged. The missing-`pyarrow` error now names `pip install 'database-tycoon[motherduck]'` instead of `pip install pyarrow`, and `data sources run` and `run-all` print pipeline errors without letting Rich read `[...]` as markup, so the extra's name survives on screen.
- **Failing tests in the terminal: `tycoon fire` and `tycoon firehouse`** ([#306][]). `tycoon fire` lists the failing tests (a test in `fail` or `error`) that the 3D city draws as buildings on fire, and `tycoon firehouse` counts them as fire trucks on duty. Each test counts by its newest result across the captured runs, as in the city, so a later `dbt run` that runs no tests leaves earlier failures listed. A model that failed to build is not a fire: both commands then say how many models failed and point at `tycoon data history`. `fire --run <id>` shows one run and takes the run ids `tycoon data history` prints or a dbt invocation id prefix; an ambiguous prefix is an error.
- **`tycoon data layers`** ([#306][]). The sources, staging, intermediate and marts layers, with the vendor of every object (dlt, Fivetran or dbt). Each model shows its status in its latest run and when it last built successfully, and each layer's summary names the newest successful build in the layer and counts the models that failed in their latest run.
- **`tycoon data sources explore`** ([#306][]). Inspect a source's schema, sample rows and run history without leaving the terminal. `--sample` takes 1 or more rows.
- **`tycoon data query --format`** ([#391][]). `--format csv`, `json` or `markdown` prints the result rows and nothing else, so a script or notebook can read them without parsing a terminal table. In JSON, a NaN or infinite `DOUBLE` is `null` so that strict parsers can read the output; in every machine format a `BLOB` is hex and an `INTERVAL` is an ISO 8601 duration. The default `table` format no longer squashes a wide result until every header reads `ro…`: when the columns don't fit the terminal, each row prints as its own block of column names and values, like `psql`'s expanded display, and an empty result lists the column names instead.
- **`tycoon data schema` can show one database or one schema** ([#393][]). `--raw` and `--warehouse` pick one database, and `--schema` takes a schema name or a glob such as `'raw_*'`. dlt's `_dlt_*` bookkeeping tables are now left out by default, with a count of how many were hidden; `--include-dlt` lists them. On a MotherDuck database, `--exact` counts only the tables left after these filters, and with `--raw` or `--warehouse` the MotherDuck token check covers only the database shown.
- **A mental model of the city map, for contributors reviewing city PRs** ([#323][]). `docs/city/mental-model.md` maps each data-stack concept (source, table, dbt model, test, run, freshness SLA, docs coverage) to what it becomes on the `tycoon city` map and the `city.json` field it comes from, walks one worked example from the `csv-import` template to the rendered city, and gives reviewers a table of which layer a PR touches plus a short checklist. `docs/city/` is withheld from the published docs site, so the page renders only under `tycoon docs serve` and on GitHub.

### Changed

- **Working on tycoon needs uv 0.12.22 or later** ([#493][]). `uv.lock` depended on which uv last locked it: older releases wrote it in an older format, so a one-line dependency change could come out as a much larger diff. The minimum now lives in `required-version` in `pyproject.toml`, CI installs the newest uv that satisfies it, and `uv.lock` is relocked once at the current format (no package versions change). For contributors; installing tycoon from PyPI is unaffected.
- **The publish workflow refuses a tag that isn't on `main`** ([#473][]). The release process tags `main` after the release branch merges into it, but nothing checked that. v0.2.4 was tagged on its release branch and published to PyPI while `main` still pointed at v0.2.3, and `main` caught up three days later. Preflight now fails when the tagged commit is not on `main`, before anything builds. A tag pushed too early can stay where it is if the promotion PR merges as a merge commit: merge it, then re-run the job. A squash or rebase merge never puts the tagged commit on `main`, so the tag has to be re-created there.
- **Steps that run after a load skip a MotherDuck raw database** ([#448][], part of [#430][]). The legacy-table warning, the dlt run capture into `.tycoon/metadata.duckdb`, the dbt staging auto-scaffold after `data sources run`, and `tycoon data analyze` all assume the raw database is a local file. On `database.raw: md:<name>` the first two skip silently and the auto-scaffold skips with one line. `tycoon data analyze` is an explicit command, so it exits 1 with one line saying it reads a local raw file, as it already did in v0.2.3 and v0.2.4. Run history for an `md:` raw is therefore not captured yet. A project on a local raw file is unchanged. `src/tycoon/ingestion/ducklake_config.py`, which had no callers, is deleted.
- **`tycoon init` scaffolds a new dbt project inline, not as a sibling repo** ([#259][], PR [#260][]). "Create new" in the dbt wizard step now defaults to `<project>/dbt_project` instead of `../<project>-dbt`, matching the Rill step's existing inline default and the `dbt_project_dir` schema default, so a fresh `tycoon init` produces one folder, one `git init`, instead of two repos that have to be cloned and tracked separately. Registering an *existing* dbt project (local path or GitHub URL) is unaffected and still accepts a sibling location; a cloned URL still defaults beside the project rather than inside it, since cloning brings its own `.git`. The project's parent-directory boundary (#65) is now enforced the moment a path is entered in the wizard, not only the first time a command reads it from `tycoon.yml`. When tycoon itself scaffolds the inline project, the generated `.gitignore` no longer ignores its `dbt_project/profiles.yml` (it holds relative DuckDB paths only, no secrets), so a fresh clone can run `tycoon data transform` without regenerating it by hand. A dbt project tycoon did not create, such as one the wizard detected, keeps its `profiles.yml` ignored, since it may hold credentials.

### Removed

- **Jira PTC keys are no longer accepted in PR titles, and the Jira sync workflow is gone** ([#351][]). The project moved its tracking from the Jira PTC board to GitHub issues and the Tycoon CLI project on 2026-10-09, so the PR title check now accepts `gh-<N>` scopes only, and `CONTRIBUTING.md` and the contributor skills no longer describe `PTC-<N>` as an option. `.github/workflows/jira-sync.yml` is deleted: its `JIRA_EMAIL` and `JIRA_API_TOKEN` secrets were never set, so every run exited without syncing anything. Existing commits, changelog entries and release notes that cite `PTC-<N>` keys are unchanged. For contributors.

### Security

- **Releases publish with `pypa/gh-action-pypi-publish` v1.14.3** ([#500][]). The TestPyPI and PyPI jobs in `publish.yml` pinned v1.14.2, which advisory GHSA-5xjx-3w67-w9x9 lists as affected. Both now pin v1.14.3 by commit SHA. For contributors; installing tycoon from PyPI is unaffected.
- **Local secret files can no longer be committed by accident** ([#410][]). The repository's `.gitignore` now covers `.env`, `.env.*` and any `.dlt/secrets.toml`, so credentials a contributor keeps for local runs stay out of commits in this public repo. `.env.example` stays committable, and a test fails if these rules are ever dropped. This changes nothing in the published package.
- **A MotherDuck token in a connection string no longer shows up in output** ([#510][]). With a source such as `md:analytics?motherduck_token=${MOTHERDUCK_TOKEN}`, `tycoon data sync` printed the full string on every copied-table line, and the token could also appear in skip reasons and in `Sync failed`. `tycoon city` printed it in its `Serving` line, logged it, and could repeat it in a catalog error. All of these now show `md:analytics`, with the query string dropped or the token masked; the full string is still used to connect.
- **Locked dependencies with open security advisories are refreshed** ([#526][]). `uv.lock` now resolves GitPython 3.2.1, certifi 2026.10.23, anyio 4.14.2, urllib3 2.8.0, msgpack 1.2.4, fsspec 2026.9.0, setuptools 84.2.1, idna 3.20 and Pygments 2.21.0. The `docs` extra pins mkdocs-material 9.8.1, which brings pymdown-extensions 13.1 and fixes an XSS in the docs site's search suggestions. The city's web tooling moves to vite 6.4.6. A plain `pip install database-tycoon` already picked up the patched transitive versions; this changes what developers and CI install. sqlparse stays below 0.6.0 until dbt-core allows it (#347).

### Fixed

- **The city inspector lists off-map dbt sources under UPSTREAM** ([#387][]). v0.2.4 added `objects[].dbt.external_upstream` to the export, but the inspector still listed only the model's edges, so a staging model whose inputs all live outside the warehouse showed its upstream as "none". The inspector now lists those sources after the edges, marked as outside this warehouse and not measured, with dbt's freshness verdict when there is one. They have no link to fly to, because the city draws no building for them. "none" now means the model has no inputs at all. Clicking text in a city panel, or dragging from a panel onto the map, no longer closes the inspector or selects the building behind the pointer.
- **`tycoon doctor` no longer calls a working `.venv` without tycoon "empty or broken"** ([#392][]). A project whose `.venv` was healthy, but with tycoon installed as a separate uv tool, got told to run `tycoon setup --force`, which re-resolves every dependency and in one project downgraded duckdb and dbt-core. Doctor now checks whether the `.venv` can run Python. If it can, doctor says built-in sources and dbt keep working from the tool install, but catalog sources need tycoon in the `.venv`: their dependencies install into the `.venv` while tycoon imports them from its own environment. It suggests `uv add database-tycoon` (or `uv pip install --python .venv database-tycoon` without a `pyproject.toml`), noting that tycoon's exact pins will apply. The rebuild advice is kept for a `.venv` that is empty, a plain file, or missing its interpreter. On Windows, doctor also finds tycoon at `.venv/Scripts/tycoon.exe`, not only `.venv/bin/tycoon`.
- **An `md:` target with no MotherDuck token fails at once instead of opening a browser sign-in** ([#460][]). With no token, DuckDB's MotherDuck extension starts a browser sign-in and waits, so `tycoon data query` on an `md:` warehouse sat on the sign-in page for about a minute, and in a script or CI job it hung. `data query`, `data schema` and `data sync` now check before they connect and exit 1 with `No MotherDuck token for md:<db>: export MOTHERDUCK_TOKEN and run again.` A token counts when `MOTHERDUCK_TOKEN` or `motherduck_token` is set or when the connection string carries `motherduck_token=<value>`. The file `~/.duckdb/motherduck_token` does not count: on DuckDB 1.5.4 a valid token in that file, with both variables unset, still started the browser sign-in. Projects on local DuckDB files never reach the check.
- **`tycoon city` refuses an `md:` or `motherduck:` catalog with no MotherDuck token** ([#460][]). `tycoon city --path md:<db>`, `tycoon-city` and `tycoon-city export` now exit 1 with the same one-line message instead of starting the server and opening a browser sign-in on the first request. The renderer accepts the same token sources as the CLI: `MOTHERDUCK_TOKEN` or `motherduck_token` in the environment, or `motherduck_token=<value>` in the catalog string. Local files and project directories are unaffected.
- **`tycoon city`, `tycoon-city` and `tycoon data sync` accept a `motherduck:` target** ([#446][], follow-up to [#308][]). v0.2.4 taught the rest of tycoon the `motherduck:` prefix, but the city renderer and `data sync` still only recognised `md:`. The catalog name shown in the city's status strip now drops the `motherduck:` prefix the same way it drops `md:`, and a `motherduck:` catalog is not looked up as a file for `pricing.toml` or for the load cache. `tycoon_city` does not import `tycoon`, so it carries its own copy of the prefix rule.
- **Projects no longer share dlt state, so a same-named source can't load duplicate rows** ([#394][]). Tycoon ran every pipeline in dlt's default `~/.dlt/pipelines`, which every project on the machine shares, and named each pipeline after its source. Two projects with a `github` source shared one incremental cursor: after one project moved it, the other reloaded rows it already had, with no error. Each project now keeps its dlt state in `<project>/.tycoon/dlt/pipelines`, which a new project's `.gitignore` excludes and which carries its own `.gitignore` for existing projects. The first run of each pipeline after upgrading copies the shared state in only when it matches what that project last loaded. When it doesn't, dlt restores the project's own state from its raw database, and a project that never loaded the dataset starts fresh. Where nothing can be checked, the shared state is copied with a warning, as the run would have used it before. The shared directory is never moved or deleted. `tycoon doctor` reports what each source's next run will do, and a `DLT_DATA_DIR` you set yourself is left alone. If `.tycoon/dlt/` can't be written, for example on a read-only checkout, the run warns in one line and keeps using the shared directory, so it still loads.
- **dlt trace capture follows the pipeline's working directory** ([#394][]). Run-history capture read `trace.pickle` from a hard-coded `~/.dlt/pipelines`, so a pipeline that ran anywhere else, for example with `DLT_DATA_DIR` set, loaded fine but never showed up in `dlt_trace_runs` or the byte and timing detail of `tycoon data history`. Capture now reads from the directory the pipeline itself used, and falls back to dlt's own default (`DLT_DATA_DIR`, else `~/.dlt/pipelines`) when it doesn't know the pipeline.
- **`duckdb` is pinned to 1.5.4, which builds `QUALIFY` over cast columns as a table** ([#339][]). On the previous pin, `duckdb==1.5.2`, a `QUALIFY` window over columns cast in a CTE failed with `INTERNAL Error: Failed to bind column reference` once wrapped in `CREATE TABLE AS`, which is how dbt builds a table model. A staging dedupe of the form "cast in a CTE, then `qualify row_number() over (...) = 1`" therefore failed under `tycoon data transform`, and on MotherDuck targets too. DuckDB 1.5.4 fixes it; `uv.lock` changes only the `duckdb` entry. Existing warehouse files need no migration: a file written by 1.5.2 opens and accepts writes under 1.5.4. MotherDuck's server runs its own DuckDB, and the issue reports a similar crash there on a different code path (`TopNWindowElimination`) that this pin does not address.
- **`tycoon city`: the legend no longer shows through the detail panel** ([#382][]). Both panels are translucent and sit on the right edge, so a tall detail panel stacked its text over the legend's. The legend now hides while a building is selected and comes back when the panel closes.
- **`tycoon city`: long model and test names wrap instead of being clipped** ([#383][]). The detail panel split model names mid-word (`station_informa` / `tion`) and cut long dbt test names off at its right edge. Identifiers now wrap after an underscore or dot, and anything still too long wraps inside the panel rather than running past it.
- **`tycoon city`: HUD panels no longer run off the window edges** ([#384][]). A trackpad pinch over a HUD panel zoomed the whole page instead of the city, which cuts the panels and the header chips off at both edges; that is the likeliest cause of the report and reproduces in headless Chrome. A pinch now only zooms the camera over the canvas and does nothing elsewhere. The page cancels every Ctrl+wheel event to do this, so Ctrl plus a mouse wheel no longer zooms the browser either; keyboard zoom (Cmd/Ctrl with + and -) still works. The panels also cap their width at the window width.
- **`tycoon city`: views no longer show `rows 0`** ([#388][]). A view stores no rows, so the catalog reports 0 for it as a placeholder, and the detail panel, the hover tooltip and the Stats table printed that 0 as if the view were empty. They now say the rows are not counted.
- **`tycoon city`: the HUD labels its two object counts** ([#389][]). The footer said `90 objects` and the run replay header said `109 nodes off this map`, with nothing to say they count different things. The footer now reads `90 tables and views`, and the run header reads `109 dbt nodes not matched to a building (tests, seeds, snapshots, models outside this catalog)`. Only models are matched to buildings, so a seed or snapshot counts here even when its table has one.
- **An invalid `tycoon.yml` no longer crashes the CLI at startup** ([#378][]). Help is available at every command level. `--version`, `init`, `city`, `docs` and `run` remain available. `doctor` reports the error and skips dbt and Rill path checks until the file is fixed. Commands such as `setup` and `data query` exit with a validation message.
- **`--help` no longer shows literal RST double backticks** ([#443][]). Help text comes from command docstrings, and several of them used RST double-backtick markup, which `--help` prints as-is. `tycoon setup`, `tycoon data sources add`, `tycoon data clean`, `tycoon docs`, `tycoon doctor`, `tycoon notify`, `tycoon observability`, `tycoon register` and `tycoon schedule` now use single backticks. A test walks every registered command and fails if a help text, short help, epilog or option help contains a double backtick.
- **A Google Sheets run no longer opens a browser sign-in when given the wrong key file** ([#349][]). The run shim passed any JSON at `credentials_path` to dlt, which reads an OAuth client file as interactive credentials and opens a browser, so cron and CI runs hung. A path that isn't a file used to pass no credentials at all, with the same result. The shim now stops with an error that names the file and says how to create a service-account key. A blank path still falls back to dlt's own credential lookup. Projects that added the source earlier pick up the new shim when the source is reinstalled.

[#349]: https://github.com/Database-Tycoon/tycoon-cli/issues/349
[#526]: https://github.com/Database-Tycoon/tycoon-cli/issues/526
[#510]: https://github.com/Database-Tycoon/tycoon-cli/issues/510
[#443]: https://github.com/Database-Tycoon/tycoon-cli/issues/443
[#410]: https://github.com/Database-Tycoon/tycoon-cli/issues/410
[#378]: https://github.com/Database-Tycoon/tycoon-cli/issues/378
[#500]: https://github.com/Database-Tycoon/tycoon-cli/issues/500
[#493]: https://github.com/Database-Tycoon/tycoon-cli/issues/493
[#473]: https://github.com/Database-Tycoon/tycoon-cli/issues/473
[#460]: https://github.com/Database-Tycoon/tycoon-cli/issues/460
[#446]: https://github.com/Database-Tycoon/tycoon-cli/issues/446
[#430]: https://github.com/Database-Tycoon/tycoon-cli/issues/430
[#447]: https://github.com/Database-Tycoon/tycoon-cli/issues/447
[#448]: https://github.com/Database-Tycoon/tycoon-cli/issues/448
[#459]: https://github.com/Database-Tycoon/tycoon-cli/issues/459
[#430]: https://github.com/Database-Tycoon/tycoon-cli/issues/430
[#392]: https://github.com/Database-Tycoon/tycoon-cli/issues/392
[#394]: https://github.com/Database-Tycoon/tycoon-cli/issues/394
[#393]: https://github.com/Database-Tycoon/tycoon-cli/issues/393
[#391]: https://github.com/Database-Tycoon/tycoon-cli/issues/391
[#351]: https://github.com/Database-Tycoon/tycoon-cli/issues/351
[#339]: https://github.com/Database-Tycoon/tycoon-cli/issues/339
[#298]: https://github.com/Database-Tycoon/tycoon-cli/issues/298
[#323]: https://github.com/Database-Tycoon/tycoon-cli/issues/323
[#260]: https://github.com/Database-Tycoon/tycoon-cli/pull/260
[#259]: https://github.com/Database-Tycoon/tycoon-cli/issues/259
[#382]: https://github.com/Database-Tycoon/tycoon-cli/issues/382
[#383]: https://github.com/Database-Tycoon/tycoon-cli/issues/383
[#384]: https://github.com/Database-Tycoon/tycoon-cli/issues/384
[#388]: https://github.com/Database-Tycoon/tycoon-cli/issues/388
[#389]: https://github.com/Database-Tycoon/tycoon-cli/issues/389
[#306]: https://github.com/Database-Tycoon/tycoon-cli/issues/306

## [0.2.4] - 2026-11-07

### Fixed

- **`tycoon data run-all` runs tycoon's own dbt, not whichever is first on `PATH`** ([#439][]). `data transform` already preferred the dbt installed next to the Python running tycoon; `run-all` looked it up on `PATH` instead. A global dbt Fusion on `PATH` rewrote the warehouse file in a storage format the project's dbt-duckdb could not read, and a `uv tool install` with no dbt on `PATH` ingested and then failed with "`dbt` not found on PATH". `run-all` now resolves dbt the same way `data transform` does.
- **`tycoon data run-all` records its dbt build in run history** ([#326][]). After `run-all`, `.tycoon/metadata.duckdb` had no `dbt_runs` or `dbt_nodes` rows, so a project that only used `run-all` showed no dbt history and the city had no build traffic or test signal for it. Its dbt step now records the build the same way `transform build` does.
- **`tycoon data status` shows when each dbt layer was last built** ([#390][]). The staging, intermediate and marts panels always said "last build never", even when `tycoon data history` listed successful builds of those models. Status looked models up by bare name, but the run ledger stores each node under its dbt `unique_id` (`model.<project>.<name>`), so nothing ever matched. It now matches on `unique_id`. The ledger also stores build start times as local wall-clock time and status read them as UTC, which would have made a build two hours old in New York show as "6h ago"; status now reads them in local time. Ledgers written by earlier versions need no migration: their builds show up on the next `data status`.
- **City labels no longer draw on top of each other** ([#385][]). District and civic chips were placed independently, so on a real catalog `main_semantic` and `main_intermediate` merged into one unreadable line and the library and firehouse chips stacked on one spot. A colliding chip now moves up or down by a chip height or two; larger districts keep their spot, and a civic chip that still has no room is hidden until the view changes.

- **`tycoon city` names the dbt sources a staging model reads, even when they live outside the warehouse** ([#387][]). When a project's sources point at a separate database (for example `database: raw`, an attached DuckDB file or a DuckLake), none of them is an object in the warehouse the city reads, so lineage stopped at staging and every staging model listed its upstream as "none". The export now lists those sources on each model under `objects[].dbt.external_upstream`, with dbt's freshness verdict when `sources.json` has one; a source read through an ephemeral model is listed on the model that uses it. The city still draws no building for them, because nothing about them can be measured from the warehouse.

- **`data history` no longer marks a successful dbt build as failed** ([#341][]). dbt 1.10 and later report exposures and saved queries as `no-op`, and tycoon counted every status outside a fixed list of good ones as an error, so a clean build that touched an exposure showed `✗`. tycoon now counts only dbt's failure statuses (`error`, `fail`, `runtime error`, `partial success`), so a status dbt adds later doesn't turn into a false failure. `dbt_runs.success` in `.tycoon/metadata.duckdb` was NULL on every row, because tycoon read a top-level `success` key that `run_results.json` doesn't have. It now comes from dbt's exit code, or from the node statuses when the exit code isn't known.
- **Failed dbt runs show up in `data history`** ([#377][]). A run that failed before dbt wrote `run_results.json`, such as an unknown target or a DuckDB file locked by another run, was never recorded, so the history only listed successes. `tycoon data transform` now records it as failed, and `data history show` gives dbt's exit code and a one-line error summary: the first failed node's message, or dbt's own error text when no node ran. dbt's output still prints as it runs; tycoon keeps its last lines for the summary. A run whose selector matched nothing, which dbt treats as a success, is now flagged with `!` and "nothing ran" instead of a green tick.
- **A `motherduck:` warehouse or raw target is no longer treated as a local file** ([#308][]). DuckDB and dbt-duckdb accept `motherduck:<name>` as well as `md:<name>`, but tycoon only recognised `md:`, so `database.warehouse: motherduck:x` resolved to `<root>/motherduck:x` and failed with "Database not found". One `is_motherduck()` helper in `tycoon.project` now decides, and `tycoon register`, `tycoon init`, dbt profile detection and secret redaction use it. Projects on `md:` or a local file behave as before; only strings that start with `motherduck:` change meaning. The city renderer and `tycoon data sync` follow in a later PR.

### Changed

- **`tycoon data query` refuses writes on a MotherDuck database unless you pass `--allow-writes`** ([#309][]). DuckDB cannot open an `md:` database read-only, so `data query` ran whatever it was given with the permissions of your token: `tycoon data query "DROP TABLE ..."` ran against production. tycoon now classifies each statement with sqlglot and, on an `md:` warehouse or `--raw` database, runs only SELECT, WITH, `FROM tbl`-first queries, `TABLE tbl`, VALUES, set operations, DESCRIBE, SHOW, SUMMARIZE, PIVOT, UNPIVOT and EXPLAIN of those. Anything else exits 1 before connecting, with `Refusing to run DROP against MotherDuck (md:x). On MotherDuck, 'data query' only runs SELECT, WITH, FROM, TABLE, VALUES, DESCRIBE, SHOW, SUMMARIZE, PIVOT, UNPIVOT and EXPLAIN. Pass --allow-writes to run other statements.` Every statement in a multi-statement input is checked, and a statement sqlglot cannot parse, or a query nested too deeply to parse, is refused too. **This changes behaviour for MotherDuck users who wrote through `data query`: add `--allow-writes` to those commands and scripts.** The check reads statement types only. Function calls inside a SELECT are not inspected, so `SELECT nextval('s')`, `read_csv` on a path or URL, or `FROM checkpoint()` still run without the flag. It guards against accidents and is not a permission boundary; scope your token if that matters. Local DuckDB files already open read-only and are unaffected.
- **`tycoon data schema` estimates row counts on a MotherDuck database** ([#310][]). It ran an exact `count(*)` on every table, which is slow and spends compute on a large account. It now reads `estimated_size` from `duckdb_tables()` and prints each figure as `~1,000 rows (estimate)`. The estimate does not drop after deletes (100,000 rows less half of them still shows `~100,000`), so treat it as an upper bound on a table that has lost rows. A view has no catalog estimate and prints `view (use --exact to count)`; a table whose catalog reports none prints `no estimate (use --exact to count)`. Pass `--exact` to count every table and view as before. Local DuckDB files are unchanged and still show exact counts, with or without `--exact`.

[#308]: https://github.com/Database-Tycoon/tycoon-cli/issues/308
[#309]: https://github.com/Database-Tycoon/tycoon-cli/issues/309
[#310]: https://github.com/Database-Tycoon/tycoon-cli/issues/310
[#341]: https://github.com/Database-Tycoon/tycoon-cli/issues/341
[#377]: https://github.com/Database-Tycoon/tycoon-cli/issues/377
[#385]: https://github.com/Database-Tycoon/tycoon-cli/issues/385
[#387]: https://github.com/Database-Tycoon/tycoon-cli/issues/387
[#390]: https://github.com/Database-Tycoon/tycoon-cli/issues/390
[#439]: https://github.com/Database-Tycoon/tycoon-cli/issues/439
[#326]: https://github.com/Database-Tycoon/tycoon-cli/issues/326

## [0.2.3] - 2026-10-24

_Headline: **documentation site and a tested city**. The documentation site now publishes to GitHub Pages whenever a release reaches `main`, with internal pages withheld by a check that fails the build rather than leaking them. The city renderer is tested and gated in CI like the CLI, and its vehicles, guests and refresh now work. Also here: `tycoon-city` help that matches every other command, and tycoon's agent skills as three Claude Code plugins._

### Added

- **The documentation site is published** ([#348][], PR [#415][]). `mkdocs build --strict` already ran on every pull request, but the built site was discarded: GitHub Pages had never been enabled, `https://database-tycoon.github.io/tycoon-cli/` returned 404, and three places in the repository linked to that dead URL (`site_url` in `mkdocs.yml`, the `tycoon docs` module docstring, which calls it "the public docs", and `docs/reference/dependencies.md`, which calls it "the docs site you're reading right now"). A `docs.yml` workflow builds the site on every push to `main` and deploys it to Pages, so those three references resolve. Since `main` only advances when a release branch merges, the published site tracks the released version. Both the pull-request job and the deploy run `scripts/check_docs_publishable.py` after the build: it fails if a page `draft_docs` or `exclude_docs` withholds reached the build, or if a `nav` entry points at a page that was not built, which `mkdocs build --strict` reports only at INFO and would otherwise ship as a dead link on every page. `CONTRIBUTING.md` gains a Documentation section recording where the line between published and internal pages is drawn, and which of its two rules the docs job can enforce.
- **The docs site has a releases index and a regrouped navigation** (PRs [#416][], [#417][]). A releases page links the current release and the 0.2 series, the home page's Releases card points at it instead of the 0.1.5 notes, a Recipes card is added, the sidebar groups releases into 0.2.x and 0.1.x sections that fold away, and every page gets its own table of contents.
- **Agent skills install as Claude Code plugins** ([#307][], PRs [#374][], [#375][]). Three plugins ship from this repository's marketplace, each in its own plugin root under `plugins/`: `tycoon`, five skills for working in a tycoon project (adding data sources, diagnosing projects, reading pipeline state, building models and dashboards, operating pipelines), and `tycoon-contributors` and `tycoon-maintainers`, for working on tycoon itself. Install with `/plugin marketplace add Database-Tycoon/tycoon-cli`, then `/plugin install tycoon@tycoon-skills`. The skills are not part of the Python package. `tests/test_agent_skills.py` checks each plugin's manifest and skill list, frontmatter, install names and `CONTRIBUTING.md` citations, and fails on stale text such as `uvx ruff`.
- **A MotherDuck roadmap for contributors** ([#429][], PR [#432][]). `docs/proposals/motherduck-support.md` orders the local-to-MotherDuck work into four phases across 0.2.4 to 0.3.1. It is a contributor page and is not published.

### Fixed

- **The city's traffic actually drives** (PR [#250][]). The animation loop ticked the vehicle and guest simulations but never called the layers' `update()`, the only writers of the instance matrices, so both meshes sat at count 0 over a fully simulated street. Listed as a known limitation in 0.2.0 and 0.2.1. The verification hooks counted the simulation arrays and hid it; they now answer from the drawn mesh.
- **`R` refresh repaints the document-derived chrome** (PR [#250][]). The footer status line, the degradation-notes popover and the legend were painted once at boot, so a refresh showed a fresh "exported N ago" over the previous city's name, counts, notes and legend.
- **Coverage renders unknown, not zero, when the evidence was never read** (PR [#251][]). The renderer's schema was missing the `achievements` block the exporter has emitted since 2026-08-06, so it was silently stripped and the problems gauges, library panel and library tour recomputed coverage from raw fields, reporting "columns documented 0%" for a catalog with no dbt manifest. All three now honour the unknown state.

### Changed

- **The city renderer is CI-gated** (PRs [#248][], [#249][], [#256][], [#252][]). `tests/tycoon_city`, including the `city.json` contract golden, joins the default `pytest` run and `src/tycoon_city` counts toward coverage (floor re-baselined to 73). A new `web` job runs `tsc --noEmit`, the production build, a check that the shipped `web_dist/` is exactly the build of `web/`, and the Playwright suite. Through 0.2.1 the CLI was gated and the renderer was not.
- **`tycoon-city` renders its help like every other tycoon command** ([#282][], PR [#287][]). The renderer's own console script is now a Typer app with `serve` and `demo` subcommands, and `tycoon-city PATH` stays legal as shorthand for `serve`, so `tycoon-city demo --help` and `tycoon city --help` no longer look like two different tools. The argparse `python -m tycoon_city.webserve [demo]` path remains for Docker and CI; both surfaces share one implementation.
- **Internal pages are kept out of the docs build** ([#348][], PR [#421][]). `docs_dir` carries 29 city-renderer pages (handover notes, agent task contracts, design log) and 4 draft proposals alongside the PyPI publishing runbook, an OpenMetadata note and an install script. They were out of `nav`, but MkDocs still built them, served them at guessable URLs and indexed them for search, so hosting the site at any point would have published all of them. `draft_docs` keeps the 33 city and proposal pages out of the build while `tycoon docs serve` still renders them locally, and `exclude_docs` drops the other three in both modes. The build carries no internal entries in its search index. Four links that pointed into the withheld directories now point at the repository instead.
- **The observability module is a package** ([#380][], PR [#381][]). `src/tycoon/observability.py`, at 1,092 lines, is split into `src/tycoon/observability/` (`store.py`, `dlt_capture.py`, `dbt_capture.py`) with the public names re-exported, so imports and behaviour are unchanged. For contributors.


### Removed

- **The retired v5 city planner and its tests** ([#281][], PR [#256][]). The ring planner replaced it in 0.2.1, and the city contract doc and design log now describe the ring planner instead (PR [#254][]). For contributors; nothing user-facing used it.
[#250]: https://github.com/Database-Tycoon/tycoon-cli/pull/250
[#251]: https://github.com/Database-Tycoon/tycoon-cli/pull/251
[#252]: https://github.com/Database-Tycoon/tycoon-cli/pull/252
[#256]: https://github.com/Database-Tycoon/tycoon-cli/pull/256
[#282]: https://github.com/Database-Tycoon/tycoon-cli/issues/282
[#348]: https://github.com/Database-Tycoon/tycoon-cli/issues/348
[#421]: https://github.com/Database-Tycoon/tycoon-cli/pull/421
[#417]: https://github.com/Database-Tycoon/tycoon-cli/pull/417
[#416]: https://github.com/Database-Tycoon/tycoon-cli/pull/416
[#415]: https://github.com/Database-Tycoon/tycoon-cli/pull/415
[#248]: https://github.com/Database-Tycoon/tycoon-cli/pull/248
[#249]: https://github.com/Database-Tycoon/tycoon-cli/pull/249
[#254]: https://github.com/Database-Tycoon/tycoon-cli/pull/254
[#281]: https://github.com/Database-Tycoon/tycoon-cli/issues/281
[#287]: https://github.com/Database-Tycoon/tycoon-cli/pull/287
[#307]: https://github.com/Database-Tycoon/tycoon-cli/issues/307
[#374]: https://github.com/Database-Tycoon/tycoon-cli/pull/374
[#375]: https://github.com/Database-Tycoon/tycoon-cli/pull/375
[#380]: https://github.com/Database-Tycoon/tycoon-cli/issues/380
[#381]: https://github.com/Database-Tycoon/tycoon-cli/pull/381
[#429]: https://github.com/Database-Tycoon/tycoon-cli/issues/429
[#432]: https://github.com/Database-Tycoon/tycoon-cli/pull/432

## [0.2.2] - 2026-10-09

_Headline: **project-local environments**. Every tycoon project now gets its own uv-managed `.venv`, and a catalog source's code and dependencies live inside the project, so deleting `.venv` and running `uv sync` rebuilds the same environment. `--no-prompt` installs what it registers instead of skipping it, and `tycoon data sources migrate` moves an existing project over. Also here: a filesystem load that finds nothing no longer empties a table that already held rows, and a zero-row run is flagged instead of reading as a healthy sync._

### Added

- **Every project gets its own uv-managed environment** ([#261][], [#262][], PRs [#270][], [#266][], [#271][]). `tycoon init` now seeds a `pyproject.toml` and builds a project-local `.venv` automatically right after scaffolding, via `uv sync`, instead of requiring a separate manual `tycoon setup` call. Adding a source used to succeed while leaving its actual dependencies uninstalled, the first `tycoon data sources run` would fail on a missing import with nothing having warned beforehand; an isolated, reproducible environment per project is what closes that gap. `tycoon setup`/`tycoon doctor --fix` build the same way. `tycoon init --no-venv` opts out entirely.
- **Downloaded source code and a source's dependencies are now project-local and durably tracked** ([#263][], [#264][], PRs [#267][], [#268][]). A catalog source's code used to live in a single `~/.tycoon/sources/` shared across every tycoon project on the machine; once a project has its own `.venv`, it downloads into `<project>/.tycoon/sources/` instead. Its dependencies install via `uv add` into the project's own `pyproject.toml`, not an ephemeral `pip install`, so deleting `.venv` and running `uv sync` reproduces the exact same environment, source dependencies included. A project without its own `.venv` yet keeps the old shared-location behavior unchanged. A source installed into the shared location before the project picked up its `.venv` doesn't move on its own; `tycoon data sources migrate <type>` copies it across, and `tycoon data sources run` now points at that command instead of reporting "not installed" when it finds the source sitting in the old shared directory. The dependency install itself now checks for the project's `pyproject.toml` rather than just a `.venv` before choosing `uv add` over `uv pip install` (a hand-made `.venv` with no `pyproject.toml` made `uv add` fail outright), and a failed install prints uv's own error instead of a generic message, so a version conflict, a missing `pyproject.toml`, and a timeout no longer look identical.
- **A project on the old environment model gets a warning, not silence** ([#265][], PR [#269][]). `tycoon doctor` reports plainly whether a project has its own `.venv` and whether tycoon is actually running from it, not just whether a `.venv` directory exists, and the same warning fires right before a pipeline run or a source install falls back to the old shared/ambient behavior, pointing at `tycoon setup`. Nothing forces a migration.
- **`--no-prompt` installs a source's dependencies instead of silently skipping them** ([#272][], PR [#273][]). `tycoon data sources add <type> --no-prompt` used to register the source in `tycoon.yml` without ever downloading or installing anything, since the whole install step was skipped along with the confirmation prompt, the same CI flag that's supposed to make this unattended. It now installs automatically, matching every other `--no-prompt` default in this command. A failed install now fails the command and removes the source from `tycoon.yml` (or restores whatever `--force` was about to overwrite), instead of exiting 0 with a source registered but not actually installed. With no project `.venv`/`pyproject.toml` of its own, a source's dependencies and dlt extras are no longer auto-installed into the shared/ambient environment unattended; that case skips and points at `tycoon setup` instead.
- **`--fail-on-empty` for orchestrated runs** ([#240][], PR [#300][]). `tycoon data sources run`, `tycoon data sources run-all` and `tycoon data run-all` accept an opt-in `--fail-on-empty`. With it, a local filesystem glob that matches no files stops the source before anything loads, and a run where a `replace` resource loads zero rows fails after it, even if other resources in the run loaded some. An append, merge, or incremental run with no new records still passes. Either way the command exits 1 with an error naming the problem, and the ledger records `run_failed` instead of `run_completed`. Without the flag, behaviour is unchanged: an empty match exits 0 with "nothing to load".
- **A root `CLAUDE.md` for coding agents** ([#245][], PR [#280][]). It points agents at `CONTRIBUTING.md`, the PR template, the writing-style skill and the city conventions, and holds no rules of its own.

### Changed

- **A run that loads zero rows no longer reads as a healthy sync** ([#240][], PR [#299][]). The `run_completed` ledger event now carries `zero_rows` and a `warnings` list. `zero_rows` is set when a run can have emptied a table: a resource loaded with `replace` got zero rows, even if another resource in the same run loaded some (a warning names each such table), or a glob matched no files. An append, merge, or incremental run that finds no new records is a normal sync and is not flagged. A filesystem run that skipped every resource because nothing matched now records a `run_completed` with `zero_rows: true` and a warning naming each unmatched glob, where it previously left a lone `run_started`. `tycoon data status` no longer counts a zero-row run as the Last Sync, so freshness stays at the last run that loaded something, and it flags a source whose latest run loaded nothing. `tycoon data history` shows such a run with a yellow `!` and "0 rows, nothing loaded" instead of a green tick, and `history show` prints its warnings. Events written before this change read back with `zero_rows: false`.
- **The build is pinned and the sdist trimmed** ([#257][], [#258][], PR [#280][]). hatchling is pinned in `[build-system] requires`, since an unpinned upgrade moved the wheel's `Metadata-Version` from 2.4 to 2.5 between 0.1.11 and 0.2.0 and the publisher rejected it. The sdist holds `src/` plus the package metadata only, 523 KB instead of 2.9 MB, and a wheel built from it matches one built from the tree.

### Fixed

- **A filesystem source whose `path` is a single file loads that file** ([#238][], PR [#292][]). `tycoon data sources add filesystem` stores whatever you answer at the path prompt, so answering `data/sales.csv` produced a source that ran to a green "load complete" with zero rows, and with `replace` it emptied a table that had already loaded. A `path` naming an existing local file, as a plain path or a `file://` URL, is now read as its directory plus that file name, in both the flat `config` shape and each `resources:` entry, and a resource pointing at a file no longer needs a `file_glob`. Setting a `file_glob` alongside a file `path` fails with an error saying `path` must be a directory when `file_glob` is set, since that glob could never match anything. Remote URLs are unchanged.
- **A glob that matches no local files no longer empties the table** ([#240][], PR [#293][]). Filesystem sources load with `replace`, so a rerun whose glob matched nothing (a typo, or a directory that emptied out) still ran and truncated the table that already held rows, while reporting "load complete". A local resource (a plain path or a `file://` URL) whose glob matches no files is now left out of the run, with a warning that its existing table was left as it was. Other resources in the same source still load. When nothing in the source matched, the pipeline doesn't run at all and `tycoon data sources run` exits 0 with "nothing to load" instead of "load complete". Remote buckets behave as before.
- **`--max-records` now caps `filesystem`, `rest_api`, and `sql_database` sources** ([#239][], PR [#294][]). `tycoon data sources run --max-records N` and both `run-all` commands printed the record cap for these source types and then loaded every row. Each resource now lands at most N rows: `sql_database` pushes the cap into the query as a `LIMIT`, `rest_api` stops requesting pages once it has N rows, and `filesystem` still reads its matched files in full but loads only the first N rows. A negative `--max-records` is now a usage error.
- **`tycoon data query`, `data schema` and `data clean` work with a MotherDuck warehouse or raw database** ([#70][], PR [#296][]). With `database.warehouse: md:<name>` or `database.raw: md:<name>_raw` in tycoon.yml, tycoon joined the connection string onto the project root and looked for a local file of that name, so `data query` failed with "Database not found" and `data clean --all` could delete a local file called `md:<name>_raw`. The config now has `warehouse_target` and `raw_target`, which pass an `md:` string through to DuckDB unchanged, and `local_db` is `None` for a MotherDuck warehouse instead of a made-up path. `data query` (including `--raw`) and `data schema` connect to MotherDuck directly. A MotherDuck query isn't opened with `read_only=True`, since DuckDB only supports that flag for local files, so what it can change depends on your token's permissions. `data clean` skips a MotherDuck warehouse or raw database with a message and still removes the local files, and `tycoon semantics scaffold` says MotherDuck isn't supported yet rather than reporting a missing file. Commands that still need a local raw file, such as `data sources run` and `data analyze`, now stop with a clear error for an `md:` raw database instead of writing a local file named after it. Printed MotherDuck targets and DuckDB errors drop the `?` query string, so a `motherduck_token` in tycoon.yml never reaches the terminal.
- **Saving `tycoon.yml` keeps your comments and formatting** ([#177][], PR [#294][]). Commands that save `tycoon.yml`, such as `tycoon data sources add` and `tycoon data sources remove`, no longer erase your comments and blank lines. The file is now updated in place with ruamel.yaml, so only the values tycoon changes are rewritten, a comment above the next section stays where it was when a source is added or removed, the file's indentation is kept and long lines are not wrapped, and a `${ENV}` reference stays a reference instead of being written back as its expanded value.
- **Rill source YAMLs no longer hard-code an absolute path** ([#275][], PR [#276][]). `tycoon` wrote its generated Rill `local_file` sources with the full path to the exported Parquet (`path: /Users/you/project/data/parquet/_tycoon/dbt_nodes.parquet`). Those files are committed to the project repo, so the absolute path broke on every other clone and in CI, and rewrote itself into the diff each time observability regenerated. The emitted path is now relative to the Rill project directory (`path: ../data/parquet/_tycoon/dbt_nodes.parquet`), which is what Rill resolves `local_file` paths against anyway. Affects both the observability sources and the per-table sources from `data analyze --rill`. A project carrying absolute paths picks up the portable form on its next regeneration.
- **`tycoon city`'s cold build no longer re-parses the whole schema per column** ([#274][], PR [#276][]). `derive_column_lineage` passed a plain `dict` as sqlglot's `schema=`, and `ensure_schema()` builds a fresh `MappingSchema` (normalizing, and so `parse_one`-ing, every identifier in the mapping) every time it is handed a dict. The entire warehouse schema was therefore re-parsed once per traced column. Building the `MappingSchema` once and reusing it cuts a cold `city.json` on an 87-object catalog from **43.6s to 10.3s** against sqlglot 27.29.0, and from 9.9s to 6.5s against 30.15.0. Column edges are byte-identical before and after (1,023 edges, same digest): this removes redundant work, it does not change lineage.
- **A quoted `motherduck_token` value is masked in printed errors** ([#345][], PR [#352][]). tycoon masks `motherduck_token=` values in DuckDB error text before printing it, but a quoted value such as `motherduck_token='...'`, `motherduck_token="..."` or `SET motherduck_token = '...'` passed through with the token intact. The value is now masked inside its quotes, with the key and the quotes kept, for any key case and with spaces around `=`. Other keys are not touched.
- **A second catalog source's requirements are now recorded and installed** ([#364][], PR [#368][]). `dlt init` writes the sources dir's shared `requirements.txt` only when the dir has no dependency system yet, so the first source added wrote the file and every later source's `dlt init` left it alone: tycoon then re-installed the first source's requirements and the new source's own were never installed, failing its first run on a missing import. `install_source` now parks the shared file while `dlt init` runs, so dlt writes the new source's requirements fresh, then merges the parked lines back in; the shared file becomes the union of every source added so far, and the install that follows covers the new source. A run killed mid-install leaves a `requirements.txt.tycoon-parked` file that the next install recovers.
- **Interactive `sources add` says where a dlt extra is going before installing it** ([#366][], PR [#367][]). With a hand-made `.venv` and no `pyproject.toml`, the interactive path passed a `.venv`-only check, so the "shared/ambient environment" warning never showed and a plain "Install it now?" installed into whatever environment was active. The gate now requires `pyproject.toml` and `.venv` together, the same pair as the requirements path (#268) and the `--no-prompt` skip (#272), and the confirm itself names the destination: "into this project's .venv" or "into the shared/ambient environment". `--no-prompt` behaviour is unchanged.
- **Source install hints name a command that exists** ([#359][], fixed in PR [#273][]). When a catalog source's download failed or was skipped, `tycoon data sources add` told you to run `tycoon data sources catalog install <type>`, which isn't a command, so following the advice failed with a usage error. The hints now point at `tycoon data sources add <type> --force --no-prompt`, and a test runs each printed hint through `--help` so a stale command name fails CI.
- **A failed source download says why** ([#365][], fixed in PR [#273][]). When `dlt init` failed or timed out during `tycoon data sources add`, tycoon printed only "Failed to download '<type>'.", so an offline run and a mistyped source name looked identical. It now prints dlt's own last error line, such as a connection failure, and a timeout names the limit it hit.
- **`tycoon data sources migrate` carries a source's dependencies and leaves your files alone** ([#358][], PR [#361][]). `migrate` copied only the source's package directory, so its `requirements.txt` never reached the project and nothing installed those packages into the project's `.venv`, and a migrated source that needed them failed on import. It now carries `requirements.txt` (adding any lines missing from the project's copy) and installs it the same way `sources add` does. If that install fails, `migrate` exits 1 with uv's error and removes the package it just copied, so a rerun starts over. It also carries the sources dir's `.gitignore` and `.dlt/config.toml` when the project has none, never overwriting existing ones and never copying `.dlt/secrets.toml`. A destination directory that exists without a `_run.py` used to be deleted before the copy; `migrate` now refuses, names the directory, and leaves it untouched.
- **`tycoon register` keeps your comments in `tycoon.yml` too** ([#297][], PR [#369][]). `register dbt`, `register warehouse` and `register rill` rewrote the file with a plain YAML dump, dropping every comment and blank line. They now update it in place the same way as `sources add` and `sources remove`.

[#70]: https://github.com/Database-Tycoon/tycoon-cli/issues/70
[#177]: https://github.com/Database-Tycoon/tycoon-cli/issues/177
[#238]: https://github.com/Database-Tycoon/tycoon-cli/issues/238
[#239]: https://github.com/Database-Tycoon/tycoon-cli/issues/239
[#240]: https://github.com/Database-Tycoon/tycoon-cli/issues/240
[#245]: https://github.com/Database-Tycoon/tycoon-cli/issues/245
[#257]: https://github.com/Database-Tycoon/tycoon-cli/issues/257
[#258]: https://github.com/Database-Tycoon/tycoon-cli/issues/258
[#261]: https://github.com/Database-Tycoon/tycoon-cli/issues/261
[#262]: https://github.com/Database-Tycoon/tycoon-cli/issues/262
[#263]: https://github.com/Database-Tycoon/tycoon-cli/issues/263
[#264]: https://github.com/Database-Tycoon/tycoon-cli/issues/264
[#265]: https://github.com/Database-Tycoon/tycoon-cli/issues/265
[#272]: https://github.com/Database-Tycoon/tycoon-cli/issues/272
[#274]: https://github.com/Database-Tycoon/tycoon-cli/issues/274
[#275]: https://github.com/Database-Tycoon/tycoon-cli/issues/275
[#297]: https://github.com/Database-Tycoon/tycoon-cli/issues/297
[#345]: https://github.com/Database-Tycoon/tycoon-cli/issues/345
[#358]: https://github.com/Database-Tycoon/tycoon-cli/issues/358
[#359]: https://github.com/Database-Tycoon/tycoon-cli/issues/359
[#364]: https://github.com/Database-Tycoon/tycoon-cli/issues/364
[#365]: https://github.com/Database-Tycoon/tycoon-cli/issues/365
[#366]: https://github.com/Database-Tycoon/tycoon-cli/issues/366
[#266]: https://github.com/Database-Tycoon/tycoon-cli/pull/266
[#267]: https://github.com/Database-Tycoon/tycoon-cli/pull/267
[#268]: https://github.com/Database-Tycoon/tycoon-cli/pull/268
[#269]: https://github.com/Database-Tycoon/tycoon-cli/pull/269
[#270]: https://github.com/Database-Tycoon/tycoon-cli/pull/270
[#271]: https://github.com/Database-Tycoon/tycoon-cli/pull/271
[#273]: https://github.com/Database-Tycoon/tycoon-cli/pull/273
[#276]: https://github.com/Database-Tycoon/tycoon-cli/pull/276
[#280]: https://github.com/Database-Tycoon/tycoon-cli/pull/280
[#292]: https://github.com/Database-Tycoon/tycoon-cli/pull/292
[#293]: https://github.com/Database-Tycoon/tycoon-cli/pull/293
[#294]: https://github.com/Database-Tycoon/tycoon-cli/pull/294
[#296]: https://github.com/Database-Tycoon/tycoon-cli/pull/296
[#299]: https://github.com/Database-Tycoon/tycoon-cli/pull/299
[#300]: https://github.com/Database-Tycoon/tycoon-cli/pull/300
[#352]: https://github.com/Database-Tycoon/tycoon-cli/pull/352
[#361]: https://github.com/Database-Tycoon/tycoon-cli/pull/361
[#367]: https://github.com/Database-Tycoon/tycoon-cli/pull/367
[#368]: https://github.com/Database-Tycoon/tycoon-cli/pull/368
[#369]: https://github.com/Database-Tycoon/tycoon-cli/pull/369

## [0.2.1] - 2026-09-16

_Headline: **multi-resource filesystem sources + validated config**. A filesystem source can now declare several named resources and load them all in a single run, `sources add` walks you through them interactively, and JSONL joins CSV and Parquet. Config that used to be quietly defaulted is validated instead — the one change here that can break an existing project. Also here: `tycoon city` lays the city out by pipeline depth, so the city looks different from 0.2.0 while the `city.json` contract stays the same._

### Added

- **Multiple named resources per filesystem source** ([#224][], [#225][], PRs [#230][], [#231][]). A filesystem source can declare a `resources:` list, each entry with its own `table_name`, `path` and `file_glob`, and one `tycoon data sources run` loads them all in a single dlt pipeline run — each landing in its own table.

  ```yaml
  sources:
    arcade:
      type: filesystem
      schema: raw_arcade
      resources:
        - table_name: arcade_games
          path: data/input
          file_glob: games.csv
        - table_name: arcade_players
          path: data/input
          file_glob: players.csv
  ```

  The older flat `path`/`file_glob` shape keeps working unchanged.
- **`tycoon sources add` prompts for resources** ([#226][], PR [#232][]). Adding a filesystem source now loops through resource entries interactively instead of accepting a single path. A table name that isn't a valid identifier, or that duplicates one already entered, is rejected with the reason and re-prompted rather than written out and failing later at load time.
- **JSONL files are parsed into rows** ([#228][], PR [#235][]). A `*.jsonl` glob pipes through dlt's `read_jsonl()`, alongside the existing CSV and Parquet support. Plain `.json` is deliberately not included — a single JSON document isn't the newline-delimited shape `read_jsonl()` reads.
- **A glob that matches no local files says so** ([#223][], PR [#234][]). Previously a typo'd glob and a source with genuinely nothing to load were indistinguishable: both loaded zero rows silently. Remote buckets (`s3://`, `gs://`, `az://`) are skipped rather than guessed at.
- **PR size and title checks, warn-only** ([#211][], [#213][], PR [#214][]). Every pull request gets two advisory checks: at most 8 counted files, with a 500-line cap on newly added `src/**/*.py` files, and a `type(scope): description` title whose scope names the tracked work as `gh-<N>` (preferred) or `PTC-<N>` (accepted during the Jira migration). Files under `src/tycoon/templates/**` are not counted, and release-promotion PRs from a `vX.Y.Z` branch into `main` are exempt from both. The checks read their config and scripts from the base ref, so a PR cannot loosen its own limits. They become required once the conventions have settled.
- **A repository writing-style skill** ([#215][], PR [#216][]) documents the house style for documentation, GitHub issues, PR descriptions, release notes and review notes, in `skills/repository-writing-style`.

### Changed

- **`tycoon city` lays the city out by pipeline depth** (PR [#247][]). The planner that 0.2.0 shipped, depth columns with schema bands, is replaced by the lattice ring planner that previously sat behind a flag. Each schema is one neighbourhood on a street lattice; neighbourhoods sit in rings by pipeline depth, gold and mart schemas downtown and sources on the edge, with ties broken on fan-out, then member count, then name. Every lineage edge is routed door to door over the lattice, streets are drawn only where routes and doors need them, and every table sits inside its own schema's district. Median route length on the dogfood catalog fell from 229 tiles to 36. A city rendered from the same catalog will not match a 0.2.0 screenshot. The `city.json` contract is unchanged: same top-level keys, same `version: 1`, same `DagPlan` fields; only the geometry moves.
- **Breaking: a filesystem source must declare `path` or `bucket_url`** ([#223][], PR [#234][]). Both missing used to fall back to `"."`, silently scanning the working directory; it now fails with an error naming the source. If a project relied on that default, add the path explicitly:

  ```yaml
  sources:
    files:
      type: filesystem
      config:
        path: data/input      # previously implicit
        file_glob: "*.csv"
  ```
- **An unrecognized `file_glob` warns instead of quietly loading metadata** ([#228][], PR [#235][]). A glob that is neither CSV, Parquet, nor JSONL still falls back to the raw filesystem resource, but now says that it is loading file listings — path, size, modification time — rather than parsed rows. Those globs also now load with `write_disposition="replace"`, matching every other filesystem resource.
- **`sources add` no longer offers to run `dlt init` for filesystem sources** ([#226][], PR [#232][]). The filesystem source ships with dlt, so the install prompt was asking to fetch something already present. The dead filesystem pipeline implementation it was wired to is gone too ([#227][], PR [#232][]).

### Removed

- **The `DATABASE_TYCOON_PLANNER` environment variable** (PR [#247][]). It opted a run into the ring planner while the old planner was the default. The ring planner is now the only one, so nothing reads the variable; setting it is harmless and does nothing.

### Fixed

- **Filesystem sources sharing a schema no longer collide into one table** ([#222][], PR [#229][]). dlt's `read_csv()`/`read_parquet()` transformers always name their resource generically, so two filesystem sources pointed at different files but sharing a schema used to land in the same table. `run_source()` now renames the resource after the tycoon source's own name. Projects with data already in the old generic table (`read_csv`/`read_parquet`) get a one-time warning naming both the stale table and the new one — new rows land in the new table only, so a dbt model still selecting the old name needs updating by hand.
- **`tycoon data analyze --rill` builds dashboards for an already-scaffolded source** ([#222][], PR [#229][]). The already-referenced check skipped the whole command, so running `analyze <source> --rill` on a source that already had dbt staging models generated no dashboards at all, and the only way past it (`--force`) would also overwrite the existing dbt files. It now skips only the dbt scaffolding step.
- **The `csv-import` template points at the renamed table** ([#222][], PR [#229][]). Its staging model selected `_read_csv`, which no longer exists after the rename above, so a freshly scaffolded project's first `dbt build` would fail.

[#211]: https://github.com/Database-Tycoon/tycoon-cli/issues/211
[#213]: https://github.com/Database-Tycoon/tycoon-cli/issues/213
[#215]: https://github.com/Database-Tycoon/tycoon-cli/issues/215
[#222]: https://github.com/Database-Tycoon/tycoon-cli/issues/222
[#223]: https://github.com/Database-Tycoon/tycoon-cli/issues/223
[#224]: https://github.com/Database-Tycoon/tycoon-cli/issues/224
[#225]: https://github.com/Database-Tycoon/tycoon-cli/issues/225
[#226]: https://github.com/Database-Tycoon/tycoon-cli/issues/226
[#227]: https://github.com/Database-Tycoon/tycoon-cli/issues/227
[#228]: https://github.com/Database-Tycoon/tycoon-cli/issues/228
[#229]: https://github.com/Database-Tycoon/tycoon-cli/pull/229
[#230]: https://github.com/Database-Tycoon/tycoon-cli/pull/230
[#231]: https://github.com/Database-Tycoon/tycoon-cli/pull/231
[#232]: https://github.com/Database-Tycoon/tycoon-cli/pull/232
[#234]: https://github.com/Database-Tycoon/tycoon-cli/pull/234
[#235]: https://github.com/Database-Tycoon/tycoon-cli/pull/235
[#214]: https://github.com/Database-Tycoon/tycoon-cli/pull/214
[#216]: https://github.com/Database-Tycoon/tycoon-cli/pull/216
[#247]: https://github.com/Database-Tycoon/tycoon-cli/pull/247
[#275]: https://github.com/Database-Tycoon/tycoon-cli/issues/275
[#276]: https://github.com/Database-Tycoon/tycoon-cli/pull/276
[#274]: https://github.com/Database-Tycoon/tycoon-cli/issues/274

## [0.2.0] - 2026-08-28

_Headline: **pipeline city**. The catalog becomes a place — `tycoon city` (PR [#205][]) serves your warehouse as an interactive 3D city, with schemas as districts, tables as buildings, and lineage as roads. The renderer ships inside the wheel, so there is nothing extra to install, and it costs nothing until you run the command._

### Added

- **`tycoon city` — the catalog as an interactive 3D city** (PR [#205][]). Schemas become districts, tables become buildings, lineage becomes roads. The renderer ships with tycoon — the pre-built web bundle is in the wheel and there is nothing extra to install. With no arguments the command walks up to the project root and serves it on `http://127.0.0.1:8000`; `--path` also accepts a DuckDB file or an `md:` catalog, and `--port`, `--host`, `--theme`, `--dist` and `--pricing` are forwarded to the renderer. Binding stays on localhost by default — the city names real schemas, tables and columns, so publishing it is opt-in.
- **The renderer costs nothing until you run it** (PR [#205][]). `tycoon_city` is imported inside the command body, never at module scope, so registering `city` does not pull duckdb and sqlglot into every other command's startup. `sqlglot` moves to a declared dependency at `>=30.15.0`; it was already arriving transitively via `dbt-core` and `dlt`, so this pins the version the renderer needs rather than adding an install.

### Fixed

- **Docs: the DuckLake read-while-ingest lock was attributed to the wrong backend** ([#71][], PR [#195][]). `docs/commands/data/analyze.md` and `docs/recipes/motherduck-cloud-sync.md` both said SQLite-backed DuckLake catalogs hold an exclusive lock that breaks Rill-while-ingesting. The lock belongs to the catalog's metadata database, not to DuckLake or SQLite: a DuckDB-backed catalog (the default) is a DuckDB file and locks per-process, while a SQLite-backed catalog is multi-process safe — Rill 0.86 reads one live during ingest with zero conflicts. Both pages corrected; the v0.1.3 release note that originated the claim carries a dated correction rather than a rewrite.
- **CONTRIBUTING's ruff commands point at the pinned version** ([#201][], PR [#208][]), matching the CI-enforced pin instead of `uvx ruff`'s floating latest.

[#71]: https://github.com/Database-Tycoon/tycoon-cli/issues/71
[#195]: https://github.com/Database-Tycoon/tycoon-cli/pull/195
[#201]: https://github.com/Database-Tycoon/tycoon-cli/issues/201
[#205]: https://github.com/Database-Tycoon/tycoon-cli/pull/205
[#208]: https://github.com/Database-Tycoon/tycoon-cli/pull/208

## [0.1.11] - 2026-08-07

_Headline: `tycoon.yml` learns its own schema version. The ingestion rewrite's M2 lands ([#83][], PR [#190][]) — `runtimes:` and `metadata:` blocks on the project model, an integer `schema_version` with comment-preserving in-place migration via `tycoon init --upgrade`, and the config singleton replaced across the ingestion commands. Plus a pinned, fully-formatted codebase (PR [#174][]) and the first release-time dependency review (PR [#180][], replacing the Dependabot PR pile)._

### Added

- **`runtimes:` and `metadata:` blocks in `tycoon.yml`** ([#90][], PR [#190][]). New `RuntimeEntry` and `MetadataConfig` models on `TycoonProject`, both defaulted — every existing `tycoon.yml` loads unchanged. This is the schema surface the rest of the ingestion rewrite ([#81][]) configures runtimes and metadata backends through.
- **`schema_version` + `migrate_project()`** ([#92][], PR [#190][]). `tycoon.yml` now carries an integer `schema_version` (currently `2`), stamped on new projects and advanced by an in-place, idempotent migration that also writes `metadata:` defaults. The migration uses ruamel.yaml so comments and blank lines survive the round-trip; `ruamel-yaml` joins the runtime dependencies. Integer rather than semver-string because string comparison ordered `"0.10.0" < "0.2.0"`.
- **`tycoon init --upgrade`** ([#96][], PR [#190][]). Runs the migration and reports whether the file changed. Loading a project with a stale `schema_version` warns and names this command as the remedy; a future `schema_version` makes gated data commands exit 1 cleanly instead of tracebacking. Enforcement is staged — it lives in `load_config()` and currently covers the ingestion commands; full-surface coverage is tracked in [#189][].
- **Docs for the schema surface** ([#188][]). `schema_version` in the `tycoon.yml` reference — including the `version` (yours) vs `schema_version` (tycoon's) split — and an "Upgrading an existing project" section on the init page.
- **Subprocess import-safety guard** ([#187][]). A `tests/test_cli_surface.py` regression test runs the real `tycoon` binary against a hostile `schema_version: 99` project: `--help`/`--version` must exit 0 and `init --upgrade` must fail cleanly. In-process `CliRunner` tests cannot observe import-time breakage by construction.

### Changed

- **Ingestion commands construct config locally** ([#94][], PR [#190][]). `sources`, `run-all`, `sync`, and `explore` build `TycoonConfig` at invocation through a new `load_config()` factory instead of importing the module-level singleton, keeping `--help` and `tycoon init --upgrade` import-safe no matter what a project's `tycoon.yml` says. Remaining singleton users (`transform`, `db`, `status`) are tracked in [#175][].
- **ruff pinned, formatting enforced in CI** (PR [#174][]). CI previously ran `uvx ruff` (always latest) against an unpinned project, so new ruff releases broke CI without a code change. ruff is now pinned in the dev group, `ruff format --check` joins the lint job, and the one-time repo-wide format pass (~75 files) clears all pre-existing violations.
- **Dependencies reviewed at release time** (PR [#180][], replacing Dependabot PRs #161–#168). `dbt-core` 1.11.8 → 1.12.0, `typer` 0.25.0 → 0.27.0; SHA-pinned actions `actions/checkout` → v7.0.1 and `astral-sh/setup-uv` → v9.0.0. dbt-core 1.12 reshapes the dependency tree (adds metricflow, drops dbt-semantic-interfaces; lockfile 109 → 113 packages).

### Fixed

- **Template scaffolding no longer flattens `tycoon.yml`** ([#185][]). `tycoon init --template` stamped `schema_version` through a `yaml.safe_load`/`dump` round-trip that stripped the template's blank-line separators — the first file a new user opens. Stamping now goes through `migrate_project()` (ruamel-based), which also writes the `metadata:` defaults in the same pass.
- **Dead code from the T2-4 review dropped** ([#186][]). `save_project` carried a two-line conditional that duplicated what `model_dump` already does.

[#81]: https://github.com/Database-Tycoon/tycoon-cli/issues/81
[#83]: https://github.com/Database-Tycoon/tycoon-cli/issues/83
[#90]: https://github.com/Database-Tycoon/tycoon-cli/issues/90
[#92]: https://github.com/Database-Tycoon/tycoon-cli/issues/92
[#94]: https://github.com/Database-Tycoon/tycoon-cli/issues/94
[#96]: https://github.com/Database-Tycoon/tycoon-cli/issues/96
[#174]: https://github.com/Database-Tycoon/tycoon-cli/pull/174
[#175]: https://github.com/Database-Tycoon/tycoon-cli/issues/175
[#180]: https://github.com/Database-Tycoon/tycoon-cli/pull/180
[#185]: https://github.com/Database-Tycoon/tycoon-cli/issues/185
[#186]: https://github.com/Database-Tycoon/tycoon-cli/issues/186
[#187]: https://github.com/Database-Tycoon/tycoon-cli/issues/187
[#188]: https://github.com/Database-Tycoon/tycoon-cli/issues/188
[#189]: https://github.com/Database-Tycoon/tycoon-cli/issues/189
[#190]: https://github.com/Database-Tycoon/tycoon-cli/pull/190
## [0.1.10] - 2026-07-21

_Headline: the codebase gets dramatically smaller and more focused. The ingestion rewrite's M1 metadata backend lands ([#82][], PRs [#136][]/[#137][]), and the FastAPI server, Dagster orchestration, and Nao/ask AI-agent extras are removed outright ([#139][], PR [#147][]) — the lockfile drops from 174 to 109 packages. Cycle plan in [`docs/proposals/v0.1.10-scope.md`](docs/proposals/v0.1.10-scope.md)._

### Added

- **MetadataBackend protocol + DuckDB file backend** ([#82][], PR [#136][]). Run history now flows through a typed abstraction — `RunStarted` / `RunCompleted` / `RunFailed` event models, a structural `MetadataBackend` Protocol, and a `DuckDBFileBackend` writing to `.tycoon/metadata.duckdb` — instead of raw SQL against hardcoded table names inside `observability.py`. This is the foundation the rest of the ingestion rewrite ([#81][]) builds on; alternative backends (MotherDuck, Postgres, in-memory for tests) become an implementation of the Protocol rather than a fork of the capture path.
- **Run events wired into the live command paths** (PR [#137][]). `runner.py` emits lifecycle events around every dlt dispatch (best-effort — a metadata write never blocks or fails a run), and `data history` / `data status` / `data transform` read through the backend. Row counts come from dlt's `load_packages`, filtered to user tables.
- **Ingestion architecture doc** (PR [#149][]). `docs/ingestion-architecture.md` — the plain-English map of the rewrite: the Runtime / Destination / MetadataBackend protocol design, the dlt tier model, the source-catalog manifest plan, and the milestone sequence for [#81][].

### Removed

- **FastAPI web UI, Dagster orchestration, and the Nao/ask AI agent** ([#139][], PR [#147][]). ~15 modules deleted (`tycoon.server`, `tycoon.orchestration`, `tycoon.services`, `tycoon.nao`, `commands/ask.py`) along with the `[server]`, `[dagster]`, and `[ask]` extras. `tycoon ask` and `tycoon register llm` are gone — no stubs, typer's standard "no such command" error. The init wizard is now 4 steps (ingestion → warehouse → dbt → rill); `tycoon start`/`stop` manage exactly two servers, Rill (`:9009`) and Quack (`:9494`). Lockfile: 174 → 109 packages. Rationale: none of it was load-bearing for the local-first analytics core, and the AI-agent surface will be rethought as part of the rewrite ([#78][]).

### Changed

- **Coverage floor re-baselined to 68%** (PR [#147][] follow-up). Deleting the largely-untested server/orchestration code lifted real coverage from ~65% to ~73%; the floor keeps the same 5-point drift headroom as before.
- **`pandas` is now an explicit, pinned core dependency**. It was previously transitive via Dagster; nothing in `src/` imports it, but dlt's filesystem source (pulled on demand via `dlt init`) needs it for its CSV reader. Optional-extra treatment tracked in [#148][].

### Fixed

- **Stale AI-agent hints removed from live error paths** (PR [#147][] follow-up). Failed ingestions and dbt test failures no longer suggest the removed `tycoon ask chat`; `data observability scaffold` no longer suggests `tycoon ask sync`. The CLI-surface stale-string sentinel now guards `tycoon ask` / `register llm` / Nao references so this class of drift fails tests. Docs swept to match the trimmed surface, and `tycoon start`'s shutdown loop catches specific exceptions (`OSError`, `TimeoutExpired`) instead of a blanket `except Exception`.

[#78]: https://github.com/Database-Tycoon/tycoon-cli/pull/78
[#81]: https://github.com/Database-Tycoon/tycoon-cli/issues/81
[#82]: https://github.com/Database-Tycoon/tycoon-cli/issues/82
[#136]: https://github.com/Database-Tycoon/tycoon-cli/pull/136
[#137]: https://github.com/Database-Tycoon/tycoon-cli/pull/137
[#139]: https://github.com/Database-Tycoon/tycoon-cli/issues/139
[#147]: https://github.com/Database-Tycoon/tycoon-cli/pull/147
[#148]: https://github.com/Database-Tycoon/tycoon-cli/issues/148
[#149]: https://github.com/Database-Tycoon/tycoon-cli/pull/149

## [0.1.9] - 2026-06-10

_Headline: Google Sheets source ([#52][]). Plus managed project-local `.venv` + `doctor --fix` ([#57][]), DuckDB Quack live warehouse ([#42][]), pipeline notifications ([#46][]), and scheduled runs ([#48][]). Layer-granular backup ([#31][]) is deferred — no backup track exists yet to make layer-aware (it depended on the deferred DuckLake path). Also closes two High-severity findings from a security review ([#60][], [#61][]). Cycle plan in [`docs/proposals/v0.1.9-scope.md`](docs/proposals/v0.1.9-scope.md)._

### Added

- **`tycoon schedule` — local cron-less scheduled runs** ([#48][]). Run any tycoon command on a timer via the platform-native scheduler — macOS launchd LaunchAgents, Linux `systemd --user` timers — with no daemon and no cloud. `tycoon schedule add <name> --command "data run-all" --at 04:00 [--cadence daily|hourly|weekly] [--notify]`, plus `list` / `remove` / `status` (which tails the run log). Output lands in `~/.local/share/tycoon/schedule/<name>/run.log`; scheduled runs execute from the project root so `tycoon.yml` resolves. `tycoon doctor` reports the count of installed schedules. Windows prints a Task Scheduler pointer (unsupported in v1). Pairs with `--notify` ([#46][]) so unattended runs report in.
- **Pipeline notifications — `tycoon notify` + `run-all --notify`** ([#46][]). A small local-first notification surface so unattended runs don't fail silently. `tycoon notify <success|error|info> <message> [-f key=val ...]` posts to a webhook read from `$TYCOON_NOTIFY_WEBHOOK_URL` (Slack incoming webhooks get a colour-coded attachment; any other URL gets a generic JSON envelope). `tycoon data run-all --notify` emits `success` on completion and `error` (with the failing stage) on failure — best-effort, so a notification problem never fails the pipeline. Non-secret prefs (which severities to emit, a source label) live in an optional `notify:` block in `tycoon.yml`; the URL never does. Webhook + Slack only for v1.
- **DuckDB Quack — live multi-client warehouse, folded into `tycoon start`** ([#42][]). When the [Quack](https://duckdb.org/quack/) extension is available (currently `core_nightly`), `tycoon start` also serves the warehouse over Quack's local RPC protocol on `:9494`, turning the single-writer DuckDB file into a multi-client server. No new commands or flags: a per-project token is generated once into `.tycoon/secrets.yml` (gitignored), and `tycoon data query` attaches over Quack automatically when the server is up (labelled `warehouse (Quack)`), falling back to direct file access otherwise. Skipped silently where the extension can't load. Opt-in by nature (core_nightly-only) and local-only. Coordinating standalone dbt writes against a served warehouse is a planned follow-up.
- **`tycoon setup` builds a managed project-local `.venv`** ([#57][]). The second piece of the managed-environment work: `tycoon setup` creates a `.venv` beside `tycoon.yml` on a supported interpreter via `uv venv --python` (uv auto-downloads a python-build-standalone CPython if the machine only has an unsupported one — zero manual installs), pins it with `.python-version`, and installs tycoon + its dbt/dlt/duckdb stack into it. Flags: `--python` (default 3.13), `--from` (install spec; `-e .` for dev checkouts), `--no-install`, `--force`, `--no-prompt`. If `uv` is absent it points at the standalone installer rather than running it. **`tycoon doctor --fix`** runs the same build flow when the interpreter check fails. Together with the v0.1.9 interpreter check, this closes the Python-version trap that produced [#55][].
- **Google Sheets data source** ([#52][]). `tycoon data sources add google_sheets` registers a spreadsheet as a first-class source — pulling tabs/ranges into DuckDB with the header row becoming typed columns. Auth is a Google service-account JSON key (headless/cron-friendly), defaulting to the standard `${GOOGLE_APPLICATION_CREDENTIALS}` env var; leaving the key blank falls back to dlt's own resolution (the OAuth / ADC path). Config is `spreadsheet_url_or_id` (required) and an optional comma-separated `range_names` (blank loads every sheet). Works under `--no-prompt` for scripted bootstrap. Per project convention the dlt `google_sheets` verified source isn't bundled — it's pulled on demand via `dlt init`. First cut is full-refresh replace per run (Sheets has no native incremental key).
- **`tycoon doctor` checks the Python interpreter version** ([#57][]). A new first check verifies the running interpreter is within tycoon's supported range (`>=3.12,<3.14`) and fails with an actionable hint otherwise — calling out that 3.14 has no dbt wheels yet and pointing at `uv venv --python 3.13`. tycoon runs dbt out of the same interpreter it lives in, so an out-of-range interpreter previously failed far from its cause at `data transform run` (this is how [#55][] stayed invisible). First sub-piece of the managed-`.venv` onboarding work; runs even without a `tycoon.yml`.

### Security

- **Fivetran credentials can no longer leak into a committed `tycoon.yml`** ([#60][]). `stack.ingestion_metadata.api_key` / `api_secret` are now `pydantic.SecretStr`, so they mask to `**********` in any `repr`/traceback, and their field docs steer you to `${FIVETRAN_API_SECRET}`-style env-var indirection (the loader already expands `${VAR}` before validation, keeping the literal secret out of the file). `save_project` now preserves the hand-authored `ingestion_metadata` block verbatim on round-trip — previously a `sources add` / `register` write would re-dump the *expanded* secret straight back into `tycoon.yml`. The scaffolded `.gitignore` also now excludes `.env`, `.dlt/secrets.toml`, and `**/profiles.yml` (the files that actually hold credentials); `tycoon.yml` stays committable as the shareable stack template.
- **SQL identifier injection in Rill export and `data schema` is closed** ([#61][]). Schema/table/column names sourced from `tycoon.yml` or introspected from a DuckDB file are now quoted via a shared `quote_identifier` helper before interpolation into SQL. Previously an attacker-crafted `schema:` value in a shared project could break out of the `COPY … TO` statement that `tycoon data analyze --rill` runs — and DuckDB's `COPY`/`INSTALL` can write files and load extensions, so this was a path to arbitrary file write, not just data disclosure. The export's destination-path literal is escaped too. (The broader `tycoon.yml` identifier/path validation layer is tracked in [#65][].)

### Fixed

- **Robustness polish from PR review** (PRs [#59][], [#69][]). `tycoon schedule add --command` now tolerates a redundant leading `tycoon` (so `"tycoon data run-all"` doesn't become `tycoon tycoon …`) and rejects an empty command after stripping; Quack detection tries a plain `LOAD quack;` before the network `INSTALL … FROM core_nightly` for offline/cached use, and fast-fails rather than cascading into the 60s install if that probe hangs; `tycoon notify` catches every failure `httpx.post` can raise (`httpx.HTTPError` plus `httpx.InvalidURL`) so a malformed URL can't crash a pipeline, without a blanket `except` that would hide real bugs; the Google Sheets service-account key is read as UTF-8 (Windows safety); and `tycoon notify --field` rejects an empty key.

[#31]: https://github.com/Database-Tycoon/tycoon-cli/issues/31
[#42]: https://github.com/Database-Tycoon/tycoon-cli/issues/42
[#46]: https://github.com/Database-Tycoon/tycoon-cli/issues/46
[#48]: https://github.com/Database-Tycoon/tycoon-cli/issues/48
[#52]: https://github.com/Database-Tycoon/tycoon-cli/issues/52
[#55]: https://github.com/Database-Tycoon/tycoon-cli/issues/55
[#57]: https://github.com/Database-Tycoon/tycoon-cli/issues/57
[#59]: https://github.com/Database-Tycoon/tycoon-cli/pull/59
[#69]: https://github.com/Database-Tycoon/tycoon-cli/pull/69
[#60]: https://github.com/Database-Tycoon/tycoon-cli/issues/60
[#61]: https://github.com/Database-Tycoon/tycoon-cli/issues/61
[#65]: https://github.com/Database-Tycoon/tycoon-cli/issues/65

## [0.1.8] - 2026-05-30

_A small, focused release: live Fivetran status in `tycoon data status` ([#50][]) plus a Python-version guardrail ([#55][]) so dbt-incompatible interpreters (3.14) aren't silently selected. The Quack headline and the backup / operate-in-prod tracks planned in [`docs/proposals/v0.1.8-scope.md`](docs/proposals/v0.1.8-scope.md) continue toward a later cut. See [`docs/releases/v0.1.8.md`](docs/releases/v0.1.8.md) for the full narrative._

### Changed

- **`tycoon data status` reads Fivetran live, with write-through cache** ([#50][]). The Sources panel and Fivetran detail no longer render only the last `tycoon data fivetran sync` snapshot — `data status` now makes a live `list_connectors()` call on every run and writes the result through to `.tycoon/metadata.duckdb`, so the panel is fresh by default. On incomplete credentials, auth failure, or network error it warns and falls back to the last cached snapshot (non-fatal). Closes the v0.1.7 design Q3 deviation where freshness was bounded by the last manual sync. `tycoon data fivetran sync` stays as the cron-friendly bulk-populate command.

### Fixed

- **Cap `requires-python` at `<3.14`** ([#55][]). The floor was `>=3.12` with no ceiling, so on a machine whose default interpreter is Python 3.14 the environment resolved to 3.14 — where dbt-core 1.11.8 / dbt-duckdb 1.10.1 have no support yet, breaking `tycoon data transform run`. Now `>=3.12,<3.14` with a re-locked `uv.lock`, so a too-new interpreter is no longer selected (uv picks or fetches a compatible 3.12/3.13). Lift the ceiling once dbt ships 3.14 wheels.

[#50]: https://github.com/Database-Tycoon/tycoon-cli/issues/50
[#55]: https://github.com/Database-Tycoon/tycoon-cli/issues/55

## [0.1.7] - 2026-05-25

_The layered-architecture release. Tycoon learns the sources → staging → intermediate → marts mental model and surfaces it across `data status`, `doctor`, `semantics scaffold`, and `data history`. Plus the test-resilience second wave ([#39][], [#41][]) and non-interactive `data sources add` ([#44][]) to unblock online recipe doctests. See [`docs/releases/v0.1.7.md`](docs/releases/v0.1.7.md) for the full narrative._

### Added

- **Layer-aware data model** ([#30][]). New `tycoon.layers` module classifies every table tycoon governs into one of `source` / `staging` / `intermediate` / `mart` / `snapshot` / `seed` / `unclassified`. dbt-side classification flows from the manifest using folder convention (`models/staging/`, `models/intermediate/`, `models/marts/`, plus the `core/` and `published/` aliases) with per-model `meta.tycoon_layer` and per-folder `+meta.tycoon_layer` overrides. Source-side classification reads dlt's `sources:` block in `tycoon.yml` and Fivetran connector snapshots. No new `tycoon.yml` block — classification authority lives in the tools that own the objects.
- **`tycoon data status` becomes layer-organized** ([#30][]). The dlt and Fivetran panels collapse into a unified **Sources** panel (vendor column distinguishes the rows) joined by **Staging**, **Intermediate**, and **Marts** panels. Projects without dbt still see all four panels with empty-state hints pointing at `tycoon register dbt`.
- **`tycoon doctor` layer-coverage check** ([#30][]). New non-fatal row reports any registered source that has no staging model. Skips silently when `transformation: none` or the dbt manifest hasn't been compiled yet.
- **`tycoon data history --layer`** ([#30][]). New flag filters dbt invocations to those that touched at least one model in the named layer (staging / intermediate / mart / snapshot / seed). Mutually exclusive with `--source`. Requires a compiled dbt manifest.
- **`tycoon` dbt tag on auto-scaffolded observability models** ([#30][]). Every model produced by `tycoon data observability scaffold` (the `stg_tycoon__*` views + `dim_runs`) now carries `tags=['tycoon']` so you can run `dbt run --exclude tag:tycoon` (or `tycoon data transform run --exclude tag:tycoon`) when iterating on business logic without rebuilding tycoon's bookkeeping models.
- **`docs/recipes/layered-architecture.md`** — full mental-model recipe covering the four layers, classification rules, override mechanisms via `meta.tycoon_layer`, and a migration guide for projects with a flat `models/` directory.
- **Non-interactive `tycoon data sources add`** ([#44][]). New flags: `--name`, `--schema`, `--base-url`, `--resources`, `--connection-string`, `--path`, repeatable `--config key=value`, `--no-prompt`, and `--force` for scripted overwrite. Interactive mode is untouched — passing the new flags simply skips the corresponding prompts. Catalog credentials default to `${ENV_VAR}` references in both modes. Designed for CI / scripted bootstrap / online recipe doctests.
- **README PokéAPI quickstart re-enabled as an online recipe doctest** ([#44][]). The live-API arc is now marked `<!-- tycoon-test: mode=online -->` and runs under `nightly-e2e.yml`'s `--run-online` step. Surfaces upstream-API contract drift within 24 hours. The arc uses the new `--no-prompt` flag and scopes `dbt run` to `stg_pokeapi__*` so it cohabits cleanly with the csv-import template's own models.
- **Snapshot harness for rendered Rich CLI output** ([#41][]). New `tests/test_snapshots.py` (syrupy-backed) pins the exact string form of install hints, doctor rows, and common error paths. Golden files live in `tests/__snapshots__/`. Catches the class of bug (`[extra]` bracket strip, doctor row text drift, stale package names) that today's "some error appears" assertions miss. Update workflow: `uv run pytest --snapshot-update tests/test_snapshots.py` regenerates the goldens; the diff lands in the PR as plain-text changes a reviewer can read at a glance. v1 covers 11 anchored renders; full-screen panels with time-dependent fields deferred to v2 with a redactor pass.

### Changed

- **`tycoon semantics scaffold` switches mart discovery from prefix matching to layer classification** ([#30][]). Previously globbed for `mart_*` / `fct_*` / `dim_*` / `obt_*`; now reads the dbt manifest and respects per-model overrides. Falls back to the old prefix matcher (with a clear warning) when no manifest is available, so behaviour is preserved for unmigrated projects.

[#30]: https://github.com/Database-Tycoon/tycoon-cli/issues/30
[#39]: https://github.com/Database-Tycoon/tycoon-cli/issues/39
[#40]: https://github.com/Database-Tycoon/tycoon-cli/issues/40
[#41]: https://github.com/Database-Tycoon/tycoon-cli/issues/41
[#44]: https://github.com/Database-Tycoon/tycoon-cli/issues/44

## [0.1.6] - 2026-05-18

_The dbt-shop polish release. Headline is OSI semantic-layer scaffolding ([#28][]); the supporting work makes the dbt side of tycoon behave the way an experienced dbt user expects. Adds first-class profile handling ([#27][]), Fivetran metadata read-out ([#26][], pulled forward from v0.2.x), in-CLI recovery paths for `init` skip-prompts ([#34][] / [#37][]), and a new subprocess-driven CI gate ([#40][]) that catches the class of bugs ([#32][] + Rich bracket strip) that escaped to PyPI in v0.1.5. See [`docs/releases/v0.1.6.md`](docs/releases/v0.1.6.md) for the full narrative._

### Added

- **Fivetran metadata read-out** ([#26][]). New `tycoon data fivetran sync` and `tycoon data fivetran list` commands. When `stack.ingestion = fivetran` in `tycoon.yml`, tycoon pulls connector metadata (id, schema, service, sync_state, succeeded_at, failed_at, paused) from the Fivetran Metadata API and snapshots it into `.tycoon/metadata.duckdb` under a new `fivetran_connectors` table. `tycoon data status` and `tycoon doctor` light up for projects that use Fivetran for ingestion. Read-only — tycoon does not *run* Fivetran. Originally targeted v0.2.x; pulled forward because the surface is small (no new install footprint — `httpx` is already a base dep). New typed `stack.ingestion_metadata` block in `tycoon.yml` carries `api_key`/`api_secret`/`group_id`.
- **`tycoon semantics` namespace** ([#28][]). New top-level command group: `scaffold` (generate `dbt_project/semantic/osi.yaml` from your warehouse marts, conforming to OSI v0.1.1) and `doctor` (validate against the vendored OSI v0.1.1 JSON Schema, hard exit code for CI). Conservative dial — datasets + dimensional fields are scaffolded; metrics + relationships are left empty for the user to fill in (OSI metrics are SQL expressions tycoon can't reasonably guess). Sentinel-protected with `--force` override, same pattern as `tycoon data analyze`. New optional `transform.auto_osi_scaffold` config key (default false) auto-emits the file after a successful `dbt run`/`build`. `tycoon doctor` includes a non-fatal OSI validation row when the file is present.
- **`tycoon profiles` namespace** ([#27][]). New top-level command group with three subcommands: `list` (every profile + targets + adapters, flagging the active one), `show NAME` (pretty-print a profile with secrets redacted), `doctor` (verify resolution + adapter matches `stack.warehouse`). Sits alongside `tycoon register` and `tycoon doctor` in the Project section.
- **`--profile` / `--profiles-dir` / `--target` flags** on every dbt-touching command — `tycoon data transform run/test/build/docs`. Flag names match dbt's CLI exactly. Resolution order: CLI flag → `tycoon.yml` → `<dbt_project_dir>/profiles.yml` → `$DBT_PROFILES_DIR` → `~/.dbt/profiles.yml`.
- **`tycoon doctor` now includes a non-fatal "dbt profile" check** that validates the resolved profile's adapter matches `stack.warehouse`, catching duckdb-vs-snowflake mismatches before a `dbt build` does.
- **`docs/recipes/existing-dbt-profile.md`** — recipe for using an existing `profiles.yml` from anywhere on disk (under `~/.dbt`, in a shared config repo, alongside an existing dbt project).
- **`tycoon register dbt --create`** ([#34][]). Recovery path for users who picked **Skip** on the dbt prompt during `tycoon init` — bootstraps a fresh dbt project at `../<project>-dbt` (or any path you pass) wired to the active tycoon warehouse, then registers it. Same scaffolder the init wizard uses (`_scaffold_dbt_project`) — produces a runnable `dbt_project.yml` + `profiles.yml` so `tycoon data transform run` works immediately. DuckDB and MotherDuck warehouses only; refuses to overwrite an existing `dbt_project.yml`. Marks `stack.transformation_managed: true` since tycoon owns the project.
- **`tycoon doctor` distinguishes the half-init state for nao** ([#38][]). When `tycoon.yml` has an `ask.llm` block but `.tycoon/nao/nao_config.yaml` is missing (or required dirs are absent), doctor now suggests `tycoon ask init` instead of `tycoon register llm`. Cold-start state (no `ask.llm` at all) still suggests `register llm`. The change avoids sending users into a re-prompt loop that overwrites nothing they wanted changed. Pairs with #37.
- **`tycoon ask init`** ([#37][]). Standalone idempotent project-bootstrap that writes `.tycoon/nao/nao_config.yaml` and `AGENTS.md` from the active `tycoon.yml`'s `ask.llm` block. Doesn't prompt for any LLM details — that's `tycoon register llm`'s job. Use when you hand-edited `ask.llm` in `tycoon.yml`, cloned a teammate's project (where `.tycoon/nao/` is gitignored), or `register llm` half-succeeded. `--force` overwrites an existing `nao_config.yaml`; `--no-refresh-agents-md` skips the `AGENTS.md` regen. Re-introduction of a removed-in-v0.1.5 surface with a different (cleaner) contract — the old version was a confusing alias for `register llm`; this one is purely the post-config write step. Refactor: `setup_ask_stack()` now delegates to a new `_init_nao_project()` helper, which all three init paths (`tycoon init`, `register llm`, and the new `ask init`) share — no body duplication.
- **Recipe doctest harness + demo-arc CI test** ([#40][]). New `tests/test_recipe_doctests.py` walks `README.md` and `docs/recipes/*.md` for `<!-- tycoon-test: mode=offline|online -->` markers and executes each marked bash block via subprocess (`bash -e -o pipefail` in a fresh tmp dir). Offline blocks run on every PR; online blocks gate on `--run-online` and run in `nightly-e2e.yml`. Plus `tests/test_e2e_demo_arc.py` — a subprocess-driven csv-import demo arc that shells out to the real `tycoon` binary (rather than Typer's in-process `CliRunner`), catching PATH / Rich rendering / console-script wiring bugs that earlier tests couldn't see. Closes the gate behind the two CI-escaped bugs in this cycle ([#32][] + Rich bracket strip). Subsumes [#33][]. Documents marker convention in `tests/README.md`. Follow-up [#44] tracks the non-interactive `sources add` flags that would let the README's PokéAPI quickstart come back as an online recipe block.

### Changed

- **dbt profile resolution centralized in `src/tycoon/dbt_profiles.py`** ([#27][]). Previously, only `tycoon register dbt` resolved profiles correctly; `tycoon data transform`, the Dagster `DbtCliResource`, and the FastAPI `/run/dbt` route all hardcoded `profiles_dir` to a path relative to the tycoon source tree (broken for installed users). Every dbt-touching surface now routes through one helper that matches dbt's own resolution.
- **`nao-core` bumped `0.1.8 → 0.1.11`** in the `[ask]` extra. Patch-level upstream — picks up the latest fixes from the nao-core team.

### Removed

- **Redundant `websockets==16.0` pin** dropped from the `[server]` extra. `uvicorn[standard]==0.46.0` already pulls websockets transitively as the protocol implementation behind fastapi's `WebSocket` class. Tycoon never imported `websockets` directly. No change to what gets installed; just removes our redundant declaration. Flagged during the v0.1.5 dependency audit.
- **Redundant `ibis-framework[duckdb]==12.0.0` pin** dropped from the `[ask]` extra. `nao-core` already lists `ibis-framework` in its requires, and tycoon never imported `ibis` directly. No change to what gets installed; just removes our redundant declaration. Flagged during the v0.1.5 dependency audit.

### Fixed

- **`register dbt --create` produced a project that failed `transform run` standalone.** Surfaced while writing the e2e coverage for [#34][]. The scaffolded `profiles.yml` ATTACHes `data/raw.duckdb` read-only, but if the user runs `tycoon data transform run` before any `tycoon data sources run` (no ingestion yet → no raw.duckdb on disk), dbt fails with `Cannot open database in read-only mode: database does not exist`. Real demo arc usually masks this because users ingest before transforming, but the recovery path from #34 hits it. Fix: `_scaffold_dbt_project` now pre-creates an empty DuckDB file at the raw path if missing (same pattern as the metadata DB it already pre-creates). Locked in with a new offline e2e test (`test_register_dbt_create_e2e`) that runs `register dbt --create` → `transform run` against an empty project and asserts exit 0 — would catch any future regression of this pair.
- **Install hints stripped the `[extra]` name from output.** Every `error()` / `warn()` / `info()` message that suggested `pip install 'database-tycoon[ask]'` (and similar for `[docs]` / `[dagster]`) rendered as `pip install 'database-tycoon'` — Rich was parsing `[ask]` as a style tag, finding no such style, and silently stripping the brackets. Users hitting these errors copied the broken command verbatim and missed the extra. Fixed by escaping the bracket (`\[ask]`) in all 7 user-facing strings; locked in with a regex-based regression test in `tests/test_cli_surface.py` that scans every `commands/*.py` for unescaped extras names. Bug was visible in `tycoon ask chat`, `tycoon register llm`, `tycoon init`, `tycoon start --only dagster`, and `tycoon docs serve/build` when the relevant extra wasn't installed.
- **rest_api ingestion was completely broken** ([#32][]). `tycoon data sources run pokeapi` (and any other rest_api source) failed with `Path '.': missing required fields {'client'}` because the runner cast tycoon's flat config shape directly to dlt's `RESTAPIConfig`, which expects `base_url` wrapped under `client` and `resources` as a list (not a comma-separated string). The fastest-path quickstart from the README was non-functional. Fixed by normalizing the flat shape into dlt's wrapped shape inside `_build_rest_api_source`, with a regression test that exercises the actual `rest_api_source` build (not just the schema).

[#26]: https://github.com/Database-Tycoon/tycoon-cli/issues/26
[#27]: https://github.com/Database-Tycoon/tycoon-cli/issues/27
[#28]: https://github.com/Database-Tycoon/tycoon-cli/issues/28
[#32]: https://github.com/Database-Tycoon/tycoon-cli/issues/32
[#33]: https://github.com/Database-Tycoon/tycoon-cli/issues/33
[#34]: https://github.com/Database-Tycoon/tycoon-cli/issues/34
[#37]: https://github.com/Database-Tycoon/tycoon-cli/issues/37
[#38]: https://github.com/Database-Tycoon/tycoon-cli/issues/38
[#40]: https://github.com/Database-Tycoon/tycoon-cli/issues/40
[#44]: https://github.com/Database-Tycoon/tycoon-cli/issues/44

## [0.1.5] - 2026-05-03

_Polish + correctness release. Closes [#7][] (4/6 → 6/6 sub-asks complete) and three bugs caught by new e2e coverage ([#22][], [#23][], [#24][]). Moves LLM config from `tycoon ask init` to `tycoon register llm` so the `ask` namespace is reserved for analytics endpoints. See [`docs/releases/v0.1.5.md`](docs/releases/v0.1.5.md) for the narrative._

### Added

- **`tycoon register llm <provider>`.** Symmetric with `register dbt` / `register warehouse` — points tycoon at an LLM runtime and writes the linkage to `tycoon.yml`. Six provider shortcuts (`lm-studio`, `ollama`, `openai`, `anthropic`, `gemini`, `mistral`). No-arg form refreshes setup against the existing provider. `--skip-install` bypasses the post-register model install offer; `--base-url`, `--model`, `--api-key-env` available for explicit overrides.
- **Auto-scaffold dbt staging models from dlt schema.** `tycoon data analyze` got a `--force` flag plus a `@generated by tycoon analyze` sentinel so re-runs skip user-edited files. Auto-triggers after `tycoon data sources run <name>` when no staging exists for the source yet. Project-wide opt-out via `transform.auto_scaffold: false`; per-call via `--no-scaffold`. Plus `--all` flag for multi-source scaffolding.
- **Local LLM probe + recommended model.** `tycoon ask doctor` and `tycoon ask chat` now distinguish "runtime unreachable" from "runtime up but 0 models loaded". The recommended model is **Qwen 2.5 Coder 7B Instruct (Q4_K_M, ~4.7 GB)** — same weights work via `ollama pull qwen2.5-coder:7b` and via LM Studio's Discover. Ollama auto-pulls; LM Studio auto-loads (see below).
- **LM Studio model auto-load.** When LM Studio is reachable but has chat models *downloaded* yet 0 *loaded* in memory, tycoon now offers to call `lms load <model>` automatically rather than punting users to the GUI. Triggers from both `tycoon register llm` and `tycoon ask chat`'s fail-fast — accepting the prompt loads the model in 5-30s and the user continues straight to chat. Falls back to the GUI hint if `lms` isn't on PATH (or at the standard `~/.cache/lm-studio/bin/lms` location). Prefers the recommended Qwen 2.5 Coder if downloaded; otherwise picks the first chat-capable model. Embeddings-only models are filtered out.
- **CLI surface stale-string sentinel.** New `tests/test_cli_surface.py` walks every `.py` under `src/tycoon/` and rejects any file containing a known-removed command name or wrong package name. The `_STALE_SUBSTRINGS` registry is one-line-extensible after future renames. Caught and prevented three classes of drift bugs that shipped in earlier RC builds: `tycoon ask init` references in user-facing strings, `pip install tycoon[ask]` (wrong package name; should be `database-tycoon[ask]`), and `tycoon start --only nao` warning users at the removed `tycoon ask init && tycoon ask sync`.
- **Wizard auto-detect.** `tycoon init`'s LLM prompt probes `:1234` (LM Studio) and `:11434` (Ollama). Exactly one runtime up → 1-keystroke `Use X? [Y/n]` confirm instead of the 7-option menu. Both up + only one has models → suggests the loaded one. Both up + both have models → menu (truly ambiguous).
- **`tycoon init` chains AI agent setup** automatically when the user picks an LLM in the wizard AND `nao_core` is importable. The chained call writes `nao_config.yaml`, refreshes `AGENTS.md`, seeds `ask.exclude_schemas`, and offers a model install — same flow as `tycoon register llm` would have. True one-command setup for users with the `[ask]` extra.
- **`ask.exclude_schemas` smart defaults ([#7][] §3).** When unset, `tycoon register llm` seeds with conservative noise patterns (`information_schema`, `pg_catalog`, `_tycoon`, `sqlmesh__main`, etc.). Idempotent — preserves user-set values.
- **csv-import mart layer.** `dbt_project/models/marts/fct_widget_summary.sql` + `schema.yml`. Demonstrates the staging→mart pattern; the offline e2e asserts mart values + runs `dbt test`.
- **Templates that declare `dbt_project_dir` but don't ship one now get one scaffolded** during `tycoon init --template <name>`. Previously only `csv-import` had a working dbt project on init.
- **`docs/reference/dependencies.md`** — per-package documentation of every pin in `pyproject.toml` (base + each extra + dev), what each package is used for at runtime, and an "install footprint" summary. Flags two pins (`websockets` in `[server]`, `ibis-framework[duckdb]` in `[ask]`) as candidates for removal in v0.1.6 since both are pulled transitively.

### Changed

- **Demoted `weather-station` and `github-analytics` templates.** They stay on disk so `tycoon init --template <name>` still works, but they no longer appear in `--list-templates` output, the docs landing pages, or the CI smoke matrix. Featured surface is now `csv-import` (offline) and `nyc-transit` (live).
- **Filesystem source CSV ingest now uses `replace` semantics** ([#22][]) — was previously `append`. Re-running `tycoon data sources run files` no longer doubles row counts.
- **`tycoon data sync` continues past broken views** ([#23][]). Views referencing unattached catalogs (e.g. dbt's `tycoon_meta`) are recorded in `SyncResult.skipped` and warned about; the sync proceeds for every other table.
- **`capture_dlt` rewritten to ATTACH `raw_db` from `meta_con`** ([#24][]). Avoids the same-process DuckDB connection-config conflict that silently zeroed out `dlt_runs` for filesystem sources. Single connection, no intra-process collision.
- **`ask doctor` LLM panel now FAILs when reachable + 0 models loaded** (was previously OK with `0 models loaded` in the detail). Same probe is run before `tycoon ask chat` launches — refuses to start a dead UI.
- **Wizard's LLM prompt always recommends a local provider first.** Added "AI agent" header note flagging that skipping leaves `tycoon ask chat` unavailable but the rest of tycoon works regardless.

### Removed

- **`tycoon ask init` and `tycoon ask install-model`.** Their surface moved entirely to `tycoon register llm`. The `ask` namespace is now reserved for analytics endpoints (chat, sync, context, doctor, skills, mcp). Read-only LLM probing stays in `ask doctor`.
- **e2e tests for the demoted templates** (`test_weather_station_e2e`, `test_github_analytics_e2e`).

### Fixed

- [#22][] — Filesystem source CSV ingest defaulted to `append` instead of `replace`. One-line fix in `_build_filesystem_source`.
- [#23][] — `tycoon data sync` failed entire run on any view referencing an unattached catalog. Per-table resilience.
- [#24][] — `capture_dlt` silently failed for filesystem source. ATTACH-based query path.
- **LM Studio probe was counting downloaded, not loaded models.** `_probe_local_llm` used the OpenAI-compat `/v1/models` endpoint which returns models on disk regardless of memory state. Switched to LM Studio's `/api/v0/models` which exposes per-model `state: loaded | not-loaded`. `tycoon ask doctor` and `tycoon ask chat`'s fail-fast now accurately distinguish "downloaded" from "ready to serve." Falls back to `/v1/models` for older LM Studio versions.
- **Stale references to removed commands across `src/tycoon/`.** Three user-facing strings still pointed at `tycoon ask init` (which v0.1.5 removed): the AGENTS.md auto-generated header, `tycoon start --only nao`'s warning, and the `_require_nao` install hint (which also had the wrong package name `tycoon[ask]` instead of `database-tycoon[ask]`). All fixed and locked in by the new stale-string sentinel test.
- **`scaffolding/templates.py` comment referenced the removed command.** Doesn't affect runtime, but caught for hygiene.

[#7]: https://github.com/Database-Tycoon/tycoon-cli/issues/7
[#22]: https://github.com/Database-Tycoon/tycoon-cli/issues/22
[#23]: https://github.com/Database-Tycoon/tycoon-cli/issues/23
[#24]: https://github.com/Database-Tycoon/tycoon-cli/issues/24

## [0.1.4] - 2026-04-30

_Closes four open issues from v0.1.3 (#7, #12, #17) plus three filed during the cycle (#18, #19, #20). Adds a MkDocs Material docs site with `tycoon docs serve`, plus a long list of UX improvements. See [`docs/releases/v0.1.4.md`](docs/releases/v0.1.4.md) for the narrative._

### Added

- **`tycoon data sync` — cloud → local DuckDB snapshots ([#12][]).** Pulls one or more DuckDB-attachable sources (`md:<catalog>` for MotherDuck or any `/path/to/other.duckdb` file) into a single local DuckDB file you can point dbt-dev / notebooks / agents at instead of prod. Three modes: `replace` (default; full overwrite per table), `append` (accumulate new rows), `skip-existing` (only fill in missing tables). Optional `sync:` block in `tycoon.yml` lets you save defaults so day-to-day re-syncs are just `tycoon data sync` with no flags. v1 ships with a deliberately narrow scope per the issue: `md:` and local-DuckDB sources, full replace per table, no incremental, one-direction-only (cloud → local; never reverse). Per-table summary printed on success (source URL, schema, table, row count).
- **`tycoon ask doctor` health check ([#7][]).** Validates the four most common breakage modes called out in the issue: missing `nao_config.yaml`, missing required directories, missing MotherDuck auth (token or OAuth), and an unreachable LM Studio endpoint when configured. Renders a Rich `status_table` with one row per check (OK / WARN / FAIL); exits non-zero on any FAIL so the command is CI-friendly.
- **`tycoon ask init --llm <provider>` ([#7][] §5).** Records an LLM provider shortcut in `tycoon.yml`'s `ask.llm.provider` field — `lm-studio`, `ollama`, `openai`, `anthropic`, `gemini`, `mistral`. The `lm-studio` shortcut is the marquee one: it expands to a valid OpenAI-compatible nao config pointed at `http://localhost:1234/v1` so users don't have to discover that "openai + custom base_url" is the LM Studio path. `LLMConfig` gains a `base_url` field for explicit overrides.
- **`tycoon ask init` now scaffolds every directory `nao sync` walks ([#7][] §4).** All eight required dirs (`databases/`, `queries/`, `docs/`, `semantics/`, `repos/`, `agent/{tools,mcps,skills}`) are created up front, eliminating the `No such file or directory: 'repos'` / `'databases'` crash class. Auto-generated `.tycoon/nao/.gitignore` keeps PII row-previews + sync artifacts out of version control by default ([#7][] §7).
- **`tycoon register dbt` profile flags ([#18][]).** Three new options mirror dbt's own CLI: `--profiles-dir`, `--profile`, `--target`. Each is persisted into `tycoon.yml` as `dbt_profiles_dir` / `dbt_profile` / `dbt_target` so subsequent `tycoon data transform` invocations reuse them automatically. The warehouse-alignment branch of `register dbt` now reads the right `outputs[]` entry rather than blindly walking dbt's default lookup.
- **`tycoon register warehouse` non-interactive flags ([#19][]).** Five new options make the command CI-scriptable: `--type duckdb|motherduck`, `--path PATH`, `--catalog NAME`, `--no-prompt`, `--force`. Aliases (`local` / `cloud` / `md`) accepted for either UX preference.
- **First-class observability metadata in dbt + Nao ([#20][]).** Tycoon's `.tycoon/metadata.duckdb` (already feeding Rill since v0.1.2) is now visible to dbt and to Nao. Every scaffolded dbt profile ATTACHes the metadata DB as `tycoon_meta` (READ_ONLY); `dbt_project/models/_tycoon/` ships nine `stg_tycoon__*` staging views (one per metadata table) plus a `dim_runs.sql` mart UNIONing dlt + dbt timelines. `tycoon ask sync` then exposes them to Nao automatically — no extra plumbing. New surfaces: `tycoon data observability scaffold` for retrofitting existing projects, `tycoon register dbt --no-attach-metadata` opt-out flag.
- **`tycoon docs serve` / `tycoon docs build`.** Wraps MkDocs Material so contributors have one command for local documentation. `serve` runs with hot reload on `:8000`; `build --strict` is the CI-friendly one-shot. New `[docs]` optional extra pulls in `mkdocs==1.6.1` + `mkdocs-material==9.5.49`.
- **MkDocs Material docs site at `docs/`.** ~30 user-facing pages organized into Getting started / Commands / Reference / Recipes / Releases. Local-first; `tycoon docs serve` is the entry point.
- **`-h` short alias for `--help`** across every command. Configured once on the root typer app; click propagates it to every sub-command.
- **CI/CD automation** — `ci.yml` gains three jobs (build + wheel install smoke, `mkdocs build --strict`, template scaffold + doctor matrix over the four built-in templates), new `nightly-e2e.yml` runs the no-credential live-API tests on a daily cron and auto-opens a GitHub issue on failure, and `publish.yml` gains a `preflight` job that asserts version-pin / CHANGELOG / release-notes coherence before any artifact builds. Removes most of the Claude-driven manual pre-release checklist.

### Changed

- **GitHub Actions runtime bumped to Node 24-compatible versions.** `actions/checkout` v4 → v6, `actions/upload-artifact` v4 → v7, `actions/download-artifact` v4 → v8, `astral-sh/setup-uv` v4 → v7 (the latest moving major tag — v8 ships as specific versions only). Node 20 was scheduled for removal from GitHub-hosted runners on September 16 2026, with the default flipping to Node 24 on June 2 2026; bumping early avoids the deprecation warning and removes any Node-20-only branch from the workflow paths.
- **Drop the "Tables" column from `tycoon data sources list`.** Always rendered `(all)` for the source types most users actually have (rest_api / filesystem) — meaningless noise. The underlying `tables:` field still exists on `SourceConfig` and shows up in the per-source `tycoon data sources show <name>` view.
- **Drop the `dbt-fusion` check from `tycoon doctor`.** Got its own panel and warned when `dbtf` was on `$PATH`, but the premise didn't survive scrutiny — `dbtf` is a separate binary, doesn't shadow `dbt`, they coexist fine. Singling out one specific competitor was disproportionate vs. the rest of doctor's checks.

### Fixed

- **Legacy NYC pipelines no longer ignore the runner-provided `raw_db_path` ([#17][]).** Three legacy pipeline modules (`nyc_dot_pipeline`, `mta_pipeline`, `mta_bus_speeds_pipeline`) were importing the global `tycoon.config.config` singleton and reading `config.raw_db` to set dlt's destination, instead of using the `raw_db_path` that the generic runner threads through for everything else. Worked fine in real CLI processes, but broke `tests/test_templates_e2e.py::test_nyc_transit_e2e` because `monkeypatch.setattr(sources_mod, "config", cfg)` rebinds the command-side reference but not the singleton the legacy modules saw. `_run_legacy` now passes `raw_db_path` through and each pipeline takes it as a required argument; the global-config dependency is gone from the three modules.
- **Repo `.gitignore` `data/` pattern was matching subdirectories anywhere.** Caused `docs/commands/data/` to be silently uncommitted across two earlier docs commits. Anchored to repo root (`/data/`). Also added `/rill/{sources,metrics,dashboards}/_tycoon_*` exclusions to the existing "this is the CLI source repo, not a tycoon project" block.
- **`docs/reference/observability.md` schema reference was wrong.** Several columns were mistyped (`elapsed_seconds` instead of the actual `elapsed_s`, `execution_time_seconds` vs `execution_time_s`, `bytes_written` vs `file_size_bytes`, etc.). Reconciled against the live captured schema. Same root cause caught a `dim_runs.sql` bug during e2e validation.

[#7]: https://github.com/Database-Tycoon/tycoon-cli/issues/7
[#12]: https://github.com/Database-Tycoon/tycoon-cli/issues/12
[#17]: https://github.com/Database-Tycoon/tycoon-cli/issues/17
[#18]: https://github.com/Database-Tycoon/tycoon-cli/issues/18
[#19]: https://github.com/Database-Tycoon/tycoon-cli/issues/19
[#20]: https://github.com/Database-Tycoon/tycoon-cli/issues/20

## [0.1.3] - 2026-04-28

_Scope tracked in [`docs/releases/v0.1.3.md`](docs/releases/v0.1.3.md). Five of seven planned themes landed: template parameterization, csv-import buildable dbt + offline e2e, dlt trace enrichment (observability v2a), dbt manifest schema-diff (observability v2b), and Snowflake/BigQuery warehouse alignment. The two XL items — one-command MotherDuck/Nao/LM Studio setup ([#7][]) and `tycoon data sync` ([#12][]) — are deferred to v0.1.4._

### Added

- **csv-import template now ships a buildable dbt project.** New `dbt_project/` under the template (with `dbt_project.yml`, `profiles.yml`, and a `models/staging/stg_widgets.sql` + `schema.yml`) gets copied verbatim into new projects by `tycoon init --template csv-import`. A sample `data/input/widgets.csv` is also bundled so `tycoon data sources run files && tycoon data transform run` works end-to-end without any manual setup.
- **Offline e2e coverage now includes `tycoon data transform run`.** The csv-import e2e test (which already gated on every PR via the `offline_e2e` marker) runs the full init → ingest → transform pipeline, asserts that `main.stg_widgets` contains the expected row count with the correct column types, and checks that observability captured a successful `dbt_runs` entry plus the corresponding `dbt_nodes` row. Catches integration regressions that unit tests can miss.
- **Template parameterization.** Templates can now declare runtime parameters via a new `template.yml` metadata file alongside `tycoon.yml`. Values are supplied with `tycoon init --template X --param name=value` (repeatable) or prompted interactively for any declared parameter that wasn't passed on the command line. `{{ name }}` placeholders (with or without whitespace) in `.yml/.yaml/.sql/.md/.txt` files get substituted at scaffold time. The `template.yml` metadata file itself is not copied into the target project — it's build-time metadata only.
- **`github-analytics` and `weather-station` templates now ship as real, runnable pipelines.** `github-analytics` declares `owner` + `repo` parameters; `weather-station` declares `station_id`, `office`, `gridX`, `gridY`. Both templates' `{{ placeholder }}` URLs get substituted at `tycoon init` time, so their `@pytest.mark.e2e` tests now run full ingestion against the live GitHub / NOAA APIs (with `--max-records 5` caps and `xfail`-on-upstream-flake semantics).
- **dlt trace enrichment (observability v2a).** After every successful ingest, tycoon now parses `~/.dlt/pipelines/<name>/trace.pickle` and enriches the metadata DB with three new tables: `dlt_trace_runs` (pipeline_name, transaction_id, started_at / finished_at / duration, engine_version, success + exception), `dlt_trace_steps` (extract / normalize / load per-step durations), and `dlt_trace_jobs` (per-job byte size + elapsed seconds + failed message). `tycoon data history show <load_id>` now surfaces pipeline duration, total bytes written, per-step timings, and a per-table bytes column alongside the existing row counts. New Parquet exports under `data/parquet/_tycoon/dlt_trace_{runs,steps,jobs}.parquet` are available for Rill dashboards. Capture is best-effort — a missing or malformed `trace.pickle` never breaks ingest.
- **Snowflake / BigQuery warehouse alignment.** `tycoon register dbt` now recognizes Snowflake, BigQuery, Redshift, and unknown-adapter profiles — not just DuckDB / MotherDuck as in v0.1.1 and v0.1.2. A new `_extract_dbt_warehouse_target` helper returns a structured `DbtWarehouseTarget` (adapter_type, identifier, display, details) so callers can reason about each adapter properly. When the dbt adapter type doesn't match `stack.warehouse`, registration offers to update `stack.warehouse`; `database.warehouse` (only meaningful for DuckDB / MotherDuck) is left alone for cloud adapters. Snowflake registration additionally warns when the dbt profile's `account` differs from a pre-recorded `warehouse_connection.account` in `tycoon.yml`.
- **dbt manifest schema-diff (observability v2b).** After every `tycoon data transform run/test/build`, tycoon snapshots `target/manifest.json` into a new `dbt_manifest_snapshots` table and diffs the fingerprint (per-node SQL checksum + column name→type map) against the previous snapshot, emitting one row per change into `dbt_schema_changes`. Five change types are recorded: `model_added`, `model_removed`, `sql_changed` (SHA mismatch), `column_added`, `column_removed`, `column_type_changed`. The first snapshot inserts with zero change rows (nothing to diff against). `tycoon data history show <invocation_id>` now appends a "Schema changes vs. previous run" table when any changes were recorded for that invocation. Both tables export to Parquet for Rill dashboards. Capture is best-effort — a missing or malformed `manifest.json` never breaks the dbt invocation.
- **Nao context surface for coding agents.** `tycoon ask init` and `tycoon ask sync` now also write an `AGENTS.md` at the project root pointing at the Nao-synced context tree (`.tycoon/nao/databases/**/{columns,preview}.md`, `.tycoon/nao/repos/dbt/`, `.tycoon/nao/RULES.md`). Coding agents (Claude Code, Cursor, Windsurf, etc.) that auto-read `AGENTS.md` get oriented to the project's data context for free. The generated file carries an `<!-- @generated by tycoon ask -->` sentinel; if it's missing on a pre-existing `AGENTS.md`, tycoon leaves the file alone and prints a hint instead of stomping user-authored content.
- **`tycoon ask context` subcommand** for piping Nao-synced context into any agent harness without launching the chat UI. `tycoon ask context` lists every synced table; `--table <name>` cats `columns.md` + `preview.md` for one table; `--schema <name>` does the same for every table in a schema; `--rules-only` cats `RULES.md`; `--include-dbt` appends synced dbt model SQL. Output is plain markdown on stdout so it composes cleanly: `tycoon ask context --table dim_users \| claude -p "explain this table"`.

### Changed

- `tycoon data history show <load_id>` (dlt drilldown) now renders pipeline duration, total bytes written, and a Steps table (extract/normalize/load durations) when a dlt trace is captured. The per-table row-count view gains a Bytes column.
- `tycoon data history show <invocation_id>` (dbt drilldown) now appends a "Schema changes vs. previous run" table below the Nodes table when a manifest-diff recorded changes for that invocation.
- `_extract_dbt_duckdb_path` is retained as a thin backwards-compatible shim over the new structured `_extract_dbt_warehouse_target`. Existing callers unchanged.
- Dependency bumps: `dlt[duckdb]` 1.25.0 → 1.26.0, `dagster` 1.13.0 → 1.13.2 (and the three sibling packages `dagster-webserver`, `dagster-dbt` 0.29.0 → 0.29.2, `dagster-dlt` 0.29.0 → 0.29.2), `nao-core` 0.1.7 → 0.1.8, `typer` 0.24.1 → 0.25.0, `uvicorn` 0.44.0 → 0.46.0, `pydantic` 2.13.2 → 2.13.3, `fastapi` 0.136.0 → 0.136.1.
- Rill 0.86 released the day this version shipped; the `rill_generator.py` module docstring is updated to reference 0.86, but the generator's output (Parquet bridge via `local_file` connector) is unchanged. Rill 0.86's "DuckLake live connector" was probed for v0.1.3 scope but deferred — SQLite-backed DuckLake catalogs hold an exclusive OS-level lock while attached, breaking the "Rill running while pipelines write" workflow that the Parquet bridge supports today.

### Fixed

- **`generate_rill_config` no longer accepts an unused `warehouse_db_path` param** (carried from v0.1.2 known issues). The function only introspects `raw_db_path`; the warehouse-path arg was a leftover. All call sites updated.
- **Type diagnostics in `src/tycoon/ingestion/runner.py` cleared** (carried from v0.1.2 known issues). The `rest_api_source` call now `cast`s its config to dlt's `RESTAPIConfig` typed dict; the env-var warning loop reads the matched `${VAR}` from `_check_unexpanded_env_vars` directly, eliminating the `# type: ignore[union-attr]` on the regex re-search.

[#7]: https://github.com/Database-Tycoon/tycoon-cli/issues/7
[#12]: https://github.com/Database-Tycoon/tycoon-cli/issues/12

## [0.1.2] - 2026-04-19

### Added

- **MotherDuck warehouse alignment**: `tycoon init` (wizard) and `tycoon register dbt` now detect when a registered dbt project targets `md:<name>` via its dbt-duckdb profile and offer to adopt that target as tycoon's warehouse — extending the DuckDB-only alignment check shipped in v0.1.1.
- **`tycoon register warehouse`**: new subcommand that prompts for cloud (MotherDuck) or local (DuckDB) and updates `database.warehouse` + `stack.warehouse` in `tycoon.yml`. For cloud, surfaces `MOTHERDUCK_TOKEN` setup guidance when the env var isn't set. Prompts before overwriting an existing warehouse.
- **`@pytest.mark.e2e` marker** registered in `pyproject.toml`, deselected from the default `pytest` run, plus `tests/test_templates_e2e.py` covering all four built-in templates (csv-import runs a full offline ingest with row-count assertion; nyc-transit hits live public APIs with record caps and an `xfail` on upstream flakes; github-analytics and weather-station are init-only pending template-side parameterization).
- **`.github/workflows/e2e.yml`**: manual-trigger-only CI workflow that runs `pytest -m e2e` with a `GITHUB_TOKEN` secret slot. No cron — runs only when someone clicks "Run workflow".
- **`.github/workflows/ci.yml`**: new PR + main-push gate that runs the full default pytest suite (unit + offline-e2e) plus `ruff check` on every change. Concurrency-gated so pushes cancel superseded runs. Closes the pre-v0.1.2 hole where tests only ran when someone remembered locally.
- **`offline_e2e` pytest marker**: the `csv-import` template test runs the full `init → sources add → sources run → row-count assertion` pipeline with no network or credentials, and is now included in the default `pytest` run. Live-API tests (`nyc-transit`, `github-analytics`, `weather-station`) stay behind the original `e2e` marker and the manual `e2e.yml` workflow.
- **Ruff configuration** in `pyproject.toml`: line length 120, target py312, per-file ignores for the two legitimate lint-exempt patterns (`cli.py`'s post-app command registration, test forward-reference annotations).
- **Test coverage gate in CI** via `pytest-cov`: baseline at v0.1.2 is ~65%; floor set at 60% in `[tool.coverage.report].fail_under` with ~5% headroom for routine drift. CI now fails PRs that drop coverage below the floor, uploads `coverage.xml` as an artifact on the 3.12 matrix leg, and the floor should ratchet upward 1–2 points per release as real tests get added.
- **FastAPI server tests** (11 new): `tests/test_server.py` now exercises every route via `TestClient` — `/`, `/health`, `/check-updates` (with mocked httpx for PyPI-unavailable + HTTP-error paths), `/api/status`, `/api/run/pipeline/{source_name}`, `/api/run/dbt` (including the 404 / 409 busy-state paths), plus the `/ws/logs/{run_id}` WebSocket (unknown-run-id and replay-then-close paths). SubprocessManager now has a state-transition test covering the `busy → not-busy` auto-transition when the underlying process exits.
- **Dagster orchestration smoke tests** (10 new): `tests/test_orchestration.py` covers the main failure mode (the legacy #13 / #4 `DagsterInvalidDefinitionError` class) — `defs` imports cleanly, `build_ingestion_assets` produces one asset per source, dashed source names are sanitized to valid Python identifiers, `get_dbt_resource` / `get_dlt_resource` factories return valid resources, and job selections don't mix AssetKey + AssetsDefinition incorrectly.
- **`CONTRIBUTING.md`**: dev setup, what CI gates on, test marker semantics, code conventions, and the release process. Onboarding doc for first-time contributors.
- **`.pre-commit-config.yaml`**: opt-in pre-commit hook running ruff (`--fix` mode) plus the standard pre-commit-hooks set (trailing whitespace, EOF, YAML, merge conflict, large-file check). Mirrors CI so lint failures are caught before commit instead of after PR open. Opt in with `uvx pre-commit install`.
- **`tycoon data history`**: terminal view of recent dlt + dbt runs from `.tycoon/metadata.duckdb`, for users who don't want to spin up Rill. `tycoon data history` lists the most recent N runs across both tools (`--tool dlt|dbt|all`, `--limit N`). `tycoon data history show <id>` drills into a specific run — per-table row counts for dlt loads, per-node status/duration/rows for dbt invocations. Short id prefixes are supported (`show deadbeef` resolves `deadbeef-cafe-…`); ambiguous prefixes error out with the candidates listed.
- **`tycoon data status` adds a Runs column** sourced from the observability metadata DB, showing the total number of captured dlt loads per source. When any source has run history, a `Drill in with tycoon data history` hint is printed beneath the table. Falls back gracefully (column shows `—`) when the metadata DB doesn't exist yet.
- **`tycoon doctor` now reports observability capture health**: a new "Checking observability..." panel prints one of three states — (a) metadata DB not yet created, (b) metadata DB present but empty (capture hooks never fired), or (c) `N dlt load(s), M dbt run(s) captured`. Makes it trivial to diagnose "my dashboards are empty" without spelunking through `.tycoon/`.
- **Scaffolded `.gitignore` now excludes `.tycoon/metadata.duckdb*`**, so new projects don't accidentally commit their observability run history when they `git add .`.
- **`tycoon data clean` learns `--metadata`**: a new flag for explicitly wiping `.tycoon/metadata.duckdb`. By default — including when `--all` is passed — the observability metadata DB is **preserved**, so routine `tycoon data clean --all` cycles don't nuke run history. The command now prints a `Preserving observability metadata DB — pass --metadata to remove.` hint when `--all` skips it.
- **Tycoon observability: dlt + dbt run history with auto-generated Rill dashboards** ([#13]).
  - **New metadata store** at `.tycoon/metadata.duckdb` — four tables (`dlt_runs`, `dlt_rows_by_table`, `dbt_runs`, `dbt_nodes`), disposable (delete the file to reset), directly queryable via `tycoon data query --db .tycoon/metadata.duckdb "..."`. All writes use `INSERT ... ON CONFLICT DO NOTHING` so captures are idempotent.
  - **dlt capture** wired into the ingestion runner: after every successful `tycoon data sources run`, mirrors each source schema's `_dlt_loads` rows plus per-table `_dlt_load_id` row counts into the metadata DB.
  - **dbt capture** wired into `tycoon data transform run/test/build`: parses `target/run_results.json` after each invocation, inserting one row into `dbt_runs` plus one row per model/test into `dbt_nodes` (status, execution_time, rows_affected, compile_time, message). `tycoon run dbt …` passthrough is deliberately *not* hooked — keeps the generic runner tool-agnostic.
  - **`_tycoon_dlt_usage` dashboard** — timeseries on `inserted_at`. Measures: total loads, success rate, rows loaded. Dimensions: source schema, table, status, load_id, schema_version_hash.
  - **`_tycoon_dbt_usage` dashboard** — timeseries on `started_at`. Measures: total runs, success rate, avg duration, models built, model errors, tests passed/failed, rows affected. Dimensions: command, target, dbt version, invocation_id, resource_type (on the nodes view).
  - **Parquet re-export** under `data/parquet/_tycoon/` after every capture, so Rill's `local_file` connector always sees current data without a manual rescaffold. Dashboards materialize only when their backing table is non-empty — new projects don't start with empty explores.
  - **Safety**: every capture + refresh is wrapped in try/except; observability failures never break ingestion or dbt runs.
  - **Caveats carried forward**: dlt per-load row counts derive from `count(*) GROUP BY _dlt_load_id` — exact for `write_disposition=append`, best-effort for `replace` / `merge` (only the most recent load's counts stay accurate). dlt byte sizes + per-job durations (via `trace.json`) and dbt schema-diff via `manifest.json` snapshotting are deferred to a follow-up.
  - **Internals**: new module `src/tycoon/observability.py` (schema, `capture_dlt`, `capture_dbt`, `export_to_parquet`, best-effort wrappers). New `rill_generator.refresh_usage_dashboards(project_root, rill_dir)` reads metadata.duckdb, re-exports the four Parquets, and writes source/metrics_view/dashboard YAMLs — invoked from `generate_rill_config`, the ingestion runner, and the transform command.

### Changed

- **`tycoon doctor` now recognizes MotherDuck OAuth** ([#3]). Previously it only checked `MOTHERDUCK_TOKEN`, producing a false-negative `ERROR` for users authenticated via browser OAuth. `doctor` now reports one of: `token (env)`, `OAuth (cached session)`, or `not configured` — and only errors in the last case. README gained a short "MotherDuck authentication" section documenting both paths.
- Init wizard's warehouse-alignment branch now fires when the chosen warehouse is either DuckDB or MotherDuck. If the adopted dbt-side target changes warehouse type (local ↔ `md:*`), `stack.warehouse` is updated to match.
- **`build_nao_config` renames `accessors` → `templates`** ([#9]) to match nao-core 0.1.7's config schema. The old key emitted a `FutureWarning` on every `nao sync` / `nao chat` invocation.
- Default scaffolded `.gitignore` now covers `.tycoon/nao/db.sqlite*`, `.tycoon/nao/databases/`, `.tycoon/nao/repos/` to keep Nao's sync artifacts (which contain row-preview samples) out of version control.
- Dependency bumps: `rich` 14.3.3 → 15.0.0, `dlt[duckdb]` 1.24.0 → 1.25.0, `duckdb` 1.5.1 → 1.5.2, `pydantic` 2.12.5 → 2.13.2, `fastapi` 0.135.3 → 0.136.0, `dagster` 1.12.20 → 1.13.0, `dagster-webserver` 1.12.20 → 1.13.0, `dagster-dbt` 0.28.20 → 0.29.0, `dagster-dlt` 0.28.20 → 0.29.0, `nao-core` 0.0.59 → 0.1.7, `pytest` (dev) 9.0.2 → 9.0.3.

### Fixed

- **`tycoon init` no longer emits `raw == warehouse`** ([#11]). The wizard's "Local DuckDB at `./data/warehouse.duckdb`" branch previously pointed both `database.raw` and `database.warehouse` at the same file; `tycoon data transform run` then failed with `Unique file handle conflict: Cannot attach "raw"` because dbt-duckdb can't attach a single file twice. Scaffolding now keeps `raw` sibling-distinct (defaults to `data/raw.duckdb`).
- **`tycoon ask sync` / `ask chat` no longer fail with `No module named nao_core.__main__`** ([#6]). `nao-core` ships a `nao` console script but no `__main__.py`; tycoon now resolves the venv-colocated `nao` binary (mirroring the `dbt` executable helper) instead of invoking `python -m nao_core`.
- **`build_nao_config` passes `md:<catalog>` URLs through verbatim** ([#5]). Previously the warehouse path was unconditionally run through `os.path.relpath`, producing garbage like `../../md:my_catalog` that breaks the Nao DuckDB connector. Local file paths still relative-ized.
- **`ask.include_schemas` is now glob-expanded to `<name>.*`** ([#10]). Nao's filter runs `fnmatch` against `schema.table` strings, so bare schema names like `mart` silently matched nothing and every table was filtered out. Already-qualified patterns (anything containing `.`, `*`, or `?`) are left alone.
- **Nao's chat SQLite database now lives at `.tycoon/nao/db.sqlite`** ([#8]) instead of inside the venv (`nao_core/bin/db.sqlite`). Chat history and local user accounts now survive `uv sync`, venv rebuilds, and tycoon upgrades. Wired via the `DB_URI` env var set in `_nao_env`.

[0.1.2]: https://github.com/Database-Tycoon/tycoon-cli/releases/tag/v0.1.2
[#3]: https://github.com/Database-Tycoon/tycoon-cli/issues/3
[#5]: https://github.com/Database-Tycoon/tycoon-cli/issues/5
[#6]: https://github.com/Database-Tycoon/tycoon-cli/issues/6
[#8]: https://github.com/Database-Tycoon/tycoon-cli/issues/8
[#9]: https://github.com/Database-Tycoon/tycoon-cli/issues/9
[#10]: https://github.com/Database-Tycoon/tycoon-cli/issues/10
[#11]: https://github.com/Database-Tycoon/tycoon-cli/issues/11
[#13]: https://github.com/Database-Tycoon/tycoon-cli/issues/13

## [0.1.1] - 2026-04-16

### Changed

- Flattened `tycoon data db <sub>` into top-level `tycoon data <sub>`:
  - `tycoon data db stats` → `tycoon data schema` (also reports any extra `.duckdb` files found in `data/`)
  - `tycoon data db query` → `tycoon data query`
  - `tycoon data db clean` → `tycoon data clean`
- `tycoon init` (without `--template`) now runs a per-component wizard that walks through ingestion, warehouse, dbt, Rill, and orchestrator individually. Each prompt describes what tycoon will do for each option and explicitly includes "skip" where it makes sense.

### Added

- `tycoon data query --source <name>` — query a specific source's raw database, with auto-resolution between the shared `raw.duckdb` (single-DB mode) and per-source `data/raw_<name>.duckdb` files. Closes [#1].
- `tycoon data query --db <path>` — query any DuckDB file directly.
- `tycoon data analyze --rill` now scaffolds the Rill project directory on demand if it doesn't exist, instead of silently skipping.
- `GET /health` endpoint on the internal server.
- `tycoon init` auto-detects existing dbt and Rill projects in common inline locations (`./dbt_project/`, `./dbt/`, `./transformation/`, `./rill/`, `./dashboards/`) and in sibling directories (e.g. `../<name>-dbt/`), and offers them as an explicit "use this" option in the wizard.
- Option to register an existing dbt project by local path or GitHub URL during `tycoon init`; remote URLs are cloned into a sibling directory.
- `TransformationTool` enum and `stack.transformation` field in `tycoon.yml` so "skip dbt" is a first-class, recorded choice (not an inferred state).
- `tycoon doctor` now reports "skipped by choice" for components the user intentionally turned off during init, instead of warning about them.
- **`tycoon register dbt <path-or-url>`** and **`tycoon register rill <path-or-url>`** — attach an existing dbt or Rill project to a tycoon.yml without re-running `tycoon init`. Supports local paths and GitHub URLs (with clone-on-register). Prompts before overwriting an already-registered component.
- **Warehouse-alignment check**: when a registered dbt project targets a different DuckDB than tycoon's warehouse (via its `profiles.yml`), the wizard / `tycoon register dbt` warns and offers to adopt the dbt path — preventing the "dbt writes here, `tycoon data query` reads there" silent-divergence footgun.
- Template smoke tests in the pytest suite: init + doctor validate cleanly for all four built-in templates (`csv-import`, `github-analytics`, `nyc-transit`, `weather-station`).

### Fixed

- `tycoon doctor` no longer falsely claims that `tycoon data analyze` creates a missing dbt project; now directs users to `tycoon init` (or to point `dbt_project_dir` at an existing project).
- `server/check-updates` now queries the correct PyPI package (`database-tycoon`) and uses `httpx` instead of `requests`.
- `tycoon data transform` now falls back to `~/.dbt/profiles.yml` when a registered external dbt project has no co-located `profiles.yml`, instead of forcing `--profiles-dir` to the project root.
- Fixed a crash in `tycoon data analyze` and `tycoon data sources run` when invoked without a source argument: the interactive "pick a source" prompt referenced `typer.Choice`, which doesn't exist at runtime. Now uses `click.Choice`. Regression test added.

[0.1.1]: https://github.com/Database-Tycoon/tycoon-cli/releases/tag/v0.1.1
[#1]: https://github.com/Database-Tycoon/tycoon-cli/issues/1

## [0.1.0] - 2026-04-09

### Added

#### Core CLI
- `tycoon init` — scaffold a new project with templates: `csv-import`, `github-analytics`, `nyc-transit`, `weather-station`
- `tycoon doctor` — environment diagnostics (checks dbt, Rill, warehouse config, and stack config)
- `tycoon check-updates` — check PyPI for a newer version of the package

#### Data Pipeline
- `tycoon data sources catalog` — browse available source integrations
- `tycoon data sources add <type>` — interactively register a source; auto-installs dlt packages on demand
- `tycoon data sources list` — list all registered sources
- `tycoon data sources show <name>` — inspect a registered source
- `tycoon data sources run <name>` — ingest a source via dlt into DuckDB
- `tycoon data sources run-all` — ingest all registered sources
- `tycoon data sources status` — show freshness and row counts per source
- `tycoon data transform run` — run `dbt build`
- `tycoon data analyze <source>` — auto-scaffold dbt staging models from raw schema; `--rill` flag generates Rill dashboards
- `tycoon data db query <sql>` — query the local DuckDB warehouse directly

#### Services
- `tycoon start` / `tycoon stop` — start/stop Rill, Dagster, Nao, and DuckDB UI
- `tycoon run <tool>` — passthrough runner for `dbt`, `dlt`, `rill`, and `dagster`

#### AI Queries (requires `tycoon[ask]`)
- `tycoon ask init` — initialize the natural language query index
- `tycoon ask sync` — sync the index with the current warehouse schema
- `tycoon ask chat` — natural language queries via Nao (Ollama supported, no API key needed)

#### Source Catalog (downloaded on demand via dlt)
- `rest_api` — any REST API; defaults to PokéAPI demo (no credentials needed)
- `filesystem` — CSV and Parquet files from local paths
- `github` — commits, issues, pull requests, repositories
- `slack` — channels, messages, users
- `stripe` — customers, invoices, products, subscriptions
- `hubspot` — companies, contacts, deals, tickets
- `notion` — databases, pages, users

#### Optional Extras
- `tycoon[dagster]` — Dagster orchestration with full asset graph
- `tycoon[ask]` — Nao + Ibis for natural language querying

### Known Limitations
- Snowflake and BigQuery warehouses are not yet supported (planned for a future release)
- `tycoon start --only rill` requires a `rill/` project directory initialized with `rill init`

[0.1.0]: https://github.com/Database-Tycoon/tycoon-cli/releases/tag/v0.1.0
