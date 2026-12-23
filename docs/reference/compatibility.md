# Compatibility and deprecations

Most people run a new tycoon against a project an older one created. This page says how tycoon changes things you rely on, how it tells you before anything goes away, and how to hide or escalate those notices.

## What the policy covers

- Commands and their options.
- Settings in `tycoon.yml`, including the ones older releases wrote.
- The warning classes in `tycoon.deprecation`, for code that imports tycoon.

A few other parts of tycoon carry a promise of their own, listed under [Other promised surfaces](#other-promised-surfaces).

## How a deprecation works

When tycoon is going to remove or rename something on that list:

1. The release that deprecates it keeps it working, and prints a warning whenever a command uses it. The warning names what is deprecated, what to use instead, and the release that removes it.
2. The deprecation is listed under **Deprecated** in the [changelog](https://github.com/Database-Tycoon/tycoon-cli/blob/main/CHANGELOG.md), with the steps to migrate.
3. It keeps working until at least the next minor release. Something deprecated in 0.2.6 still works in every later 0.2.x release, and is removed in 0.3.0 at the earliest.
4. The release that removes it lists the removal under **Removed** in the changelog.

A deprecation warning has this shape, with the parts in angle brackets filled in:

```text
WARN <what> is deprecated and will be removed in tycoon <version>. Use <replacement> instead.
```

Some warnings add the release that deprecated the feature, or a sentence on how to migrate.

## Other promised surfaces

Each promise in this section comes from an accepted design decision record, cited by number.

### The `raw_destination` import path

The `_run.py` shim tycoon writes for each installed source imports `tycoon.ingestion.destination.raw_destination`, in every shim written by 0.2.5 or later. Its import path and its signature, one `target` argument that takes a string or a `Path`, are frozen, so shims already on your disk keep working after an upgrade without being regenerated. Source: record 0002.

### Exit codes

Every command exits with one of these codes. Earlier releases already used the same codes; from 0.2.7 they are documented and promised. Source: record 0004.

| Exit code | Meaning |
|---|---|
| 0 | Success, including reports that describe problems in the data, such as stale sources |
| 1 | tycoon or the project failed |
| 2 | Invalid arguments or options |
| The child process's code | Commands that wrap another process, such as `tycoon run`, the dbt-backed `tycoon data transform` commands and the dbt step of `tycoon data run-all`, exit with that process's code |

No existing failure changes its exit code. A code above 2 can only arrive with a new opt-in flag, never by reassigning an existing failure.

### JSON output

From 0.2.8, a command's `--json` output is one JSON document whose top-level keys are `schema_version`, `command`, `tycoon_version`, `ok`, `data`, `error` and `warnings`. Source: record 0004.

- These keys are frozen. Later releases only add optional keys.
- `schema_version` is per command. Removing, renaming, retyping or changing the meaning of a field bumps it, and the old version stays available for at least one minor release.
- An error code listed in the docs is never renamed or reused for another condition.

### The metadata schema

Run history is stored in `.tycoon/metadata.duckdb`. Source: record 0005.

- The observability tables documented in the [observability reference](observability.md) keep their names and columns.
- A store written by 0.1.10 or later stays readable.
- The planned move to time-zone-aware timestamps ([#600](https://github.com/Database-Tycoon/tycoon-cli/issues/600)) runs as a versioned migration that keeps a backup copy of the file.

### The Python API

There is no public Python API yet: the `tycoon` package exports only `__version__`. Anything else you import from tycoon, apart from the surfaces on this page, has no written promise yet.

## Where warnings appear

Deprecation and `tycoon.yml` warnings (the classes in the next section) print on stderr, each one once per command, however many times the command hits it. Command output stays on stdout, so a redirect or a pipe carries only the output:

```bash
tycoon data query "select count(*) from raw.orders" --format csv > counts.csv
```

Any such warning still shows in the terminal, and `counts.csv` holds only the CSV.

Other `WARN` lines a command prints about its own work, such as `tycoon data clean` reporting a database that was not there to remove, are not part of this channel. They still print with the command's output on stdout, and the filters below don't affect them.

## Warning classes

Every class lives in `tycoon.deprecation`.

| Class | Subclass of | Raised when |
|---|---|---|
| `TycoonWarning` | `UserWarning` | Base for every warning tycoon emits |
| `TycoonDeprecationWarning` | `TycoonWarning`, `FutureWarning` | You use something that will be removed |
| `TycoonConfigWarning` | `TycoonWarning` | `tycoon.yml` holds something tycoon ignores or no longer acts on |

Deprecations are a `FutureWarning`, not a `DeprecationWarning`, because Python hides `DeprecationWarning` by default outside the script you run, and these notices are meant for the person running tycoon.

## Hiding or escalating warnings

Fixing what a warning points at is the lasting answer: a hidden deprecation still breaks when the removal ships. These settings apply to the classes above. They are for when you need quiet output for a while, or want a deprecation to fail a build.

### On the command line

Set `PYTHONWARNINGS`. Python reads it before tycoon is imported, so it only accepts built-in classes such as `FutureWarning`, not `tycoon.deprecation.TycoonDeprecationWarning`; Python ignores a filter that names a tycoon class and says so on stderr.

Hide deprecation warnings:

```bash
PYTHONWARNINGS="ignore::FutureWarning" tycoon data status
```

Hide deprecation and `tycoon.yml` warnings:

```bash
PYTHONWARNINGS="ignore::UserWarning" tycoon data status
```

Both also hide warnings of the same class from other Python libraries tycoon loads.

Fail on any deprecation, for example in CI before an upgrade:

```bash
PYTHONWARNINGS="error::FutureWarning" tycoon data run-all
```

The escalated warning becomes an error at the first deprecated use. What you see then depends on the command, until commands stop catching broad errors around their steps: most stop with a traceback and exit with status 1, a command that reports step failures itself (such as `tycoon data run-all`) prints it as that step's `ERROR` line, and a command that tolerates a failing step can carry on and exit 0. Check the output, not only the exit status. A `FutureWarning` from another library is escalated the same way.

### From Python

Code that imports tycoon gets standard Python warnings, so the `warnings` module filters them by class:

```python
import warnings

from tycoon.deprecation import TycoonDeprecationWarning

warnings.filterwarnings("error", category=TycoonDeprecationWarning)
```

### In pytest

pytest resolves classes by import, so a test suite can name tycoon's classes directly in `pyproject.toml`:

```toml
[tool.pytest.ini_options]
filterwarnings = ["error::tycoon.deprecation.TycoonDeprecationWarning"]
```
