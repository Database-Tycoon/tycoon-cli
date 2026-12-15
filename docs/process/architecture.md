---
title: Target architecture
description: The four layers tycoon is moving toward by v0.3.1, the rules that come with them, habits to avoid in a new change, and the working rules for getting there
tags: [process, architecture]
related: [ci-cd-workflows]
updated: '2026-12-12'
---

# Target architecture

This page describes the shape tycoon is moving toward by v0.3.1: a library with four layers, and a CLI built on top of it.

The rules apply to new code and to the lines a PR touches. Existing code moves toward them in flight, one feature at a time, never in a standalone rewrite. Most of `src/` doesn't follow them yet, so expect the surrounding file to look different from what this page asks for.

[#662](https://github.com/Database-Tycoon/tycoon-cli/issues/662) measures how far the code has come. The [decision records](../decisions/index.md) hold the detailed designs this page summarises.

## The four layers

| Layer | Holds | Must not |
|---|---|---|
| **domain** | Typed models (project, source, run, event, finding, status), the error hierarchy, the schemas of the public surface | Do I/O, import adapters, or know about the CLI |
| **services** | Use cases such as ingest, transform, status and findings. They take config as an argument, call adapters through protocols, and return typed results | Print, exit, read the working directory implicitly, or import `typer` or `rich` |
| **adapters** | dlt, dbt, DuckDB and MotherDuck, the metadata store, the filesystem, subprocesses. Tycoon's own code reaches them through protocols such as `Destination` and `MetadataBackend` | Make product decisions, or import services or interfaces |
| **interfaces** | The Typer CLI and JSON output | Hold logic beyond parsing input, building config, calling a service and formatting the result |

Each layer imports only the layers below it: interfaces import services, services import adapters and domain, adapters import domain. An import that points up the stack, or a function-local import that exists to dodge one, means a piece of logic is in the wrong layer.

The split between services and adapters is the one to watch. An adapter returns facts: which tests ran, when a table was last loaded, how many rows a table holds. A service decides what those facts mean: that a `docs` run is not a build, that a zero-row load doesn't make a source fresh, which failures count as a fire.

### Where each layer lives

On the v0.2.7 branch:

| Layer | Today | Planned |
|---|---|---|
| domain | `src/tycoon/core/` (`events.py`, `history.py`, `metadata.py`, `motherduck.py`) and `src/tycoon/deprecation.py` | `core/errors.py` (#574, record 0004), `core/destination.py` (record 0002), `core/ledger.py` (record 0005), `core/status.py` (record 0004) |
| services | No package yet. `config.py` sits at the edge: it loads and validates `tycoon.yml` | `src/tycoon/services/` (`status.py` in record 0004, `findings.py` in record 0010) |
| adapters | `metadata_backends/`, `ingestion/` (dlt pipelines and `raw_destination`), `observability/` (reading dbt and dlt artifacts), `quack.py` | `destinations/` (record 0002), `metadata_backends/duckdb_sql.py` (record 0005) |
| interfaces | `cli.py` and `commands/`; `commands/context.py` holds `CliState` and `project_config` | `commands/output.py` for the exit-code table and the JSON envelope (record 0004) |

Many modules in `commands/` and `ingestion/` still mix layers. `commands/fire.py`, for example, is a findings engine that opens DuckDB itself. Those are the modules the planned work moves apart.

## Rules that come with the layers

### Config is built once at the CLI edge

The root callback in `cli.py` builds one `TycoonConfig` per invocation and stores it on the Click context as `CliState`. A command reads it with `project_config(ctx)` and passes it, or just the values it needs, down as a parameter. Code below the CLI takes config as an argument and never builds its own.

The module-level `tycoon.config.config` is now a stand-in that resolves to the same object during a CLI invocation, kept only until its last reader moves ([#578](https://github.com/Database-Tycoon/tycoon-cli/issues/578)). Don't add a reader of it, and don't add a `load_config()` call. Record 0001 has the design.

### Code below the CLI raises typed errors; only the CLI decides the exit

Below the command functions, code raises a `TycoonError` subclass from `tycoon.core.errors` (the module arrives with [#574](https://github.com/Database-Tycoon/tycoon-cli/pull/574)). Each class has a stable code in `area.condition` form, such as `project.schema_too_new`, a plain message, and an optional fix. When it wraps another exception it uses `raise ... from exc`, so the cause travels with it.

Only the CLI turns an error into an exit code: 0 for success, 1 for a failure, 2 for a usage error, or the exit code of a child process the command wraps. Nothing below the command functions calls `typer.Exit` or `sys.exit`, or prints an error itself. A broad `except Exception:` belongs only at the interface edge, and it records the cause. Record 0004 has the contract and the exit-code table.

### Run history goes through one metadata store

The target is that every read and write of tycoon's own history (events, the observability tables, snapshots) goes through `MetadataBackend`. The protocol grows methods named for the questions callers ask, such as the newest status of each dbt node, not for tables, so a command never needs to know how history is stored.

Today `MetadataBackend` covers only events and snapshots. The observability tables are still written by `observability/store.py` and the capture modules, and several commands still open the metadata file themselves. Record 0010's slices M1, M2a, M2b and M7 (#434, #664, #665, #666) build the shared schema module, the first read methods and typed metadata errors. Until a method exists for your question, add it to the backend as those records describe rather than opening the file.

A command doesn't open `.tycoon/metadata.duckdb` itself. It opens the backend for one unit of work, calls a method or a service, and closes it. That is what lets history move to MotherDuck without touching every command. Records 0005 and 0010 have the design and the order of the work.

### Raw data goes through one Destination

The user's data (the raw database, the warehouse, any `data/*.duckdb` file) is read only through a `Destination` built from the resolved target, and dlt gets its destination the same way, through `raw_destination`. Only the DuckDB and MotherDuck adapters may call `dlt.destinations.duckdb` or `dlt.destinations.motherduck`.

`Destination` methods are named for introspection questions: list tables, list columns, count or sample rows. The one free-form method runs SQL the user typed for `tycoon data query`, and a source-scan test is planned to keep every other caller off it. The metadata store is not a `Destination`. Records 0002 and 0010 have the design.

### The public surface and what each part promises

The public surface, and what each source promises today:

| Part | Written down in | What it promises |
|---|---|---|
| CLI commands and their options | the [compatibility policy](../reference/compatibility.md) | A deprecated command or option keeps working and warns, is listed under Deprecated in the changelog, and is removed in the next minor release at the earliest. |
| `tycoon.yml`, including keys older releases wrote | the compatibility policy | The same deprecation steps as commands and options. |
| The warning classes in `tycoon.deprecation` | the compatibility policy | The same deprecation steps, for code that imports tycoon. |
| The import path `tycoon.ingestion.destination.raw_destination` | record 0002 | The import path and its signature, one `target` argument that takes a string or a `Path`, are frozen, so pipeline shims already generated on users' disks keep working without being regenerated. |
| JSON output and exit codes | record 0004 | Exit codes stay 0, 1, 2 and a child process's own code. From 0.2.8, the envelope's keys are frozen and only gain optional keys. Removing, renaming, retyping or changing the meaning of a field bumps the command's `schema_version`, and the old version stays available for at least one minor release. An error code listed in the docs is never renamed or reused. |
| The metadata schema | record 0005 and the [observability reference](../reference/observability.md) | The observability tables keep their names and columns, and a store written by 0.1.10 or later stays readable. The planned move to time-zone-aware timestamps (#600) runs as a versioned migration that keeps a backup copy of the file. |
| The Python API | none | Not public yet; `tycoon` exports only `__version__` today. |

Listing the record-backed rows on the compatibility page is tracked in #675.

Anything not in the table has no written promise yet. Before changing something users may rely on, such as an environment variable like `TYCOON_NOTIFY_WEBHOOK_URL`, the Parquet export behind the Rill dashboards, the layout of generated pipeline files, or today's `data query --format json` output, treat it as public and raise it in the issue first.

## Habits to avoid in a new change

Each of these is small alone. Together they are what makes the code hard to change. When you notice one in your own diff, do the alternative instead.

- **Logic added to a command module because it was the file open.** Put it in the layer it belongs to. The command parses input, calls one service or adapter method, and formats the result.
- **A helper copied into a second module.** Move it to a module both callers can import.
- **A private name imported across modules**, such as `from tycoon.commands.transform import _run_dbt`. Make the function public in a shared module below both callers.
- **A function-local import that dodges an import cycle.** Fix the direction of the dependency, usually by moving the shared piece down a layer.
- **`except Exception:` that drops the cause.** Catch the exceptions you expect by name, and wrap them in a typed error with `from exc`.
- **`typer.Exit` or `sys.exit` below the command function.** Raise a typed error and let the CLI decide the exit code.
- **A new global, or a new reader of the config singleton.** Take config, or the value you need, as a parameter.
- **`duckdb.connect` or raw SQL against tycoon's metadata outside an adapter.** Call a `MetadataBackend` method, or add one named for the question.
- **A test that patches tycoon's own modules to force a path.** Drive the behaviour through `CliRunner` on a real temporary project with real DuckDB. Patch only true external boundaries: the network, an external tool's subprocess, environment variables. Needing to patch tycoon itself means a seam is missing.
- **A hand-written `tycoon.yml` or a redefined `project` fixture in a test.** Use the shared factory in `tests/fixtures/tycoon_factory.py`.
- **A change to what an existing user sees, with no warning.** Deprecate it under the compatibility policy, and test it from a project an older tycoon created.
- **A long function doing several jobs, named after the first.** Split it by job, and name each part for what it means in the domain.
- **Comments that narrate what the code does.** Let names carry that, and keep comments for why, as `CONTRIBUTING.md` already asks.

## Working rules

### Fix one habit where you work

When a feature PR lands in a messy spot, it may fix the habits in the lines it touches, within the PR size cap. It doesn't widen scope to clean the whole file. Anything bigger becomes its own issue, linked from the PR.

### Warn for a release before removing

New code goes in the new layer, and the old call site becomes a thin call into it. Old public behaviour stays, with a deprecation warning, until a release removes it on schedule.

Never leave two live implementations of the same behaviour without a deprecation and an issue that tracks the removal. A shim with no removal date is how a codebase ends up with two ways to do everything.

`CONTRIBUTING.md` ("Code conventions") still says to avoid backwards-compat shims and delete aggressively. For anything on the public surface, this rule and the compatibility policy apply instead. Internal code with no caller left can still be deleted outright.

### Say so when a PR departs from a repo convention

Sometimes the right change departs from something the repository documents or from the pattern of the surrounding file. That is fine when it is said openly.

- **Where:** in a "Deviations from repo conventions" subsection under "Notes for reviewers" in the PR body for anything PR-wide, or as a review comment on the exact lines when the departure is local to a few lines.
- **What each one says:**
  1. the documented rule or pattern being departed from, cited by file and section;
  2. what the PR does instead;
  3. why, argued from evidence a reader can check: user impact, upgrade safety, an issue number, a measured fact about the code, an upstream behaviour;
  4. the cost or risk, and how it is contained;
  5. the follow-up, if the repo doc should change.
- **Self-contained:** the reasoning stands on its own for a reviewer who has only the repository and the PR.

The test: a reviewer reads it and concludes the departure is deliberate and the reasoning holds. If the argument needs context the reader doesn't have, spell it out or don't depart.

For example, adapted from record 0001:

> **Deviations from repo conventions**
>
> - `CONTRIBUTING.md` ("Code conventions") says to avoid backwards-compat shims. This PR tolerates the keys tycoon 0.1.0 to 0.1.9 wrote (`stack.orchestrator`, `stack.orchestrator_managed`, `ask`) and warns the user to delete them, instead of rejecting the file. Every project initialised before 0.1.10 carries `stack.orchestrator`, so rejecting it would stop those projects from loading on upgrade. Cost: one table of three keys, covered by a test that loads a 0.1.9 `tycoon.yml`.

## Measuring progress

[#662](https://github.com/Database-Tycoon/tycoon-cli/issues/662) lists the counts that should only go down on the way to v0.3.1, such as `duckdb.connect` calls in `commands/`, readers of the config singleton and `except Exception:` blocks, with the `git grep` behind each one and a scoreboard per release. A PR that raises one of them should say why in its description.

## Decision records

The [decision records](../decisions/index.md) hold the accepted designs behind the rules above:

- [0001](../decisions/0001-compat-foundation-and-explicit-config.md): the compatibility foundation (warnings, unknown `tycoon.yml` keys, the schema-version check) and config built once at the CLI edge.
- [0002](../decisions/0002-destination-protocol.md): one destination path, then the `Destination` protocol with DuckDB and MotherDuck.
- [0003](../decisions/0003-source-freshness-events.md): `tycoon data transform freshness` records dbt source freshness as a metadata event.
- [0004](../decisions/0004-data-status-slice-and-error-contract.md): the `data status` reference slice, the error contract, the exit-code table and the JSON envelope.
- [0005](../decisions/0005-metadata-layer-and-run-ledger.md): one metadata access layer, where metadata lives, and a run ID across dlt and dbt.
- [0010](../decisions/0010-commands-read-through-metadata-and-destination.md): commands read history through the metadata backend and user data through the `Destination`.
